"""The two supplied tools, implemented exactly to the contracts in data/tools.md,
plus the caller-side retry wrapper the agent uses for the account lookup.

Contract (do not change):
  get_account_state(customer_id) -> dict
      the record from accounts.json; CustomerNotFound for an unknown id;
      ~400 ms latency; fails with UpstreamTimeout roughly 1 call in 12.
  raise_service_request(customer_id, category, summary) -> dict
      {"request_id": "SR-…", "queue": "…", "sla_hours": int};
      InvalidCategory for any category not named in POL-SVC-006. It never guesses.

The functions are async, so concurrent requests can wait on latency in parallel.
Names, parameters, return shapes and errors match the contract.
"""

import asyncio
import copy
import itertools
import json
import random
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from agent import config


# ---------------------------------------------------------------- errors
class ToolError(Exception):
    """Base class for errors raised by the supplied tools."""


class CustomerNotFound(ToolError):
    pass


class UpstreamTimeout(ToolError):
    pass


class InvalidCategory(ToolError):
    pass


# ---------------------------------------------------------------- data
_ACCOUNTS: dict[str, dict] = json.loads(config.ACCOUNTS_PATH.read_text(encoding="utf-8"))

# Every request raised, kept in memory, so code can check a ticket really exists.
SERVICE_REQUESTS: list[dict] = []
_request_numbers = itertools.count(10001)


# ---------------------------------------------------------------- fault simulation
# Seeded, so a run of the eval or the tests sees the same failures every time.
_rng = random.Random(config.TOOL_SEED)

# Per-request override of TOOL_FAILURE_MODE. A ContextVar is isolated per asyncio
# task, so forcing a failure for one API request never affects a concurrent one.
_failure_mode: ContextVar[str | None] = ContextVar("failure_mode", default=None)


@contextmanager
def failure_mode(mode: str):
    """Force the account tool's behaviour inside this block: 'always' | 'never' | 'random'."""
    if mode not in ("always", "never", "random"):
        raise ValueError(f"unknown failure mode: {mode}")
    token = _failure_mode.set(mode)
    try:
        yield
    finally:
        _failure_mode.reset(token)


def reset_rng(seed: int = config.TOOL_SEED) -> None:
    """Restart the failure sequence, e.g. at the start of an eval run."""
    _rng.seed(seed)


def _should_fail() -> bool:
    mode = _failure_mode.get() or config.TOOL_FAILURE_MODE
    if mode == "always":
        return True
    if mode == "never":
        return False
    return _rng.random() < config.TOOL_TIMEOUT_RATE


# ---------------------------------------------------------------- the tools
async def get_account_state(customer_id: str) -> dict:
    await asyncio.sleep(config.TOOL_LATENCY_S)
    if _should_fail():
        raise UpstreamTimeout("account service did not respond")
    if customer_id not in _ACCOUNTS:
        raise CustomerNotFound(customer_id)
    return copy.deepcopy(_ACCOUNTS[customer_id])  # callers can't mutate the store


async def raise_service_request(customer_id: str, category: str, summary: str) -> dict:
    if category not in config.QUEUE_SLA_HOURS:
        raise InvalidCategory(f"{category!r} is not a queue named in POL-SVC-006")
    request = {
        "request_id": f"SR-{next(_request_numbers)}",
        "queue": category,
        "sla_hours": config.QUEUE_SLA_HOURS[category],
    }
    SERVICE_REQUESTS.append({**request, "customer_id": customer_id, "summary": summary})
    return request


# ---------------------------------------------------------------- caller-side resilience
@dataclass
class AccountLookup:
    """What the agent knows after trying to fetch the account."""

    status: str                     # "ok" | "unavailable" | "not_found"
    record: dict | None = None
    attempts: int = 0
    errors: list[str] = field(default_factory=list)
    latency_ms: int = 0


async def fetch_account_with_retry(customer_id: str) -> AccountLookup:
    """Call get_account_state with a per-call timeout, retrying only transient failures.

    3 attempts in total (1 + ACCOUNT_RETRIES), with exponential backoff between them.
    With a 1-in-12 failure rate, all three fail about 0.06% of the time; that case is
    reported as 'unavailable', and the agent degrades instead of guessing.
    An unknown customer is not transient, so it is never retried.
    """
    lookup = AccountLookup(status="unavailable")
    started = time.perf_counter()
    for attempt in range(1 + config.ACCOUNT_RETRIES):
        lookup.attempts = attempt + 1
        try:
            lookup.record = await asyncio.wait_for(
                get_account_state(customer_id), timeout=config.ACCOUNT_CALL_TIMEOUT_S
            )
            lookup.status = "ok"
            break
        except CustomerNotFound:
            lookup.status = "not_found"
            lookup.errors.append("CustomerNotFound")
            break
        except (UpstreamTimeout, asyncio.TimeoutError) as exc:
            lookup.errors.append(type(exc).__name__)
            if attempt < config.ACCOUNT_RETRIES:
                await asyncio.sleep(config.BACKOFF_BASE_S * 2**attempt)
    lookup.latency_ms = round((time.perf_counter() - started) * 1000)
    return lookup
