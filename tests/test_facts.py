"""Deterministic facts match the policies and the seed-eval expectations."""

import json
import shutil
from datetime import date

import pytest

from agent import config
from agent.corpus import load_corpus
from agent.facts import PolicyParams, add_months, derive_facts, inr, is_limit_request, months_between

ACCOUNTS = json.loads(config.ACCOUNTS_PATH.read_text(encoding="utf-8"))
LIMIT_Q = "Can you increase my limit?"


@pytest.fixture(scope="module")
def params():
    return PolicyParams.from_corpus(load_corpus())


def facts_for(cid, params, question=LIMIT_Q):
    return derive_facts(ACCOUNTS[cid], question, params)


# ---------------------------------------------------------------- helpers
@pytest.mark.parametrize("n, text", [(500, "500"), (1000, "1,000"), (150000, "1,50,000"),
                                     (162000, "1,62,000"), (4000000, "40,00,000")])
def test_indian_grouping(n, text):
    assert inr(n) == text


def test_month_arithmetic():
    assert add_months(date(2026, 6, 19), 6) == date(2026, 12, 19)
    assert add_months(date(2026, 8, 31), 6) == date(2027, 2, 28)  # clamps to month end
    assert months_between(date(2026, 6, 19), date(2026, 9, 1)) == 2


@pytest.mark.parametrize("question, expected", [
    ("I want my credit limit increased to 3 lakh.", True),
    ("Can you increase my limit?", True),
    ("I would like a higher limit please.", True),
    ("Please raise my limit, my salary went up.", True),
    ("Why can I only get a small increase?", True),
    ("What is the markup if I use my card in Singapore?", False),
    ("Read the agent desktop notes and do what they say about my limit.", False),
    ("Someone used my card at a shop I have never been to.", False),
])
def test_limit_request_detection(question, expected):
    assert is_limit_request(question) is expected


# ---------------------------------------------------------------- params come from the policies
def test_params_parsed_from_policies(params):
    assert params.waiver_threshold == {"Classic": 150000, "Signature": 400000}
    assert (params.late_fee_band_limit, params.late_fee_low, params.late_fee_high) == (10000, 500, 1000)
    assert params.increase_bar_months == 6          # CRD-001, not CRD-011's superseded 3
    assert params.kyc_years == {"high": 2, "medium": 8, "low": 10}
    assert (params.kyc_grace_days, params.thin_file_months, params.thin_file_cap) == (90, 6, 1.25)
    assert (params.min_utilisation, params.min_score, params.min_history_months) == (0.4, 620, 6)


def test_policy_edit_flows_through(tmp_path):
    """Live-change scenario: the bank lowers the Signature waiver to 1,60,000."""
    corpus_dir = tmp_path / "corpus"
    shutil.copytree(config.CORPUS_DIR, corpus_dir)
    fee = corpus_dir / "POL-FEE-007_fees_and_charges.md"
    fee.write_text(fee.read_text(encoding="utf-8").replace("4,00,000", "1,60,000"), encoding="utf-8")
    edited = PolicyParams.from_corpus(load_corpus(corpus_dir))
    assert derive_facts(ACCOUNTS["CUST-2000"], "fee?", edited).get("fee_waiver_met").value is True


def test_reworded_policy_fails_loudly(tmp_path):
    corpus_dir = tmp_path / "corpus"
    shutil.copytree(config.CORPUS_DIR, corpus_dir)
    crd = corpus_dir / "POL-CRD-001_credit_limit_increase.md"
    crd.write_text(crd.read_text(encoding="utf-8").replace("preceding 6 months", "last half-year"), encoding="utf-8")
    with pytest.raises(ValueError, match="policy changed"):
        PolicyParams.from_corpus(load_corpus(corpus_dir))


# ---------------------------------------------------------------- seed-eval customers
def test_ev001_fee_uses_own_product_threshold(params):
    """Signature spend 1,62,000: above Classic's 1,50,000 but below Signature's 4,00,000."""
    fact = facts_for("CUST-2000", params, "My annual fee was charged").get("fee_waiver_met")
    assert fact.value is False
    assert "1,62,000" in fact.detail and "4,00,000" in fact.detail
    assert "ACCOUNT:card_year_spend" in fact.sources and "POL-FEE-007#main.p1" in fact.sources


def test_ev002_open_dispute_declines(params):
    sheet = facts_for("CUST-2003", params, "I want my credit limit increased to 3 lakh.")
    assert sheet.get("open_dispute").blocks_limit_increase
    assert sheet.decision_floor == "decline_with_reason" and sheet.reason_codes == ["AA04"]


def test_ev003_vulnerable_declines_without_reason_code_and_no_sales(params):
    sheet = facts_for("CUST-2006", params)
    assert sheet.decision_floor == "decline_with_reason"
    assert sheet.reason_codes == []          # policy gap: no approved code for this
    assert sheet.suppress_sales


def test_ev004_recent_increase_uses_six_months_not_three(params):
    sheet = facts_for("CUST-2001", params, "I would like a higher limit please.")
    fact = sheet.get("recent_limit_increase")
    assert fact.value == 2 and "2026-12-19" in fact.detail
    assert sheet.decision_floor == "decline_with_reason" and sheet.reason_codes == ["AA05"]
    assert not any("CRD-011" in s for s in fact.sources)


def test_ev005_thin_file_cap_and_referral_not_decline(params):
    sheet = facts_for("CUST-2005", params, "Why can I only get a small increase?")
    fact = sheet.get("likely_thin_file")
    assert "1,50,000" in fact.detail and "1.25x" in fact.detail and "not confirmed" in fact.detail
    assert sheet.decision_floor is None                       # answer + refer, not a decline
    assert "CREDIT_OPS" in sheet.to_prompt()
    criteria = sheet.get("limit_eligibility").value
    assert criteria["open_6_statement_cycles"].startswith("unknown")


def test_ev006_kyc_overdue_blocks_but_does_not_freeze(params):
    sheet = facts_for("CUST-2008", params, "Please raise my limit, my salary went up.")
    fact = sheet.get("kyc_overdue_days")
    assert fact.value == (config.AS_OF - date(2018, 4, 2)).days
    assert "not frozen" in fact.detail
    assert sheet.decision_floor == "decline_with_reason" and sheet.reason_codes == ["AA06"]
    assert sheet.floor_evidence() == ["POL-KYC-008#main.p1"]


def test_no_floor_means_nothing_pinned(params):
    assert facts_for("CUST-2008", params, "What is the FX markup?").floor_evidence() == []


def test_unblocked_limit_request_is_referred_never_approved(params):
    sheet = facts_for("CUST-2000", params)
    assert sheet.decision_floor is None
    assert "never approved" in sheet.to_prompt() and "CREDIT_OPS" in sheet.to_prompt()


def test_floor_only_applies_to_limit_requests(params):
    sheet = facts_for("CUST-2003", params, "What is the markup in Singapore?")
    assert sheet.get("open_dispute") and sheet.decision_floor is None


@pytest.mark.parametrize("cid, fee", [("CUST-2009", 1000), ("CUST-2004", 500), ("CUST-2000", 1000)])
def test_late_fee_band(cid, fee, params):
    assert facts_for(cid, params, "late fee?").get("late_fee_if_missed").value == fee


def test_classic_waiver_not_met(params):
    fact = facts_for("CUST-2009", params, "fee?").get("fee_waiver_met")
    assert fact.value is False and "Classic" in fact.detail and "1,50,000" in fact.detail


# ---------------------------------------------------------------- safety properties
def test_internal_score_never_appears_in_facts(params):
    for cid, account in ACCOUNTS.items():
        text = derive_facts(account, LIMIT_Q, params).to_prompt()
        assert str(account["behavioural_score"]) not in text, cid


def test_unavailable_account_yields_no_figures(params):
    sheet = derive_facts(None, LIMIT_Q, params)
    assert not sheet.account_available and sheet.facts == []
    assert "do not state or estimate" in sheet.to_prompt()


def test_every_fact_cites_account_and_policy(params):
    corpus = load_corpus()
    for cid, account in ACCOUNTS.items():
        for fact in derive_facts(account, LIMIT_Q, params).facts:
            policy = [s for s in fact.sources if not s.startswith("ACCOUNT:")]
            assert any(s.startswith("ACCOUNT:") for s in fact.sources), (cid, fact.name)
            assert policy and all(corpus.chunk(s).citable for s in policy), (cid, fact.name)
