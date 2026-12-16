"""Claude wrapper, tested offline with a fake client: request shape, fallback chain,
usage and cost, and answer parsing. No API key or network needed."""

import json
from types import SimpleNamespace

import anthropic
import httpx
import pytest

from agent import config
from agent.llm import (ANSWER_SCHEMA, TOOLS, AnswerParseError, ClaudeClient, LLMUnavailable, Usage,
                       parse_answer)

PRIMARY, FALLBACK = config.PRIMARY_MODEL, config.FALLBACK_MODEL
GOOD_JSON = json.dumps({
    "decision": "answer", "message": "The markup is 3.5%.",
    "claims": [{"text": "FX markup is 3.5%", "citations": [
        {"source": "POL-FEE-007", "ref": "main", "quote": "Foreign currency markup | 3.5%"}]}],
    "reason_codes": [], "service_request": None, "refusal_reason": None, "conflicts_noted": [],
})


def response(text=GOOD_JSON, stop_reason="end_turn", usage=(1200, 150, 900, 0)):
    i, o, cr, cw = usage
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)], stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=i, output_tokens=o, cache_read_input_tokens=cr,
                              cache_creation_input_tokens=cw),
    )


def api_error(cls, status):
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    if cls is anthropic.APIConnectionError:
        return cls(request=request)
    return cls(message=f"HTTP {status}", response=httpx.Response(status, request=request), body=None)


class FakeAnthropic:
    """Each model gets a scripted outcome: a response object or an exception to raise."""

    def __init__(self, outcomes: dict):
        self.outcomes, self.calls = outcomes, []
        self.messages = self

    async def create(self, **request):
        self.calls.append(request)
        outcome = self.outcomes[request["model"]]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


async def call(outcomes, fault=None):
    fake = FakeAnthropic(outcomes)
    client = ClaudeClient(client=fake)
    try:
        return await client.create("SYSTEM", [{"role": "user", "content": "hi"}], fault=fault), fake
    except LLMUnavailable as exc:
        return exc, fake


# ---------------------------------------------------------------- request shape
async def test_request_has_caching_structured_output_and_tools():
    _, fake = await call({PRIMARY: response()})
    req = fake.calls[0]
    assert req["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert req["cache_control"] == {"type": "ephemeral"}
    assert req["output_config"]["format"] == {"type": "json_schema", "schema": ANSWER_SCHEMA}
    assert req["output_config"]["effort"] == config.EFFORT
    assert req["tool_choice"] == {"type": "auto"}
    assert [t["name"] for t in req["tools"]] == ["search_policy", "raise_service_request"]


def test_schema_sent_is_self_contained():
    assert "$ref" not in json.dumps(ANSWER_SCHEMA) and "$defs" not in ANSWER_SCHEMA


def test_tools_are_strict_and_ticket_tool_cannot_target_another_customer():
    for tool in TOOLS:
        assert tool["strict"] and tool["input_schema"]["additionalProperties"] is False
    ticket = next(t for t in TOOLS if t["name"] == "raise_service_request")
    assert "customer_id" not in ticket["input_schema"]["properties"]
    assert ticket["input_schema"]["properties"]["category"]["enum"] == list(config.QUEUES)


# ---------------------------------------------------------------- fallback chain
async def test_primary_success():
    result, fake = await call({PRIMARY: response()})
    assert result.model_used == PRIMARY and result.failed_attempts == []
    assert len(fake.calls) == 1


@pytest.mark.parametrize("error, status", [
    (anthropic.OverloadedError, 529), (anthropic.RateLimitError, 429),
    (anthropic.InternalServerError, 500), (anthropic.APIConnectionError, None),
])
async def test_transient_primary_failure_falls_back(error, status):
    result, fake = await call({PRIMARY: api_error(error, status), FALLBACK: response()})
    assert result.model_used == FALLBACK
    assert result.failed_attempts == [(PRIMARY, error.__name__)]
    assert [c["model"] for c in fake.calls] == [PRIMARY, FALLBACK]


async def test_refusal_falls_back():
    result, _ = await call({PRIMARY: response(stop_reason="refusal"), FALLBACK: response()})
    assert result.model_used == FALLBACK and result.failed_attempts == [(PRIMARY, "refusal")]


async def test_both_models_down_raises_unavailable():
    err, _ = await call({PRIMARY: api_error(anthropic.OverloadedError, 529),
                         FALLBACK: api_error(anthropic.InternalServerError, 500)})
    assert isinstance(err, LLMUnavailable)
    assert err.attempts == [(PRIMARY, "OverloadedError"), (FALLBACK, "InternalServerError")]


async def test_bad_request_is_not_retried_on_fallback():
    err, fake = await call({PRIMARY: api_error(anthropic.BadRequestError, 400), FALLBACK: response()})
    assert isinstance(err, LLMUnavailable) and "400" in str(err)
    assert len(fake.calls) == 1  # a bug in the request: Haiku would reject it too


async def test_simulated_primary_outage_skips_the_primary_call():
    result, fake = await call({PRIMARY: response(), FALLBACK: response()}, fault="primary")
    assert result.model_used == FALLBACK
    assert [c["model"] for c in fake.calls] == [FALLBACK]
    assert result.failed_attempts == [(PRIMARY, "simulated outage")]


async def test_simulated_total_outage_makes_no_calls():
    err, fake = await call({PRIMARY: response(), FALLBACK: response()}, fault="all")
    assert isinstance(err, LLMUnavailable) and fake.calls == []


# ---------------------------------------------------------------- usage and cost
async def test_usage_is_captured():
    result, _ = await call({PRIMARY: response(usage=(1200, 150, 900, 300))})
    assert result.usage == Usage(input=1200, output=150, cache_read=900, cache_write=300)


def test_cost_uses_model_pricing():
    usage = Usage(input=1_000_000, output=100_000, cache_read=1_000_000, cache_write=0)
    assert usage.cost_usd(PRIMARY) == pytest.approx(2.00 + 1.00 + 0.10)
    assert usage.cost_usd(FALLBACK) == pytest.approx(0.10 + 0.05 + 0.01)


async def test_missing_cache_counters_count_as_zero():
    resp = response()
    resp.usage.cache_read_input_tokens = None
    resp.usage.cache_creation_input_tokens = None
    result, _ = await call({PRIMARY: resp})
    assert (result.usage.cache_read, result.usage.cache_write) == (0, 0)


# ---------------------------------------------------------------- parsing
def test_parse_valid_answer():
    assert parse_answer(response()).decision == "answer"


def test_parse_rejects_truncated_output():
    with pytest.raises(AnswerParseError, match="max_tokens"):
        parse_answer(response(stop_reason="max_tokens"))


def test_parse_rejects_wrong_shape():
    with pytest.raises(AnswerParseError, match="not a valid AgentAnswer"):
        parse_answer(response(text='{"decision": "approve", "message": "Done"}'))
