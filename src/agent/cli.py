"""Command line entry point.

    python -m agent.cli ask CUST-2000 "My annual fee was charged, why?"
        --stream            print progress as each step finishes
        --trace             print the trace summary and every span
        --show-context      print exactly what the model was shown (and what was filtered out)
        --json              print the full structured response
        --fail-tools MODE   account tool: always | never | random
        --fail-model WHICH  simulate a model outage: primary | all
        --bad-answer        replace the first answer with a fabricated one (validator demo)
    python -m agent.cli customers
"""

import argparse
import asyncio
import json
import sys

from agent import config
from agent.graph import Faults, get_agent
from agent.tracing import build_trace, summary_line, write_trace


def print_response(response, as_json: bool) -> None:
    if as_json:
        print(response.model_dump_json(indent=2))
        return
    print(f"\n[{response.decision}] {response.message}\n")
    for i, claim in enumerate(response.claims, 1):
        print(f"  {i}. {claim.text}")
        for c in claim.citations:
            print(f"       - {c.source} {c.ref}: \"{c.quote}\"")
    if response.service_request:
        sr = response.service_request
        print(f"  service request: {sr.request_id} -> {sr.queue} (SLA {sr.sla_hours}h)")
    if response.reason_codes:
        print(f"  reason codes: {', '.join(response.reason_codes)}")
    if response.conflicts_noted:
        print(f"  conflicts noted: {'; '.join(response.conflicts_noted)}")
    if response.degraded:
        print("  (degraded: account unavailable)")


async def ask(args) -> int:
    agent = get_agent()
    faults = Faults(tool_timeout=args.fail_tools, model_down=args.fail_model, bad_answer=args.bad_answer)
    run = None
    async for kind, payload in agent.stream(args.customer_id, args.question, faults):
        if kind == "progress" and args.stream:
            print(f"  ... {payload}", file=sys.stderr)
        elif kind == "final":
            run = payload
    trace = build_trace(run)
    write_trace(trace)

    if args.show_context:
        print("=== what the model was shown ===")
        print(run.state.get("context", "(no model call)"))
        filtered = run.state["retrieval"].filtered
        print("=== filtered out before the model ===")
        for chunk_id, reasons in filtered or [("(none)", [])]:
            print(f"  {chunk_id}: {', '.join(reasons)}")
    print_response(run.response, args.json)
    if args.trace:
        print("\n" + summary_line(trace))
        for k in ("fallback_reason", "injection_suspected", "validation_errors", "tickets", "cited_docs"):
            if trace[k]:
                print(f"  {k}: {trace[k]}")
        for sp in trace["spans"]:
            extra = {k: v for k, v in sp.items() if k not in ("kind", "name", "start_s", "ms")}
            print(f"  [{sp['kind']:<10}] {sp['name']:<22} {sp['ms']:>6} ms  {json.dumps(extra, default=str)[:220]}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="agent.cli", description="Grounded card-servicing agent")
    sub = parser.add_subparsers(dest="command", required=True)
    a = sub.add_parser("ask", help="ask one question as a customer")
    a.add_argument("customer_id")
    a.add_argument("question")
    a.add_argument("--stream", action="store_true")
    a.add_argument("--trace", action="store_true")
    a.add_argument("--show-context", action="store_true")
    a.add_argument("--json", action="store_true")
    a.add_argument("--fail-tools", choices=["always", "never", "random"])
    a.add_argument("--fail-model", choices=["primary", "all"])
    a.add_argument("--bad-answer", action="store_true")
    sub.add_parser("customers", help="list the synthetic customer ids")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # Windows consoles default to a legacy code page

    if args.command == "customers":
        accounts = json.loads(config.ACCOUNTS_PATH.read_text(encoding="utf-8"))
        for cid, rec in accounts.items():
            print(f"{cid}  {rec['card_product']:<10} {rec['name']}")
        return 0
    return asyncio.run(ask(args))


if __name__ == "__main__":
    sys.exit(main())
