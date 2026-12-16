"use client";

import { useEffect, useState } from "react";
import Chat from "@/components/Chat";
import TracePanel from "@/components/TracePanel";
import { getCustomers, type Customer, type Faults, type TraceSummary } from "@/lib/api";

export default function Page() {
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [customerId, setCustomerId] = useState("CUST-2000");
  const [faults, setFaults] = useState<Faults>({});
  const [trace, setTrace] = useState<TraceSummary | null>(null);
  const [apiDown, setApiDown] = useState(false);

  useEffect(() => {
    getCustomers().then(setCustomers).catch(() => setApiDown(true));
  }, []);

  return (
    <main>
      <header>
        <h1>Card servicing assistant</h1>
        <label>
          Signed in as{" "}
          {/* Demo stand-in for a real login: switching customer starts a new conversation. */}
          <select value={customerId} onChange={(e) => { setCustomerId(e.target.value); setTrace(null); }}>
            {customers.map((c) => (
              <option key={c.customer_id} value={c.customer_id}>{c.customer_id} · {c.name} · {c.card_product}</option>
            ))}
          </select>
        </label>
      </header>
      {apiDown && <p className="error">Can't reach the API. Start it with: uvicorn api.main:app --app-dir src --port 8000</p>}
      <div className="layout">
        <Chat key={customerId} customerId={customerId} faults={faults} onTrace={setTrace} />
        <TracePanel trace={trace} customerId={customerId} faults={faults} setFaults={setFaults} />
      </div>
    </main>
  );
}
