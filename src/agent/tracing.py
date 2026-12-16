"""One trace record per request, appended to traces/<date>.jsonl.

A record has the outcome (decision, model, fallback reason, validation errors),
the totals (latency, LLM calls, tokens, cost) and every span (node, tool, LLM call,
retrieval, validation) with its own timing.

Deliberately NOT logged: account values (spans carry field names and statuses only)
and the model's full prompt. The question text is logged, because the data here is
synthetic; in production it would be redacted or hashed (see README).
"""

import json
from collections import OrderedDict
from datetime import datetime, timezone

from agent import config

_recent: OrderedDict[str, dict] = OrderedDict()  # last N traces, for GET /traces/{id}
_RECENT_MAX = 500


def build_trace(run) -> dict:
    s = run.state
    response = run.response
    llm_spans = [sp for sp in s["spans"] if sp["kind"] == "llm" and "usage" in sp]
    tokens = {k: sum(sp["usage"][k] for sp in llm_spans) for k in ("input", "output", "cache_read", "cache_write")}
    return {
        "trace_id": response.trace_id,
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "customer_id": s["customer_id"],
        "question": s["question"],
        "provider": config.LLM_PROVIDER,
        "prompt_version": run.prompt_version,
        "decision": response.decision,
        "model_used": response.model_used,
        "degraded": response.degraded,
        "fallback_reason": s.get("fallback_reason"),
        "injection_suspected": s.get("injection_suspected", []),
        "validation_errors": response.validation_errors,
        "repairs": s.get("repairs", 0),
        "tickets": [t["request_id"] + ":" + t["queue"] for t in s.get("tickets", [])],
        "cited_docs": sorted({c.source for claim in response.claims for c in claim.citations}),
        "shown_chunks": s.get("shown_chunk_ids", []),
        "total_ms": run.total_ms,
        "llm_calls": len(llm_spans),
        "tokens": tokens,
        "cost_usd": round(sum(sp["cost_usd"] for sp in llm_spans), 6),
        "spans": s["spans"],
    }


def write_trace(trace: dict) -> None:
    _recent[trace["trace_id"]] = trace
    if len(_recent) > _RECENT_MAX:
        _recent.popitem(last=False)
    config.TRACES_DIR.mkdir(parents=True, exist_ok=True)
    path = config.TRACES_DIR / f"{trace['ts'][:10]}.jsonl"
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(trace, default=str) + "\n")


def get_trace(trace_id: str) -> dict | None:
    return _recent.get(trace_id)


def summary_line(trace: dict) -> str:
    t = trace["tokens"]
    return (f"trace {trace['trace_id']} | {trace['decision']} | model {trace['model_used']} | "
            f"{trace['total_ms']} ms | {trace['llm_calls']} LLM calls | tokens in {t['input']} "
            f"out {t['output']} cache_read {t['cache_read']} cache_write {t['cache_write']} | "
            f"${trace['cost_usd']:.5f} | prompt {trace['prompt_version']}")
