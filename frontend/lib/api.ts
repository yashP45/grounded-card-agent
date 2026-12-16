// Thin client for the FastAPI service. The browser never calls the model directly.
// X-Customer-Id stands in for the authenticated session (see src/api/main.py).

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type Citation = { source: string; ref: string; quote: string };
export type Claim = { text: string; citations: Citation[] };
export type AgentResponse = {
  decision: "answer" | "decline_with_reason" | "raise_request" | "refuse";
  message: string;
  claims: Claim[];
  reason_codes: string[];
  service_request: { request_id: string; queue: string; sla_hours: number } | null;
  refusal_reason: string | null;
  conflicts_noted: string[];
  degraded: boolean;
  trace_id: string;
  model_used: string;
  prompt_version: string;
  validation_errors: string[];
};
export type TraceSummary = {
  trace_id: string;
  decision: string;
  model_used: string;
  degraded: boolean;
  fallback_reason: string | null;
  injection_suspected: string[];
  validation_errors: string[];
  repairs: number;
  tickets: string[];
  cited_docs: string[];
  total_ms: number;
  llm_calls: number;
  tokens: { input: number; output: number; cache_read: number; cache_write: number };
  cost_usd: number;
  prompt_version: string;
  provider: string;
};
export type Span = { kind: string; name: string; ms: number; [key: string]: unknown };
export type Faults = { tool_timeout?: "always" | "never"; model_down?: "primary" | "all"; bad_answer?: boolean };
export type Customer = { customer_id: string; name: string; card_product: string };

export async function getCustomers(): Promise<Customer[]> {
  const r = await fetch(`${API_URL}/customers`);
  return r.json();
}

export async function getSpans(traceId: string, customerId: string): Promise<Span[]> {
  const r = await fetch(`${API_URL}/traces/${traceId}`, { headers: { "X-Customer-Id": customerId } });
  return r.ok ? (await r.json()).spans : [];
}

// POST + streamed response (EventSource can't send headers or a body), parsed as SSE.
export async function askStream(
  customerId: string,
  question: string,
  faults: Faults | null,
  onProgress: (step: string) => void,
): Promise<{ response: AgentResponse; trace: TraceSummary }> {
  const r = await fetch(`${API_URL}/ask/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Customer-Id": customerId },
    body: JSON.stringify(faults ? { question, faults } : { question }),
  });
  if (!r.ok || !r.body) throw new Error(`HTTP ${r.status}: ${await r.text()}`);

  const reader = r.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let end;
    while ((end = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      const event = block.match(/^event: (.*)$/m)?.[1];
      const data = JSON.parse(block.match(/^data: (.*)$/m)?.[1] ?? "{}");
      if (event === "progress") onProgress(data.step);
      if (event === "final") return data;
      if (event === "error") throw new Error(data.message);
    }
  }
  throw new Error("stream ended without a final answer");
}
