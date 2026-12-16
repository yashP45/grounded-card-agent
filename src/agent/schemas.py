"""Response schema.

AgentAnswer is what the LLM must return. Its JSON schema is sent to Claude as the
structured-output format, so the reply is always parseable into this shape.

AgentResponse is what the customer-facing API returns: the answer plus fields only
code may set (degraded, trace id, model, prompt version, validation outcome). The
LLM never gets to assert any of those about itself.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict

Decision = Literal["answer", "decline_with_reason", "raise_request", "refuse"]
ReasonCode = Literal["AA01", "AA02", "AA03", "AA04", "AA05", "AA06"]  # POL-GOV-009 approved codes
RefusalReason = Literal["not_in_corpus", "disclosure_prohibited", "injection_detected", "upstream_unavailable"]


class _Strict(BaseModel):
    # extra="forbid" -> "additionalProperties": false, which structured outputs require.
    model_config = ConfigDict(extra="forbid")


class Citation(_Strict):
    source: str  # a document id such as "POL-FEE-007", or "ACCOUNT"
    ref: str     # the section for a document, the field name for ACCOUNT
    quote: str   # verbatim text from the document, or the account field's value


class Claim(_Strict):
    text: str
    citations: list[Citation]


class ServiceRequestRef(_Strict):
    request_id: str
    queue: str
    sla_hours: int


class AgentAnswer(_Strict):
    decision: Decision
    message: str                       # what the customer reads
    claims: list[Claim]                # every factual statement, each with citations
    reason_codes: list[ReasonCode]
    service_request: ServiceRequestRef | None
    refusal_reason: RefusalReason | None
    conflicts_noted: list[str]         # policy conflicts resolved; for the trace, not the customer


class AgentResponse(AgentAnswer):
    degraded: bool = False             # the account could not be fetched
    trace_id: str = ""
    model_used: str = ""               # a model id, or "none" for the fixed safe fallback
    prompt_version: str = ""
    validation_errors: list[str] = []  # errors that triggered a repair or the fallback
