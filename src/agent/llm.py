"""LLM access: one neutral interface, two backends, model fallback, usage capture.

    get_llm()  ->  OpenRouterLLM  (default: one key, fallback to a different vendor)
               ->  AnthropicLLM   (direct API; LLM_PROVIDER=anthropic)

Both return the same LLMResult (text, tool calls, finish, usage, cost), so the graph
never sees provider-specific shapes. Each backend also builds its own messages
(user_message / assistant_message / tool_results), because the wire formats differ.

Fallback chain (config.MODELS[provider]): try each model once, in order.
  - move on: transient failures (rate limit, overload, 5xx, timeout, network), a
    provider-side error reported inside an HTTP 200, and a safety refusal;
  - stop: a request error (400/401/402). The same request would fail on the next
    model too, so that is a bug or a billing problem to surface, not an outage;
  - every model failed -> LLMUnavailable -> the graph serves the fixed safe response.
Every answer, from any model, then goes through the same validator.
"""

import asyncio
import copy
import json
import time
from dataclasses import dataclass, field

import httpx

from agent import config
from agent.schemas import AgentAnswer


# ---------------------------------------------------------------- what the model may do
def _inline_refs(schema: dict) -> dict:
    """Replace "$ref": "#/$defs/X" with the definition itself, so the schema we send is
    self-contained and doesn't depend on $ref support."""
    defs = schema.get("$defs", {})

    def resolve(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return resolve(copy.deepcopy(defs[node["$ref"].split("/")[-1]]))
            return {k: resolve(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [resolve(v) for v in node]
        return node

    return resolve(schema)


ANSWER_SCHEMA = _inline_refs(AgentAnswer.model_json_schema())

# Neutral tool definitions; each backend wraps them in its own format.
# raise_service_request has NO customer_id: the graph fills it from the authenticated
# session, so the model can't act on another customer's account whatever it is told.
TOOLS = [
    {
        "name": "search_policy",
        "description": "Search the bank's governed policy documents. Use when the documents provided "
                       "don't cover what you need, e.g. the routing queue for a request.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "What to look for"}},
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "raise_service_request",
        "description": "Create a service request for this customer in one of the routing-policy queues. "
                       "Use GENERAL when the request can't be categorised with confidence.",
        "parameters": {
            "type": "object",
            "properties": {
                "category": {"type": "string", "enum": list(config.QUEUES)},
                "summary": {"type": "string", "description": "One sentence for the team handling it"},
            },
            "required": ["category", "summary"],
            "additionalProperties": False,
        },
    },
]


# ---------------------------------------------------------------- neutral results
@dataclass
class Usage:
    input: int = 0        # uncached input tokens
    output: int = 0       # output tokens, including reasoning
    cache_read: int = 0
    cache_write: int = 0

    def cost_usd(self, model: str) -> float:
        p = config.PRICING.get(model)
        if p is None:
            return 0.0
        return (self.input * p["input"] + self.output * p["output"]
                + self.cache_read * p["cache_read"] + self.cache_write * p["cache_write"]) / 1_000_000


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict | None  # None = the model sent arguments that aren't valid JSON


@dataclass
class LLMResult:
    text: str | None                 # the final answer JSON (when finish == "end")
    tool_calls: list[ToolCall]
    finish: str                      # "end" | "tool_use" | "max_tokens"
    assistant_message: dict          # replay this into the conversation, unmodified
    model_used: str
    usage: Usage
    latency_ms: int
    failed_attempts: list[tuple[str, str]] = field(default_factory=list)  # (model, error) before success
    reported_cost_usd: float | None = None  # the provider's own figure, when it gives one

    @property
    def cost_usd(self) -> float:
        if self.reported_cost_usd is not None:
            return self.reported_cost_usd
        return self.usage.cost_usd(self.model_used)


class LLMUnavailable(Exception):
    def __init__(self, attempts: list[tuple[str, str]]):
        self.attempts = attempts
        super().__init__("; ".join(f"{m}: {e}" for m, e in attempts))


class _TryNextModel(Exception):
    """This model failed in a way another model may not: move down the chain."""


class _RequestError(Exception):
    """The request itself is wrong: every model would reject it."""


# ---------------------------------------------------------------- shared fallback loop
class BaseLLM:
    provider = ""

    def __init__(self, models: tuple[str, ...] | None = None):
        self.models = models or config.MODELS[self.provider]
        self._semaphore = asyncio.Semaphore(config.LLM_CONCURRENCY)  # cap concurrent calls

    async def create(self, system: str, messages: list[dict], fault: str | None = None) -> LLMResult:
        """fault (demo only): 'primary' simulates the primary model being down, 'all' every model."""
        failed: list[tuple[str, str]] = []
        for i, model in enumerate(self.models):
            if fault == "all" or (fault == "primary" and i == 0):
                failed.append((model, "simulated outage"))
                continue
            started = time.perf_counter()
            try:
                async with self._semaphore:
                    result = await self._call(model, system, messages)
            except _TryNextModel as exc:
                failed.append((model, str(exc)))
                continue
            except _RequestError as exc:
                raise LLMUnavailable(failed + [(model, str(exc))]) from exc
            result.latency_ms = round((time.perf_counter() - started) * 1000)
            result.failed_attempts = failed
            return result
        raise LLMUnavailable(failed)

    async def _call(self, model: str, system: str, messages: list[dict]) -> LLMResult:
        raise NotImplementedError

    # message builders, so the graph stays provider-neutral
    @staticmethod
    def user_message(text: str) -> dict:
        return {"role": "user", "content": text}

    def tool_results(self, results: list[tuple[str, str, bool]]) -> list[dict]:
        """results: (tool_call_id, content, is_error) -> messages to append."""
        raise NotImplementedError


# ---------------------------------------------------------------- OpenRouter backend
RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


class OpenRouterLLM(BaseLLM):
    """OpenRouter's OpenAI-style chat completions API, over plain httpx."""

    provider = "openrouter"

    def __init__(self, models: tuple[str, ...] | None = None, http: httpx.AsyncClient | None = None,
                 api_key: str | None = None):
        super().__init__(models)
        self._http = http or httpx.AsyncClient(base_url=config.OPENROUTER_BASE_URL, timeout=config.LLM_TIMEOUT_S)
        self._api_key = api_key if api_key is not None else config.OPENROUTER_API_KEY

    def _request(self, model: str, system: str, messages: list[dict]) -> dict:
        return {
            "model": model,
            "max_tokens": config.MAX_TOKENS,
            "messages": [
                # The system prompt is identical on every request: mark it cacheable.
                # (Anthropic models honour cache_control; other vendors cache automatically.)
                {"role": "system", "content": [
                    {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]},
                *messages,
            ],
            "tools": [{"type": "function", "function": t} for t in TOOLS],
            "tool_choice": "auto",
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "agent_answer", "strict": True, "schema": ANSWER_SCHEMA}},
            "reasoning": {"effort": config.EFFORT},
            # Only route to provider endpoints that support tools + structured output;
            # without this OpenRouter may silently drop response_format.
            "provider": {"require_parameters": True},
        }

    async def _call(self, model: str, system: str, messages: list[dict]) -> LLMResult:
        try:
            response = await self._http.post(
                "/chat/completions", json=self._request(model, system, messages),
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
        except httpx.TransportError as exc:  # network errors and timeouts
            raise _TryNextModel(type(exc).__name__) from exc

        if response.status_code in RETRYABLE_STATUS:
            raise _TryNextModel(f"HTTP {response.status_code}")
        if response.status_code in (403, 404):  # moderation block / no endpoint for this model
            raise _TryNextModel(f"HTTP {response.status_code}")
        if response.status_code != 200:  # 400 bad request, 401 key, 402 credits
            raise _RequestError(f"HTTP {response.status_code}: {_error_message(response)}")

        body = response.json()
        # OpenRouter can report a provider failure inside an HTTP 200.
        if "error" in body:
            raise _TryNextModel(f"provider error: {body['error'].get('message', '')[:80]}")
        choice = body["choices"][0]
        if choice.get("error") or choice.get("finish_reason") == "error":
            raise _TryNextModel("provider error mid-response")
        if choice.get("finish_reason") == "content_filter":
            raise _TryNextModel("refusal")

        message = choice["message"]
        tool_calls = [ToolCall(c["id"], c["function"]["name"], _json_or_none(c["function"]["arguments"]))
                      for c in message.get("tool_calls") or []]
        if tool_calls:
            finish = "tool_use"
        elif choice.get("finish_reason") == "length":
            finish = "max_tokens"
        else:
            finish = "end"
        # Replay exactly what came back (incl. reasoning_details), as OpenRouter requires.
        assistant = {k: v for k, v in message.items() if k in ("role", "content", "tool_calls", "reasoning_details")}

        u = body.get("usage") or {}
        details = u.get("prompt_tokens_details") or {}
        cache_read = details.get("cached_tokens") or 0
        cache_write = details.get("cache_write_tokens") or 0
        usage = Usage(input=max(0, (u.get("prompt_tokens") or 0) - cache_read - cache_write),
                      output=u.get("completion_tokens") or 0, cache_read=cache_read, cache_write=cache_write)
        return LLMResult(text=message.get("content"), tool_calls=tool_calls, finish=finish,
                         assistant_message=assistant, model_used=model, usage=usage,
                         latency_ms=0, reported_cost_usd=u.get("cost"))

    def tool_results(self, results: list[tuple[str, str, bool]]) -> list[dict]:
        # This format has no is_error flag, so errors are marked in the text.
        return [{"role": "tool", "tool_call_id": call_id, "content": f"ERROR: {content}" if is_error else content}
                for call_id, content, is_error in results]


def _json_or_none(text: str) -> dict | None:
    try:
        value = json.loads(text or "{}")
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _error_message(response: httpx.Response) -> str:
    try:
        return response.json()["error"]["message"][:200]
    except (ValueError, KeyError, TypeError):
        return response.text[:200]


# ---------------------------------------------------------------- Anthropic backend
class AnthropicLLM(BaseLLM):
    """The Anthropic Messages API through the official SDK."""

    provider = "anthropic"

    def __init__(self, models: tuple[str, ...] | None = None, client=None):
        super().__init__(models)
        import anthropic  # imported here: slow to import, and unused on the OpenRouter path
        self._anthropic = anthropic
        # max_retries=1: one quick SDK retry, then hand over to the fallback model,
        # rather than spending the customer's time retrying a model that is down.
        self._client = client or anthropic.AsyncAnthropic(max_retries=1, timeout=config.LLM_TIMEOUT_S)

    def _request(self, model: str, system: str, messages: list[dict]) -> dict:
        return {
            "model": model,
            "max_tokens": config.MAX_TOKENS,
            # Tools render before system, so the cached prefix is tools + system.
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            # Top-level auto-cache: also caches the conversation so far, which pays off
            # on the 2nd+ call inside one request's tool loop.
            "cache_control": {"type": "ephemeral"},
            "messages": messages,
            "tools": [{"name": t["name"], "description": t["description"], "strict": True,
                       "input_schema": t["parameters"]} for t in TOOLS],
            "tool_choice": {"type": "auto"},
            "output_config": {
                "format": {"type": "json_schema", "schema": ANSWER_SCHEMA},
                "effort": config.EFFORT,
            },
        }

    async def _call(self, model: str, system: str, messages: list[dict]) -> LLMResult:
        a = self._anthropic
        try:
            response = await self._client.messages.create(**self._request(model, system, messages))
        except (a.RateLimitError, a.InternalServerError, a.APIConnectionError) as exc:  # incl. 529 overloaded
            raise _TryNextModel(type(exc).__name__) from exc
        except a.APIStatusError as exc:  # 4xx: a bug in our request, not an outage
            raise _RequestError(f"{type(exc).__name__} {exc.status_code}") from exc
        if response.stop_reason == "refusal":
            raise _TryNextModel("refusal")

        text = next((b.text for b in response.content if b.type == "text"), None)
        tool_calls = [ToolCall(b.id, b.name, b.input) for b in response.content if b.type == "tool_use"]
        finish = {"tool_use": "tool_use", "max_tokens": "max_tokens"}.get(response.stop_reason, "end")
        u = response.usage
        usage = Usage(u.input_tokens, u.output_tokens,
                      u.cache_read_input_tokens or 0, u.cache_creation_input_tokens or 0)
        # Replay the content blocks unchanged (thinking blocks included).
        return LLMResult(text=text, tool_calls=tool_calls, finish=finish,
                         assistant_message={"role": "assistant", "content": response.content},
                         model_used=model, usage=usage, latency_ms=0)

    def tool_results(self, results: list[tuple[str, str, bool]]) -> list[dict]:
        return [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": call_id, "content": content, "is_error": is_error}
            for call_id, content, is_error in results]}]


# ---------------------------------------------------------------- factory
_llm: BaseLLM | None = None


def get_llm() -> BaseLLM:
    """One client per process, chosen by LLM_PROVIDER."""
    global _llm
    if _llm is None:
        backends = {"openrouter": OpenRouterLLM, "anthropic": AnthropicLLM}
        if config.LLM_PROVIDER not in backends:
            raise ValueError(f"LLM_PROVIDER must be one of {sorted(backends)}, not {config.LLM_PROVIDER!r}")
        _llm = backends[config.LLM_PROVIDER]()
    return _llm


# ---------------------------------------------------------------- parsing
class AnswerParseError(ValueError):
    pass


def parse_answer(result: LLMResult) -> AgentAnswer:
    """Turn a final (non-tool) result into an AgentAnswer, or raise AnswerParseError."""
    if result.finish == "max_tokens":
        raise AnswerParseError("response was cut off at max_tokens")
    if not result.text:
        raise AnswerParseError("response has no text")
    text = result.text.strip()
    if text.startswith("```"):  # some models wrap JSON in a code fence despite the schema
        text = text.strip("`").removeprefix("json").strip()
    try:
        return AgentAnswer.model_validate_json(text)
    except ValueError as exc:
        raise AnswerParseError(f"response is not a valid AgentAnswer: {exc}") from exc
