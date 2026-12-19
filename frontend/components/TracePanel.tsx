"use client";

import { useEffect, useState } from "react";
import { getSpans, type Faults, type Span, type TraceSummary } from "@/lib/api";

type Props = {
  trace: TraceSummary | null;
  customerId: string;
  faults: Faults;
  setFaults: (f: Faults) => void;
};

type Ticket = { request_id: string; queue: string; time_frame: string; summary: string; by: string; reused?: boolean };

// Tickets as the team receives them: from the ticket tool's spans, or raised by the safe fallback itself.
function ticketsFrom(spans: Span[]): Ticket[] {
  const out: Ticket[] = [];
  for (const s of spans) {
    if (s.kind === "tool" && s.ticket) out.push({ ...(s.ticket as Omit<Ticket, "by">), by: "model" });
    else if (s.name === "safe_fallback" && s.queue) {
      out.push({ request_id: String(s.ticket), queue: String(s.queue), time_frame: String(s.time_frame),
        summary: String(s.summary), by: "safe fallback" });
    }
  }
  return out;
}

// For the demo audience, not the customer: what happened inside the last request,
// and switches that make each failure happen on demand (API must run with DEMO_MODE=true).
export default function TracePanel({ trace, customerId, faults, setFaults }: Props) {
  const [spans, setSpans] = useState<Span[]>([]);

  useEffect(() => {
    if (trace) getSpans(trace.trace_id, customerId).then(setSpans);
  }, [trace, customerId]);

  const active = Object.values(faults).some(Boolean);
  const tickets = ticketsFrom(spans);

  return (
    <aside className="trace card">
      <h2>Fault switches {active && <span className="pill-warn">on</span>}</h2>
      <div className={`switches${active ? " active" : ""}`}>
      <label>
        <input type="checkbox" checked={faults.tool_timeout === "always"}
          onChange={(e) => setFaults({ ...faults, tool_timeout: e.target.checked ? "always" : undefined })} />
        Account tool times out
      </label>
      <label>
        Model outage{" "}
        <select value={faults.model_down ?? ""}
          onChange={(e) => setFaults({ ...faults, model_down: (e.target.value || undefined) as Faults["model_down"] })}>
          <option value="">none</option>
          <option value="primary">primary down</option>
          <option value="all">all down</option>
        </select>
      </label>
      <label>
        <input type="checkbox" checked={!!faults.bad_answer}
          onChange={(e) => setFaults({ ...faults, bad_answer: e.target.checked || undefined })} />
        Fabricated first answer
      </label>
      </div>

      <h2>Last request</h2>
      {!trace ? <p className="muted">Ask something to see its trace.</p> : (
        <>
          <table>
            <tbody>
              <tr><td>Decision</td><td>{trace.decision}</td></tr>
              <tr><td>Model</td><td>{trace.model_used}</td></tr>
              <tr><td>Latency</td><td>{trace.total_ms} ms</td></tr>
              <tr><td>LLM calls</td><td>{trace.llm_calls}</td></tr>
              <tr><td>Tokens in / out</td><td>{trace.tokens.input} / {trace.tokens.output}</td></tr>
              <tr><td>Cache read / write</td><td>{trace.tokens.cache_read} / {trace.tokens.cache_write}</td></tr>
              <tr><td>Cost</td><td>${trace.cost_usd.toFixed(5)}</td></tr>
              <tr><td>Prompt</td><td>{trace.prompt_version}</td></tr>
              {trace.fallback_reason && <tr className="warn"><td>Fallback</td><td>{trace.fallback_reason}</td></tr>}
              {trace.degraded && <tr className="warn"><td>Degraded</td><td>account unavailable</td></tr>}
              {trace.injection_suspected.length > 0 && <tr className="warn"><td>Injection?</td><td>{trace.injection_suspected.join(", ")}</td></tr>}
            </tbody>
          </table>
          {tickets.length > 0 && (
            <>
              <h3>Tickets raised</h3>
              <ul className="tickets">
                {tickets.map((t, i) => (
                  <li key={i}>
                    <div><b>{t.request_id}</b> · {t.queue} · {t.time_frame}</div>
                    <div className="ticket-summary">“{t.summary}”</div>
                    <div className="muted">
                      {t.reused ? "Repeat call: the first ticket was reused, no new one created" : `Raised by the ${t.by}; customer id from the session`}
                    </div>
                  </li>
                ))}
              </ul>
            </>
          )}
          {trace.validation_errors.length > 0 && (
            <>
              <h3>Validator rejected</h3>
              <ul className="errors">{trace.validation_errors.map((e, i) => <li key={i}>{e}</li>)}</ul>
            </>
          )}
          <h3>Spans</h3>
          <ul className="spans">
            {spans.map((s, i) => (
              <li key={i}><span className="kind">{s.kind}</span> {s.name} <span className="muted">{s.ms} ms</span></li>
            ))}
          </ul>
        </>
      )}
    </aside>
  );
}
