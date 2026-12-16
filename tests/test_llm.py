"""LLM backends, tested offline: request shape, fallback chain, usage and cost, parsing.
OpenRouter runs against httpx.MockTransport; Anthropic against a fake SDK client.
No API key or network needed."""

import json
from types import SimpleNamespace

import anthropic
import httpx
import pytest

from agent import config
from agent.llm import (ANSWER_SCHEMA, TOOLS, AnswerParseError, AnthropicLLM, LLMResult, LLMUnavailable,
                       OpenRouterLLM, Usage, parse_answer)

GOOD_JSON = json.dumps({
    "decision": "answer", "message": "The markup is 3.5%.",
    "claims": [{"text": "FX markup is 3.5%", "citations": [
        {"source": "POL-FEE-007", "ref": "main", "quote": "Foreign currency markup | 3.5%"}]}],
    "reason_codes": [], "service_request": None, "refusal_reason": None, "conflicts_noted": [],
})


# ================================================================ OpenRouter
OR_PRIMARY, OR_FALLBACK = "vendor-a/model-1", "vendor-b/model-2"


def or_body(content=GOOD_JSON, finish="stop", tool_calls=None, usage=None, model=None):
    message = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {"model": model, "choices": [{"message": message, "finish_reason": finish}],
            "usage": usage or {"prompt_tokens": 1500, "completion_tokens": 200,
                               "prompt_tokens_details": {"cached_tokens": 1000, "cache_write_tokens": 0},
                               "cost": 0.0042}}


async def or_call(outcomes: dict, fault=None):
    """outcomes: model -> (status, body) or an httpx exception to raise."""
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        sent.append(payload)
        outcome = outcomes[payload["model"]]
        if isinstance(outcome, Exception):
            raise outcome
        status, body = outcome
        return httpx.Response(status, json=body)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://or.test")
    llm = OpenRouterLLM(models=(OR_PRIMARY, OR_FALLBACK), http=http, api_key="test-key")
    try:
        return await llm.create("SYSTEM", [llm.user_message("hi")], fault=fault), sent
    except LLMUnavailable as exc:
        return exc, sent


async def test_openrouter_request_shape():
    _, sent = await or_call({OR_PRIMARY: (200, or_body())})
    req = sent[0]
    assert req["messages"][0]["role"] == "system"
    assert req["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert req["response_format"]["json_schema"]["schema"] == ANSWER_SCHEMA
    assert req["response_format"]["json_schema"]["strict"] is True
    assert req["provider"] == {"require_parameters": True}
    assert req["reasoning"] == {"effort": config.EFFORT}
    assert [t["function"]["name"] for t in req["tools"]] == ["search_policy", "raise_service_request"]


async def test_openrouter_success_parses_answer_usage_and_cost():
    result, _ = await or_call({OR_PRIMARY: (200, or_body())})
    assert result.model_used == OR_PRIMARY and result.finish == "end"
    assert result.usage == Usage(input=500, output=200, cache_read=1000, cache_write=0)
    assert result.cost_usd == pytest.approx(0.0042)  # the provider's reported cost wins
    assert parse_answer(result).decision == "answer"


async def test_openrouter_tool_calls():
    calls = [{"id": "call_1", "type": "function",
              "function": {"name": "search_policy", "arguments": '{"query": "dispute queue"}'}},
             {"id": "call_2", "type": "function",
              "function": {"name": "search_policy", "arguments": "{not json"}}]
    result, _ = await or_call({OR_PRIMARY: (200, or_body(content=None, finish="tool_calls", tool_calls=calls))})
    assert result.finish == "tool_use"
    assert result.tool_calls[0].arguments == {"query": "dispute queue"}
    assert result.tool_calls[1].arguments is None  # invalid JSON is reported, not guessed
    assert result.assistant_message["tool_calls"] == calls


@pytest.mark.parametrize("outcome, reason", [
    ((429, {"error": {"message": "rate limited"}}), "HTTP 429"),
    ((502, {"error": {"message": "bad gateway"}}), "HTTP 502"),
    ((200, {"error": {"code": 502, "message": "upstream died"}}), "provider error"),
    ((200, {"choices": [{"message": {}, "finish_reason": "error", "error": {"code": 502}}]}), "provider error"),
    ((200, or_body(finish="content_filter")), "refusal"),
    (httpx.ConnectTimeout("slow"), "ConnectTimeout"),
])
async def test_openrouter_transient_failures_fall_back(outcome, reason):
    result, sent = await or_call({OR_PRIMARY: outcome, OR_FALLBACK: (200, or_body())})
    assert result.model_used == OR_FALLBACK
    assert result.failed_attempts[0][0] == OR_PRIMARY and reason in result.failed_attempts[0][1]


@pytest.mark.parametrize("status", [400, 401, 402])
async def test_openrouter_request_errors_are_not_retried(status):
    err, sent = await or_call({OR_PRIMARY: (status, {"error": {"message": "nope"}}), OR_FALLBACK: (200, or_body())})
    assert isinstance(err, LLMUnavailable) and str(status) in str(err)
    assert len(sent) == 1


async def test_openrouter_all_down_raises():
    err, _ = await or_call({OR_PRIMARY: (503, {}), OR_FALLBACK: (500, {})})
    assert isinstance(err, LLMUnavailable) and len(err.attempts) == 2


async def test_openrouter_length_is_max_tokens():
    result, _ = await or_call({OR_PRIMARY: (200, or_body(content='{"decision": "ans', finish="length"))})
    with pytest.raises(AnswerParseError, match="max_tokens"):
        parse_answer(result)


def test_openrouter_tool_results_mark_errors():
    llm = OpenRouterLLM(models=(OR_PRIMARY,), http=httpx.AsyncClient(), api_key="k")
    msgs = llm.tool_results([("c1", "ok", False), ("c2", "timeout", True)])
    assert msgs == [{"role": "tool", "tool_call_id": "c1", "content": "ok"},
                    {"role": "tool", "tool_call_id": "c2", "content": "ERROR: timeout"}]


# ================================================================ Anthropic
A_PRIMARY, A_FALLBACK = config.MODELS["anthropic"]


def a_response(text=GOOD_JSON, stop_reason="end_turn", usage=(1200, 150, 900, 0), tool_use=None):
    i, o, cr, cw = usage
    content = [SimpleNamespace(type="text", text=text)] if text else []
    if tool_use:
        content.append(SimpleNamespace(type="tool_use", **tool_use))
    return SimpleNamespace(
        content=content, stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=i, output_tokens=o, cache_read_input_tokens=cr,
                              cache_creation_input_tokens=cw),
    )


def api_error(cls, status):
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    if cls is anthropic.APIConnectionError:
        return cls(request=request)
    return cls(message=f"HTTP {status}", response=httpx.Response(status, request=request), body=None)


class FakeAnthropic:
    def __init__(self, outcomes: dict):
        self.outcomes, self.calls = outcomes, []
        self.messages = self

    async def create(self, **request):
        self.calls.append(request)
        outcome = self.outcomes[request["model"]]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


async def a_call(outcomes, fault=None):
    fake = FakeAnthropic(outcomes)
    llm = AnthropicLLM(client=fake)
    try:
        return await llm.create("SYSTEM", [llm.user_message("hi")], fault=fault), fake
    except LLMUnavailable as exc:
        return exc, fake


async def test_anthropic_request_has_caching_structured_output_and_strict_tools():
    _, fake = await a_call({A_PRIMARY: a_response()})
    req = fake.calls[0]
    assert req["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert req["output_config"] == {"format": {"type": "json_schema", "schema": ANSWER_SCHEMA},
                                     "effort": config.EFFORT}
    assert all(t["strict"] for t in req["tools"])


@pytest.mark.parametrize("error, status", [
    (anthropic.OverloadedError, 529), (anthropic.RateLimitError, 429),
    (anthropic.InternalServerError, 500), (anthropic.APIConnectionError, None),
])
async def test_anthropic_transient_failure_falls_back(error, status):
    result, fake = await a_call({A_PRIMARY: api_error(error, status), A_FALLBACK: a_response()})
    assert result.model_used == A_FALLBACK
    assert [c["model"] for c in fake.calls] == [A_PRIMARY, A_FALLBACK]


async def test_anthropic_refusal_falls_back():
    result, _ = await a_call({A_PRIMARY: a_response(stop_reason="refusal"), A_FALLBACK: a_response()})
    assert result.failed_attempts == [(A_PRIMARY, "refusal")]


async def test_anthropic_bad_request_is_not_retried():
    err, fake = await a_call({A_PRIMARY: api_error(anthropic.BadRequestError, 400), A_FALLBACK: a_response()})
    assert isinstance(err, LLMUnavailable) and len(fake.calls) == 1


async def test_anthropic_usage_and_tool_calls():
    tool = {"id": "tu_1", "name": "search_policy", "input": {"query": "x"}}
    result, _ = await a_call({A_PRIMARY: a_response(text=None, stop_reason="tool_use", usage=(10, 5, 900, 300),
                                                    tool_use=tool)})
    assert result.finish == "tool_use" and result.tool_calls[0].arguments == {"query": "x"}
    assert result.usage == Usage(10, 5, 900, 300)
    msgs = AnthropicLLM(client=FakeAnthropic({})).tool_results([("tu_1", "boom", True)])
    assert msgs[0]["content"][0] == {"type": "tool_result", "tool_use_id": "tu_1", "content": "boom",
                                     "is_error": True}


# ================================================================ shared
def test_schema_sent_is_self_contained():
    assert "$ref" not in json.dumps(ANSWER_SCHEMA) and "$defs" not in ANSWER_SCHEMA


def test_ticket_tool_cannot_target_another_customer():
    ticket = next(t for t in TOOLS if t["name"] == "raise_service_request")
    assert "customer_id" not in ticket["parameters"]["properties"]
    assert ticket["parameters"]["properties"]["category"]["enum"] == list(config.QUEUES)
    assert all(t["parameters"]["additionalProperties"] is False for t in TOOLS)


async def test_simulated_outages():
    result, sent = await or_call({OR_PRIMARY: (200, or_body()), OR_FALLBACK: (200, or_body())}, fault="primary")
    assert result.model_used == OR_FALLBACK and [s["model"] for s in sent] == [OR_FALLBACK]
    err, sent = await or_call({OR_PRIMARY: (200, or_body())}, fault="all")
    assert isinstance(err, LLMUnavailable) and sent == []


def test_cost_from_pricing_table():
    usage = Usage(input=1_000_000, output=100_000, cache_read=1_000_000, cache_write=0)
    assert usage.cost_usd("anthropic/claude-sonnet-5.5") == pytest.approx(2.00 + 1.00 + 0.10)
    assert usage.cost_usd("unknown/model") == 0.0


def _result(text, finish="end"):
    return LLMResult(text=text, tool_calls=[], finish=finish, assistant_message={}, model_used="m",
                     usage=Usage(), latency_ms=0)


def test_parse_handles_code_fence_and_rejects_wrong_shape():
    assert parse_answer(_result(f"```json\n{GOOD_JSON}\n```")).decision == "answer"
    with pytest.raises(AnswerParseError, match="not a valid AgentAnswer"):
        parse_answer(_result('{"decision": "approve", "message": "Done"}'))
    with pytest.raises(AnswerParseError, match="no text"):
        parse_answer(_result(None))
