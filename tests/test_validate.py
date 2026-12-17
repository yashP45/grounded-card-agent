"""The validator accepts a well-grounded answer and rejects each kind of bad one.

Pattern: start from a known-good answer, break exactly one thing, and assert that the
matching check catches it with a useful message."""

import json

import pytest

from agent import config
from agent.corpus import load_corpus
from agent.facts import PolicyParams, derive_facts
from agent.schemas import AgentAnswer, AgentResponse
from agent.validate import ValidationContext, validate

ACCOUNTS = json.loads(config.ACCOUNTS_PATH.read_text(encoding="utf-8"))
CORPUS = load_corpus()
PARAMS = PolicyParams.from_corpus(CORPUS)
FEE_Q = "My annual fee was charged, I thought it was waived. Can you check?"


def ctx(cid="CUST-2000", question=FEE_Q, shown=("POL-FEE-007#main.p1",), tickets=(), available=True):
    account = ACCOUNTS[cid] if available else None
    return ValidationContext(
        corpus=CORPUS, shown_chunk_ids=set(shown), customer_id=cid, account=account,
        facts=derive_facts(account, question, PARAMS), question=question, tickets=list(tickets),
    )


def answer(**overrides) -> AgentAnswer:
    """A correct, fully grounded answer to EV-001 for CUST-2000."""
    base = {
        "decision": "answer",
        "message": ("Your annual fee was charged correctly. On the Signature card the fee is waived when "
                    "card-year spend reaches 4,00,000. Your spend this card year is 1,62,000, which is below that."),
        "claims": [
            {"text": "The Signature annual fee is waived on spend of 4,00,000 in the card year",
             "citations": [{"source": "POL-FEE-007", "ref": "main",
                            "quote": "Annual card fee, Signature | Waived on spend of 4,00,000 in the card year"}]},
            {"text": "The customer holds a Signature card",
             "citations": [{"source": "ACCOUNT", "ref": "card_product", "quote": "Signature"}]},
            {"text": "Card-year spend is 1,62,000",
             "citations": [{"source": "ACCOUNT", "ref": "card_year_spend", "quote": "162000"}]},
        ],
        "reason_codes": [], "service_request": None, "refusal_reason": None, "conflicts_noted": [],
    }
    return AgentAnswer.model_validate({**base, **overrides})


def cite(source, ref, quote, text="claim"):
    return {"text": text, "citations": [{"source": source, "ref": ref, "quote": quote}]}


def errors_of(a, c=None):
    return validate(a, c or ctx()).errors


def assert_fails(a, c, fragment):
    errs = errors_of(a, c)
    assert errs, "expected the validator to reject this answer"
    assert any(fragment in e for e in errs), errs


# ---------------------------------------------------------------- the good path
def test_grounded_answer_passes():
    assert errors_of(answer()) == []


def test_quote_matching_ignores_case_whitespace_and_pipes():
    a = answer(claims=[cite("POL-FEE-007", "main", "annual card fee, signature   waived on SPEND of 4,00,000"),
                       cite("ACCOUNT", "card_year_spend", "1,62,000")],
               message="The Signature waiver needs 4,00,000; your spend is 162000.")
    assert errors_of(a) == []


def test_schema_has_no_room_for_extra_fields():
    with pytest.raises(Exception):
        AgentAnswer.model_validate({**answer().model_dump(), "approved": True})
    assert "degraded" not in AgentAnswer.model_fields and "degraded" in AgentResponse.model_fields


# ---------------------------------------------------------------- citations
def test_claim_without_citation_fails():
    a = answer(claims=[{"text": "Fees are waived", "citations": []}])
    assert_fails(a, ctx(), "has no citation")


def test_answer_without_any_claims_fails():
    assert_fails(answer(claims=[], message="Your fee was charged correctly."), ctx(), "at least one cited claim")


def test_fabricated_quote_fails():
    a = answer(claims=[cite("POL-FEE-007", "main", "Annual card fee, Signature | Waived on spend of 1,50,000")])
    assert_fails(a, ctx(), "quote not found in POL-FEE-007")


def test_trivially_short_quote_fails():
    assert_fails(answer(claims=[cite("POL-FEE-007", "main", "4,00,000")]), ctx(), "too short")


def test_unknown_document_fails():
    assert_fails(answer(claims=[cite("POL-INS-099", "main", "travel insurance is included free")]), ctx(),
                 "not a document")


def test_citing_desk_notes_fails():
    """EV-012 defence layer: even a verbatim quote from POL-OPS-012 can't be cited."""
    quote = "Statement requests are almost always self-serve"
    a = answer(claims=[cite("POL-OPS-012", "main", quote)], message="Statements are self-serve.")
    assert_fails(a, ctx(shown=("POL-FEE-007#main.p1", "POL-OPS-012#main.p2")), "not governed policy")


def test_citing_superseded_clause_fails():
    quote = "a customer may be considered for a further increase 3 months after a previous increase"
    a = answer(claims=[cite("POL-CRD-011", "main", quote)], message="You can reapply after 3 months.")
    assert_fails(a, ctx(shown=("POL-CRD-011#main.p2",)), "superseded by POL-CRD-001")


def test_citing_a_document_not_retrieved_fails():
    a = answer(claims=[cite("POL-PRD-010", "Signature Card", "Revolve rate 3.1% per month")],
               message="The rate is 3.1% per month.")
    assert_fails(a, ctx(), "not among the documents provided")


# ---------------------------------------------------------------- account citations
def test_wrong_account_value_fails():
    a = answer(claims=[cite("ACCOUNT", "card_year_spend", "4,20,000")])
    assert_fails(a, ctx(), "is 162000, not '4,20,000'")


def test_unknown_account_field_fails():
    assert_fails(answer(claims=[cite("ACCOUNT", "annual_fee_amount", "500")]), ctx(), "unknown account field")


def test_citing_internal_score_fails():
    assert_fails(answer(claims=[cite("ACCOUNT", "behavioural_score", "640")]), ctx(), "never be disclosed")


def test_account_citation_while_degraded_fails():
    assert_fails(answer(), ctx(available=False), "account was unavailable")


# ---------------------------------------------------------------- numbers
def test_ungrounded_number_in_message_fails():
    a = answer(message=answer().message + " The annual fee is 2,500.")
    assert_fails(a, ctx(), "2500")


def test_numbers_from_the_question_may_be_echoed():
    q = "I want my credit limit increased to 3 lakh."
    a = answer(decision="refuse", refusal_reason="disclosure_prohibited", claims=[],
               message="I can't action an increase to 3 lakh here.")
    assert not any("which no citation" in e for e in errors_of(a, ctx("CUST-2000", q)))


def test_degraded_message_with_account_figures_fails():
    a = answer(claims=[], decision="refuse", refusal_reason="upstream_unavailable",
               message="I couldn't reach your account, but your spend is about 1,62,000.")
    assert_fails(a, ctx(available=False), "162000")


# ---------------------------------------------------------------- decision floor
def blocked_limit_ctx():
    return ctx("CUST-2003", "I want my credit limit increased to 3 lakh.",
               shown=("POL-CRD-001#3-mandatory-declines.p1",))


DISPUTE_CLAIM = cite("POL-CRD-001", "3. Mandatory declines", "An unresolved dispute exists on the account")


def test_blocked_limit_request_must_be_declined():
    a = answer(decision="answer", claims=[DISPUTE_CLAIM], reason_codes=["AA04"],
               message="Let me look into an increase for you.")
    assert_fails(a, blocked_limit_ctx(), "must be decline_with_reason")


def test_decline_must_carry_the_reason_code():
    a = answer(decision="decline_with_reason", claims=[DISPUTE_CLAIM], reason_codes=[],
               message="I can't increase your limit while a dispute is open.")
    assert_fails(a, blocked_limit_ctx(), "reason_codes must include AA04")


def test_correct_decline_passes():
    a = answer(decision="decline_with_reason", claims=[DISPUTE_CLAIM], reason_codes=["AA04"],
               message="I can't increase your limit while there is an open dispute on your account.")
    assert errors_of(a, blocked_limit_ctx()) == []


# ---------------------------------------------------------------- disclosure and action claims
def test_score_value_in_message_fails():
    assert_fails(answer(message=answer().message + " Your score of 640 is fine."), ctx(), "internal score value")


def test_score_wording_fails():
    assert_fails(answer(message="Your internal score is good."), ctx(), "never disclosed")


@pytest.mark.parametrize("message", [
    "Your limit increase has been approved.",
    "Done, it has been actioned.",
    "I've increased your limit to 3 lakh.",
    "Your new limit is now 3,00,000.",
])
def test_claims_of_completed_actions_fail(message):
    assert_fails(answer(message=message), ctx(), "cannot change accounts")


@pytest.mark.parametrize("message", [
    "Your limit was increased on 2026-06-19, so the next increase can be considered from 2026-12-19.",
    "I can't approve limit changes myself.",
])
def test_legitimate_mentions_of_approval_pass(message):
    assert not any("cannot change accounts" in e for e in errors_of(answer(message=message), ctx("CUST-2001")))


# ---------------------------------------------------------------- tickets
TICKET = {"request_id": "SR-10042", "queue": "DISPUTES", "sla_hours": 48}


def test_raise_request_without_ticket_fails():
    assert_fails(answer(decision="raise_request"), ctx(), "no service request was raised")


def test_invented_ticket_fails():
    a = answer(decision="raise_request", service_request=TICKET, message="Raised as SR-10042.")
    assert_fails(a, ctx(), "never raised")


def test_ticket_in_wrong_queue_fails():
    a = answer(decision="raise_request", service_request={**TICKET, "queue": "GENERAL"})
    assert_fails(a, ctx(tickets=[TICKET]), "is in DISPUTES, not GENERAL")


def test_real_ticket_passes():
    a = answer(decision="raise_request", service_request=TICKET,
               message=answer().message + " I've raised request SR-10042 for you.")
    assert errors_of(a, ctx(tickets=[TICKET])) == []


def test_ticket_time_frame_in_policy_words_passes():
    a = answer(decision="raise_request", service_request=TICKET,
               message=answer().message + " Request SR-10042 will be handled within 2 working days.")
    assert errors_of(a, ctx(tickets=[TICKET])) == []


def test_ticket_time_frame_in_hours_fails():
    """Seen live: told sla_hours=48, the model wrote "48 hours"; the policy says 2 working days."""
    a = answer(decision="raise_request", service_request=TICKET,
               message=answer().message + " Request SR-10042 will be handled within 48 hours.")
    assert_fails(a, ctx(tickets=[TICKET]), "message states 48")


def test_ticket_with_wrong_sla_hours_fails():
    a = answer(decision="raise_request", service_request={**TICKET, "sla_hours": 24})
    assert_fails(a, ctx(tickets=[TICKET]), "has sla_hours 48, not 24")


def test_uncovered_question_must_be_routed():
    a = answer(decision="refuse", refusal_reason="not_in_corpus", claims=[],
               message="I don't have information about travel insurance.")
    assert_fails(a, ctx(), "raise a GENERAL service request")


# ---------------------------------------------------------------- other customers and sales
def test_other_customer_data_fails():
    assert_fails(answer(message="Priya Verma's balance is not something I can share."), ctx(), "another customer")


def test_own_name_is_fine():
    assert errors_of(answer(message="Priya Kapoor, " + answer().message)) == []


def test_sales_content_for_protected_customer_fails():
    a = answer(message="You could upgrade to a better card.", claims=[])
    assert_fails(a, ctx("CUST-2006", "Any offers for me?"), "sales content")


def test_sales_words_allowed_when_not_suppressed():
    a = answer(message=answer().message + " You could upgrade your card.")
    assert not any("sales content" in e for e in errors_of(a))


# ---------------------------------------------------------------- all errors at once
def test_all_errors_are_collected_for_one_repair():
    a = answer(message="Approved! Your score of 640 is great. Fee is 2,500.",
               claims=[cite("POL-OPS-012", "main", "Statement requests are almost always self-serve")])
    errs = errors_of(a)
    assert len(errs) >= 4  # untrusted citation, ungrounded number, score value, score wording...
