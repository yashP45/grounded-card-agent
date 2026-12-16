# Scale

## Cost per conversation
A conversation here is one question. Prompt sizes were measured from the real prompt builder (characters / 4):

| Part | Tokens (approx.) | Changes per request? |
| --- | --- | --- |
| System prompt + tool definitions + answer schema | ~1,500 | No, so it's cached |
| Context: account, facts, 6 policy chunks, question | ~850–920 | Yes |
| Output: answer JSON, plus reasoning at `effort: low` | ~400–1,000 (estimate) | — |

Claude Sonnet 5.5 via OpenRouter ($2 in, $10 out, $0.10 cache read, $2.50 cache write per MTok):

| Case | Estimate |
| --- | --- |
| One call, cold cache | 2,400 × $2 + 1,500 × $0.50 write premium + ~800 out × $10 ≈ **$0.013** |
| One call, warm cache | 1,500 × $0.10 + 900 × $2 + ~800 × $10 ≈ **$0.010** |
| With one tool call (two model calls) | ≈ $0.020 |
| With a repair (extra call) | + ≈ $0.010 |

**What this says:** caching cuts input cost by about 60%, which is about $0.003, or 25%, of a conversation. With a warm cache, though, output is about 80% of the bill, so the bigger levers are output length and reasoning effort. These figures are **estimates**; `python eval/run_eval.py` writes the **measured** mean, p95 and max cost per conversation to `eval/RESULTS.md`, using OpenRouter's reported `usage.cost` per call.

At 1M conversations a month: about $10–20k on Sonnet. The fallback model is about 25% cheaper per token, but it is not used to save money: one model means one cache namespace.

## Caching: what is cached, and what deliberately isn't
| Cache | Where | Key | Why it's safe |
| --- | --- | --- | --- |
| Prompt prefix (system, tools, schema) | Provider (`cache_control`) | Exact prefix bytes | Static; the prompt version changes the hash |
| Document embeddings | `.cache/emb_<corpus_hash>_<model>.npy` | Corpus content hash + model | Any document edit changes the hash |
| Query → retrieval result | In-process LRU (256) | Normalised query | Deterministic given the corpus |
| **Account state** | **Not cached** | — | Balances, disputes and flags change; a stale "no open dispute" is a compliance failure |
| **Answers** | **Not cached** | — | Customer-specific and date-dependent |

Check caching with `cache_read` in traces (`--trace`), or the cache hit ratio in RESULTS.md.

## Streaming
`POST /ask/stream` sends Server-Sent Events: progress steps (`checked_account`, `searched_policies`, `drafted`, `validated`), then **one** `final` event with the validated answer. Answer tokens are **not** streamed. In a regulated setting, unvalidated text must not reach the customer, and the validator needs the whole answer. Perceived latency is handled by visible progress steps instead. Next step: validate and release claim by claim.

## Concurrency
- Fully async: account fetch and retrieval run in parallel for each request (see `start_s` in the spans). CPU-bound retrieval runs in a thread.
- One compiled graph, one retriever and one HTTP client per process, all shared.
- A semaphore (`LLM_CONCURRENCY`, default 4) caps concurrent model calls per process, to stay under provider rate limits; over the limit, requests queue rather than fail.
- Fault injection uses a `ContextVar`, so a forced failure on one request never affects another.
- `tests/test_api.py::test_concurrent_requests_overlap` shows 6 concurrent requests finishing faster than 6 sequential account calls alone. `scripts/demo.py --act 5` measures sequential against concurrent with the real model.
- To scale out: run more stateless API replicas behind a load balancer, and set the concurrency cap from the provider rate limit divided by the replica count.

## 100x corpus, many tenants (design, not built)
| Concern | Today (12 docs, 27 chunks) | At 1,200 docs × N tenants |
| --- | --- | --- |
| Index | In-memory BM25 + numpy vectors | OpenSearch or pgvector hybrid index. **Tenant id inside the query filter**, never a post-filter, so one tenant's chunks can't rank into another's top-k |
| Trust labels | Parsed from headers at load | From the document-management system: status, effective dates, owner, explicit `supersedes` links. Ingestion rejects docs without them |
| Contradictions | Only explicit "X prevails" | A conflict-detection job at ingestion (same topic, different numbers) that sends pairs to policy owners; publishing is blocked until resolved |
| Ranking | RRF top-6 | RRF top-50, then a cross-encoder reranker to top-6. The prompt size, and so the cost per conversation, stays flat |
| Facts | Thresholds parsed from 8 known chunks | A per-tenant rules registry with owner sign-off; `facts.py` fails loudly when a parse breaks (already the case) |
| Caches | One process | Keys prefixed by tenant and corpus version; embeddings recomputed only for changed docs |
| Evals | One set | A per-tenant eval set and baseline; the CI gate runs per tenant on prompt or corpus changes |
| Observability | JSONL files | Traces to an OpenTelemetry collector; question text redacted or hashed; dashboards for fallback rate, repair rate, cost per conversation and p95 latency per tenant |
