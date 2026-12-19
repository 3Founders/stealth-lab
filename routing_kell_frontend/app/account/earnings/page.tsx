"use client";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useState, type CSSProperties } from "react";
import AnimatedHeading from "@/components/AnimatedHeading";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import { springVars } from "@/lib/chat/spring";
import { MCP_ORIGIN } from "@/lib/connector";
import { getAccessToken, getSession, onSessionChange, type Session } from "@/lib/session";
import "./earnings.css";

type Payout = { id: string; amount_paise: number; status: string; created_at: string };
type KindSummary = { paise: number; count: number };
type TaxStatus = {
  country_iso2: string;
  entity_type: string;
  legal_name: string;
  pan_last4: string | null;
  pan_verified: boolean;
  gstin: string | null;
  tds_regime: string;
  fy_label: string;
  fy_gross_paise: number;
  fy_tds_paise: number;
  fy_exempt_remaining_paise: number;
  effective_tds_bps: number;
  tds_reason: string;
};
type PublishedWay = {
  id: string;
  title: string;
  status: string;
  price_paise: number | null;
  earned_paise: number;
  paid_runs: number;
};
type Earnings = {
  held_paise: number;
  payable_paise: number;
  negative_debit_paise?: number;
  in_payout_paise: number;
  paid_paise: number;
  entries: number;
  by_kind?: Record<string, KindSummary>;
  published_ways?: PublishedWay[];
  published_ways_count?: number;
  hold_days: number;
  min_payout_paise: number;
  thresholds?: { credits_paise: number; upi_paise: number; bank_paise: number; intl_usd_cents: number };
  credit_bonus_bps?: number;
  payouts_on: boolean;
  tax_status?: TaxStatus | null;
  account: {
    kind: "bank_account" | "vpa";
    label: string;
    provider?: string;
    rail?: string;
    verification_status?: string;
    cooldown_until?: string | null;
  } | null;
  payouts: Payout[];
};
type LedgerRow = {
  id: string;
  purchase_id: string | null;
  kind: string;
  gross_paise: number;
  amount_paise: number;
  status: string;
  available_at: string | null;
  created_at: string | null;
};
type ToolEarnings = {
  total_calls: number;
  earned_paise: number;
  by_tool: { registration_id: string; label: string; calls: number; earned_paise: number }[];
};

const SOURCE_TABS: { key: string; label: string }[] = [
  { key: "all", label: "All" },
  { key: "sale", label: "Ways" },
  { key: "subway_usage", label: "Sub-Ways" },
  { key: "tool_usage", label: "Tools & Scripts" },
  { key: "model_usage", label: "Models" },
  { key: "harness_usage", label: "Harnesses & Agents" },
  { key: "verifier", label: "Verifications" },
  { key: "referral_bonus", label: "Referrals" },
];

const KIND_LABEL: Record<string, string> = {
  sale: "Way sale",
  subway_usage: "Sub-Way",
  tool_usage: "Tool call",
  model_usage: "Model host",
  harness_usage: "Harness / Agent",
  verifier: "Verification",
  reviewer: "Review",
  upstream: "Upstream license",
  referral_bonus: "Referral boost",
  ad_share: "Ad share",
  refund_debit: "Refund clawback",
  credit_conversion: "Converted to credits",
};

const link = { textDecoration: "underline" } as const;
const rupees = (paise: number) =>
  `₹${(paise / 100).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const when = (iso: string | null) => {
  if (!iso) return "";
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
    headers: {
      ...(init?.headers || {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(init?.body ? { "Content-Type": "application/json" } : {}),
    },
  });
  const body = await res.json().catch(() => null);
  return { ok: res.ok, status: res.status, body };
}

export default function EarningsPage() {
  const [session, setSession] = useState<Session | null | undefined>(undefined);
  const [data, setData] = useState<Earnings | null>(null);
  const [toolEarnings, setToolEarnings] = useState<ToolEarnings | null>(null);
  const [ledgerRows, setLedgerRows] = useState<LedgerRow[]>([]);
  const [activeTab, setActiveTab] = useState("all");
  const [error, setError] = useState<string | null>(null);
  // docs/ios_animation.md §2 & §4.2: inject real spring CSS vars and wire sliding pill highlight
  const springs = useMemo(() => springVars(), []);
  const highlight = useSlideHighlight();
  const slideTabs = highlight(".earn-tab", '[aria-selected="true"]');

  useEffect(() => {
    let live = true;
    getSession().then((s) => { if (live) setSession(s); });
    const off = onSessionChange((s) => { if (live) setSession(s); });
    return () => { live = false; off(); };
  }, []);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [r, tr, lr] = await Promise.all([
        call("/v1/creator/earnings"),
        call("/v1/tools/earnings").catch(() => ({ ok: false, status: 0, body: null })),
        call(`/v1/creator/earnings/ledger?kind=${encodeURIComponent(activeTab)}&limit=40`).catch(() => ({ ok: false, status: 0, body: null })),
      ]);
      if (r.ok) setData(r.body as Earnings);
      else setError(r.status === 401 ? "Your session has ended. Sign in again." : (r.body?.error?.message || r.body?.error || "Your earnings could not be loaded."));
      if (tr.ok && tr.body) setToolEarnings(tr.body as ToolEarnings);
      if (lr.ok && Array.isArray(lr.body?.entries)) setLedgerRows(lr.body.entries as LedgerRow[]);
    } catch {
      setError("Your earnings could not be loaded. Check your connection and try again.");
    }
  }, [activeTab]);

  useEffect(() => { if (session) void load(); }, [session, load]);

  return (
    <div className="earn-page" style={springs}>
      <section className="page-hero frame grid">
        <div className="marker caption" style={{ gridColumn: "1 / -1" }}><b>ACCOUNT</b></div>
        <h1 className="display"><AnimatedHeading>Your earnings</AnimatedHeading></h1>
        <p className="lead">Unified ledger across your Ways, Sub-Ways, Tools, Public Models, Harnesses, and Referrals.</p>
      </section>
      <section className="frame grid" style={{ paddingBottom: 120 }}>
        <div className="profile-wrap" style={{ gridColumn: "1 / span 12", display: "grid", gap: 24 }}>
          <div className="earn-card" style={{ "--e-i": 0 } as CSSProperties} aria-labelledby="earn-title">
            <h2 className="h3" id="earn-title">Balance &amp; instant liquidity</h2>
            {session === undefined && <p className="small dim" role="status">Checking your session…</p>}
            {session === null && <p className="small"><Link href="/sign-in?redirect=/account/earnings" style={link}>Sign in to see your earnings</Link>.</p>}
            {session && !data && !error && <p className="small dim" role="status">Looking up your earnings…</p>}
            {error && <p className="small" role="alert">{error} <button type="button" className="earn-btn-secondary" onClick={() => void load()}>Try again</button></p>}
            {data && <Balance data={data} onChanged={load} />}
          </div>

          {data && data.published_ways && data.published_ways.length > 0 && (
            <div className="earn-card" style={{ "--e-i": 1 } as CSSProperties} aria-labelledby="ways-title">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
                <h2 className="h3" id="ways-title" style={{ margin: 0 }}>Your published Ways ({data.published_ways.length})</h2>
                <Link href="/studio?tab=ways" className="small" style={link}>Manage in Studio →</Link>
              </div>
              <div style={{ overflowX: "auto", marginTop: 10 }}>
                <table className="small" style={{ width: "100%", borderCollapse: "collapse" }}>
                  <thead>
                    <tr style={{ textAlign: "left", borderBottom: "1px solid var(--rule-strong)" }}>
                      <th style={{ padding: "6px 8px 6px 0", fontWeight: 500 }}>Way</th>
                      <th style={{ padding: "6px 8px 6px 0", fontWeight: 500 }}>Status</th>
                      <th style={{ padding: "6px 8px 6px 0", fontWeight: 500 }}>Price</th>
                      <th style={{ padding: "6px 8px 6px 0", fontWeight: 500, textAlign: "right" }}>Paid runs</th>
                      <th style={{ padding: "6px 0", fontWeight: 500, textAlign: "right" }}>Earned</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.published_ways.map((w) => (
                      <tr key={w.id} style={{ borderBottom: "1px solid var(--rule)" }}>
                        <td style={{ padding: "8px 8px 8px 0" }}>
                          <Link href={`/way/${w.id}`} style={link}>{w.title}</Link>
                        </td>
                        <td style={{ padding: "8px 8px 8px 0" }} className="dim">
                          {w.status === "ai_approved" || w.status === "approved" ? "Live" : w.status}
                        </td>
                        <td style={{ padding: "8px 8px 8px 0" }} className="dim">
                          {w.price_paise && w.price_paise > 0 ? rupees(w.price_paise) : "Free / Measuring"}
                        </td>
                        <td style={{ padding: "8px 8px 8px 0", textAlign: "right" }}>{w.paid_runs}</td>
                        <td style={{ padding: "8px 0", textAlign: "right", fontWeight: 500 }}>{rupees(w.earned_paise)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {data && (
            <div className="earn-card" style={{ "--e-i": 1 } as CSSProperties} aria-labelledby="sources-title">
              <h2 className="h3" id="sources-title">Earnings by source</h2>
              <div className="earn-tabs" role="tablist" aria-label="Filter earnings by source" ref={slideTabs}>
                {SOURCE_TABS.map((t) => {
                  const stat = t.key === "all" ? null : data.by_kind?.[t.key];
                  const active = activeTab === t.key;
                  return (
                    <button
                      key={t.key}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      className="earn-tab"
                      onClick={() => setActiveTab(t.key)}
                    >
                      {t.label}
                      {stat && stat.paise > 0 ? ` · ${rupees(stat.paise)}` : ""}
                    </button>
                  );
                })}
              </div>
              {ledgerRows.length > 0 ? (
                <div style={{ overflowX: "auto", marginTop: 14 }}>
                  <table className="small" style={{ width: "100%", borderCollapse: "collapse" }}>
                    <thead>
                      <tr style={{ textAlign: "left", borderBottom: "1px solid var(--rule-strong)" }}>
                        <th style={{ padding: "6px 8px 6px 0", fontWeight: 500 }}>Date</th>
                        <th style={{ padding: "6px 8px 6px 0", fontWeight: 500 }}>Source</th>
                        <th style={{ padding: "6px 8px 6px 0", fontWeight: 500 }}>Status</th>
                        <th style={{ padding: "6px 0", fontWeight: 500, textAlign: "right" }}>Share</th>
                      </tr>
                    </thead>
                    <tbody>
                      {ledgerRows.map((row) => (
                        <tr key={row.id} style={{ borderBottom: "1px solid var(--rule)" }}>
                          <td style={{ padding: "8px 8px 8px 0" }}>{when(row.created_at)}</td>
                          <td style={{ padding: "8px 8px 8px 0" }}>{KIND_LABEL[row.kind] || row.kind}</td>
                          <td style={{ padding: "8px 8px 8px 0" }} className="dim">{row.status}</td>
                          <td style={{ padding: "8px 0", textAlign: "right", fontWeight: 500 }}>{rupees(row.amount_paise)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p className="small dim" style={{ marginTop: 12 }}>No entries in this category yet.</p>
              )}
            </div>
          )}

          {data && <TaxCard data={data} onSaved={load} />}
          {data && <AccountCard data={data} onSaved={load} />}

          {toolEarnings && toolEarnings.by_tool.length > 0 && (
            <div className="earn-card" style={{ "--e-i": 4 } as CSSProperties} aria-labelledby="tool-earn-title">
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
    </div>
  );
}

function Balance({ data, onChanged }: { data: Earnings; onChanged: () => void }) {
  const [busy, setBusy] = useState<"withdraw" | "convert" | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  const upiThreshold = data.thresholds?.upi_paise ?? data.min_payout_paise ?? 20000;
  const creditsMin = data.thresholds?.credits_paise ?? 1000;
  const bonusPct = Math.round((data.credit_bonus_bps ?? 1000) / 100);
  const pct = Math.min(100, Math.round((data.payable_paise / Math.max(1, upiThreshold)) * 100));

  async function doWithdraw() {
    setBusy("withdraw"); setStatusMsg(null);
    try {
      const r = await call("/v1/creator/withdraw", { method: "POST", body: JSON.stringify({}) });
      if (r.ok) {
        setStatusMsg(`Payout initiated (${rupees(r.body.net_paise)} net after ${rupees(r.body.tds_paise || 0)} TDS).`);
        onChanged();
      } else {
        setStatusMsg(r.body?.error?.message || r.body?.error || "Withdrawal could not be started.");
      }
    } catch {
      setStatusMsg("Network error while starting withdrawal.");
    } finally { setBusy(null); }
  }

  async function doConvert() {
    setBusy("convert"); setStatusMsg(null);
    try {
      const r = await call("/v1/creator/convert-credits", {
        method: "POST",
        body: JSON.stringify({
          amount_paise: data.payable_paise,
          idempotency_key: `web-${Date.now()}`,
        }),
      });
      if (r.ok) {
        setStatusMsg(`Converted ${rupees(r.body.gross_paise)} → ${rupees(r.body.credited_paise)} in keळ Run Credits (including +${bonusPct}% bonus).`);
        onChanged();
      } else {
        setStatusMsg(r.body?.error?.message || r.body?.error || "Conversion failed.");
      }
    } catch {
      setStatusMsg("Network error while converting to credits.");
    } finally { setBusy(null); }
  }

  const publishedCount = data.published_ways_count ?? data.published_ways?.length ?? 0;

  if (data.entries === 0 && publishedCount === 0) {
    return (
      <p className="small" style={{ marginTop: 10 }}>
        Nothing yet. Publish a Way, Tool, Public Model, or Agent — as verified runs complete, every actor&rsquo;s share accrues here automatically.{" "}
        <Link href="/studio" style={link}>Open Creator Studio</Link>.
      </p>
    );
  }
  const rows: [string, number, string][] = [
    ["Held", data.held_paise, `Earned in the last ${data.hold_days} days (refund hold).`],
    ["Ready to pay", data.payable_paise, `UPI from ${rupees(upiThreshold)} · Credits from ${rupees(creditsMin)}.`],
    ["Being paid", data.in_payout_paise, "In a payout on its way to you."],
    ["Paid to you", data.paid_paise, "Already settled to your account."],
  ];
  return (
    <div style={{ display: "grid", gap: 16, marginTop: 12 }}>
      {data.entries === 0 && publishedCount > 0 && (
        <p className="small dim" role="status" style={{ margin: 0 }}>
          You have {publishedCount} published {publishedCount === 1 ? "Way" : "Ways"} live. No paid runs have settled yet — as verified paid runs complete, your share accrues here automatically.
        </p>
      )}
      <dl style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))", gap: 16, margin: 0 }}>
        {rows.map(([label, paise, hint]) => (
          <div key={label}>
            <dt className="caption dim">{label}</dt>
            <dd style={{ margin: "4px 0 2px", fontSize: 24 }}>{rupees(paise)}</dd>
            <dd className="small dim" style={{ margin: 0 }}>{hint}</dd>
          </div>
        ))}
      </dl>

      <div className="earn-meter-box">
        <div style={{ display: "flex", justifyContent: "space-between", fontSize: 13 }}>
          <span>Progress to free instant UPI payout</span>
          <b>{rupees(data.payable_paise)} / {rupees(upiThreshold)}</b>
        </div>
        <div className="earn-meter-track">
          {/* docs/ios_animation.md §6 rule 1: GPU-only transform: scaleX(...) instead of width transition */}
          <div className="earn-meter-fill" style={{ transform: `scaleX(${pct / 100})` }} />
        </div>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 10, marginTop: 4 }}>
          <button
            type="button"
            className="earn-btn-primary"
            disabled={busy !== null || !data.payouts_on || !data.account || data.payable_paise < upiThreshold}
            onClick={() => void doWithdraw()}
          >
            {busy === "withdraw" ? "Withdrawing…" : `Withdraw ${rupees(data.payable_paise)} now`}
          </button>
          <button
            type="button"
            className="earn-btn-secondary"
            disabled={busy !== null || data.payable_paise < creditsMin}
            onClick={() => void doConvert()}
          >
            {busy === "convert"
              ? "Converting…"
              : `Convert to keळ Run Credits (+${bonusPct}% bonus · non-withdrawable)`}
          </button>
        </div>
        {statusMsg && <p className="small" role="status" style={{ margin: "4px 0 0" }}>{statusMsg}</p>}
      </div>

      {!data.payouts_on && (
        <p className="small dim" role="status" style={{ margin: 0 }}>
          Bank/UPI disbursements are in ledger mode while final compliance checks complete — your balance accrues normally and can be converted to keळ Run Credits immediately once payable.
        </p>
      )}
    </div>
  );
}

function TaxCard({ data, onSaved }: { data: Earnings; onSaved: () => void }) {
  const ts = data.tax_status;
  const [legalName, setLegalName] = useState(ts?.legal_name || "");
  const [entityType, setEntityType] = useState(ts?.entity_type || "individual_huf");
  const [pan, setPan] = useState("");
  const [gstin, setGstin] = useState(ts?.gstin || "");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [open, setOpen] = useState(false);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setMsg(null);
    try {
      const r = await call("/v1/creator/tax-profile", {
        method: "POST",
        body: JSON.stringify({ country_iso2: "IN", entity_type: entityType, legal_name: legalName, pan, gstin }),
      });
      if (r.ok) { setPan(""); setOpen(false); setMsg("Tax profile updated."); onSaved(); }
      else setMsg(r.body?.error?.message || r.body?.error || "Could not save tax profile.");
    } catch {
      setMsg("Network error while saving tax profile.");
    } finally { setBusy(false); }
  }

  return (
    <div className="earn-card" style={{ "--e-i": 2 } as CSSProperties} aria-labelledby="tax-title">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
        <h2 className="h3" id="tax-title" style={{ margin: 0 }}>Tax &amp; TDS ({ts?.fy_label || "India 194-O"})</h2>
        <button type="button" className="earn-btn-secondary" onClick={() => setOpen((v) => !v)}>
          {open ? "Close" : ts?.pan_verified ? "Update PAN / GSTIN" : "Add PAN (keep TDS at 0–0.1%)"}
        </button>
      </div>
      <p className="small dim" style={{ margin: 0 }}>
        {ts?.pan_verified
          ? `PAN verified (*****${ts.pan_last4 || ""}) · ${ts.tds_reason} · FY gross ${rupees(ts.fy_gross_paise)} · TDS withheld ${rupees(ts.fy_tds_paise)}.`
          : "No PAN on file yet. Adding your PAN keeps Section 194-O TDS at 0% up to ₹5,00,000/FY for individuals (0.1% above) instead of the 5% no-PAN statutory rate."}
      </p>
      {open && (
        <form className="cform" onSubmit={save} style={{ marginTop: 4 }}>
          <div className="cfield">
            <label htmlFor="t-name">Legal name (as on PAN)</label>
            <input id="t-name" className="earn-input" type="text" value={legalName} onChange={(e) => setLegalName(e.target.value)} required />
          </div>
          <div className="cfield">
            <label htmlFor="t-entity">Entity type</label>
            <select id="t-entity" className="earn-input" value={entityType} onChange={(e) => setEntityType(e.target.value)}>
              <option value="individual_huf">Individual / HUF (₹5L/FY 194-O exemption)</option>
              <option value="company_llp_firm">Company / LLP / Firm (0.1% from ₹1)</option>
              <option value="foreign_individual">Non-Indian Individual (W-8BEN)</option>
              <option value="foreign_entity">Non-Indian Entity (W-8BEN-E)</option>
            </select>
          </div>
          <div className="cfield">
            <label htmlFor="t-pan">PAN (10 characters)</label>
            <input id="t-pan" className="earn-input" type="text" maxLength={10} placeholder="ABCDE1234F" value={pan}
              onChange={(e) => setPan(e.target.value.toUpperCase().trim())} />
          </div>
          <div className="cfield">
            <label htmlFor="t-gstin">GSTIN (optional)</label>
            <input id="t-gstin" className="earn-input" type="text" maxLength={15} placeholder="27ABCDE1234F1Z5" value={gstin}
              onChange={(e) => setGstin(e.target.value.toUpperCase().trim())} />
          </div>
          <div className="cluster" style={{ marginTop: 10 }}>
            <button type="submit" className="earn-btn-primary" disabled={busy}>{busy ? "Saving…" : "Save tax profile"}</button>
          </div>
        </form>
      )}
      {msg && <p className="small" role="status" style={{ marginTop: 4 }}>{msg}</p>}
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
    <div className="earn-card" style={{ "--e-i": 3 } as CSSProperties} aria-labelledby="acct-title">
      <h2 className="h3" id="acct-title">Where you are paid</h2>
      {data.account && !editing && (
        <p className="small" style={{ margin: 0 }}>
          {data.account.kind === "vpa" ? "UPI" : "Bank account"}: <b>{data.account.label}</b>{" "}
          {data.payouts_on && <button type="button" className="earn-btn-secondary" onClick={() => setEditing(true)}>Change</button>}
        </p>
      )}
      {!data.payouts_on && !data.account && (
        <p className="small" style={{ margin: 0 }}>You can add your bank account or UPI id here once bank/UPI payouts are switched on.</p>
      )}
      {data.payouts_on && (!data.account || editing) && (
        <form className="cform" onSubmit={save} style={{ marginTop: 4 }}>
          <fieldset className="cfield">
            <legend>Pay me by</legend>
            <label><input type="radio" name="kind" checked={kind === "vpa"} onChange={() => setKind("vpa")} /> UPI (₹{Math.round((data.thresholds?.upi_paise ?? 20_000) / 100).toLocaleString("en-IN")} min, instant)</label>{" "}
            <label><input type="radio" name="kind" checked={kind === "bank_account"} onChange={() => setKind("bank_account")} /> Bank transfer (₹{Math.round((data.thresholds?.bank_paise ?? 50_000) / 100).toLocaleString("en-IN")} min)</label>
          </fieldset>
          <div className="cfield"><label htmlFor="e-name">Account holder&rsquo;s name</label>
            <input id="e-name" className="earn-input" type="text" autoComplete="name" maxLength={120} value={name} onChange={(e) => setName(e.target.value)} required /></div>
          {kind === "vpa" ? (
            <div className="cfield"><label htmlFor="e-vpa">UPI id</label>
              <input id="e-vpa" className="earn-input" type="text" inputMode="email" placeholder="name@bank" value={vpa} onChange={(e) => setVpa(e.target.value.trim())} required /></div>
          ) : (
            <>
              <div className="cfield"><label htmlFor="e-ifsc">IFSC code</label>
                <input id="e-ifsc" className="earn-input" type="text" maxLength={11} value={ifsc} onChange={(e) => setIfsc(e.target.value.toUpperCase().trim())} required /></div>
              <div className="cfield"><label htmlFor="e-acct">Account number</label>
                <input id="e-acct" className="earn-input" type="text" inputMode="numeric" autoComplete="off" maxLength={18} value={acct} onChange={(e) => setAcct(e.target.value.replace(/\D/g, ""))} required /></div>
            </>
          )}
          <span className="hint small dim">Checked when you add it. keळ keeps only the last four digits.</span>
          <div className="cluster" style={{ marginTop: 10 }}>
            <button type="submit" className="earn-btn-primary" disabled={busy}>{busy ? "Saving…" : "Save"}</button>
            {editing && <button type="button" className="earn-btn-secondary" onClick={() => setEditing(false)}>Cancel</button>}
          </div>
        </form>
      )}
      {msg && <p className="small" role="status" style={{ marginTop: 4 }}>{msg}</p>}
    </div>
  );
}

function PayoutList({ payouts }: { payouts: Payout[] }) {
  return (
    <div className="earn-card" style={{ "--e-i": 5 } as CSSProperties} aria-labelledby="payouts-title">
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
                <td style={{ padding: "6px 8px 6px 0" }}>{PAYOUT_TEXT[p.status] || p.status}</td>
                <td style={{ padding: "6px 0" }}>{rupees(p.amount_paise)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
