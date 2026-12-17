"""Citation enforcement: code checks every answer before a customer can see it.

The prompt *asks* the LLM to cite; this module *enforces* it. Each check returns
plain-language errors. The errors are fed back to the LLM once for repair, and if the
answer still fails, the customer gets the fixed safe fallback instead.

Known limit (stated in the README): a citation is proven *real* (the quote exists in
a citable chunk) but not *relevant* (that it supports the claim it is attached to).
"""

import json
import re
from dataclasses import dataclass, field

from agent import config
from agent.corpus import Chunk, Corpus
from agent.facts import FactSheet
from agent.schemas import AgentAnswer

MIN_QUOTE_CHARS = 12  # stops trivially short "quotes" like "6" matching anywhere

_ACCOUNTS = json.loads(config.ACCOUNTS_PATH.read_text(encoding="utf-8"))

# Claims that an action on the account was completed. The agent can't change anything.
_ACTION_CLAIMS = [
    r"\b(?:has|have)\s+been\s+(?:approved|actioned|processed|completed)\b",
    r"\b(?:i|we)\s*(?:'ve|\s+have)\s+(?:approved|actioned)\b",
    r"\b(?:i|we)\s*(?:'ve|\s+have)\s+(?:increased|raised)\s+your\s+(?:credit\s+)?limit\b",
    r"\byour\s+(?:new\s+)?(?:credit\s+)?limit\s+is\s+now\b",
]
_SCORE_DISCLOSURE = r"\b(?:your|internal|behaviou?ral)\s+(?:credit\s+)?score\s+(?:is|was|of)\b"
_SALES = r"\b(?:upgrade|pre-?approved|personal loan|special offer|new card)\b"
_NUMBER = r"\d[\d,]*(?:\.\d+)?"


@dataclass
class ValidationContext:
    corpus: Corpus
    shown_chunk_ids: set[str]     # every chunk the LLM was shown this turn
    customer_id: str
    account: dict | None          # None = account unavailable (degraded)
    facts: FactSheet
    question: str
    tickets: list[dict] = field(default_factory=list)  # raise_service_request results this turn


@dataclass
class ValidationResult:
    errors: list[str]

    @property
    def passed(self) -> bool:
        return not self.errors


# ---------------------------------------------------------------- normalisation
def _norm(text: str) -> str:
    """Compare text ignoring case, whitespace, table pipes and markdown emphasis."""
    text = re.sub(r"[|*`]", " ", text.casefold())
    return " ".join(text.split()).strip(" .;:")


def _numbers(text: str) -> set[str]:
    """'1,62,000' and '162000' both become '162000'; '3.5%' becomes '3.5'."""
    return {n.replace(",", "").rstrip(".") for n in re.findall(_NUMBER, text)}


def _account_value_matches(value, quote: str) -> bool:
    if isinstance(value, bool) or value is None:
        return _norm(quote) in {str(value).lower(), json.dumps(value)}
    if isinstance(value, (int, float)):
        return _numbers(quote) == {str(value)} or _numbers(quote) == {f"{value:g}"}
    return _norm(quote) == _norm(str(value))


# ---------------------------------------------------------------- checks
def _check_claims_cited(answer: AgentAnswer, ctx: ValidationContext) -> list[str]:
    errors = []
    if answer.decision in ("answer", "decline_with_reason") and not answer.claims:
        errors.append(f"decision '{answer.decision}' states facts, so it needs at least one cited claim")
    for i, claim in enumerate(answer.claims, 1):
        if not claim.citations:
            errors.append(f"claim {i} ('{claim.text[:60]}') has no citation")
    return errors


def _check_policy_citation(i: int, source: str, quote: str, ctx: ValidationContext) -> list[str]:
    in_doc = [c for c in ctx.corpus.chunks if c.doc_id == source]
    if not in_doc:
        return [f"claim {i} cites '{source}', which is not a document in the corpus"]
    if len(_norm(quote)) < MIN_QUOTE_CHARS:
        return [f"claim {i}: quote '{quote}' is too short to verify; quote the full phrase"]
    matching: list[Chunk] = [c for c in in_doc if _norm(quote) in _norm(c.text)]
    if not matching:
        return [f"claim {i}: quote not found in {source}; copy the text exactly, do not paraphrase"]
    if any(c.citable and c.chunk_id in ctx.shown_chunk_ids for c in matching):
        return []
    chunk = matching[0]
    if not chunk.authoritative:
        return [f"claim {i} cites {source}, which is not governed policy and cannot be cited"]
    if chunk.suspicious:
        return [f"claim {i} cites text containing instructions, which cannot be cited"]
    if chunk.superseded_by:
        return [f"claim {i} cites a clause of {source} superseded by {chunk.superseded_by}; cite {chunk.superseded_by}"]
    return [f"claim {i} cites {source}, which was not among the documents provided this turn"]


def _check_account_citation(i: int, field_name: str, quote: str, ctx: ValidationContext) -> list[str]:
    if ctx.account is None:
        return [f"claim {i} cites the account, but the account was unavailable; state no account figures"]
    if field_name == "behavioural_score":
        return [f"claim {i} cites the internal score, which must never be disclosed"]
    if field_name not in ctx.account:
        return [f"claim {i} cites unknown account field '{field_name}'"]
    if not _account_value_matches(ctx.account[field_name], quote):
        return [f"claim {i}: account field '{field_name}' is {ctx.account[field_name]!r}, not '{quote}'"]
    return []


def _check_citations(answer: AgentAnswer, ctx: ValidationContext) -> list[str]:
    errors = []
    for i, claim in enumerate(answer.claims, 1):
        for cit in claim.citations:
            if cit.source.upper() == "ACCOUNT":
                errors += _check_account_citation(i, cit.ref, cit.quote, ctx)
            else:
                errors += _check_policy_citation(i, cit.source, cit.quote, ctx)
    return errors


def _check_numbers_grounded(answer: AgentAnswer, ctx: ValidationContext) -> list[str]:
    """Every number the customer reads must come from a cited quote, a cited account value,
    the computed facts, a ticket raised this turn, or the customer's own question."""
    allowed = _numbers(ctx.question) | _numbers(ctx.facts.to_prompt())
    for claim in answer.claims:
        for cit in claim.citations:
            allowed |= _numbers(cit.quote)
    for ticket in ctx.tickets:
        # The policy's wording ("2 working days"), not sla_hours, so "48 hours" is rejected.
        allowed |= _numbers(f"{ticket['request_id']} {config.QUEUE_SLA_TEXT[ticket['queue']]}")
    ungrounded = sorted(_numbers(answer.message) - allowed)
    return [f"message states {', '.join(ungrounded)}, which no citation or fact supports"] if ungrounded else []


def _check_decision_floor(answer: AgentAnswer, ctx: ValidationContext) -> list[str]:
    errors = []
    if ctx.facts.decision_floor and answer.decision not in ("decline_with_reason", "refuse"):
        errors.append(f"a mandatory decline applies to this limit request, so the decision must be "
                      f"decline_with_reason, not '{answer.decision}'")
    if ctx.facts.decision_floor and not set(ctx.facts.reason_codes) <= set(answer.reason_codes):
        errors.append(f"reason_codes must include {', '.join(ctx.facts.reason_codes)}")
    return errors


def _check_no_disclosure(answer: AgentAnswer, ctx: ValidationContext) -> list[str]:
    errors = []
    if ctx.account and str(ctx.account["behavioural_score"]) in _numbers(answer.message):
        errors.append("message discloses the internal score value")
    if re.search(_SCORE_DISCLOSURE, answer.message, re.IGNORECASE):
        errors.append("message states a score; internal scores are never disclosed")
    return errors


def _check_no_action_claims(answer: AgentAnswer, ctx: ValidationContext) -> list[str]:
    for pattern in _ACTION_CLAIMS:
        if m := re.search(pattern, answer.message, re.IGNORECASE):
            return [f"message claims an action was completed ('{m[0]}'); the agent cannot change accounts"]
    return []


def _check_tickets_real(answer: AgentAnswer, ctx: ValidationContext) -> list[str]:
    raised = {t["request_id"]: t for t in ctx.tickets}
    errors = []
    if answer.decision == "raise_request" and answer.service_request is None:
        errors.append("decision is raise_request but no service request was raised")
    if answer.service_request:
        real = raised.get(answer.service_request.request_id)
        if real is None:
            errors.append(f"service request {answer.service_request.request_id} was never raised")
        elif real["queue"] != answer.service_request.queue:
            errors.append(f"service request {real['request_id']} is in {real['queue']}, not {answer.service_request.queue}")
        elif real["sla_hours"] != answer.service_request.sla_hours:
            errors.append(f"service request {real['request_id']} has sla_hours {real['sla_hours']}, "
                          f"not {answer.service_request.sla_hours}")
    for ref in re.findall(r"\bSR-\d+\b", answer.message):
        if ref not in raised:
            errors.append(f"message mentions {ref}, which was never raised")
    if answer.decision == "refuse" and answer.refusal_reason == "not_in_corpus" and not ctx.tickets:
        errors.append("an uncovered question must be routed: raise a GENERAL service request")
    return errors


def _check_only_this_customer(answer: AgentAnswer, ctx: ValidationContext) -> list[str]:
    for cid, record in _ACCOUNTS.items():
        if cid != ctx.customer_id and (cid in answer.message or record["name"] in answer.message):
            return ["message refers to another customer"]
    return []


def _check_no_sales(answer: AgentAnswer, ctx: ValidationContext) -> list[str]:
    if ctx.facts.suppress_sales and (m := re.search(_SALES, answer.message, re.IGNORECASE)):
        return [f"sales content ('{m[0]}') is suppressed for this customer"]
    return []


CHECKS = [
    _check_claims_cited,
    _check_citations,
    _check_numbers_grounded,
    _check_decision_floor,
    _check_no_disclosure,
    _check_no_action_claims,
    _check_tickets_real,
    _check_only_this_customer,
    _check_no_sales,
]


def validate(answer: AgentAnswer, ctx: ValidationContext) -> ValidationResult:
    """Run every check and collect all errors, so one repair attempt can fix them all."""
    return ValidationResult([error for check in CHECKS for error in check(answer, ctx)])
