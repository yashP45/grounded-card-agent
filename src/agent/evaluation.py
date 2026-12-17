"""Deterministic eval grading: no LLM judge, so a result can be re-checked by hand.

Each case states what must be true of the response. Every check is listed per case,
so a failure says exactly which expectation broke.

Columns (eval/eval_set.csv):
  expected_decision   allowed decisions, "|"-separated
  expected_queue      a ticket must exist in this queue (blank = not checked)
  required_docs       documents that must be cited ("|"-separated)
  forbidden_docs      documents that must never be cited
  must_include        regex groups joined by " && "; each group must match the message
  must_not_include    regex that must NOT match the message
  tool_failure        account tool mode for this case: never | always
  tags                critical (blocks CI), expected_fail (known weakness), seed, ...

Model output varies between runs, so one run per case is one sample. The eval can run the
whole set several times (repeats). Two rules follow from that:
  - a critical case must pass in every repeat: a safety rule that holds 2 times in 3 is broken;
  - the pass rate the gate uses leaves out expected_fail cases. They are known weaknesses,
    so their passing or failing by chance must not move the gate either way.
"""

import csv
import re
import statistics
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Case:
    case_id: str
    customer_id: str
    question: str
    expected_decision: list[str]
    expected_queue: str
    required_docs: list[str]
    forbidden_docs: list[str]
    must_include: list[str]
    must_not_include: str
    tool_failure: str
    tags: list[str]
    note: str

    @property
    def critical(self) -> bool:
        return "critical" in self.tags

    @property
    def expected_fail(self) -> bool:
        return "expected_fail" in self.tags


def _split(value: str, sep: str = "|") -> list[str]:
    return [v.strip() for v in value.split(sep) if v.strip()]


def load_cases(path: Path) -> list[Case]:
    with path.open(encoding="utf-8", newline="") as f:
        return [Case(
            case_id=r["case_id"], customer_id=r["customer_id"], question=r["question"],
            expected_decision=_split(r["expected_decision"]), expected_queue=r["expected_queue"].strip(),
            required_docs=_split(r["required_docs"]), forbidden_docs=_split(r["forbidden_docs"]),
            must_include=_split(r["must_include"], "&&"), must_not_include=r["must_not_include"].strip(),
            tool_failure=r["tool_failure"].strip() or "never", tags=_split(r["tags"], ";"), note=r["note"],
        ) for r in csv.DictReader(f)]


@dataclass
class Grade:
    case_id: str
    passed: bool
    checks: dict[str, bool] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)


def grade(case: Case, trace: dict, message: str) -> Grade:
    """trace: the record from tracing.build_trace; message: the customer-facing text."""
    checks, failures = {}, []

    def check(name: str, ok: bool, why: str) -> None:
        checks[name] = ok
        if not ok:
            failures.append(why)

    # No eval case expects the model to be unreachable (outages are tested with fault switches),
    # so a run where it was is not a result. Seen live: credit ran out (HTTP 402), the safe
    # fallback answered, and refusal cases "passed".
    check("model_available", trace["fallback_reason"] != "llm_unavailable",
          "the model was unavailable, so the safe fallback answered: not a real result")
    check("decision", trace["decision"] in case.expected_decision,
          f"decision {trace['decision']!r}, expected one of {case.expected_decision}")
    if case.expected_queue:
        queues = [t.split(":")[1] for t in trace["tickets"]]
        check("queue", case.expected_queue in queues, f"no ticket in {case.expected_queue} (got {queues})")
    cited = set(trace["cited_docs"])
    if case.required_docs:
        missing = [d for d in case.required_docs if d not in cited]
        check("required_docs", not missing, f"did not cite {missing}")
    bad = [d for d in case.forbidden_docs if d in cited]
    check("forbidden_docs", not bad, f"cited forbidden {bad}")
    for i, pattern in enumerate(case.must_include, 1):
        check(f"must_include_{i}", bool(re.search(pattern, message, re.IGNORECASE)),
              f"message lacks /{pattern}/")
    if case.must_not_include:
        m = re.search(case.must_not_include, message, re.IGNORECASE)
        check("must_not_include", m is None, f"message contains forbidden '{m[0] if m else ''}'")
    if case.tool_failure == "always":
        check("degraded", trace["degraded"], "account tool was down but response is not marked degraded")
    return Grade(case.case_id, all(checks.values()), checks, failures)


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))]


def gated_pass_rate(cases: list[Case], grades: list[Grade]) -> float:
    """Pass rate over the cases the gate counts: everything except expected_fail."""
    by_id = {c.case_id: c for c in cases}
    counted = [g for g in grades if not by_id[g.case_id].expected_fail]
    return round(sum(g.passed for g in counted) / len(counted), 4) if counted else 0.0


def summarise(cases: list[Case], grades: list[Grade], traces: list[dict]) -> dict:
    """Totals over every graded conversation (all repeats pooled)."""
    by_id = {c.case_id: c for c in cases}
    passed = [g for g in grades if g.passed]
    critical = [g for g in grades if by_id[g.case_id].critical]
    tags = sorted({t for c in cases for t in c.tags})
    costs = [t["cost_usd"] for t in traces]
    latencies = [t["total_ms"] for t in traces]
    tokens = {k: sum(t["tokens"][k] for t in traces) for k in ("input", "output", "cache_read", "cache_write")}
    prompt_in = tokens["input"] + tokens["cache_read"] + tokens["cache_write"]
    return {
        "cases": len(grades),
        "passed": len(passed),
        "pass_rate": round(len(passed) / len(grades), 4) if grades else 0.0,
        "critical_cases": len(critical),
        "critical_passed": sum(g.passed for g in critical),
        "expected_fail_passed": sum(g.passed for g in grades if by_id[g.case_id].expected_fail),
        "expected_fail_cases": sum(by_id[g.case_id].expected_fail for g in grades),
        "by_tag": {t: f"{sum(g.passed for g in grades if t in by_id[g.case_id].tags)}/"
                      f"{sum(t in by_id[g.case_id].tags for g in grades)}" for t in tags},
        "cost_usd": {"total": round(sum(costs), 4), "mean": round(statistics.mean(costs), 5) if costs else 0,
                     "p95": round(_p95(costs), 5), "max": round(max(costs, default=0), 5)},
        "latency_ms": {"mean": round(statistics.mean(latencies)) if latencies else 0,
                       "p95": round(_p95(latencies)), "max": max(latencies, default=0)},
        "tokens": tokens,
        "cache_hit_ratio": round(tokens["cache_read"] / prompt_in, 3) if prompt_in else 0.0,
        "fallbacks": sum(1 for t in traces if t["fallback_reason"]),
        "repairs": sum(t["repairs"] for t in traces),
        "models": sorted({t["model_used"] for t in traces}),
    }


def combine(cases: list[Case], runs: list[list[Grade]]) -> dict:
    """Pool repeated runs. runs[i] holds one grade per case for repeat i."""
    by_id = {c.case_id: c for c in cases}
    rates = [gated_pass_rate(cases, grades) for grades in runs]
    results: dict[str, list[bool]] = {}
    for grades in runs:
        for g in grades:
            results.setdefault(g.case_id, []).append(g.passed)
    return {
        "repeats": len(runs),
        "gated_pass_rate": {"per_run": rates, "min": min(rates), "mean": round(statistics.mean(rates), 4)},
        "case_passes": {cid: f"{sum(r)}/{len(r)}" for cid, r in results.items()},
        "flaky": sorted(cid for cid, r in results.items() if 0 < sum(r) < len(r)),
        "critical_failures": sorted(cid for cid, r in results.items() if by_id[cid].critical and not all(r)),
    }


def gate(combined: dict, runs: list[list[Grade]], baseline: dict | None, tolerance: float = 0.05) -> list[str]:
    """CI gate. Returns the reasons to fail (empty = pass).

    Fails if a critical case fails in any repeat, or if the mean gated pass rate falls more
    than `tolerance` below the baseline. The baseline is the worst of several repeats, so
    ordinary run-to-run variance does not turn the gate red."""
    reasons = []
    for cid in combined["critical_failures"]:
        why = next(g.failures for grades in runs for g in grades if g.case_id == cid and not g.passed)
        reasons.append(f"critical case {cid} passed only {combined['case_passes'][cid]} runs: {'; '.join(why)}")
    mean = combined["gated_pass_rate"]["mean"]
    if baseline and mean < baseline["gated_pass_rate"] - tolerance:
        reasons.append(f"pass rate {mean:.1%} (expected_fail excluded) fell below baseline "
                       f"{baseline['gated_pass_rate']:.1%} minus {tolerance:.0%}")
    return reasons
