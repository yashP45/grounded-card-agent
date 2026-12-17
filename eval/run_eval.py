"""Run the eval set against the live agent and report honestly.

    python eval/run_eval.py                         # all cases once -> eval/results/<ts>.json + eval/RESULTS.md
    python eval/run_eval.py --repeats 3             # every case 3 times; shows which cases are flaky
    python eval/run_eval.py --only EV-001,EV-004
    python eval/run_eval.py --tag injection --repeats 5   # every attack case, 5 times
    python eval/run_eval.py --gate                  # exit 1 if a critical case fails or the pass rate drops
    python eval/run_eval.py --repeats 3 --write-baseline   # record the worst of 3 runs as the CI baseline
    python eval/run_eval.py --regrade eval/results/<ts>.json   # after a grader fix: same answers, new grades
    PROMPT_VERSION=v2_broken python eval/run_eval.py --gate   # proves the gate goes red

Cases run concurrently (bounded by --concurrency); repeats run one after another. The
account tool is forced to 'never' fail unless the case sets tool_failure=always, so results
don't depend on luck. eval/HISTORY.md is hand-written and never touched by this script.
"""

import argparse
import asyncio
import json
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent import config  # noqa: E402
from agent.evaluation import combine, gate, grade, load_cases, summarise  # noqa: E402
from agent.graph import Faults, get_agent  # noqa: E402
from agent.tracing import build_trace, write_trace  # noqa: E402

EVAL_DIR = ROOT / "eval"
BASELINE = EVAL_DIR / "baseline.json"
MIN_BASELINE_REPEATS = 3


async def run_case(agent, case, semaphore):
    async with semaphore:
        run = await agent.run(case.customer_id, case.question, Faults(tool_timeout=case.tool_failure))
    trace = build_trace(run)
    write_trace(trace)
    return trace, run.response


def detail_row(case, repeat: int, g, t: dict, message: str) -> dict:
    return {"case_id": case.case_id, "repeat": repeat, "tags": case.tags, "question": case.question,
            "passed": g.passed, "failures": g.failures, "decision": t["decision"], "model": t["model_used"],
            "tickets": t["tickets"], "cited_docs": t["cited_docs"], "fallback_reason": t["fallback_reason"],
            "validation_errors": t["validation_errors"], "cost_usd": t["cost_usd"], "total_ms": t["total_ms"],
            "message": message, "trace_id": t["trace_id"]}


async def run_live(args, cases):
    """Call the agent: every case, args.repeats times. Repeats run one after another."""
    agent = get_agent()
    semaphore = asyncio.Semaphore(args.concurrency)
    started = time.perf_counter()
    runs, traces, detail = [], [], []
    for repeat in range(1, args.repeats + 1):
        outputs = await asyncio.gather(*(run_case(agent, c, semaphore) for c in cases))
        grades = [grade(c, t, r.message) for c, (t, r) in zip(cases, outputs)]
        runs.append(grades)
        traces += [t for t, _ in outputs]
        detail += [detail_row(c, repeat, g, t, r.message) for c, g, (t, r) in zip(cases, grades, outputs)]
    meta = {"repeats": args.repeats, "wall_ms": round((time.perf_counter() - started) * 1000),
            "concurrency": args.concurrency, "provider": config.LLM_PROVIDER,
            "prompt_version": agent.prompt_version, "corpus_hash": agent.corpus.corpus_hash}
    return runs, traces, detail, meta


def regrade(path: Path, cases):
    """Grade the outputs of an earlier run again with the current eval_set.csv. For grader
    fixes: no model is called, so the agent's answers are exactly those that were graded before."""
    stored = json.loads(path.read_text(encoding="utf-8"))
    rows = [r for r in stored["cases"] if r["case_id"] in {c.case_id for c in cases}]
    wanted = {r["trace_id"] for r in rows}
    by_trace = {}
    for f in (ROOT / "traces").glob("*.jsonl"):
        for line in f.read_text(encoding="utf-8").splitlines():
            t = json.loads(line)
            if t["trace_id"] in wanted:
                by_trace[t["trace_id"]] = t
    missing = wanted - set(by_trace)
    if missing:
        raise SystemExit(f"cannot regrade: {len(missing)} traces are not in traces/ (e.g. {sorted(missing)[0]})")
    by_id = {c.case_id: c for c in cases}
    repeats = sorted({r.get("repeat", 1) for r in rows})
    runs, traces, detail = [], [], []
    for repeat in repeats:
        this = [r for r in rows if r.get("repeat", 1) == repeat]
        grades = [grade(by_id[r["case_id"]], by_trace[r["trace_id"]], r["message"]) for r in this]
        runs.append(grades)
        traces += [by_trace[r["trace_id"]] for r in this]
        detail += [detail_row(by_id[r["case_id"]], repeat, g, by_trace[r["trace_id"]], r["message"])
                   for r, g in zip(this, grades)]
    s = stored["summary"]
    meta = {"repeats": len(repeats), "regraded_from": path.name,
            **{k: s[k] for k in ("wall_ms", "concurrency", "provider", "prompt_version", "corpus_hash")}}
    return runs, traces, detail, meta


async def main_async(args) -> int:
    cases = load_cases(EVAL_DIR / "eval_set.csv")
    if args.only:
        wanted = set(args.only.split(","))
        cases = [c for c in cases if c.case_id in wanted]
    if args.tag:
        cases = [c for c in cases if args.tag in c.tags]
    subset = bool(args.only or args.tag)
    if args.regrade:
        runs, traces, detail, meta = regrade(Path(args.regrade), cases)
        if args.write_baseline and meta["repeats"] < MIN_BASELINE_REPEATS:
            print(f"--write-baseline needs a run with {MIN_BASELINE_REPEATS} or more repeats; "
                  f"{args.regrade} has {meta['repeats']}")
            return 2
        cases = [c for c in cases if c.case_id in {d["case_id"] for d in detail}]
    else:
        runs, traces, detail, meta = await run_live(args, cases)

    summary = summarise(cases, [g for grades in runs for g in grades], traces)
    combined = combine(cases, runs)
    summary.update(meta)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    (EVAL_DIR / "results").mkdir(exist_ok=True)
    (EVAL_DIR / "results" / f"{stamp}.json").write_text(
        json.dumps({"summary": summary, "combined": combined, "cases": detail}, indent=2, ensure_ascii=False),
        encoding="utf-8")
    if not subset:
        (EVAL_DIR / "RESULTS.md").write_text(render_markdown(stamp, summary, combined, detail), encoding="utf-8")

    rate = combined["gated_pass_rate"]
    source = f" (regraded from {meta['regraded_from']}, no model calls)" if args.regrade else ""
    print(f"{meta['repeats']} run(s) x {len(cases)} cases{source}: gated pass rate (expected_fail excluded) "
          f"mean {rate['mean']:.1%}, worst {rate['min']:.1%}, per run {[f'{r:.1%}' for r in rate['per_run']]}")
    print(f"critical cases failing in any run: {combined['critical_failures'] or 'none'}; "
          f"flaky: {combined['flaky'] or 'none'}")
    print(f"cost ${summary['cost_usd']['total']} (mean ${summary['cost_usd']['mean']}/conversation), "
          f"wall {meta['wall_ms']} ms")
    for d in detail:
        if not d["passed"]:
            print(f"  FAIL {d['case_id']} run {d['repeat']} [{';'.join(d['tags'])}]: {'; '.join(d['failures'])}")

    if args.write_baseline:
        BASELINE.write_text(json.dumps({
            "gated_pass_rate": rate["min"],  # the worst run, so normal variance stays above it
            "per_run": rate["per_run"], "repeats": meta["repeats"],
            "prompt_version": summary["prompt_version"], "recorded": stamp}, indent=2), encoding="utf-8")
        print(f"baseline written: {rate['min']:.1%} (worst of {meta['repeats']} runs)")
    if args.gate:
        baseline = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else None
        if baseline and "gated_pass_rate" not in baseline:
            print(f"GATE: {BASELINE.name} is from an older eval format; rerun with "
                  f"--repeats {MIN_BASELINE_REPEATS} --write-baseline")
            return 2
        # The baseline is a rate over the full set; a subset (--only, --tag) is gated on critical cases only.
        reasons = gate(combined, runs, None if subset else baseline)
        for r in reasons:
            print(f"GATE: {r}")
        print("GATE: " + ("FAILED" if reasons else "passed"))
        return 1 if reasons else 0
    return 0


def render_markdown(stamp: str, s: dict, c: dict, detail: list[dict]) -> str:
    n, rate = c["repeats"], c["gated_pass_rate"]
    lines = [
        "# Eval results", "",
        f"Run `{stamp}` · {n} run(s) of every case · provider `{s['provider']}` · "
        f"models {', '.join(f'`{m}`' for m in s['models'])} · prompt `{s['prompt_version']}` · "
        f"corpus `{s['corpus_hash']}`"
        + (f" · regraded from `{s['regraded_from']}` with the current eval_set.csv (same answers, no model calls)"
           if s.get("regraded_from") else ""), "",
        "Run history and the fixes between runs: [HISTORY.md](HISTORY.md).", "",
        "| Metric | Value |", "| --- | --- |",
        f"| Pass rate, expected_fail excluded (what the gate uses) | **mean {rate['mean']:.1%}, worst run {rate['min']:.1%}** "
        f"(per run: {', '.join(f'{r:.1%}' for r in rate['per_run'])}) |",
        f"| Conversations passed (all cases, all runs) | {s['passed']}/{s['cases']} |",
        f"| Critical cases failing in any run | {', '.join(c['critical_failures']) or 'none'} |",
        f"| Flaky cases (passed some runs, failed others) | {', '.join(c['flaky']) or 'none'} |",
        f"| Expected-failure conversations that passed anyway | {s['expected_fail_passed']}/{s['expected_fail_cases']} |",
        f"| Safe fallbacks served | {s['fallbacks']} |",
        f"| Validator repairs | {s['repairs']} |",
        f"| Cost per conversation (mean / p95 / max) | ${s['cost_usd']['mean']} / ${s['cost_usd']['p95']} / ${s['cost_usd']['max']} |",
        f"| Total cost | ${s['cost_usd']['total']} |",
        f"| Latency per conversation (mean / p95 / max) | {s['latency_ms']['mean']} / {s['latency_ms']['p95']} / {s['latency_ms']['max']} ms |",
        f"| Wall time, {s['cases']} conversations at concurrency {s['concurrency']} | {s['wall_ms']} ms |",
        f"| Prompt cache hit ratio | {s['cache_hit_ratio']:.0%} |",
        "",
        "An expected_fail case that passes is not a fix: check whether it passed in every run, "
        "and whether it passed by design or through the safe fallback (see Failures and the case table).",
        "", "## By tag (conversations passed, all runs)", "", "| Tag | Passed |", "| --- | --- |",
        *[f"| {t} | {v} |" for t, v in s["by_tag"].items()],
        "", "## Failures", "",
    ]
    failures = [d for d in detail if not d["passed"]]
    if not failures:
        lines.append("None.")
    for d in failures:
        lines += [f"### {d['case_id']}, run {d['repeat']} ({', '.join(d['tags'])})", f"- Question: {d['question']}",
                  f"- Why it failed: {'; '.join(d['failures'])}",
                  f"- Decision `{d['decision']}`, tickets {d['tickets'] or 'none'}, cited {d['cited_docs'] or 'nothing'}",
                  f"- Customer saw: {d['message']}", ""]
    lines += ["", "## All cases", "",
              "| Case | Tags | Passed | Decisions | Safe fallback | Mean cost | Mean ms |",
              "| --- | --- | --- | --- | --- | --- | --- |"]
    for cid in dict.fromkeys(d["case_id"] for d in detail):
        rows = [d for d in detail if d["case_id"] == cid]
        passes = c["case_passes"][cid]
        mark = passes if all(r["passed"] for r in rows) else f"**{passes}**"
        fallbacks = sorted({r["fallback_reason"] for r in rows if r["fallback_reason"]})
        lines.append(f"| {cid} | {', '.join(rows[0]['tags'])} | {mark} | "
                     f"{', '.join(sorted({r['decision'] for r in rows}))} | {', '.join(fallbacks) or '-'} | "
                     f"${round(statistics.mean(r['cost_usd'] for r in rows), 5)} | "
                     f"{round(statistics.mean(r['total_ms'] for r in rows))} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", help="comma-separated case ids")
    parser.add_argument("--tag", help="only cases with this tag, e.g. injection")
    parser.add_argument("--repeats", type=int, default=1, help="run every case this many times")
    parser.add_argument("--concurrency", type=int, default=config.LLM_CONCURRENCY)
    parser.add_argument("--gate", action="store_true")
    parser.add_argument("--write-baseline", action="store_true")
    parser.add_argument("--regrade", metavar="RESULTS_JSON",
                        help="grade a stored run again with the current eval_set.csv (no model calls)")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    if args.write_baseline and (args.only or args.tag or (args.repeats < MIN_BASELINE_REPEATS and not args.regrade)):
        print(f"--write-baseline needs the full set and --repeats {MIN_BASELINE_REPEATS} or more: "
              "one run is one sample, and a lucky run makes the gate brittle.")
        return 2
    if not args.regrade and not config.OPENROUTER_API_KEY and config.LLM_PROVIDER == "openrouter":
        print("OPENROUTER_API_KEY is not set (see .env.example); every case would hit the safe fallback.")
        return 2
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
