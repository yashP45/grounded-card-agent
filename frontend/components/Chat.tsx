"use client";

import { useEffect, useRef, useState } from "react";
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

// One-click starters for the demo: a plain answer, a policy decision, a ticket, a refusal.
const SUGGESTIONS = [
  "Why was my annual fee charged?",
  "Can I get a credit limit increase?",
  "My card was stolen yesterday",
  "What is the markup on international transactions?",
  "Does my card include travel insurance?",
];

type Props = { customerId: string; faults: Faults; onTrace: (t: TraceSummary) => void };

export default function Chat({ customerId, faults, onTrace }: Props) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [question, setQuestion] = useState("");
  const [steps, setSteps] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const scroller = useRef<HTMLDivElement>(null);
  const hasFaults = Object.values(faults).some(Boolean);

  // Keep the newest message in view.
  useEffect(() => {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [turns, steps, busy]);

  async function send(text: string) {
    const q = text.trim();
    if (!q || busy) return;
    setBusy(true);
    setQuestion("");
    setSteps([]);
    setTurns((t) => [...t, { question: q }]);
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
    <section className="chat card">
      <div className="messages" ref={scroller}>
        {turns.length === 0 && (
          <div className="empty">
            <h2>How can I help with your card?</h2>
            <p>Every answer cites the policy or account field it comes from. Open “Sources” under a reply to check them.</p>
            <div className="suggestions">
              {SUGGESTIONS.map((s) => <button key={s} onClick={() => send(s)}>{s}</button>)}
            </div>
          </div>
        )}
        {turns.map((turn, i) => (
          <div key={i} className="turn">
            <div className="bubble user">{turn.question}</div>
            {turn.response && (
              <div className="bubble agent">
                <span className={`badge ${turn.response.decision}`}>{DECISION_LABELS[turn.response.decision]}</span>
                {turn.response.degraded && <span className="badge degraded">account unavailable</span>}
                <p>{turn.response.message}</p>
                {turn.response.service_request && (
                  <div className="ticket">
                    Reference {turn.response.service_request.request_id} · {turn.response.service_request.queue}
                  </div>
                )}
                <Citations claims={turn.response.claims} />
              </div>
            )}
            {turn.error && (
              <div className="bubble agent">
                <span className="badge error">Error</span>
                <p>Something went wrong: {turn.error}</p>
              </div>
            )}
          </div>
        ))}
        {busy && (
          <ul className="progress">
            {steps.map((s, i) => <li key={i}>{s}</li>)}
            <li className="thinking"><span className="dots"><span /><span /><span /></span></li>
          </ul>
        )}
      </div>
      {hasFaults && <div className="fault-note">Fault switches are on: the next question will hit a simulated failure.</div>}
      <form className="composer" onSubmit={(e) => { e.preventDefault(); send(question); }}>
        <input value={question} onChange={(e) => setQuestion(e.target.value)} placeholder="Ask about your card…"
          disabled={busy} maxLength={2000} autoFocus />
        <button disabled={busy || !question.trim()}>{busy ? "…" : "Send"}</button>
      </form>
    </section>
  );
}
