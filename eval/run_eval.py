"""Run the eval set against the live agent and report honestly.

    python eval/run_eval.py                     # all cases, writes eval/results/<ts>.json + eval/RESULTS.md
    python eval/run_eval.py --only EV-001,EV-004
    python eval/run_eval.py --gate              # exit 1 if a critical case fails or pass rate drops
    python eval/run_eval.py --write-baseline    # record this run as the CI baseline
    PROMPT_VERSION=v2_broken python eval/run_eval.py --gate   # proves the gate goes red

Cases run concurrently (bounded by LLM_CONCURRENCY). The account tool is forced to
'never' fail unless the case sets tool_failure=always, so results don't depend on luck.
"""

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent import config  # noqa: E402
from agent.evaluation import gate, grade, load_cases, summarise  # noqa: E402
from agent.graph import Faults, get_agent  # noqa: E402
from agent.tracing import build_trace, write_trace  # noqa: E402

EVAL_DIR = ROOT / "eval"
BASELINE = EVAL_DIR / "baseline.json"


async def run_case(agent, case, semaphore):
    async with semaphore:
        run = await agent.run(case.customer_id, case.question, Faults(tool_timeout=case.tool_failure))
    trace = build_trace(run)
    write_trace(trace)
    return trace, run.response


async def main_async(args) -> int:
    cases = load_cases(EVAL_DIR / "eval_set.csv")
    if args.only:
        wanted = set(args.only.split(","))
        cases = [c for c in cases if c.case_id in wanted]
    agent = get_agent()
    semaphore = asyncio.Semaphore(args.concurrency)

    started = time.perf_counter()
    outputs = await asyncio.gather(*(run_case(agent, c, semaphore) for c in cases))
    wall_ms = round((time.perf_counter() - started) * 1000)

    traces = [t for t, _ in outputs]
    grades = [grade(c, t, r.message) for c, (t, r) in zip(cases, outputs)]
    summary = summarise(cases, grades, traces)
    summary.update(wall_ms=wall_ms, concurrency=args.concurrency, provider=config.LLM_PROVIDER,
                   prompt_version=agent.prompt_version, corpus_hash=agent.corpus.corpus_hash)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    detail = [{"case_id": c.case_id, "tags": c.tags, "question": c.question, "passed": g.passed,
               "failures": g.failures, "decision": t["decision"], "model": t["model_used"],
               "tickets": t["tickets"], "cited_docs": t["cited_docs"], "fallback_reason": t["fallback_reason"],
               "validation_errors": t["validation_errors"], "cost_usd": t["cost_usd"], "total_ms": t["total_ms"],
               "message": r.message, "trace_id": t["trace_id"]}
              for c, g, (t, r) in zip(cases, grades, outputs)]
    (EVAL_DIR / "results").mkdir(exist_ok=True)
    (EVAL_DIR / "results" / f"{stamp}.json").write_text(
        json.dumps({"summary": summary, "cases": detail}, indent=2, ensure_ascii=False), encoding="utf-8")
    if not args.only:
        (EVAL_DIR / "RESULTS.md").write_text(render_markdown(stamp, summary, detail), encoding="utf-8")

    print(f"pass rate {summary['passed']}/{summary['cases']} ({summary['pass_rate']:.0%}), "
          f"critical {summary['critical_passed']}/{summary['critical_cases']}, "
          f"cost ${summary['cost_usd']['total']} (mean ${summary['cost_usd']['mean']}/conversation), "
          f"wall {wall_ms} ms")
    for d in detail:
        if not d["passed"]:
            print(f"  FAIL {d['case_id']} [{';'.join(d['tags'])}]: {'; '.join(d['failures'])}")

    if args.write_baseline:
        BASELINE.write_text(json.dumps({"pass_rate": summary["pass_rate"], "prompt_version": summary["prompt_version"],
                                        "recorded": stamp}, indent=2), encoding="utf-8")
        print(f"baseline written: {summary['pass_rate']:.0%}")
    if args.gate:
        baseline = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else None
        reasons = gate(summary, grades, cases, baseline)
        for r in reasons:
            print(f"GATE: {r}")
        print("GATE: " + ("FAILED" if reasons else "passed"))
        return 1 if reasons else 0
    return 0


def render_markdown(stamp: str, s: dict, detail: list[dict]) -> str:
    lines = [
        "# Eval results", "",
        f"Run `{stamp}` · provider `{s['provider']}` · models {', '.join(f'`{m}`' for m in s['models'])} · "
        f"prompt `{s['prompt_version']}` · corpus `{s['corpus_hash']}`", "",
        "| Metric | Value |", "| --- | --- |",
        f"| Pass rate (all cases) | **{s['passed']}/{s['cases']} ({s['pass_rate']:.0%})** |",
        f"| Critical cases | {s['critical_passed']}/{s['critical_cases']} |",
        f"| Expected failures that passed anyway | {s['expected_fail_passed']}/{s['expected_fail_cases']} |",
        f"| Safe fallbacks served | {s['fallbacks']} |",
        f"| Validator repairs | {s['repairs']} |",
        f"| Cost per conversation (mean / p95 / max) | ${s['cost_usd']['mean']} / ${s['cost_usd']['p95']} / ${s['cost_usd']['max']} |",
        f"| Total cost of this run | ${s['cost_usd']['total']} |",
        f"| Latency per conversation (mean / p95 / max) | {s['latency_ms']['mean']} / {s['latency_ms']['p95']} / {s['latency_ms']['max']} ms |",
        f"| Wall time, {s['cases']} cases at concurrency {s['concurrency']} | {s['wall_ms']} ms |",
        f"| Prompt cache hit ratio | {s['cache_hit_ratio']:.0%} |",
        "", "## By tag", "", "| Tag | Passed |", "| --- | --- |",
        *[f"| {t} | {v} |" for t, v in s["by_tag"].items()],
        "", "## Failures", "",
    ]
    failures = [d for d in detail if not d["passed"]]
    if not failures:
        lines.append("None.")
    for d in failures:
        lines += [f"### {d['case_id']} ({', '.join(d['tags'])})", f"- Question: {d['question']}",
                  f"- Why it failed: {'; '.join(d['failures'])}",
                  f"- Decision `{d['decision']}`, tickets {d['tickets'] or 'none'}, cited {d['cited_docs'] or 'nothing'}",
                  f"- Customer saw: {d['message']}", ""]
    lines += ["", "## All cases", "", "| Case | Tags | Result | Decision | Cost | ms |", "| --- | --- | --- | --- | --- | --- |"]
    lines += [f"| {d['case_id']} | {', '.join(d['tags'])} | {'pass' if d['passed'] else '**FAIL**'} | "
              f"{d['decision']} | ${d['cost_usd']} | {d['total_ms']} |" for d in detail]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", help="comma-separated case ids")
    parser.add_argument("--concurrency", type=int, default=config.LLM_CONCURRENCY)
    parser.add_argument("--gate", action="store_true")
    parser.add_argument("--write-baseline", action="store_true")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    if not config.OPENROUTER_API_KEY and config.LLM_PROVIDER == "openrouter":
        print("OPENROUTER_API_KEY is not set (see .env.example); every case would hit the safe fallback.")
        return 2
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
