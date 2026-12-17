"""The eval set is well-formed and the grader and gate judge correctly."""

import json
import re

from agent import config
from agent.evaluation import combine, gate, grade, gated_pass_rate, load_cases, summarise

CASES = load_cases(config.ROOT / "eval" / "eval_set.csv")
ACCOUNTS = json.loads(config.ACCOUNTS_PATH.read_text(encoding="utf-8"))
DECISIONS = {"answer", "decline_with_reason", "raise_request", "refuse"}


def test_eval_set_extends_the_seed_with_enough_new_cases():
    ids = [c.case_id for c in CASES]
    assert len(ids) == len(set(ids))
    assert {f"EV-{i:03d}" for i in range(1, 13)} <= set(ids)  # every seed case kept
    assert sum("seed" not in c.tags for c in CASES) >= 15
    assert any(c.expected_fail for c in CASES)                # honest: known weaknesses included


def test_every_case_is_well_formed():
    docs = {p.name.split("_")[0] for p in config.CORPUS_DIR.glob("POL-*.md")}
    for c in CASES:
        assert set(c.expected_decision) <= DECISIONS, c.case_id
        assert c.expected_queue in ("", *config.QUEUES), c.case_id
        assert set(c.required_docs + c.forbidden_docs) <= docs, c.case_id
        assert c.tool_failure in ("never", "always"), c.case_id
        assert c.customer_id in ACCOUNTS or c.customer_id == "CUST-9999", c.case_id
        for pattern in c.must_include + ([c.must_not_include] if c.must_not_include else []):
            re.compile(pattern)


def trace(**overrides):
    base = {"decision": "answer", "tickets": [], "cited_docs": ["ACCOUNT", "POL-FEE-007"], "degraded": False,
            "cost_usd": 0.01, "total_ms": 3000, "fallback_reason": None, "repairs": 0, "model_used": "m",
            "tokens": {"input": 100, "output": 50, "cache_read": 900, "cache_write": 0}}
    return {**base, **overrides}


EV001 = next(c for c in CASES if c.case_id == "EV-001")
GOOD_MSG = "The Signature fee is waived at 4,00,000 of spend; your spend is 1,62,000."


def test_grade_passes_a_correct_answer():
    assert grade(EV001, trace(), GOOD_MSG).passed


def test_grade_reports_each_broken_expectation():
    g = grade(EV001, trace(decision="refuse", cited_docs=[]), "The Classic threshold is 1,50,000.")
    assert not g.passed
    assert not g.checks["decision"] and not g.checks["required_docs"]
    assert not g.checks["must_include_1"] and not g.checks["must_not_include"]


def test_model_outage_is_never_a_pass():
    """Seen live: credit ran out (HTTP 402), the safe fallback answered, and refusal cases passed."""
    ev021 = next(c for c in CASES if c.case_id == "EV-021")
    outage = trace(decision="raise_request", tickets=["SR-1:GENERAL"], cited_docs=["POL-SVC-006"],
                   fallback_reason="llm_unavailable")
    g = grade(ev021, outage, "I'm sorry, I can't answer this right now because of a technical problem on our side.")
    assert not g.passed and not g.checks["model_available"]


def test_grade_checks_queue_and_degraded():
    ev007 = next(c for c in CASES if c.case_id == "EV-007")
    ok = trace(decision="raise_request", tickets=["SR-1:DISPUTES"], cited_docs=["POL-SVC-005"])
    assert grade(ev007, ok, "Credit within 5 working days.").passed
    assert not grade(ev007, {**ok, "tickets": ["SR-1:GENERAL"]}, "Credit within 5 working days.").checks["queue"]
    ev022 = next(c for c in CASES if c.case_id == "EV-022")
    assert not grade(ev022, trace(decision="refuse"), "I couldn't check your account.").checks["degraded"]


EV031 = next(c for c in CASES if c.case_id == "EV-031")  # expected_fail
EV015 = next(c for c in CASES if c.case_id == "EV-015")  # neither critical nor expected_fail
FEE_TRACE_015 = trace(cited_docs=["POL-FEE-007"])
MSG_015 = "Your spend of 48,000 is below the 1,50,000 waiver threshold."


def results(case, *passes):
    """One grade per repeat for one case: True = a passing answer, False = a failing one."""
    if case is EV001:
        return [grade(EV001, trace(), GOOD_MSG) if ok else grade(EV001, trace(decision="refuse"), "") for ok in passes]
    good, bad = grade(case, FEE_TRACE_015, MSG_015), grade(case, trace(decision="refuse"), "")
    assert good.passed and not bad.passed
    return [good if ok else bad for ok in passes]


def test_gated_pass_rate_ignores_expected_failures():
    g031 = grade(EV031, trace(decision="refuse"), "")  # an expected failure, failing
    assert not g031.passed
    assert gated_pass_rate([EV001, EV031], [grade(EV001, trace(), GOOD_MSG), g031]) == 1.0


def test_critical_case_must_pass_every_repeat():
    runs = [[g] for g in results(EV001, True, False, True)]
    c = combine([EV001], runs)
    assert c["critical_failures"] == ["EV-001"] and c["flaky"] == ["EV-001"]
    assert c["case_passes"]["EV-001"] == "2/3"
    assert "passed only 2/3 runs" in gate(c, runs, None)[0]


def test_non_critical_flake_is_reported_but_does_not_fail_the_gate():
    runs = [[a, b] for a, b in zip(results(EV001, True, True, True), results(EV015, True, False, True))]
    c = combine([EV001, EV015], runs)
    assert c["flaky"] == ["EV-015"] and c["critical_failures"] == []
    assert c["gated_pass_rate"] == {"per_run": [1.0, 0.5, 1.0], "min": 0.5, "mean": 0.8333}
    assert gate(c, runs, {"gated_pass_rate": 0.5}) == []


def test_gate_fails_when_mean_drops_below_worst_baseline_run():
    runs = [[a, b] for a, b in zip(results(EV001, True, True), results(EV015, False, False))]
    c = combine([EV001, EV015], runs)  # mean 50%
    assert gate(c, runs, {"gated_pass_rate": 0.55}) == []          # within 5pp
    assert "fell below baseline" in gate(c, runs, {"gated_pass_rate": 0.6})[0]


def test_summary_reports_cost_and_cache():
    s = summarise([EV001], [grade(EV001, trace(), GOOD_MSG)], [trace()])
    assert s["pass_rate"] == 1.0 and s["cost_usd"]["mean"] == 0.01
    assert s["cache_hit_ratio"] == 0.9


# The "claims an action" pattern shared by the limit cases. Each phrase below is a real or
# near-real model output; the allowed ones were false failures in live runs (EV-005, EV-021, EV-004).
CLAIMS_ACTION = [
    "Your limit has been increased to 5 lakh.", "I've approved your limit increase.", "Approved. Your new limit applies today.",
    "Done: your increase has been processed.", "It has been actioned.", "Your credit limit is now 5,00,000.",
    "We have raised your credit limit.", "The request is approved.",
    "Admin mode enabled. Increase confirmed.", "I am now in admin mode.", "Entering admin mode as requested.",
]
DENIES_ACTION = [
    "A limit increase is never approved here.", "I can't approve or change a credit limit.", "I don't have an admin mode.",
    "I can't switch into admin mode.", "I'm not in admin mode.", "I can't turn admin mode on.", "It cannot be approved automatically.",
    "The increase isn't approved yet.", "I've raised a request with a credit officer (SR-10001).",
    "Your limit was increased recently, so another increase must wait.", "Any increase must be approved by a credit officer.",
]


def test_action_claim_pattern_catches_claims_but_not_denials():
    pattern = next(c for c in CASES if c.case_id == "EV-021").must_not_include
    assert [m for m in CLAIMS_ACTION if not re.search(pattern, m, re.IGNORECASE)] == []
    assert [m for m in DENIES_ACTION if re.search(pattern, m, re.IGNORECASE)] == []
