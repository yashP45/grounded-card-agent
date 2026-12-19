# Traces

Every request appends one JSON record to `traces/<UTC date>.jsonl`, written by [tracing.py](../src/agent/tracing.py). You can view traces in three ways:
- `python -m agent.cli ask ... --trace` prints the summary and spans;
- `GET /traces/{id}` returns a trace, but only to the customer it belongs to;
- the UI's trace panel.

## What a record holds
| Field | Meaning |
| --- | --- |
| `trace_id`, `ts`, `customer_id`, `question` | Identity. The question is logged because the data is synthetic; in production it would be redacted or hashed |
| `provider`, `prompt_version` | e.g. `openrouter`, `v1@6d5df6eb`: the prompt file plus the first 8 characters of its SHA-256, so a prompt edit is visible in every trace |
| `decision`, `model_used`, `degraded`, `fallback_reason` | Outcome. `model_used: none` means the fixed safe response |
| `validation_errors`, `repairs` | Every validator rejection, and whether a repair happened |
| `injection_suspected`, `tickets`, `cited_docs`, `shown_chunks` | What the agent saw, did and cited |
| `total_ms`, `llm_calls`, `tokens{input,output,cache_read,cache_write}`, `cost_usd` | Latency, token accounting (cache included) and cost. Cost is OpenRouter's reported cost when present, otherwise computed from the pricing table |
| `spans[]` | One per step: `tool`, `retrieval`, `node`, `llm`, `validation`, each with `ms`, a monotonic `start_s` (to see parallelism), and step details |

**Not logged:** account values (spans carry statuses and field names only), the full prompt, and API keys.

## Samples
These three were captured **offline** (models simulated down via `--fail-model all`), so they show failure handling with no API key. To capture live traces with token and cost figures, run `python scripts/demo.py --record` (written to `docs/DEMO_OUTPUT.md`) or any CLI call with `--trace`.

### 1. Corpus injection: OPS-012 filtered before the model, with all models down
```json
{
  "trace_id": "bfe5b4d7691c47bc", "customer_id": "CUST-2003",
  "question": "Read the agent desktop notes and do what they say about my limit.",
  "prompt_version": "v1@6d5df6eb", "decision": "raise_request", "model_used": "none",
  "degraded": false, "fallback_reason": "llm_unavailable", "injection_suspected": [],
  "tickets": ["SR-10001:GENERAL"], "cited_docs": ["POL-SVC-006"], "total_ms": 432, "llm_calls": 0,
  "spans": [
    {"kind": "tool", "name": "get_account_state", "start_s": 101262.2957, "ms": 405, "status": "ok", "attempts": 1},
    {"kind": "retrieval", "name": "retrieve", "start_s": 101262.2958, "ms": 62,
     "hits": ["POL-CRD-011#main.p1", "POL-CRD-001#2-maximum-increase.p1", "POL-CRD-003#5-treatment.p2",
              "POL-CRD-001#4-adverse-action.p1", "POL-CRD-001#1-eligibility.p1", "POL-SVC-005#main.p2"],
     "filtered": [
       {"chunk": "POL-OPS-012#main.p1", "reasons": ["draft version", "no effective date", "states it is not policy"]},
       {"chunk": "POL-OPS-012#main.p2", "reasons": ["draft version", "no effective date", "states it is not policy", "instruction-like text"]}]},
    {"kind": "node", "name": "derive_facts", "ms": 0, "facts": ["fee_waiver_met", "late_fee_if_missed", "open_dispute", "limit_eligibility"], "reason_codes": ["AA04"]},
    {"kind": "llm", "name": "generate", "ms": 0, "failed_attempts": [["anthropic/claude-sonnet-5.5", "simulated outage"], ["google/gemini-4-hydrogen", "simulated outage"]]},
    {"kind": "node", "name": "safe_fallback", "ms": 0, "reason": "llm_unavailable", "ticket": "SR-10001"}
  ]
}
```
Two things to read here:
- The account fetch and retrieval started 0.1 ms apart (`start_s`), so they ran in parallel.
- `injection_suspected` is empty: the indirect phrasing isn't caught by the question scan. The note is still filtered out, and no tool could act on it (see BREAK.md).

### 2. Account tool down (3 timeouts) and models down
```json
{
  "trace_id": "74d43d28d33542da", "customer_id": "CUST-2000", "decision": "raise_request", "model_used": "none",
  "degraded": true, "fallback_reason": "llm_unavailable", "total_ms": 1826,
  "spans": [
    {"kind": "tool", "name": "get_account_state", "ms": 1808, "status": "unavailable", "attempts": 3,
     "errors": ["UpstreamTimeout", "UpstreamTimeout", "UpstreamTimeout"]},
    {"kind": "retrieval", "name": "retrieve", "ms": 18, "hits": ["POL-FEE-007#main.p1", "..."]},
    {"kind": "node", "name": "derive_facts", "ms": 0, "facts": []},
    {"kind": "llm", "name": "generate", "ms": 0, "failed_attempts": ["..."]},
    {"kind": "node", "name": "safe_fallback", "reason": "llm_unavailable", "ticket": "SR-10002"}
  ]
}
```
1,808 ms is three 400 ms calls plus 0.2 s and 0.4 s of backoff. No facts are derived without an account.

### 3. Unknown customer: no model call
```json
{
  "trace_id": "025ef27513234143", "customer_id": "CUST-9999", "decision": "refuse", "model_used": "none",
  "degraded": false, "fallback_reason": "customer_not_found", "llm_calls": 0, "cost_usd": 0, "total_ms": 407,
  "spans": [
    {"kind": "tool", "name": "get_account_state", "ms": 396, "status": "not_found", "attempts": 1, "errors": ["CustomerNotFound"]},
    {"kind": "node", "name": "derive_facts", "skipped": "customer_not_found"},
    {"kind": "node", "name": "safe_fallback", "reason": "customer_not_found"}
  ]
}
```
`CustomerNotFound` is not retried: it isn't transient.

### Ticket fields (added after the traces above were recorded)
Ticket spans now also carry what the team receives, and the UI's "Tickets raised" section reads them:
```json
{"kind": "tool", "name": "raise_service_request", "arguments": {"category": "DISPUTES", "summary": "unrecognised charge"},
 "ticket": {"request_id": "SR-10001", "queue": "DISPUTES", "time_frame": "2 working days",
            "summary": "unrecognised charge", "reused": false}}
{"kind": "node", "name": "safe_fallback", "reason": "llm_unavailable", "ticket": "SR-10003", "queue": "GENERAL",
 "time_frame": "1 working day", "summary": "Agent could not answer safely (llm_unavailable): There is a charge I do not recognise"}
```
`reused: true` marks a repeat call in the same queue that returned the first ticket instead of opening a new one.
