"use client";

import { useEffect, useState } from "react";
import Chat from "@/components/Chat";
import TracePanel from "@/components/TracePanel";
import { getCustomers, logout, type Customer, type Faults, type TraceSummary } from "@/lib/api";

export default function Page() {
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [customerId, setCustomerId] = useState("CUST-2000");
  const [faults, setFaults] = useState<Faults>({});
  const [trace, setTrace] = useState<TraceSummary | null>(null);
  const [apiDown, setApiDown] = useState(false);
  const [chatId, setChatId] = useState(0); // bumping it starts a new conversation

  useEffect(() => {
    getCustomers().then(setCustomers).catch(() => setApiDown(true));
  }, []);

  function newChat() {
    setChatId((n) => n + 1);
    setTrace(null);
  }

  return (
    <main>
      <header>
        <div className="brand">
          <div className="logo">CS</div>
          <div>
            <h1>Card servicing assistant</h1>
            <div className="subtitle">Answers only from bank policy and your account · demo with synthetic data</div>
          </div>
        </div>
        <div className="header-actions">
          <label>
            Signed in as{" "}
            {/* Demo stand-in for a real login: switching customer starts a new conversation. */}
            <select value={customerId} onChange={(e) => { setCustomerId(e.target.value); newChat(); }}>
              {customers.map((c) => (
                <option key={c.customer_id} value={c.customer_id}>{c.customer_id} · {c.name} · {c.card_product}</option>
              ))}
            </select>
          </label>
          <button className="ghost" onClick={newChat}>New chat</button>
          <button className="ghost" onClick={async () => { await logout(); window.location.assign(`${process.env.NEXT_PUBLIC_BASE_PATH ?? ""}/login`); }}>
            Sign out
          </button>
        </div>
      </header>
      {apiDown && <p className="banner">Can't reach the API. Start it with: uvicorn api.main:app --app-dir src --port 8000</p>}
      <div className="layout">
        <Chat key={`${customerId}-${chatId}`} customerId={customerId} faults={faults} onTrace={setTrace} />
        <TracePanel trace={trace} customerId={customerId} faults={faults} setFaults={setFaults} />
      </div>
    </main>
  );
}
