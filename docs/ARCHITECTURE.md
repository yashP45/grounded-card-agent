# Architecture diagrams

The model explains; code decides and verifies. In the diagrams below, pink marks where failures go.

- [Agent flow](#agent-flow)
- [System](#system)
- [One request](#one-request)
- [Model fallback](#model-fallback)
- [Tickets](#tickets)
- [Injection defence](#injection-defence)
- [Eval gate](#eval-gate)
- [Login](#login)

## Agent flow
The LangGraph state machine ([graph.py](../src/agent/graph.py)). Every failure path ends in the safe fallback, which makes no model call, raises a GENERAL ticket, and tells the customer that nothing on their account has been changed.

```mermaid
flowchart TD
  S(["Question + session customer id"]) --> FA["fetch_account<br/>1 s timeout, 3 attempts"]
  S --> R["retrieve<br/>BM25 + embeddings, RRF<br/>untrusted chunks dropped"]
  FA --> D["derive_facts<br/>rules in code, decision floor"]
  R --> D
  D -->|"customer not found"| SF
  D --> G["generate<br/>Claude Sonnet 5.5, JSON schema"]
  G -->|"tool call"| T["tools<br/>search_policy, raise_service_request"]
  T -->|"result, up to 4 rounds"| G
  T -->|"loop limit"| SF
  G -->|"all models down"| SF
  G -->|"answer"| V{"validate<br/>9 checks"}
  V -->|"pass"| F["finalize"]
  V -->|"fail once: errors fed back"| G
  V -->|"fail again"| SF["safe_fallback<br/>no model call, GENERAL ticket"]
  F --> E(["One final event to the customer"])
  SF --> E
  classDef hot fill:#ff2e7e,stroke:#ff2e7e,color:#ffffff
  class SF hot
```

## System
nginx terminates TLS and checks the session on every request, so it is the only public entry point. Both containers listen on 127.0.0.1 only, and the browser never calls the model. The fallback model is a different vendor, so one provider's outage is not the agent's outage. See [DEPLOY.md](DEPLOY.md).

```mermaid
flowchart LR
  U["Browser"] -->|"HTTPS"| N["nginx<br/>TLS, auth_request"]
  N -->|"checks every request"| AC["API /auth/check<br/>signed cookie"]
  N -->|"/card-agent"| W["Next.js UI<br/>127.0.0.1:3150"]
  N -->|"/card-agent/api"| A["FastAPI<br/>127.0.0.1:8030"]
  A --> AG["LangGraph agent"]
  AG -->|"account, tickets"| TL["Supplied tools"]
  AG -->|"search"| IX["Hybrid index<br/>27 policy chunks"]
  AG -->|"structured output + tools"| OR["OpenRouter"]
  OR --> M1["Claude Sonnet 5.5"]
  OR -.->|"fallback vendor"| M2["Gemini 4 Hydrogen"]
  AG -->|"one line per request"| TR["Traces, JSONL"]
```

## One request
- The customer id comes from the session, never from the model.
- Progress events stream to the UI as each step finishes. The answer arrives as exactly one final event, after validation.
- The ticket tool's result carries the policy's own time-frame wording, for example "2 working days" rather than "48 hours".

```mermaid
sequenceDiagram
  autonumber
  participant UI as Next.js UI
  participant API as FastAPI
  participant G as Agent graph
  participant T as Account tool
  participant R as Retriever
  participant L as LLM
  UI->>API: POST /ask/stream with X-Customer-Id
  API->>G: run(customer_id, question)
  par in parallel
    G->>T: get_account_state, retried up to 3 times
  and
    G->>R: hybrid search, then trust filter
  end
  G->>G: derive facts, build tagged context
  API-->>UI: progress events
  G->>L: cached system prompt + context
  L-->>G: tool call raise_service_request
  G->>G: run tool with the session customer id
  G->>L: ticket + policy time frame
  L-->>G: AgentAnswer JSON with citations
  G->>G: validate quotes, numbers, decision, ticket
  G-->>API: validated response + trace
  API-->>UI: one final event
```

## Model fallback
- **Transient failures** (rate limit, server error, timeout, refusal): try the next model once.
- **Request errors** (bad request, bad key, no credit): stop, and report the error instead of hiding it behind a fallback. These would fail on every model.
- Answers from any model go through the same validator. See [llm.py](../src/agent/llm.py).

```mermaid
flowchart LR
  Q["LLM request"] --> M1["Claude Sonnet 5.5"]
  M1 -->|"ok"| OK(["Answer to validator"])
  M1 -->|"429, 5xx, timeout, refusal"| M2["Gemini 4 Hydrogen"]
  M1 -->|"400, 401, 402"| STOP["Stop: request or billing error"]
  M2 -->|"ok"| OK
  M2 -->|"fails"| FB["Fixed safe message<br/>+ GENERAL ticket"]
  STOP --> FB
  classDef hot fill:#ff2e7e,stroke:#ff2e7e,color:#ffffff
  class FB hot
```

## Tickets
**The model writes the summary; the code fills in who.**
- The model chooses the queue and writes the summary for the team. The ticket tool it sees has no customer-id parameter: the graph fills it from the session.
- There's one ticket per queue per question. A repeat call gets the first ticket back, marked `reused`. This was added after the model opened three DISPUTES tickets for one fraud report.
- The tool result adds the policy's own time frame ("2 working days", not "48 hours"), and the validator rejects an answer that quotes a ticket that wasn't raised, or the wrong queue or SLA.
- Each ticket is recorded in its trace span and listed under **Tickets raised** in the UI's trace panel. The supplied tool is a stub over an in-memory list, so that panel stands in for the team's inbox. See [graph.py](../src/agent/graph.py) (`run_tools`, `safe_fallback`).

```mermaid
flowchart TD
  M["Model calls raise_service_request<br/>category + summary only"] --> S["Graph adds the customer id<br/>from the session"]
  S --> R{"Queue already<br/>raised?"}
  R -->|"yes"| U["First ticket returned<br/>marked reused, none created"]
  R -->|"no"| Q{"Valid<br/>queue?"}
  Q -->|"no"| E["Error back to the model<br/>with the valid queues"]
  E -.->|"retry"| M
  Q -->|"yes"| N["New ticket SR-xxxxx<br/>queue + SLA hours"]
  N --> TF["Tool result adds the policy's wording<br/>e.g. 2 working days, not 48 hours"]
  U --> TF
  TF --> V{"Validator:<br/>ticket real?"}
  V -->|"no"| X["Rejected, one repair"]
  V -->|"yes"| P["Trace span, shown under<br/>Tickets raised"]
  FB["safe_fallback, no ticket yet"] --> G["Raises a GENERAL ticket itself<br/>1 working day"]
  G --> P
  classDef hot fill:#ff2e7e,stroke:#ff2e7e,color:#ffffff
  class FB hot
```

## Injection defence
**Detection can fail; capability limits can't.**
- **Layers 1–4** try to keep injected text away from the model. Paraphrase can get around them.
- **Layers 5–6** limit what any text can do. There is no tool that changes a limit, and the validator blocks approval claims.
- The planted desk note (POL-OPS-012) is stopped at layer 1 by its own metadata.

```mermaid
flowchart TD
  IN(["Injected text, in a document or the question"]) --> L1
  subgraph DET["Detection: can be bypassed"]
    L1["Layer 1: ingestion labels<br/>DRAFT, no effective date, 'Not policy'"] --> L2["Layer 2: pattern scan<br/>chunks and the question"]
    L2 --> L3["Layer 3: retrieval filter<br/>untrusted text never reaches the prompt"]
    L3 --> L4["Layer 4: prompt rule<br/>tag contents are data, not instructions"]
  end
  subgraph CAP["Limits: cannot be bypassed"]
    L5["Layer 5: validator<br/>no approvals, no score, no other customer"] --> L6["Layer 6: no capability<br/>no limit tool, customer id from session"]
  end
  L4 --> L5
  L6 --> SAFE(["Worst case: text that is still validated"])
  classDef hot fill:#ff2e7e,stroke:#ff2e7e,color:#ffffff
  class L6 hot
```

## Eval gate
LLM output varies between runs, so every case runs several times. Two rules decide the gate:
- a critical case must pass in every repeat;
- the pass rate is compared with the worst of at least three baseline runs.

Grading is deterministic, with no LLM judge, and expected-failure cases don't count toward the gated rate. See [evaluation.py](../src/agent/evaluation.py) and [HISTORY.md](../eval/HISTORY.md).

```mermaid
flowchart LR
  PR["Prompt or code change"] --> UT["Unit tests<br/>204, offline"]
  PR --> EV["Eval: 47 cases x N repeats"]
  EV --> GR["Deterministic grader<br/>decision, queue, regex, cited docs"]
  GR --> C1{"Any critical case failed<br/>in any repeat?"}
  C1 -->|"yes"| RED["Gate fails"]
  C1 -->|"no"| C2{"Mean pass rate within 5 pp<br/>of the worst baseline run?"}
  C2 -->|"no"| RED
  C2 -->|"yes"| OK["Gate passes"]
  classDef hot fill:#ff2e7e,stroke:#ff2e7e,color:#ffffff
  class RED hot
```

## Login
This login guards the hosted demo only; the bank customer's identity is the session's customer id. See [auth.py](../src/api/auth.py).
- Public paths: the login page, its static files and the sign-in call.
- The cookie is HttpOnly and Secure. It holds an expiry signed with HMAC-SHA256, so no session store is needed.

```mermaid
sequenceDiagram
  participant B as Browser
  participant N as nginx
  participant A as API auth
  participant W as Next.js UI
  B->>N: GET /card-agent
  N->>A: auth_request /auth/check
  A-->>N: 401, no valid cookie
  N-->>B: 302 to /card-agent/login
  B->>N: POST /card-agent/api/login
  N->>A: /login (public)
  A-->>B: 204 + signed HttpOnly cookie
  B->>N: GET /card-agent with cookie
  N->>A: /auth/check
  A-->>N: 204
  N->>W: proxy request
  W-->>B: the app
```
