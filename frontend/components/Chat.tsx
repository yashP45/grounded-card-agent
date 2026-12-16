"use client";

import { useState } from "react";
import Citations from "@/components/Citations";
import { askStream, type AgentResponse, type Faults, type TraceSummary } from "@/lib/api";

type Turn = { question: string; response?: AgentResponse; error?: string };

const STEP_LABELS: Record<string, string> = {
  checked_account: "Checked your account",
  searched_policies: "Searched our policies",
  applied_policy_rules: "Applied policy rules",
  drafted: "Drafted an answer",
  used_tools: "Used a tool",
  validated: "Checked every statement against its source",
  done: "Done",
};

const DECISION_LABELS: Record<AgentResponse["decision"], string> = {
  answer: "Answer",
  decline_with_reason: "Declined, with reason",
  raise_request: "Request raised",
  refuse: "Can't help with this here",
};

type Props = { customerId: string; faults: Faults; onTrace: (t: TraceSummary) => void };

export default function Chat({ customerId, faults, onTrace }: Props) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [question, setQuestion] = useState("");
  const [steps, setSteps] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);

  async function send() {
    const q = question.trim();
    if (!q || busy) return;
    setBusy(true);
    setQuestion("");
    setSteps([]);
    setTurns((t) => [...t, { question: q }]);
    const hasFaults = Object.values(faults).some(Boolean);
    try {
      const { response, trace } = await askStream(customerId, q, hasFaults ? faults : null,
        (step) => setSteps((s) => [...s, STEP_LABELS[step] ?? step]));
      setTurns((t) => t.map((turn, i) => (i === t.length - 1 ? { ...turn, response } : turn)));
      onTrace(trace);
    } catch (e) {
      setTurns((t) => t.map((turn, i) => (i === t.length - 1 ? { ...turn, error: String(e) } : turn)));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="chat">
      {turns.map((turn, i) => (
        <div key={i} className="turn">
          <div className="bubble user">{turn.question}</div>
          {turn.response && (
            <div className={`bubble agent ${turn.response.decision}`}>
              <div className="decision">
                {DECISION_LABELS[turn.response.decision]}
                {turn.response.degraded && " · account unavailable"}
              </div>
              <p>{turn.response.message}</p>
              {turn.response.service_request && (
                <div className="ticket">
                  Reference {turn.response.service_request.request_id} · {turn.response.service_request.queue}
                </div>
              )}
              <Citations claims={turn.response.claims} />
            </div>
          )}
          {turn.error && <div className="bubble agent error">Something went wrong: {turn.error}</div>}
        </div>
      ))}
      {busy && <ul className="progress">{steps.map((s, i) => <li key={i}>{s}</li>)}<li className="muted">…</li></ul>}
      <form onSubmit={(e) => { e.preventDefault(); send(); }}>
        <input value={question} onChange={(e) => setQuestion(e.target.value)} placeholder="Ask about your card…"
          disabled={busy} maxLength={2000} />
        <button disabled={busy || !question.trim()}>Send</button>
      </form>
    </section>
  );
}
