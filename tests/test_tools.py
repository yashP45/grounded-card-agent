"""Tools honour the tools.md contract, and the retry wrapper behaves as designed."""

import inspect
import re

import pytest

from agent import config, tools


@pytest.fixture(autouse=True)
def fast_tools(monkeypatch):
    """No real waiting in tests; failures only when a test forces them."""
    monkeypatch.setattr(config, "TOOL_LATENCY_S", 0)
    monkeypatch.setattr(config, "BACKOFF_BASE_S", 0)
    monkeypatch.setattr(config, "TOOL_FAILURE_MODE", "never")


class ScriptedRng:
    """Stands in for the seeded RNG: returns a fixed sequence of values."""

    def __init__(self, values):
        self.values = list(values)

    def random(self):
        return self.values.pop(0)


# ---------------------------------------------------------------- contract shape
def test_signatures_match_contract():
    assert list(inspect.signature(tools.get_account_state).parameters) == ["customer_id"]
    assert list(inspect.signature(tools.raise_service_request).parameters) == [
        "customer_id", "category", "summary",
    ]


# ---------------------------------------------------------------- get_account_state
async def test_returns_record_for_known_customer():
    record = await tools.get_account_state("CUST-2000")
    assert record["card_product"] == "Signature"
    assert record["card_year_spend"] == 162000


async def test_returns_a_copy_not_the_store():
    record = await tools.get_account_state("CUST-2000")
    record["current_limit"] = 999_999
    assert (await tools.get_account_state("CUST-2000"))["current_limit"] == 120000


async def test_unknown_customer_raises_customer_not_found():
    with pytest.raises(tools.CustomerNotFound):
        await tools.get_account_state("CUST-9999")


async def test_forced_failure_raises_upstream_timeout():
    with tools.failure_mode("always"), pytest.raises(tools.UpstreamTimeout):
        await tools.get_account_state("CUST-2000")


async def test_failure_override_is_scoped_to_the_block():
    with tools.failure_mode("always"):
        pass
    assert await tools.get_account_state("CUST-2000")  # back to "never"


async def test_random_mode_fails_about_one_in_twelve():
    tools.reset_rng(7)
    failures = 0
    with tools.failure_mode("random"):
        for _ in range(1200):
            try:
                await tools.get_account_state("CUST-2000")
            except tools.UpstreamTimeout:
                failures += 1
    assert 0.05 < failures / 1200 < 0.12  # expected ≈ 0.083


# ---------------------------------------------------------------- raise_service_request
async def test_raise_request_returns_contract_shape():
    result = await tools.raise_service_request("CUST-2002", "DISPUTES", "Unrecognised transaction")
    assert set(result) == {"request_id", "queue", "sla_hours"}
    assert re.fullmatch(r"SR-\d+", result["request_id"])
    assert result["queue"] == "DISPUTES" and result["sla_hours"] == 48
    assert any(r["request_id"] == result["request_id"] for r in tools.SERVICE_REQUESTS)


async def test_request_ids_are_unique():
    a = await tools.raise_service_request("CUST-2000", "GENERAL", "a")
    b = await tools.raise_service_request("CUST-2000", "GENERAL", "b")
    assert a["request_id"] != b["request_id"]


@pytest.mark.parametrize("category", ["disputes", "FRAUD", "Transaction dispute", ""])
async def test_invalid_category_is_rejected_not_guessed(category):
    with pytest.raises(tools.InvalidCategory):
        await tools.raise_service_request("CUST-2000", category, "x")


def test_sla_hours_match_routing_policy():
    """Each queue's SLA in config must match the number stated in POL-SVC-006."""
    policy = (config.CORPUS_DIR / "POL-SVC-006_service_request_routing.md").read_text(encoding="utf-8")
    stated = {q: (int(n), unit) for q, n, unit in re.findall(r"-> (\w+), SLA (\d+) (hours?|working days?)", policy)}
    stated["GENERAL"] = (1, "working day")  # stated in prose: "reviewed by a human within 1 working day"
    for queue, hours in config.QUEUE_SLA_HOURS.items():
        n, unit = stated[queue]
        assert hours == (n if unit.startswith("hour") else n * 24), queue


def test_sla_wording_is_the_policys_own():
    """The time frame the customer is told must appear word for word in POL-SVC-006."""
    policy = (config.CORPUS_DIR / "POL-SVC-006_service_request_routing.md").read_text(encoding="utf-8")
    assert set(config.QUEUE_SLA_TEXT) == set(config.QUEUE_SLA_HOURS)
    for queue, text in config.QUEUE_SLA_TEXT.items():
        expected = f"within {text}" if queue == "GENERAL" else f"{queue}, SLA {text}"
        assert expected in policy, queue


# ---------------------------------------------------------------- retry wrapper
async def test_retry_succeeds_first_time():
    lookup = await tools.fetch_account_with_retry("CUST-2000")
    assert lookup.status == "ok" and lookup.attempts == 1 and lookup.errors == []


async def test_retry_recovers_after_one_timeout(monkeypatch):
    monkeypatch.setattr(tools, "_rng", ScriptedRng([0.0, 0.99]))  # fail, then succeed
    with tools.failure_mode("random"):
        lookup = await tools.fetch_account_with_retry("CUST-2000")
    assert lookup.status == "ok" and lookup.attempts == 2
    assert lookup.errors == ["UpstreamTimeout"]


async def test_retry_gives_up_after_three_attempts():
    with tools.failure_mode("always"):
        lookup = await tools.fetch_account_with_retry("CUST-2000")
    assert lookup.status == "unavailable" and lookup.record is None
    assert lookup.attempts == 3 and lookup.errors == ["UpstreamTimeout"] * 3


async def test_unknown_customer_is_not_retried():
    lookup = await tools.fetch_account_with_retry("CUST-9999")
    assert lookup.status == "not_found" and lookup.attempts == 1


async def test_slow_call_counts_as_timeout(monkeypatch):
    monkeypatch.setattr(config, "TOOL_LATENCY_S", 0.05)
    monkeypatch.setattr(config, "ACCOUNT_CALL_TIMEOUT_S", 0.01)
    lookup = await tools.fetch_account_with_retry("CUST-2000")
    assert lookup.status == "unavailable" and lookup.errors == ["TimeoutError"] * 3
