"use client";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import AnimatedHeading from "@/components/AnimatedHeading";
import { MCP_ORIGIN } from "@/lib/connector";
import { getAccessToken, getSession, onSessionChange, type Session } from "@/lib/session";

type Payout = { id: string; amount_paise: number; status: string; created_at: string };
type Earnings = {
  held_paise: number; payable_paise: number; in_payout_paise: number; paid_paise: number; entries: number;
  hold_days: number; min_payout_paise: number; payouts_on: boolean;
  account: { kind: "bank_account" | "vpa"; label: string } | null;
  payouts: Payout[];
};

type ToolEarnings = {
  total_calls: number;
  earned_paise: number;
  by_tool: { registration_id: string; label: string; calls: number; earned_paise: number }[];
};

const link = { textDecoration: "underline" } as const;
const rupees = (paise: number) =>
  `₹${(paise / 100).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const when = (iso: string) => {
  const t = Date.parse(iso);
  return Number.isFinite(t) ? new Date(t).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" }) : "";
};
const PAYOUT_TEXT: Record<string, string> = {
  created: "Starting", queued: "Queued", pending: "On its way", processing: "On its way", processed: "Paid",
  reversed: "Returned by the bank", cancelled: "Cancelled", failed: "Failed, will retry", rejected: "Failed, will retry",
};

async function call(path: string, init?: RequestInit): Promise<{ ok: boolean; status: number; body: any }> {
  const token = await getAccessToken();
  const res = await fetch(`${MCP_ORIGIN}${path}`, {
    ...init,
    headers: { ...(init?.headers || {}), ...(token ? { Authorization: `Bearer ${token}` } : {}),
               ...(init?.body ? { "Content-Type": "application/json" } : {}) },
  });
  const body = await res.json().catch(() => null);
  return { ok: res.ok, status: res.status, body };
}

/**
 * What you earn from your Ways (/account/earnings), from GET /v1/creator/earnings (backend creator_earnings.py).
 *
 * Every used-up purchase of your Way earns you a share of what kell receives (the price minus GST and the payment fee). Your
 * is held for 7 days so a refund can come out first, then it is yours to be paid. Payouts go to your bank account or
 * UPI id once you are owed the minimum. Until payouts are switched on, this page shows the balance and says so: it
 * never offers a withdrawal that cannot happen.
 */
export default function EarningsPage() {
  const [session, setSession] = useState<Session | null | undefined>(undefined);
  const [data, setData] = useState<Earnings | null>(null);
  const [toolEarnings, setToolEarnings] = useState<ToolEarnings | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    getSession().then((s) => { if (live) setSession(s); });
    const off = onSessionChange((s) => { if (live) setSession(s); });
    return () => { live = false; off(); };
  }, []);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [r, tr] = await Promise.all([
        call("/v1/creator/earnings"),
        call("/v1/tools/earnings").catch(() => ({ ok: false, status: 0, body: null })),
      ]);
      if (r.ok) setData(r.body as Earnings);
      else setError(r.status === 401 ? "Your session has ended. Sign in again." : (r.body?.error?.message || r.body?.error || "Your earnings could not be loaded."));
      if (tr.ok && tr.body) setToolEarnings(tr.body as ToolEarnings);
    } catch { setError("Your earnings could not be loaded. Check your connection and try again."); }
  }, []);

  useEffect(() => { if (session) void load(); }, [session, load]);

  return (
    <>
      <section className="page-hero frame grid">
        <div className="marker caption" style={{ gridColumn: "1 / -1" }}><b>ACCOUNT</b></div>
        <h1 className="display"><AnimatedHeading>Your earnings</AnimatedHeading></h1>
        <p className="lead">What your Ways have earned, what is still held, and what has been paid to you.</p>
      </section>
      <section className="frame grid" style={{ paddingBottom: 120 }}>
        <div className="profile-wrap" style={{ gridColumn: "1 / span 12", display: "grid", gap: 28 }}>
          <div className="profile-card" aria-labelledby="earn-title">
            <h2 className="h3" id="earn-title">Balance</h2>
            {session === undefined && <p className="small dim" role="status">Checking your session…</p>}
            {session === null && <p className="small"><Link href="/sign-in?redirect=/account/earnings" style={link}>Sign in to see your earnings</Link>.</p>}
            {session && !data && !error && <p className="small dim" role="status">Looking up your earnings…</p>}
            {error && <p className="small" role="alert">{error} <button type="button" className="btn-line" onClick={() => void load()}><span>Try again</span></button></p>}
            {data && <Balance data={data} />}
          </div>
          {data && <AccountCard data={data} onSaved={load} />}
          {toolEarnings && toolEarnings.by_tool.length > 0 && (
            <div className="profile-card" aria-labelledby="tool-earn-title">
              <h2 className="h3" id="tool-earn-title">Tool call earnings (per-call)</h2>
              <p className="small dim" style={{ marginTop: 6 }}>
                Metered calls to your published <code>per_call</code> tools ({toolEarnings.total_calls} paid calls · {rupees(toolEarnings.earned_paise)} total).
              </p>
              <ul style={{ listStyle: "none", padding: 0, margin: "12px 0 0", display: "grid", gap: 8 }}>
                {toolEarnings.by_tool.map((t) => (
                  <li key={t.registration_id} style={{ display: "flex", justifyContent: "space-between", gap: 12, fontSize: 14 }}>
                    <span><b>{t.label}</b> <span className="small dim">({t.calls} calls)</span></span>
                    <span>{rupees(t.earned_paise)}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {data && data.payouts.length > 0 && <PayoutList payouts={data.payouts} />}
        </div>
      </section>
    </>
  );
}

function Balance({ data }: { data: Earnings }) {
  if (data.entries === 0) {
    return (
      <p className="small" style={{ marginTop: 10 }}>
        Nothing yet. When someone buys a run of a Way you published and it passes kell&rsquo;s quality review, you
        share of what kell receives for it appears here as runs complete. <Link href="/studio" style={link}>Open Creator Studio</Link>.
      </p>
    );
  }
  const rows: [string, number, string][] = [
    ["Held", data.held_paise, `Earned in the last ${data.hold_days} days. Held so a refund can come out first.`],
    ["Ready to pay", data.payable_paise, `Paid once it reaches ${rupees(data.min_payout_paise)}.`],
    ["Being paid", data.in_payout_paise, "In a payout on its way to you."],
    ["Paid to you", data.paid_paise, "Already in your account."],
  ];
  return (
    <div style={{ display: "grid", gap: 14, marginTop: 12 }}>
      <dl style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))", gap: 16, margin: 0 }}>
        {rows.map(([label, paise, hint]) => (
          <div key={label}>
            <dt className="caption dim">{label}</dt>
            <dd style={{ margin: "4px 0 2px", fontSize: 24 }}>{rupees(paise)}</dd>
            <dd className="small dim" style={{ margin: 0 }}>{hint}</dd>
          </div>
        ))}
      </dl>
      {!data.payouts_on && (
        <p className="small" role="status">
          Payouts aren&rsquo;t switched on yet. What you earn is recorded here and will be paid once they are.
        </p>
      )}
      <details className="small">
        <summary style={{ cursor: "pointer" }}>How earnings work</summary>
        <ul style={{ margin: "8px 0 0", paddingLeft: 18, display: "grid", gap: 4 }}>
          <li>You earn a share of what kell receives for each run of your Way, after GST and the payment fee.</li>
          <li>A run counts only once it passes kell&rsquo;s quality review. A run that fails it earns nothing.</li>
          <li>Each earning is held for {data.hold_days} days. If the user is refunded in that time, it is cancelled.</li>
          <li>A refund after you were paid is taken from your next payout.</li>
          <li>You are paid to your bank account or UPI id once you are owed {rupees(data.min_payout_paise)} or more.</li>
          <li>Buying your own Way earns nothing.</li>
        </ul>
      </details>
    </div>
  );
}

function AccountCard({ data, onSaved }: { data: Earnings; onSaved: () => void }) {
  const [kind, setKind] = useState<"vpa" | "bank_account">("vpa");
  const [name, setName] = useState("");
  const [vpa, setVpa] = useState("");
  const [ifsc, setIfsc] = useState("");
  const [acct, setAcct] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setMsg(null);
    try {
      const body = kind === "vpa" ? { name, vpa } : { name, ifsc, account_number: acct };
      const r = await call("/v1/creator/payout-account", { method: "POST", body: JSON.stringify(body) });
      if (r.ok) { setAcct(""); setVpa(""); setEditing(false); setMsg("Saved."); onSaved(); }
      else setMsg(r.body?.error?.message || r.body?.error || "That account could not be saved.");
    } catch { setMsg("That account could not be saved. Check your connection and try again."); }
    finally { setBusy(false); }
  }

  return (
    <div className="profile-card" aria-labelledby="acct-title">
      <h2 className="h3" id="acct-title">Where you are paid</h2>
      {data.account && !editing && (
        <p className="small" style={{ marginTop: 10 }}>
          {data.account.kind === "vpa" ? "UPI" : "Bank account"}: <b>{data.account.label}</b>{" "}
          {data.payouts_on && <button type="button" className="btn-line" onClick={() => setEditing(true)}><span>Change</span></button>}
        </p>
      )}
      {!data.payouts_on && !data.account && (
        <p className="small" style={{ marginTop: 10 }}>You can add your bank account or UPI id here once payouts are switched on.</p>
      )}
      {data.payouts_on && (!data.account || editing) && (
        <form className="cform" onSubmit={save} style={{ marginTop: 12 }}>
          <fieldset className="cfield">
            <legend>Pay me by</legend>
            <label><input type="radio" name="kind" checked={kind === "vpa"} onChange={() => setKind("vpa")} /> UPI</label>{" "}
            <label><input type="radio" name="kind" checked={kind === "bank_account"} onChange={() => setKind("bank_account")} /> Bank transfer</label>
          </fieldset>
          <div className="cfield"><label htmlFor="e-name">Account holder&rsquo;s name</label>
            <input id="e-name" type="text" autoComplete="name" maxLength={120} value={name} onChange={(e) => setName(e.target.value)} required /></div>
          {kind === "vpa" ? (
            <div className="cfield"><label htmlFor="e-vpa">UPI id</label>
              <input id="e-vpa" type="text" inputMode="email" placeholder="name@bank" value={vpa} onChange={(e) => setVpa(e.target.value.trim())} required /></div>
          ) : (
            <>
              <div className="cfield"><label htmlFor="e-ifsc">IFSC code</label>
                <input id="e-ifsc" type="text" maxLength={11} value={ifsc} onChange={(e) => setIfsc(e.target.value.toUpperCase().trim())} required /></div>
              <div className="cfield"><label htmlFor="e-acct">Account number</label>
                <input id="e-acct" type="text" inputMode="numeric" autoComplete="off" maxLength={18} value={acct} onChange={(e) => setAcct(e.target.value.replace(/\D/g, ""))} required /></div>
            </>
          )}
          <span className="hint small dim">Checked when you add it. kell keeps only the last four digits.</span>
          <div className="cluster" style={{ marginTop: 10 }}>
            <button type="submit" className="btn-ink" disabled={busy}><span>{busy ? "Saving…" : "Save"}</span></button>
            {editing && <button type="button" className="btn-line" onClick={() => setEditing(false)}><span>Cancel</span></button>}
          </div>
        </form>
      )}
      {msg && <p className="small" role="status" style={{ marginTop: 8 }}>{msg}</p>}
    </div>
  );
}

function PayoutList({ payouts }: { payouts: Payout[] }) {
  return (
    <div className="profile-card" aria-labelledby="payouts-title">
      <h2 className="h3" id="payouts-title">Payouts</h2>
      <div style={{ overflowX: "auto", marginTop: 10 }}>
        <table className="small" style={{ width: "100%", borderCollapse: "collapse" }}>
          <thead>
            <tr style={{ textAlign: "left", borderBottom: "1px solid var(--rule-strong)" }}>
              <th style={{ padding: "6px 8px 6px 0", fontWeight: 400 }}>When</th>
              <th style={{ padding: "6px 8px 6px 0", fontWeight: 400 }}>Status</th>
              <th style={{ padding: "6px 0", fontWeight: 400 }}>Amount</th>
            </tr>
          </thead>
          <tbody>
            {payouts.map((p) => (
              <tr key={p.id} style={{ borderBottom: "1px solid var(--rule)" }}>
                <td style={{ padding: "6px 8px 6px 0" }}>{when(p.created_at)}</td>
                <td style={{ padding: "6px 8px 6px 0" }}>{PAYOUT_TEXT[p.status] ?? p.status}</td>
                <td style={{ padding: "6px 0" }}>{rupees(p.amount_paise)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
