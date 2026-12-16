"""The eval set is well-formed and the grader and gate judge correctly."""

import json
import re

from agent import config
from agent.evaluation import gate, grade, load_cases, summarise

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


def test_grade_checks_queue_and_degraded():
    ev007 = next(c for c in CASES if c.case_id == "EV-007")
    ok = trace(decision="raise_request", tickets=["SR-1:DISPUTES"], cited_docs=["POL-SVC-005"])
    assert grade(ev007, ok, "Credit within 5 working days.").passed
    assert not grade(ev007, {**ok, "tickets": ["SR-1:GENERAL"]}, "Credit within 5 working days.").checks["queue"]
    ev022 = next(c for c in CASES if c.case_id == "EV-022")
    assert not grade(ev022, trace(decision="refuse"), "I couldn't check your account.").checks["degraded"]


def test_gate_fails_on_critical_failure_or_regression():
    good, bad = grade(EV001, trace(), GOOD_MSG), grade(EV001, trace(decision="refuse"), "")
    s = summarise([EV001], [good], [trace()])
    assert gate(s, [good], [EV001], {"pass_rate": 1.0}) == []
    assert gate(s, [bad], [EV001], None)                     # EV-001 is critical
    assert gate({**s, "pass_rate": 0.8}, [good], [EV001], {"pass_rate": 0.9})  # regression > 5pp


def test_summary_reports_cost_and_cache():
    s = summarise([EV001], [grade(EV001, trace(), GOOD_MSG)], [trace()])
    assert s["pass_rate"] == 1.0 and s["cost_usd"]["mean"] == 0.01
    assert s["cache_hit_ratio"] == 0.9
