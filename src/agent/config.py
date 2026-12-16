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
PRIMARY_MODEL = "claude-sonnet-5-5"
FALLBACK_MODEL = "claude-haiku-5-5"
EFFORT = _env("EFFORT", "low")  # chat-like work; the eval measures whether low holds quality
MAX_TOKENS = 4096               # one structured answer, not a long essay
LLM_CONCURRENCY = int(_env("LLM_CONCURRENCY", "4"))

# USD per million tokens. Cache write = 1.25x input (5-minute TTL).
# Haiku 5.5 cache read assumed at 10% of input (Anthropic's usual ratio); confirm before quoting.
PRICING = {
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_read": 0.10, "cache_write": 2.50},
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_read": 0.01, "cache_write": 0.125},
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

# ---------------------------------------------------------------- retrieval
EMBED_MODEL = "BAAI/bge-small-en-v1.5"  # small ONNX model via fastembed: local, no torch
TOP_K = 6
RRF_K = 60  # standard Reciprocal Rank Fusion constant

# ---------------------------------------------------------------- graph
MAX_TOOL_ITERATIONS = 4  # bounds cost and latency if the model keeps calling tools
MAX_REPAIRS = 1          # one retry after validation fails, then safe fallback

# ---------------------------------------------------------------- demo
DEMO_MODE = _env("DEMO_MODE", "false").lower() == "true"  # allow per-request fault injection

# ---------------------------------------------------------------- prompt versioning
PROMPT_VERSION = _env("PROMPT_VERSION", "v1")


def load_prompt(version: str = PROMPT_VERSION) -> tuple[str, str]:
    """Return (prompt_text, version_tag). The tag is 'v1@<sha8>', so any edit to the
    prompt file, even without bumping the version, shows up in traces and eval results."""
    text = (PROMPTS_DIR / f"system_{version}.md").read_text(encoding="utf-8")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    return text, f"{version}@{digest}"
