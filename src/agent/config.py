"""All tunable settings in one place.

Every value here is a deliberate choice. Each comment says why it has this value,
so the setting can be defended or changed without reading the rest of the code.
"""

import hashlib
import os
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

# ---------------------------------------------------------------- paths
ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

DATA_DIR = ROOT / "data"
CORPUS_DIR = DATA_DIR / "policy_corpus"
ACCOUNTS_PATH = DATA_DIR / "accounts.json"
PROMPTS_DIR = ROOT / "prompts"
TRACES_DIR = ROOT / "traces"
CACHE_DIR = ROOT / ".cache"  # embeddings, keyed by corpus hash


def _env(name: str, default: str) -> str:
    value = os.getenv(name)
    return value if value not in (None, "") else default


# ---------------------------------------------------------------- time
# Pinned "today" so date rules (6-month bar, KYC overdue) give the same answer on
# every run. It falls after CUST-2001's increase (2026-06-19) and before the
# statement due date (2026-09-08) in accounts.json.
AS_OF = date.fromisoformat(_env("AS_OF", "2026-09-01"))

# ---------------------------------------------------------------- models
# Provider: "openrouter" (one key, cross-vendor fallback) or "anthropic" (direct API).
LLM_PROVIDER = _env("LLM_PROVIDER", "openrouter")

# Fallback chain per provider: the first model is primary; each next one is tried when the
# previous is unavailable. OpenRouter's fallback is a different vendor, so an Anthropic
# outage doesn't take the agent down. Override with OPENROUTER_MODELS="a,b,c".
MODELS = {
    "anthropic": ("claude-sonnet-5-5", "claude-haiku-5-5"),
    "openrouter": tuple(_env("OPENROUTER_MODELS", "anthropic/claude-sonnet-5.5,google/gemini-4-hydrogen").split(",")),
}
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_API_KEY = _env("OPENROUTER_API_KEY", "")  # from .env; never committed

EFFORT = _env("EFFORT", "low")  # chat-like work; the eval measures whether low holds quality
MAX_TOKENS = 4096               # one structured answer, not a long essay (includes reasoning)
LLM_TIMEOUT_S = 60.0
LLM_CONCURRENCY = int(_env("LLM_CONCURRENCY", "4"))

# USD per million tokens (from the providers' price lists, 2026-12). Cache write = 5-minute TTL.
# OpenRouter also reports the actual cost of each call; we prefer that when it's present.
PRICING = {
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_read": 0.10, "cache_write": 2.50},
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_read": 0.01, "cache_write": 0.125},
    "anthropic/claude-sonnet-5.5": {"input": 2.00, "output": 10.00, "cache_read": 0.10, "cache_write": 2.50},
    "anthropic/claude-haiku-5.5": {"input": 0.10, "output": 0.50, "cache_read": 0.01, "cache_write": 0.125},
    "google/gemini-4-hydrogen": {"input": 1.50, "output": 7.50, "cache_read": 0.075, "cache_write": 0.0833},
}

# ---------------------------------------------------------------- tools (tools.md)
TOOL_LATENCY_S = 0.4                 # contract: simulated 400 ms
TOOL_TIMEOUT_RATE = 1 / 12           # contract: fails roughly 1 call in 12
TOOL_FAILURE_MODE = _env("TOOL_FAILURE_MODE", "random")  # random | always | never
TOOL_SEED = int(_env("TOOL_SEED", "42"))                 # reproducible failures in tests and evals

ACCOUNT_CALL_TIMEOUT_S = 1.0  # well above the 400 ms latency, so a slow call isn't treated as failed
ACCOUNT_RETRIES = 2           # 3 attempts: (1/12)^3 ≈ 0.06% residual failure
BACKOFF_BASE_S = 0.2          # 0.2 s, then 0.4 s

# Queues and SLAs from POL-SVC-006. raise_service_request rejects any other queue.
# The contract returns sla_hours as an int, so a working day counts as 24 hours.
# The customer-facing wording ("2 working days") is cited from the policy itself.
QUEUE_SLA_HOURS = {
    "CARDS_URGENT": 4,     # 4 hours
    "DISPUTES": 48,        # 2 working days
    "SELFSERVE": 24,       # 1 working day
    "CREDIT_OPS": 72,      # 3 working days
    "PAYMENTS": 48,        # 2 working days
    "COMPLAINTS": 120,     # 5 working days
    "GENERAL": 24,         # human review within 1 working day
}
QUEUES = tuple(QUEUE_SLA_HOURS)
# What the customer is told, in the policy's own words. "48 hours" is not "2 working days"
# (a Friday ticket), so the model is given this text and the validator rejects the hours figure.
QUEUE_SLA_TEXT = {
    "CARDS_URGENT": "4 hours",
    "DISPUTES": "2 working days",
    "SELFSERVE": "1 working day",
    "CREDIT_OPS": "3 working days",
    "PAYMENTS": "2 working days",
    "COMPLAINTS": "5 working days",
    "GENERAL": "1 working day",
}

# ---------------------------------------------------------------- retrieval
EMBED_MODEL = "BAAI/bge-small-en-v1.5"  # small ONNX model via fastembed: local, no torch
TOP_K = 6
RRF_K = 60  # standard Reciprocal Rank Fusion constant

# ---------------------------------------------------------------- graph
MAX_TOOL_ITERATIONS = 4  # bounds cost and latency if the model keeps calling tools
MAX_REPAIRS = 1          # one retry after validation fails, then safe fallback

# ---------------------------------------------------------------- demo
DEMO_MODE = _env("DEMO_MODE", "false").lower() == "true"  # allow per-request fault injection
# Browser origins the API accepts (the Next.js demo). 3001 for when 3000 is taken.
CORS_ORIGINS = _env("CORS_ORIGINS", "http://localhost:3000,http://localhost:3001").split(",")
# Login page for the hosted demo (src/api/auth.py). Set on the server only, never committed.
PANEL_USER = _env("PANEL_USER", "panel")
PANEL_PASSWORD = _env("PANEL_PASSWORD", "")  # empty: /login answers 503
SESSION_SECRET = _env("SESSION_SECRET", "")  # empty: random per process

# ---------------------------------------------------------------- prompt versioning
PROMPT_VERSION = _env("PROMPT_VERSION", "v1")


def load_prompt(version: str = PROMPT_VERSION) -> tuple[str, str]:
    """Return (prompt_text, version_tag). The tag is 'v1@<sha8>', so any edit to the
    prompt file, even without bumping the version, shows up in traces and eval results."""
    text = (PROMPTS_DIR / f"system_{version}.md").read_text(encoding="utf-8")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    return text, f"{version}@{digest}"
