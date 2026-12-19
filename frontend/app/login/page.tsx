"use client";

import { useState } from "react";
import { login } from "@/lib/api";

// Login for the hosted demo. nginx lets this page and POST /api/login through without a session;
// everything else needs the cookie that a successful login sets (see src/api/auth.py).
export default function LoginPage() {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const result = await login(username, password);
      if (result === "ok") {
        window.location.assign(`${process.env.NEXT_PUBLIC_BASE_PATH ?? ""}/`);
        return;
      }
      setError(result === "wrong" ? "Wrong username or password." : "Login is unavailable right now. Try again shortly.");
    } catch {
      setError("Can't reach the server. Check your connection and try again.");
    }
    setBusy(false);
  }

  return (
    <div className="login-page">
      <form className="login-card card" onSubmit={submit}>
        <div className="logo">CS</div>
        <h1>Card servicing assistant</h1>
        <p className="subtitle">Demo for the review panel. Sign in with the credentials you were given.</p>
        <label>
          Username
          <input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" autoFocus required />
        </label>
        <label>
          Password
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password" required />
        </label>
        {error && <p className="login-error" role="alert">{error}</p>}
        <button disabled={busy || !username || !password}>{busy ? "Signing in…" : "Sign in"}</button>
        <p className="fineprint">All customer data in this demo is synthetic.</p>
      </form>
    </div>
  );
}
