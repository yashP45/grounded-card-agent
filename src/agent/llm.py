"""Claude wrapper: one call with structured output, tools, caching and model fallback.

Fallback chain:  claude-sonnet-5-5  ->  claude-haiku-5-5  ->  LLMUnavailable
  - moves to the next model on transient failures (rate limit, overload, 5xx,
    connection/timeout) and on a safety-classifier refusal (stop_reason "refusal");
  - does NOT move on for a 4xx request error: the same request would fail again,
    so that is a bug to surface, not an outage to route around;
  - when every model fails, the graph serves the fixed safe response (no model).
Every answer, from either model, goes through the same validator.

Usage (input, output, cache read/write tokens) is captured per call for cost.
"""

import asyncio
import copy
import time
from dataclasses import dataclass, field

import anthropic

from agent import config
from agent.schemas import AgentAnswer

# ---------------------------------------------------------------- request shapes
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

# The model sees these tools. Note raise_service_request has NO customer_id: the graph
# fills it from the authenticated session, so the model can't act on another account.
TOOLS = [
    {
        "name": "search_policy",
        "description": "Search the bank's governed policy documents. Use when the documents provided "
                       "don't cover what you need, e.g. the routing queue for a request.",
        "strict": True,
        "input_schema": {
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
        "strict": True,
        "input_schema": {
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

# ---------------------------------------------------------------- results and errors
RETRYABLE = (
    anthropic.RateLimitError,       # 429
    anthropic.OverloadedError,      # 529
    anthropic.InternalServerError,  # 5xx
    anthropic.APIConnectionError,   # network; includes APITimeoutError
)


@dataclass
class Usage:
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0

    def cost_usd(self, model: str) -> float:
        p = config.PRICING[model]
        return (self.input * p["input"] + self.output * p["output"]
                + self.cache_read * p["cache_read"] + self.cache_write * p["cache_write"]) / 1_000_000


@dataclass
class LLMResult:
    response: object                # the SDK Message: content blocks, stop_reason
    model_used: str
    usage: Usage
    latency_ms: int
    failed_attempts: list[tuple[str, str]] = field(default_factory=list)  # (model, error) before success

    @property
    def cost_usd(self) -> float:
        return self.usage.cost_usd(self.model_used)


class LLMUnavailable(Exception):
    def __init__(self, attempts: list[tuple[str, str]]):
        self.attempts = attempts
        super().__init__("; ".join(f"{m}: {e}" for m, e in attempts))


# ---------------------------------------------------------------- client
class ClaudeClient:
    def __init__(self, client: anthropic.AsyncAnthropic | None = None,
                 models: tuple[str, ...] = (config.PRIMARY_MODEL, config.FALLBACK_MODEL)):
        # max_retries=1: one quick SDK retry, then hand over to the fallback model,
        # rather than spending the customer's time retrying a model that is down.
        self._client = client or anthropic.AsyncAnthropic(max_retries=1, timeout=60.0)
        self.models = models
        self._semaphore = asyncio.Semaphore(config.LLM_CONCURRENCY)  # cap concurrent calls

    def _request(self, model: str, system: str, messages: list[dict]) -> dict:
        return {
            "model": model,
            "max_tokens": config.MAX_TOKENS,
            # The system prompt is identical on every request: mark it cacheable. Tools render
            # before system, so the cached prefix is tools + system.
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            # Top-level auto-cache: also caches the conversation so far, which pays off
            # on the 2nd+ call inside one request's tool loop.
            "cache_control": {"type": "ephemeral"},
            "messages": messages,
            "tools": TOOLS,
            "tool_choice": {"type": "auto"},
            "output_config": {
                "format": {"type": "json_schema", "schema": ANSWER_SCHEMA},
                "effort": config.EFFORT,
            },
        }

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
                    response = await self._client.messages.create(**self._request(model, system, messages))
            except RETRYABLE as exc:
                failed.append((model, type(exc).__name__))
                continue
            except anthropic.APIStatusError as exc:  # 4xx: a bug in our request, not an outage
                raise LLMUnavailable(failed + [(model, f"{type(exc).__name__} {exc.status_code}")]) from exc
            if response.stop_reason == "refusal":
                failed.append((model, "refusal"))
                continue
            u = response.usage
            usage = Usage(u.input_tokens, u.output_tokens,
                          u.cache_read_input_tokens or 0, u.cache_creation_input_tokens or 0)
            return LLMResult(response, model, usage, round((time.perf_counter() - started) * 1000), failed)
        raise LLMUnavailable(failed)


# ---------------------------------------------------------------- parsing
class AnswerParseError(ValueError):
    pass


def parse_answer(response) -> AgentAnswer:
    """Turn a final (non-tool) response into an AgentAnswer, or raise AnswerParseError."""
    if response.stop_reason == "max_tokens":
        raise AnswerParseError("response was cut off at max_tokens")
    text = next((b.text for b in response.content if b.type == "text"), None)
    if text is None:
        raise AnswerParseError("response has no text block")
    try:
        return AgentAnswer.model_validate_json(text)
    except ValueError as exc:
        raise AnswerParseError(f"response is not a valid AgentAnswer: {exc}") from exc
