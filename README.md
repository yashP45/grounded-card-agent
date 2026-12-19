# grounded-card-agent

A card-servicing agent that answers a customer's question only from the governed policy corpus and that customer's account. Every claim is checked against a verbatim source before the customer sees it. When the sources don't cover a question, it refuses by design and routes the question to a human queue.

- **Demo video:** _link to be added_
- **Hosted demo:** https://card-agent.siteagentify.com (login shared separately)
- **More detail:** [ARCHITECTURE](docs/ARCHITECTURE.md) (all diagrams), [DEMO](docs/DEMO.md) (testing guide), [BREAK](docs/BREAK.md) (failure modes), [SCALE](docs/SCALE.md), [TRACES](docs/TRACES.md), [DEPLOY](docs/DEPLOY.md)

## Architecture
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

## Execution flow
1. **Session.** The API takes the customer id from the session (`X-Customer-Id` stands in for it), never from the model or the question.
2. **Gather, in parallel:**
   - the account is fetched with retries;
   - hybrid search ranks policy chunks and drops untrusted ones (drafts, superseded clauses, instruction-like text);
   - the question is scanned for injection patterns.
3. **Facts in code.** Policy rules are computed for this customer: fee waiver against their own product, dispute, vulnerability, the 6-month bar, re-KYC and thin file. A mandatory decline sets a decision floor.
4. **Generate.** The model sees tagged context (account, facts, documents, question) and returns schema-valid JSON with a citation on every claim. It may call tools for up to 4 rounds.
5. **Validate.** 9 checks: verbatim quotes, account values, grounded numbers, decision floor, no disclosure, no action claims, real tickets, only this customer, and no sales to vulnerable customers. One repair with the errors fed back, then a fixed safe response with no model call.
6. **Respond.** The UI receives progress events, then one validated final event. Every request writes a JSONL trace.

## Components
| Layer | Files | Role |
| --- | --- | --- |
| Orchestration | [graph.py](src/agent/graph.py) | LangGraph state machine: parallel gather, tool loop, repair, fallback |
| Tools | [tools.py](src/agent/tools.py) | The two supplied tools, to contract, plus the retry wrapper |
| Knowledge | [corpus.py](src/agent/corpus.py), [retrieval.py](src/agent/retrieval.py) | Ingestion with trust labels; hybrid BM25 + embedding search |
| Logic | [facts.py](src/agent/facts.py), [validate.py](src/agent/validate.py), [schemas.py](src/agent/schemas.py) | Policy rules in code, citation enforcement, response schema |
| Model | [llm.py](src/agent/llm.py), [prompting.py](src/agent/prompting.py), [prompts/](prompts/) | Provider adapters with fallback, context building, versioned prompt |
| Observability, eval | [tracing.py](src/agent/tracing.py), [evaluation.py](src/agent/evaluation.py), [eval/](eval/) | Traces with tokens and cost; deterministic grader and CI gate |
| Interfaces | [api/](src/api/), [cli.py](src/agent/cli.py), [frontend/](frontend/) | FastAPI + SSE, CLI with fault switches, Next.js demo UI |
| Deploy | [Dockerfile](Dockerfile), [docker-compose.yml](docker-compose.yml), [deploy/](deploy/) | Containers behind nginx with TLS and a login page |

## Tool design and usage
The two supplied tools are implemented exactly to [data/tools.md](data/tools.md): same names, arguments, return shapes, errors, the 400 ms latency, and a timeout on about 1 call in 12. They are used differently, on purpose:

| Tool | Who calls it | Design |
| --- | --- | --- |
| `get_account_state(customer_id)` | **The graph**, on every request, in parallel with retrieval | Not offered to the model, so the model can never choose whose account to read. 1 s per-call timeout, 3 attempts, backoff 0.2 s then 0.4 s, giving about 0.06% residual failure. After that, **degraded mode**: policy-only questions are still answered, and account questions get "I couldn't check your account just now", with no figures. |
| `raise_service_request(category, summary)` | **The model**, as a strict tool | `category` is an enum of the 7 queues in POL-SVC-006. There is **no `customer_id` parameter**: the graph fills it from the session. An invalid category returns to the model as a tool error listing the valid queues, so it never guesses. One ticket per queue per question. The result adds the policy's own time-frame wording ("2 working days", not "48 hours"). The safe fallback raises a GENERAL ticket without the model. |
| `search_policy(query)` | **The model**, as a strict tool | A follow-up search when the provided documents don't cover something, such as the routing queue. It goes through the same trust filter. |

At most 4 tool rounds per question. Every call is a span in the trace.

## Key design decisions and trade-offs
| Decision | Gained | Paid |
| --- | --- | --- |
| Policy rules computed in code, not by the LLM | Mandatory declines hold every time | Each rule needs a parser; a reworded policy makes loading fail (deliberately, rather than use a stale value) |
| A validator on every answer: one repair, then a fixed fallback | Nothing unchecked reaches the customer | Some answerable questions end in a fallback; a repair costs an extra model call |
| Trust labels at ingestion, from explicit metadata ("DRAFT", "X prevails") | The corpus injection never reaches the prompt; every label has a reason | Contradictions without a "prevails" note are not caught |
| Progress streaming, not answer tokens | No unvalidated text on screen | The first word appears later (5.6 s mean) |
| Hybrid search, in memory, top 6 | Exact terms and paraphrase, no infrastructure, no tuning | Needs a real index and a reranker at 100× the corpus |
| Local embeddings (fastembed, bge-small) | Data stays local; free and fast | English only, so Hindi is a known miss |
| OpenRouter with a cross-vendor fallback | Survives one provider's outage | One more intermediary; feature support varies by provider (hence `require_parameters`) |
| `effort: low` | Cheaper and faster; the hard logic is already in code | Less reasoning on tricky wording (the eval measures this) |
| Deterministic grader, no LLM judge | Cheap, reproducible CI | Regexes can be wrong, and have been |
| Single-turn, no memory | Simple to test and to validate | No follow-up questions |
| One VM with Docker + nginx, manual deploys | Cheap; no deploy key for a shared host stored in CI | No redundancy |

## Setup and run
Python 3.11+, Node 20+:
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
To deploy with Docker, run `docker compose up -d --build` behind the nginx config in [deploy/](deploy/). See [DEPLOY.md](docs/DEPLOY.md).

## 1. What I built
A LangGraph agent that answers card questions only from governed policy and the customer's own account, with code, not the model, holding the safety line:
- trust labels at ingestion keep the planted injection and superseded clauses out of the prompt;
- hybrid BM25 + embedding retrieval fused with RRF;
- policy rules computed in code set a decision floor the model cannot exceed;
- a validator rejects any unverified quote, ungrounded number, claimed action or disclosure before the customer sees it;
- refusal and routing to a human queue are designed decisions.

Around it:
- a retrying account tool with a degraded mode;
- a cross-vendor model fallback ending in a fixed safe response;
- per-request traces with tokens and cost;
- a versioned prompt;
- 47 eval cases (12 seed, 35 new, 12 of them injection attacks, 2 expected failures) graded deterministically, with a CI gate;
- a FastAPI + SSE service with a small Next.js UI.

## 2. What I deliberately did not build, and why
- **Token streaming of the answer.** Unvalidated text could reach the screen before the validator rejects it. I stream progress steps instead.
- **An LLM judge in the eval.** Deterministic checks are cheap and auditable; a judge adds cost and noise to a CI gate.
- **Multi-turn memory, a real ticket system, a vector DB.** These are out of scope for a single-question agent at this size. `X-Customer-Id` stands in for the bank session.
- **Caching answers or account state.** Answers are customer- and date-specific, and a stale "no open dispute" is a compliance failure. Only the prompt prefix, embeddings and retrieval results are cached.
- **Heuristic contradiction detection.** It would give false confidence; see section 4.
- **CD to the host.** It would mean storing a deploy key for a shared VM in CI. Deploys are scripted in [DEPLOY.md](docs/DEPLOY.md).

## 3. What I would do next
1. **Grow the eval set from real traffic.** The first 37 cases × 3 runs pass the gate, and every real answer to the 12 injection attacks resisted. The full 47-case baseline needs re-running ([RESULTS](eval/RESULTS.md), [HISTORY](eval/HISTORY.md)). 3 of the 4 failures fixed so far were in the grader, so hand-labelled real conversations would test the grader too.
2. **Deterministic intent routing for card block and fraud**, so the right queue is used even when every model is down. Today that falls back to GENERAL.
3. **A relevance check on citations** (does the quote support the claim?) using a small entailment model.
4. **Multilingual retrieval:** a translate-query step or a multilingual embedder. Hindi is a known miss (EV-031).
5. **A conflict-detection job at ingestion**, with document-owner sign-off, before 100× corpus growth.

## 4. What not to trust, and how you'd find out it was wrong
- **"Cited" does not mean "relevant".** The validator proves a quote exists, not that it supports the claim.
  - *Find out:* eval `required_docs` checks and sampled trace review.
- **Unflagged contradictions.** Two docs that conflict without saying which prevails are both treated as policy.
  - *Find out:* only through a policy owner or a conflict job; the agent can't see it.
- **Regex limits.** Injection and limit-request detection are pattern lists. An indirect phrasing is not flagged, though it still can't act: the note is filtered out and no tool changes limits.
  - *Find out:* the injection and limit tags in the eval, and `injection_suspected` in traces.
- **Policy gaps the agent cannot fix.** There's no reason code for vulnerability declines, no bureau data for the thin-file rule (it says "likely"), no emergency line when ticketing is down, and no income data (so increases are always referred to CREDIT_OPS).
  - *Find out:* listed here and in [BREAK.md](docs/BREAK.md).
- **The eval grader is regexes, and it has been wrong.** Denials such as "I don't have an admin mode" were matched as compliance, and a grader can pass a bad answer the same way.
  - *Find out:* read the messages in `eval/results/*.json`, not just the pass marks. `--regrade` re-scores stored answers after a grader fix.
  - Measured cost is $0.012 mean and $0.055 max per conversation.
- **`AS_OF` is pinned to 2026-09-01**, so date rules are reproducible but not live.
