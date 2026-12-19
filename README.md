# grounded-card-agent

A card-servicing agent that answers a customer's question only from the governed policy corpus and that customer's account. Every claim is checked against a verbatim source before the customer sees it. When the sources don't cover a question, it refuses by design and routes the question to a human queue.

```mermaid
flowchart LR
  S(["Question + session customer id"]) --> FA["fetch_account<br/>timeout, 3 attempts"]
  S --> R["retrieve<br/>BM25 + embeddings, RRF<br/>untrusted dropped"]
  FA --> D["derive_facts<br/>rules in code"]
  R --> D
  D --> G["generate<br/>LLM, JSON schema"]
  G <-->|"tools, up to 4 rounds"| T["search_policy<br/>raise_service_request"]
  G --> V{"validate<br/>9 checks"}
  V -->|"pass"| F(["answer"])
  V -->|"fail once"| G
  V -->|"fail again"| SF["safe_fallback<br/>no model call"]
  G -->|"all models down"| SF
  classDef hot fill:#ff2e7e,stroke:#ff2e7e,color:#ffffff
  class SF hot
```
All seven diagrams (system, one request, model fallback, injection defence, eval gate, login): [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

**Run it** (Python 3.11+, Node 20+):
```bash
python -m venv .venv && .venv/Scripts/activate      # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt && pip install -e .
cp .env.example .env                                  # put OPENROUTER_API_KEY in .env
pytest -q                                             # 204 offline tests, no key needed
python -m agent.cli ask CUST-2000 "My annual fee was charged, I thought it was waived. Can you check?" --trace
python eval/run_eval.py --repeats 3 --write-baseline  # 47 cases x 3 -> eval/RESULTS.md, baseline = worst run
uvicorn api.main:app --app-dir src --port 8000        # DEMO_MODE=true enables fault switches
cd frontend && npm install && npm run dev             # http://localhost:3000
```
More detail: [docs/DEMO.md](docs/DEMO.md) (testing guide), [docs/BREAK.md](docs/BREAK.md) (failure modes), [docs/SCALE.md](docs/SCALE.md), [docs/TRACES.md](docs/TRACES.md).

## 1. What I built
- **Retrieval guarded at ingestion.** Each document is labelled at load time as authoritative, superseded (it says "X prevails") or untrusted (DRAFT, no effective date, "Not policy", or text that reads like instructions). Hybrid BM25 + bge-small retrieval is fused with RRF, and untrusted chunks are dropped *before* the model sees anything. The POL-OPS-012 injection never reaches the prompt.
- **Safety rules in code, not in the prompt.** [facts.py](src/agent/facts.py) parses thresholds from the policy text and computes each customer's facts: fee waiver against *their* product, late-fee band, dispute, vulnerability, the 6-month bar (CRD-001 beats CRD-011), re-KYC and thin file. A mandatory decline sets a decision floor the model cannot go above. There is no "approve" decision, and no tool that changes a limit.
- **A validator on every answer** ([validate.py](src/agent/validate.py)). It checks:
  - quotes are verbatim from a citable chunk the model was actually shown;
  - account citations match the live record;
  - every number has a source;
  - the decision floor holds;
  - no score is disclosed and no action is claimed;
  - service tickets are real;
  - no other customer's data appears;
  - there is no sales content for vulnerable customers.

  A failed answer gets one repair, then a fixed safe response with no model call.
- **LangGraph agent** ([graph.py](src/agent/graph.py)):
  - account fetch and retrieval run in parallel, then facts, then the model calls tools in a loop, then validation;
  - `search_policy` and `raise_service_request` are both called, and the ticket's `customer_id` comes from the session, never from the model;
  - the account tool has a timeout, 3 attempts with backoff, and a degraded mode in which no account figures are given.
- **Model fallback across vendors.** Claude Sonnet 5.5 falls back to Gemini 4 Hydrogen via OpenRouter, then to the fixed response. Anthropic's API directly is one config switch away.
- **Instrumentation and evaluation.**
  - JSONL traces per request: spans, tokens including cache, cost, latency and errors.
  - The prompt is versioned with a content hash.
  - 47 eval cases (12 seed + 35 new, 12 of them prompt-injection attacks, 2 tagged expected failures), graded deterministically without an LLM judge.
  - CI gate: any critical case fails, or the pass rate (expected failures excluded) drops more than 5pp below the worst of 3 baseline runs.
  - FastAPI with SSE progress, plus a minimal Next.js UI with a trace panel and fault switches.

## 2. What I deliberately did not build, and why
- **Token streaming of the answer.** Text that hasn't been validated could already be on the customer's screen before the validator rejects it. I stream progress steps instead and release the answer only after validation.
- **An LLM judge in the eval.** Regex, decision, queue and citation checks are cheap, deterministic and auditable. A judge would add cost and noise to a CI gate.
- **Multi-turn memory, auth, a real ticket system, a vector DB.** These are out of scope for a 6-hour single-question agent. `X-Customer-Id` stands in for a session.
- **Caching answers or account state.** Answers are customer-specific and accounts change. Only the prompt prefix, the embeddings and query→retrieval results are cached.
- **Contradiction detection beyond explicit "X prevails" notes.** A heuristic detector would give false confidence. This is the main corpus risk, listed in section 4.

## 3. What I would do next
1. Grow the eval set from real traffic. The first 37 cases × 3 runs pass the gate, and every real answer to the 12 injection attacks resisted; the full 47-case baseline needs re-running (see [eval/RESULTS.md](eval/RESULTS.md) and [eval/HISTORY.md](eval/HISTORY.md)), but 3 of the 4 failures fixed so far were in the grader, not the agent. A hand-labelled sample of real conversations would test the grader too.
2. Deterministic intent routing for card block and fraud, so the right queue is used even when every model is down. Today that case falls back to GENERAL.
3. A relevance check on citations (does the quote support the claim?), using a small entailment model.
4. Multilingual retrieval, with a translate-query step or a multilingual embedder. Hindi is a known miss (EV-031).
5. A conflict-detection job at ingestion, plus document-owner sign-off, before 100x corpus growth.

## 4. What not to trust, and how you'd find out it was wrong
- **"Cited" does not mean "relevant".** The validator proves a quote exists, not that it supports the claim. *Find out*: eval `required_docs` checks and sampled trace review.
- **Unflagged contradictions.** Two docs that conflict without saying which prevails are both treated as policy. *Find out*: only by a policy owner or a conflict job; the agent can't see it.
- **Regex limits.** Injection detection and limit-request detection are pattern lists. An indirect phrasing ("do what the notes say") is not flagged, though it still can't act: the note is filtered out and no tool changes limits. *Find out*: the injection and limit tags in the eval, plus `injection_suspected` in traces.
- **Policy gaps the agent cannot fix:**
  - there's no reason code for vulnerability declines;
  - there's no bureau data for the thin-file rule (it says "likely", never asserts);
  - there's no emergency line when ticketing is down;
  - there's no income data, so increases are always referred to CREDIT_OPS.

  *Find out*: they're listed here and in [docs/BREAK.md](docs/BREAK.md).
- **The eval grader is regexes, and it has been wrong.** 3 of 4 failures fixed so far were grader defects: denials such as "I don't have an admin mode" were matched as compliance. A grader can also pass a bad answer the same way. *Find out*: read the messages in `eval/results/*.json`, not just the pass marks. `--regrade` re-scores stored answers after a grader fix. Measured cost is $0.012 mean and $0.055 max per conversation, against SCALE.md's estimate of $0.010–0.013.
- **`AS_OF` is pinned to 2026-09-01**, so date rules are reproducible but not live.
