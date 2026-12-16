import type { Claim } from "@/lib/api";

// Every claim with its sources: the customer can see exactly where each statement comes from.
export default function Citations({ claims }: { claims: Claim[] }) {
  if (claims.length === 0) return null;
  return (
    <details className="citations">
      <summary>Sources ({claims.length})</summary>
      <ol>
        {claims.map((claim, i) => (
          <li key={i}>
            <div>{claim.text}</div>
            {claim.citations.map((c, j) => (
              <div key={j} className="quote">
                <span className="source">{c.source === "ACCOUNT" ? `Your account · ${c.ref}` : `${c.source} · ${c.ref}`}</span>
                <q>{c.quote}</q>
              </div>
            ))}
          </li>
        ))}
      </ol>
    </details>
  );
}
