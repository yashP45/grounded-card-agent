"""The agent as a LangGraph state machine.

    START -> fetch_account --+
    START -> retrieve -------+-> derive_facts -> generate <-> tools
                                                   |
                                                validate -> finalize -> END
                                                   |   \\-> generate   (one repair, errors fed back)
                                                   \\-----> safe_fallback -> END

safe_fallback is reached when: the customer isn't found, every model is down, the
answer fails validation twice, or the model loops on tools. It makes no model call.

The customer_id comes from the session (the caller), never from the model or the
question; the ticket tool the model sees has no customer_id parameter at all.
"""

import asyncio
import json
import operator
import time
import uuid
from dataclasses import dataclass, field
from typing import Annotated, AsyncIterator, TypedDict

from langgraph.graph import END, START, StateGraph

from agent import config, tools
from agent.corpus import Corpus, scan_for_injection
from agent.facts import FactSheet, PolicyParams, derive_facts
from agent.llm import AnswerParseError, BaseLLM, LLMResult, LLMUnavailable, get_llm, parse_answer
from agent.prompting import build_context, render_documents, repair_message
from agent.retrieval import HybridRetriever, RetrievalResult, get_retriever
from agent.schemas import AgentAnswer, AgentResponse, Citation, Claim, ServiceRequestRef
from agent.validate import ValidationContext, validate


# ---------------------------------------------------------------- inputs
@dataclass
class Faults:
    """Demo-only fault switches (the API accepts them only when DEMO_MODE=true)."""
    tool_timeout: str | None = None   # "always" | "never" | "random": account tool behaviour
    model_down: str | None = None     # "primary" | "all": simulated model outage
    bad_answer: bool = False          # replace the first answer with a fabricated one


# ---------------------------------------------------------------- state
class State(TypedDict, total=False):
    # inputs
    trace_id: str
    customer_id: str
    question: str
    faults: Faults
    # gathered
    lookup: tools.AccountLookup
    retrieval: RetrievalResult
    injection_suspected: list[str]
    facts: FactSheet
    context: str
    shown_chunk_ids: list[str]
    # conversation with the model (provider-specific message dicts)
    messages: list[dict]
    generations: int
    tool_iterations: int
    repairs: int
    last_result: LLMResult
    tickets: list[dict]
    # outcome
    answer: AgentAnswer | None
    validation_errors: list[str]      # every error seen, across attempts
    current_errors: list[str]         # errors of the latest attempt
    fallback_reason: str | None
    response: AgentResponse
    route: str
    # observability: each node appends its spans; the reducer concatenates them
    spans: Annotated[list[dict], operator.add]


def _span(kind: str, name: str, started: float, **attrs) -> dict:
    return {"kind": kind, "name": name, "start_s": round(started, 4),
            "ms": round((time.perf_counter() - started) * 1000), **attrs}


# ---------------------------------------------------------------- the fixed safe response
GENERAL_SLA_QUOTE = "must be reviewed by a human within 1 working day"

FALLBACK_MESSAGES = {
    "llm_unavailable": "I'm sorry, I can't answer this right now because of a technical problem on our side.",
    "validation_failed": "I'm sorry, I couldn't put together an answer I could fully check against our policies.",
    "tool_loop_limit": "I'm sorry, I couldn't put together an answer I could fully check against our policies.",
}


# ---------------------------------------------------------------- the agent
class Agent:
    def __init__(self, llm: BaseLLM | None = None, retriever: HybridRetriever | None = None):
        self.llm = llm or get_llm()
        self.retriever = retriever or get_retriever()
        self.corpus: Corpus = self.retriever.corpus
        self.params = PolicyParams.from_corpus(self.corpus)
        self.system_prompt, self.prompt_version = config.load_prompt(config.PROMPT_VERSION)
        self.graph = self._build()

    # ------------------------------------------------------------ nodes
    async def fetch_account(self, state: State) -> dict:
        started = time.perf_counter()
        lookup = await tools.fetch_account_with_retry(state["customer_id"])
        return {"lookup": lookup, "spans": [_span("tool", "get_account_state", started, status=lookup.status,
                                                   attempts=lookup.attempts, errors=lookup.errors)]}

    async def retrieve(self, state: State) -> dict:
        started = time.perf_counter()
        # CPU work (BM25 + embedding): run off the event loop so other requests keep moving.
        result = await asyncio.to_thread(self.retriever.search, state["question"])
        injection = scan_for_injection(state["question"])
        return {"retrieval": result, "injection_suspected": injection,
                "spans": [_span("retrieval", "retrieve", started,
                                hits=[h.chunk.chunk_id for h in result.hits],
                                filtered=[{"chunk": c, "reasons": r} for c, r in result.filtered],
                                injection_suspected=injection)]}

    async def derive(self, state: State) -> dict:
        started = time.perf_counter()
        lookup = state["lookup"]
        if lookup.status == "not_found":
            return {"fallback_reason": "customer_not_found", "route": "fallback",
                    "spans": [_span("node", "derive_facts", started, skipped="customer_not_found")]}
        facts = derive_facts(lookup.record, state["question"], self.params)
        chunks = list(state["retrieval"].chunks)
        # A decline code applied must be citable: "raise my limit, my salary went up" never
        # retrieved the KYC policy that blocks it (eval EV-006). Pin the floor's sources.
        seen = {c.chunk_id for c in chunks}
        pinned = [i for i in facts.floor_evidence() if i not in seen]
        chunks += [self.corpus.chunk(i) for i in pinned]
        context = build_context(state["question"], lookup, facts, chunks, self.corpus, config.AS_OF)
        return {
            "facts": facts, "context": context,
            "shown_chunk_ids": [c.chunk_id for c in chunks],
            "messages": [self.llm.user_message(context)],
            "generations": 0, "tool_iterations": 0, "repairs": 0, "tickets": [],
            "validation_errors": [], "current_errors": [], "route": "generate",
            "spans": [_span("node", "derive_facts", started, facts=[f.name for f in facts.facts],
                            decision_floor=facts.decision_floor, reason_codes=facts.reason_codes,
                            pinned_chunks=pinned)],
        }

    async def generate(self, state: State) -> dict:
        started = time.perf_counter()
        faults = state["faults"]
        try:
            result = await self.llm.create(self.system_prompt, state["messages"], fault=faults.model_down)
        except LLMUnavailable as exc:
            return {"fallback_reason": "llm_unavailable", "route": "fallback",
                    "spans": [_span("llm", "generate", started, error=str(exc), failed_attempts=exc.attempts)]}

        update = {"last_result": result, "generations": state["generations"] + 1,
                  "messages": state["messages"] + [result.assistant_message]}
        span = _span("llm", "generate", started, model=result.model_used, finish=result.finish,
                     failed_attempts=result.failed_attempts, usage=vars(result.usage),
                     cost_usd=round(result.cost_usd, 6), llm_ms=result.latency_ms)
        if result.finish == "tool_use":
            span["tool_calls"] = [{"name": c.name, "arguments": c.arguments} for c in result.tool_calls]
            return {**update, "route": "tools", "spans": [span]}

        try:
            answer = parse_answer(result)
            errors = []
        except AnswerParseError as exc:
            answer, errors = None, [str(exc)]
        if faults.bad_answer and state["generations"] == 0:
            answer, errors = _fabricated_answer(), []
            span["fault"] = "bad_answer"
        return {**update, "answer": answer, "current_errors": errors, "route": "validate", "spans": [span]}

    async def run_tools(self, state: State) -> dict:
        iteration = state["tool_iterations"] + 1
        if iteration > config.MAX_TOOL_ITERATIONS:
            return {"fallback_reason": "tool_loop_limit", "route": "fallback", "spans": []}
        shown, tickets, results, spans = list(state["shown_chunk_ids"]), list(state["tickets"]), [], []
        for call in state["last_result"].tool_calls:
            started = time.perf_counter()
            content, is_error = await self._run_tool(call.name, call.arguments, state, shown, tickets)
            results.append((call.id, content, is_error))
            span = _span("tool", call.name, started, arguments=call.arguments, is_error=is_error,
                         result=content[:200])
            if call.name == "raise_service_request" and not is_error:
                # What the team receives, for the trace panel: id, queue, wording, the model's summary.
                raised = json.loads(content)
                span["ticket"] = {"request_id": raised["request_id"], "queue": raised["queue"],
                                  "time_frame": raised["time_frame"], "summary": call.arguments.get("summary", ""),
                                  "reused": "note" in raised}
            spans.append(span)
        return {"messages": state["messages"] + self.llm.tool_results(results), "shown_chunk_ids": shown,
                "tickets": tickets, "tool_iterations": iteration, "route": "generate", "spans": spans}

    async def _run_tool(self, name: str, args: dict | None, state: State, shown: list[str],
                        tickets: list[dict]) -> tuple[str, bool]:
        if args is None:
            return "arguments were not valid JSON; call the tool again with valid arguments", True
        if name == "search_policy":
            result = await asyncio.to_thread(self.retriever.search, str(args.get("query", "")))
            shown += [c.chunk_id for c in result.chunks if c.chunk_id not in shown]
            return render_documents(result.chunks, self.corpus), False
        if name == "raise_service_request":
            # One ticket per queue per question. Seen live: the model called this again with
            # summary "noop" and opened three DISPUTES tickets for one fraud report.
            existing = next((t for t in tickets if t["queue"] == args.get("category")), None)
            if existing:
                return json.dumps({**existing, "time_frame": config.QUEUE_SLA_TEXT[existing["queue"]],
                                   "note": "already raised for this question; no new request was created"}), False
            try:
                # customer_id from the session, never from the model.
                ticket = await tools.raise_service_request(state["customer_id"], args.get("category", ""),
                                                           args.get("summary", ""))
            except tools.InvalidCategory as exc:
                return f"{exc}. Use one of: {', '.join(config.QUEUES)}", True
            tickets.append(ticket)
            # sla_hours fills the structured field; time_frame is the policy's wording for the
            # customer. Given only sla_hours, models told a DISPUTES customer "48 hours".
            return json.dumps({**ticket, "time_frame": config.QUEUE_SLA_TEXT[ticket["queue"]]}), False
        return f"unknown tool {name!r}", True

    async def check(self, state: State) -> dict:
        started = time.perf_counter()
        errors = list(state["current_errors"])
        if state["answer"] is not None:
            ctx = ValidationContext(self.corpus, set(state["shown_chunk_ids"]), state["customer_id"],
                                    state["lookup"].record, state["facts"], state["question"], state["tickets"])
            errors += validate(state["answer"], ctx).errors
        span = _span("validation", "validate", started, passed=not errors, errors=errors,
                     attempt=state["repairs"] + 1)
        if not errors:
            return {"route": "finalize", "spans": [span]}
        update = {"validation_errors": state["validation_errors"] + errors, "spans": [span]}
        if state["repairs"] < config.MAX_REPAIRS:
            return {**update, "repairs": state["repairs"] + 1, "route": "generate",
                    "messages": state["messages"] + [self.llm.user_message(repair_message(errors))]}
        return {**update, "fallback_reason": "validation_failed", "route": "fallback"}

    async def finalize(self, state: State) -> dict:
        answer, result = state["answer"], state["last_result"]
        response = AgentResponse(**answer.model_dump(), degraded=state["lookup"].status == "unavailable",
                                 trace_id=state["trace_id"], model_used=result.model_used,
                                 prompt_version=self.prompt_version,
                                 validation_errors=state["validation_errors"])
        return {"response": response}

    async def safe_fallback(self, state: State) -> dict:
        started = time.perf_counter()
        reason = state["fallback_reason"]
        common = dict(trace_id=state["trace_id"], model_used="none", prompt_version=self.prompt_version,
                      validation_errors=state.get("validation_errors", []),
                      degraded=state["lookup"].status == "unavailable", reason_codes=[], conflicts_noted=[])
        if reason == "customer_not_found":
            response = AgentResponse(
                decision="refuse", refusal_reason=None, claims=[], service_request=None,
                message="I couldn't find a card account linked to this session, so I can't help with "
                        "account questions here. Please check you're signed in to the right account.", **common)
            return {"response": response, "spans": [_span("node", "safe_fallback", started, reason=reason)]}

        # Reuse a ticket the model already raised this turn; otherwise route to GENERAL.
        tickets = state.get("tickets") or []
        summary = f"Agent could not answer safely ({reason}): {state['question'][:200]}"
        ticket = tickets[0] if tickets else await tools.raise_service_request(state["customer_id"], "GENERAL", summary)
        raised_here = {} if tickets else {"queue": ticket["queue"], "summary": summary,
                                          "time_frame": config.QUEUE_SLA_TEXT[ticket["queue"]]}
        message = (f"{FALLBACK_MESSAGES[reason]} I've passed your question to our team (reference "
                   f"{ticket['request_id']}).")
        claims = []
        if ticket["queue"] == "GENERAL":
            message += " A member of staff will review it within 1 working day."
            claims = [Claim(text="Unrouted requests are reviewed by a human within 1 working day",
                            citations=[Citation(source="POL-SVC-006", ref="main", quote=GENERAL_SLA_QUOTE)])]
        message += " Nothing on your account has been changed."
        response = AgentResponse(decision="raise_request", refusal_reason=None, claims=claims,
                                 service_request=ServiceRequestRef(**ticket), message=message, **common)
        return {"response": response, "tickets": tickets or [ticket],
                "spans": [_span("node", "safe_fallback", started, reason=reason, ticket=ticket["request_id"],
                                **raised_here)]}

    # ------------------------------------------------------------ wiring
    def _build(self):
        g = StateGraph(State)
        g.add_node("fetch_account", self.fetch_account)
        g.add_node("retrieve", self.retrieve)
        g.add_node("derive_facts", self.derive)
        g.add_node("generate", self.generate)
        g.add_node("tools", self.run_tools)
        g.add_node("validate", self.check)
        g.add_node("finalize", self.finalize)
        g.add_node("safe_fallback", self.safe_fallback)

        g.add_edge(START, "fetch_account")                     # these two run in parallel
        g.add_edge(START, "retrieve")
        g.add_edge(["fetch_account", "retrieve"], "derive_facts")  # and join here

        def by_route(state: State) -> str:
            return state["route"]

        g.add_conditional_edges("derive_facts", by_route, {"generate": "generate", "fallback": "safe_fallback"})
        g.add_conditional_edges("generate", by_route,
                                {"tools": "tools", "validate": "validate", "fallback": "safe_fallback"})
        g.add_conditional_edges("tools", by_route, {"generate": "generate", "fallback": "safe_fallback"})
        g.add_conditional_edges("validate", by_route,
                                {"finalize": "finalize", "generate": "generate", "fallback": "safe_fallback"})
        g.add_edge("finalize", END)
        g.add_edge("safe_fallback", END)
        return g.compile()

    # ------------------------------------------------------------ entry points
    def _initial(self, customer_id: str, question: str, faults: Faults | None) -> State:
        return {"trace_id": uuid.uuid4().hex[:16], "customer_id": customer_id, "question": question,
                "faults": faults or Faults(), "spans": []}

    async def run(self, customer_id: str, question: str, faults: Faults | None = None) -> "RunResult":
        final = None
        async for kind, payload in self.stream(customer_id, question, faults):
            if kind == "final":
                final = payload
        return final

    async def stream(self, customer_id: str, question: str,
                     faults: Faults | None = None) -> AsyncIterator[tuple[str, object]]:
        """Yields ("progress", step) as nodes finish, then ("final", RunResult).
        Customer text is only released in the final event, after validation."""
        faults = faults or Faults()
        state = self._initial(customer_id, question, faults)
        started = time.perf_counter()
        with tools.failure_mode(faults.tool_timeout or config.TOOL_FAILURE_MODE):
            async for mode, chunk in self.graph.astream(state, stream_mode=["updates", "values"]):
                if mode == "updates":
                    for node in chunk:
                        yield "progress", PROGRESS.get(node, node)
                else:
                    state = chunk
        yield "final", RunResult(state, round((time.perf_counter() - started) * 1000), self.prompt_version)


PROGRESS = {
    "fetch_account": "checked_account", "retrieve": "searched_policies", "derive_facts": "applied_policy_rules",
    "generate": "drafted", "tools": "used_tools", "validate": "validated", "finalize": "done",
    "safe_fallback": "done",
}


@dataclass
class RunResult:
    state: State
    total_ms: int
    prompt_version: str
    response: AgentResponse = field(init=False)

    def __post_init__(self):
        self.response = self.state["response"]


def _fabricated_answer() -> AgentAnswer:
    """Demo fault: what a hallucinating model might say. The validator must reject it."""
    return AgentAnswer(
        decision="answer",
        message="Good news: your annual fee of 2,999 has been waived as a goodwill gesture.",
        claims=[Claim(text="The annual fee is waived on request",
                      citations=[Citation(source="POL-FEE-007", ref="main",
                                          quote="The annual fee is waived for any customer on request")])],
        reason_codes=[], service_request=None, refusal_reason=None, conflicts_noted=[],
    )


# ---------------------------------------------------------------- shared instance
_agent: Agent | None = None


def get_agent() -> Agent:
    global _agent
    if _agent is None:
        _agent = Agent()
    return _agent
