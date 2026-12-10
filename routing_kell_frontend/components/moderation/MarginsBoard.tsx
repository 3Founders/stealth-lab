"use client";
/**
 * Margins (backend: app/services/way_margins.py, GET /v1/admin/margins). Per Way over a period, worst first: revenue,
 * GST, Razorpay fee, creator share, models, judges, tools, sandbox, what kell keeps and the margin against the 40%
 * target. Click a Way for its sales one by one. Figures that are assumed rather than measured are marked.
 */
import { Fragment, useCallback, useEffect, useState } from "react";
import { getAccessToken } from "@/lib/session";
import { MCP_ORIGIN } from "@/lib/connector";

type WayRow = {
  way: string; name: string; sales: number; refunds: number; revenue: number; gst: number; fee: number; creator: number;
  models: number; judges: number; tools: number; sandbox: number; runs: number; failed_runs: number;
  sample_runs: number; sample_cost: number; contribution: number; margin: number | null; per_sale: number | null;
  target_margin: number; fee_assumed: number;
};
type Sale = {
  purchase_id: string; at: string | null; refunded: boolean; price: number; gst: number; fee: number; creator: number;
  models: number; judges: number; tools: number; sandbox: number; contribution: number; margin: number | null;
  fee_assumed: boolean; sandbox_unpriced: boolean;
};
type Metrics = {
  window_days: number;
  investor: {
    verified_gmv_inr: number; net_take_rate_pct: number; inference_gross_margin_pct: number;
    first_pass_verified_pct: number; goal_match_to_paid_pct: number; nrr_pct: number;
  };
  operations: {
    p50_run_ms: number; p95_run_ms: number; lease_lost_24h: number; sse_fallback_pct: number;
    sse_dropped_frames: number; input_tier_422_count: number; budget_exceeded_count: number;
    projection_outbox_lag: number; settlement_drift_count: number;
    security_refusals: { ssrf: number; manifest_drift: number; non_zdr: number };
    margin_alerts: { procedure_row_id: string; name: string; p95_cogs_pct: number }[];
  };
};
type State = { kind: "loading" } | { kind: "signed-out" } | { kind: "forbidden" } | { kind: "error"; message: string }
  | { kind: "ok"; ways: WayRow[]; sandboxPriced: boolean; metrics: Metrics | null };

async function authed(path: string) {
  const token = await getAccessToken();
  if (!token) return null;
  return fetch(`${MCP_ORIGIN}${path}`, { headers: { Accept: "application/json", Authorization: `Bearer ${token}` } });
}

async function loadMetrics(days: number): Promise<Metrics | null> {
  try {
    const res = await authed(`/v1/admin/metrics?days=${days}`);
    if (!res || !res.ok) return null;
    return (await res.json()) as Metrics;
  } catch {
    // The scorecard is supplementary: a failure here must not hide the margins table below it.
    return null;
  }
}

const inr = (v: number) => `₹${v.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const pct = (v: number | null) => (v === null ? "—" : `${Math.round(v * 100)}%`);
const when = (iso: string | null) => (iso ? new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short" }) : "");
const cell = { padding: "6px 10px 6px 0", textAlign: "right" as const, whiteSpace: "nowrap" as const };
const left = { ...cell, textAlign: "left" as const };

export default function MarginsBoard() {
  const [days, setDays] = useState(30);
  const [state, setState] = useState<State>({ kind: "loading" });
  const [open, setOpen] = useState<string | null>(null);
  const [sales, setSales] = useState<Record<string, Sale[] | "loading" | "error">>({});

  const load = useCallback(async () => {
    setState({ kind: "loading" });
    try {
      const [res, metrics] = await Promise.all([
        authed(`/v1/admin/margins?days=${days}`),
        loadMetrics(days),
      ]);
      if (!res) return setState({ kind: "signed-out" });
      if (res.status === 401) return setState({ kind: "signed-out" });
      if (res.status === 403) return setState({ kind: "forbidden" });
      const body = await res.json();
      if (!res.ok) return setState({ kind: "error", message: body?.error?.message || body?.error || `The server answered ${res.status}.` });
      setState({ kind: "ok", ways: body.ways || [], sandboxPriced: Boolean(body.sandbox_priced), metrics });
    } catch { setState({ kind: "error", message: "Margins could not be loaded." }); }
  }, [days]);
  useEffect(() => { void load(); }, [load]);

  async function toggle(way: string) {
    if (open === way) return setOpen(null);
    setOpen(way);
    if (sales[way] && sales[way] !== "error") return;
    setSales((s) => ({ ...s, [way]: "loading" }));
    try {
      const res = await authed(`/v1/admin/margins?days=${days}&way=${way}`);
      const body = res ? await res.json() : null;
      setSales((s) => ({ ...s, [way]: res?.ok ? (body.sales as Sale[]) : "error" }));
    } catch { setSales((s) => ({ ...s, [way]: "error" })); }
  }

  return (
    <div style={{ gridColumn: "1 / -1", paddingBottom: 120 }}>
      <div className="marker caption"><b>MODERATION</b></div>
      <h1 className="display">Margins</h1>
      <p className="lead">What kell keeps from each Way, worst first. Click a Way to see its sales one by one.</p>
      <div className="cluster" style={{ margin: "12px 0 20px" }} role="group" aria-label="Period">
        {[7, 30, 90].map((d) => (
          <button key={d} type="button" className={d === days ? "btn-ink" : "btn-line"} onClick={() => { setDays(d); setSales({}); setOpen(null); }}>
            <span>Last {d} days</span>
          </button>
        ))}
      </div>
      {state.kind === "loading" && <p className="small dim" role="status">Loading…</p>}
      {state.kind === "signed-out" && <p className="small">Sign in with a moderator account to see margins.</p>}
      {state.kind === "forbidden" && <p className="small">Only kell&rsquo;s moderators can see margins.</p>}
      {state.kind === "error" && <p className="small" role="alert">{state.message}</p>}
      {state.kind === "ok" && (
        <>
          {state.metrics && <Scorecard metrics={state.metrics} />}
          {!state.sandboxPriced && (
            <p className="small" role="status">Sandbox time isn&rsquo;t priced yet (AGENT37_USD_PER_HOUR is not set), so it counts as ₹0 here.</p>
          )}
          {state.ways.length === 0 ? <p className="small">No sales or runs in this period.</p> : (
            <div style={{ overflowX: "auto" }}>
              <table className="small" style={{ width: "100%", borderCollapse: "collapse" }}>
                <thead>
                  <tr style={{ borderBottom: "1px solid var(--rule-strong)" }}>
                    {["Way", "Sales", "Revenue", "GST", "Fee", "Creator", "Models", "Judges", "Tools", "Sandbox", "kell keeps", "Margin", "Per sale", "Runs (failed)", "Samples"].map((h, i) => (
                      <th key={h} style={{ ...(i === 0 ? left : cell), fontWeight: 400 }}>{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {state.ways.map((w) => (
                    <Fragment key={w.way}>
                      <tr style={{ borderBottom: "1px solid var(--rule)", cursor: "pointer" }} onClick={() => void toggle(w.way)}
                          aria-expanded={open === w.way}>
                        <td style={left}><button type="button" className="link-btn" style={{ textDecoration: "underline", background: "none", border: 0, padding: 0, font: "inherit", cursor: "pointer" }}>{w.name || w.way.slice(0, 8)}</button></td>
                        <td style={cell}>{w.sales}{w.refunds ? ` (+${w.refunds} refunded)` : ""}</td>
                        <td style={cell}>{inr(w.revenue)}</td>
                        <td style={cell}>{inr(w.gst)}</td>
                        <td style={cell} title={w.fee_assumed ? `${w.fee_assumed} fee(s) assumed, not yet read from Razorpay` : undefined}>{inr(w.fee)}{w.fee_assumed ? "*" : ""}</td>
                        <td style={cell}>{inr(w.creator)}</td>
                        <td style={cell}>{inr(w.models)}</td>
                        <td style={cell}>{inr(w.judges)}</td>
                        <td style={cell}>{inr(w.tools)}</td>
                        <td style={cell}>{inr(w.sandbox)}</td>
                        <td style={{ ...cell, fontWeight: 600, color: w.contribution < 0 ? "var(--danger, #b42318)" : undefined }}>{inr(w.contribution)}</td>
                        <td style={{ ...cell, color: w.margin !== null && w.margin < w.target_margin ? "var(--danger, #b42318)" : undefined }}>{pct(w.margin)}</td>
                        <td style={cell}>{w.per_sale === null ? "—" : inr(w.per_sale)}</td>
                        <td style={cell}>{w.runs} ({w.failed_runs})</td>
                        <td style={cell}>{w.sample_runs ? `${w.sample_runs} · ${inr(w.sample_cost)}` : "—"}</td>
                      </tr>
                      {open === w.way && (
                        <tr><td colSpan={15} style={{ padding: "8px 0 16px" }}><SalesTable rows={sales[w.way]} /></td></tr>
                      )}
                    </Fragment>
                  ))}
                </tbody>
              </table>
              <p className="small dim" style={{ marginTop: 10 }}>
                Margin is what kell keeps as a share of revenue; the target is {pct(state.ways[0]?.target_margin ?? 0.4)}. Red: below target or losing money.
                Runs counts every live run, failed retries included, since kell paid for them. * fee assumed at 2.36% until Razorpay&rsquo;s actual fee is read.
              </p>
            </div>
          )}
        </>
      )}
    </div>
  );
}

function Kpi({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div style={{ background: "var(--surface, transparent)", border: "1px solid var(--rule)", padding: "10px 12px", minWidth: 130 }}>
      <div className="caption dim" style={{ fontSize: 11, letterSpacing: ".04em", textTransform: "uppercase" }}>{label}</div>
      <div style={{ fontSize: 20, fontWeight: 600, marginTop: 2 }}>{value}</div>
      {hint && <div className="small dim" style={{ fontSize: 11, marginTop: 2 }}>{hint}</div>}
    </div>
  );
}

function Scorecard({ metrics }: { metrics: Metrics }) {
  const { investor, operations } = metrics;
  const alerts = operations.margin_alerts || [];
  return (
    <section aria-label="Investor and operations scorecard" style={{ margin: "0 0 24px" }}>
      <h2 className="display" style={{ fontSize: 18, margin: "0 0 10px" }}>
        Scorecard <span className="small dim" style={{ fontWeight: 400 }}>last {metrics.window_days} days</span>
      </h2>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(150px, 1fr))", gap: 8 }}>
        <Kpi label="Verified GMV" value={inr(investor.verified_gmv_inr)} hint="settled rooms" />
        <Kpi label="Net take rate" value={`${investor.net_take_rate_pct}%`} hint="fee + platform" />
        <Kpi label="Inference margin" value={`${investor.inference_gross_margin_pct}%`} hint="after model + tool cost" />
        <Kpi label="First-pass verified" value={`${investor.first_pass_verified_pct}%`} hint="≤ 1 attempt" />
        <Kpi label="Goal → paid" value={`${investor.goal_match_to_paid_pct}%`} hint="purchase names a Goal" />
        <Kpi label="NRR" value={`${investor.nrr_pct}%`} hint="repeat buyers' share" />
      </div>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(150px, 1fr))", gap: 8, marginTop: 8 }}>
        <Kpi label="Run p50 / p95" value={`${operations.p50_run_ms} / ${operations.p95_run_ms} ms`} />
        <Kpi label="Lease lost (24h)" value={String(operations.lease_lost_24h)} />
        <Kpi label="Settlement drift" value={String(operations.settlement_drift_count)} hint="paid without settlement / settlement without purchase" />
        <Kpi label="Outbox lag" value={String(operations.projection_outbox_lag)} hint="pending projections" />
        <Kpi label="Tier 422s" value={String(operations.input_tier_422_count)} />
        <Kpi label="Budget stops" value={String(operations.budget_exceeded_count)} />
      </div>
      {(evidenceLinks(operations)) && (
        <p className="small dim" style={{ marginTop: 8 }}>{evidenceLinks(operations)}</p>
      )}
      {alerts.length > 0 && (
        <div style={{ marginTop: 14 }}>
          <h3 className="small" style={{ margin: "0 0 8px", display: "flex", alignItems: "center", gap: 8 }}>
            COGS over the 80% ceiling
            <span style={{ background: "var(--yellow, #f5c518)", color: "var(--ink, #111)", fontSize: 11, fontWeight: 700, padding: "1px 7px", borderRadius: 999 }}>
              {alerts.length}
            </span>
          </h3>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(220px, 1fr))", gap: 8 }}>
            {alerts.map((a) => (
              <div key={a.procedure_row_id} style={{ border: "1px solid var(--rule-strong, var(--rule))", borderLeft: "3px solid var(--danger, #b42318)", padding: "8px 10px" }}>
                <div style={{ fontWeight: 600 }}>{a.name || a.procedure_row_id.slice(0, 8)}</div>
                <div className="small" style={{ color: "var(--danger, #b42318)" }}>P95 COGS {a.p95_cogs_pct}%</div>
                <a className="small" href={`/moderation/margins?way=${encodeURIComponent(a.procedure_row_id)}`} style={{ textDecoration: "underline" }}>
                  Step refutations
                </a>
              </div>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}

function evidenceLinks(operations: Metrics["operations"]): string {
  const refusals = operations.security_refusals;
  const parts = [
    refusals.ssrf ? `${refusals.ssrf} SSRF` : "",
    refusals.manifest_drift ? `${refusals.manifest_drift} manifest drift` : "",
    refusals.non_zdr ? `${refusals.non_zdr} non-ZDR` : "",
    operations.sse_dropped_frames ? `${operations.sse_dropped_frames} dropped SSE frames` : "",
  ].filter(Boolean);
  return parts.length ? `Security refusals this window: ${parts.join(" · ")}.` : "";
}

function SalesTable({ rows }: { rows: Sale[] | "loading" | "error" | undefined }) {
  if (!rows || rows === "loading") return <p className="small dim" role="status">Loading sales…</p>;
  if (rows === "error") return <p className="small" role="alert">Sales could not be loaded.</p>;
  if (rows.length === 0) return <p className="small dim">No sales in this period.</p>;
  return (
    <table className="small" style={{ width: "100%", borderCollapse: "collapse", background: "var(--paper-2, transparent)" }}>
      <thead>
        <tr>{["When", "Price", "GST", "Fee", "Creator", "Models", "Judges", "Tools", "Sandbox", "kell keeps", "Margin"].map((h, i) => (
          <th key={h} style={{ ...(i === 0 ? left : cell), fontWeight: 400 }}>{h}</th>))}</tr>
      </thead>
      <tbody>
        {rows.map((s) => (
          <tr key={s.purchase_id} style={{ borderTop: "1px solid var(--rule)" }}>
            <td style={left}>{when(s.at)}{s.refunded ? " · refunded" : ""}</td>
            <td style={cell}>{inr(s.price)}</td>
            <td style={cell}>{inr(s.gst)}</td>
            <td style={cell}>{inr(s.fee)}{s.fee_assumed ? "*" : ""}</td>
            <td style={cell}>{inr(s.creator)}</td>
            <td style={cell}>{inr(s.models)}</td>
            <td style={cell}>{inr(s.judges)}</td>
            <td style={cell}>{inr(s.tools)}</td>
            <td style={cell}>{inr(s.sandbox)}{s.sandbox_unpriced ? "*" : ""}</td>
            <td style={{ ...cell, fontWeight: 600 }}>{inr(s.contribution)}</td>
            <td style={cell}>{pct(s.margin)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
