"use client";
/**
 * "Sponsored placements" on /account/billing (slice09spec 3.8C, docs/design.md).
 *
 * A campaign is reviewed and prepaid. Money comes from the advertiser's PREPAID BALANCE, not from a
 * pasted payment id: top-ups live with the rest of billing. The preview is the same card the room rail
 * draws, so what is approved is what is shown. No-stroke surfaces (`--shadow-card` / `--shadow-btn`);
 * stations that animate use `--dg-micro` and stop under `prefers-reduced-motion`.
 */
import { useCallback, useEffect, useState } from "react";
import FilePick from "@/components/chat/FilePick";
import "@/components/billing/sponsored.css";
import { MCP_ORIGIN } from "@/lib/connector";
import { getAccessToken } from "@/lib/session";

type Campaign = {
  id: string; title: string; body?: string; cta_label?: string; status: string; target_kind: string;
  target_url?: string | null; budget_paise: number; spent_paise: number;
  daily_cap_paise?: number | null; pacing_mode?: string; hourly_cap_paise?: number | null;
  frequency_cap_per_24h?: number; creative_headline?: string | null; creative_body?: string | null;
  creative_cta?: string | null;
};
type Wallet = { balance_paise: number; escrowed_paise: number };

async function call<T>(path: string, init?: { method?: string; body?: unknown }): Promise<{ ok: boolean; status: number; body: T | null }> {
  const token = await getAccessToken();
  if (!token) return { ok: false, status: 401, body: null };
  try {
    const res = await fetch(`${MCP_ORIGIN}${path}`, {
      method: init?.method || "GET",
      headers: { Accept: "application/json", "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body: init?.body === undefined ? undefined : JSON.stringify(init.body),
    });
    const body = await res.json().catch(() => null);
    return { ok: res.ok, status: res.status, body: body as T | null };
  } catch {
    return { ok: false, status: 0, body: null };
  }
}

const inr = (paise: number) => `₹${(paise / 100).toLocaleString("en-IN")}`;
const toPaise = (rupees: number) => Math.max(0, Math.round((Number(rupees) || 0) * 100));

type GoalOption = { id: string; name: string };

const EMPTY = {
  sponsor: "", title: "", body: "", cta: "Learn more", target_url: "", target_goal_id: "",
  cpm_inr: 0, cpc_inr: 5, daily_cap_inr: 0, hourly_cap_inr: 0,
  pacing: "even", frequency: 3, starts_at: "", ends_at: "",
};

export default function SponsoredPlacements() {
  const [campaigns, setCampaigns] = useState<Campaign[]>([]);
  const [goals, setGoals] = useState<GoalOption[]>([]);
  const [wallet, setWallet] = useState<Wallet | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [form, setForm] = useState(EMPTY);
  const [creative, setCreative] = useState<{ url: string; name: string } | null>(null);
  const [fundFor, setFundFor] = useState<string | null>(null);
  const [fundAmountInr, setFundAmountInr] = useState(0);
  const [topupInr, setTopupInr] = useState(0);
  const [checkingOut, setCheckingOut] = useState(false);

  const load = useCallback(async () => {
    const [c, w, g] = await Promise.all([
      call<{ campaigns: Campaign[] }>("/v1/ads/campaigns"),
      call<Wallet>("/v1/ads/wallet"),
      call<{ results?: { goal?: Array<{ id?: string; canonical_name?: string; name?: string }> } }>("/v1/search?q=&object_types=goal"),
    ]);
    if (c.ok && c.body) setCampaigns(c.body.campaigns || []);
    if (w.ok && w.body) setWallet(w.body);
    const rawGoals = g.ok ? (g.body?.results?.goal || []) : [];
    setGoals(rawGoals.filter((x) => x.id).map((x) => ({ id: String(x.id), name: String(x.canonical_name || x.name || x.id) })));
    if (c.status === 404) setError("Ads are not enabled on this deployment.");
    setLoaded(true);
  }, []);
  useEffect(() => { void load(); }, [load]);

  const create = async () => {
    setBusy(true); setError(null);
    const headline = form.sponsor.trim() ? `${form.sponsor.trim()} · ${form.title.trim()}` : form.title.trim();
    const res = await call<Campaign>("/v1/ads/campaigns", {
      method: "POST",
      body: {
        title: form.title.trim(), body: form.body.trim(), cta_label: form.cta.trim() || "Learn more",
        target_kind: form.target_url.trim() ? "external" : "goal",
        target_url: form.target_url.trim() || undefined,
        target_goal_ids: form.target_goal_id ? [form.target_goal_id] : [],
        bid_cpm_paise: toPaise(form.cpm_inr), bid_cpc_paise: toPaise(form.cpc_inr),
        daily_cap_paise: form.daily_cap_inr ? toPaise(form.daily_cap_inr) : undefined,
        pacing_mode: form.pacing,
        hourly_cap_paise: form.hourly_cap_inr ? toPaise(form.hourly_cap_inr) : undefined,
        frequency_cap_per_24h: Number(form.frequency) || 3,
        creative_headline: headline, creative_body: form.body.trim(), creative_cta: form.cta.trim() || "Learn more",
        starts_at: form.starts_at ? new Date(form.starts_at).toISOString() : undefined,
        ends_at: form.ends_at ? new Date(form.ends_at).toISOString() : undefined,
      },
    });
    setBusy(false);
    if (!res.ok) { setError((res.body as { detail?: string } | null)?.detail || `The campaign could not be created (${res.status}).`); return; }
    setForm(EMPTY); setCreative(null);
    await load();
  };

  const patch = async (id: string, body: Record<string, unknown>) => {
    setBusy(true); setError(null);
    const res = await call(`/v1/ads/campaigns/${encodeURIComponent(id)}`, { method: "PATCH", body });
    setBusy(false);
    if (!res.ok) setError((res.body as { detail?: string } | null)?.detail || `Could not update the campaign (${res.status}).`);
    await load();
  };

  const fund = async (id: string) => {
    setBusy(true); setError(null);
    const res = await call(`/v1/ads/campaigns/${encodeURIComponent(id)}/fund`, {
      method: "POST", body: { amount_paise: toPaise(fundAmountInr) },
    });
    setBusy(false);
    if (!res.ok) { setError((res.body as { detail?: string } | null)?.detail || `Funding was refused (${res.status}).`); return; }
    setFundFor(null); setFundAmountInr(0);
    await load();
  };

  const addBalance = async () => {
    setCheckingOut(true); setError(null);
    const res = await call<{ checkout_url: string }>("/v1/ads/wallet/checkout", {
      method: "POST", body: { amount_paise: toPaise(topupInr) },
    });
    setCheckingOut(false);
    if (!res.ok || !res.body?.checkout_url) {
      setError((res.body as { detail?: string } | null)?.detail || `Checkout could not be opened (${res.status}).`);
      return;
    }
    window.location.assign(res.body.checkout_url);
  };

  const preview = {
    title: form.title || "Your headline", body: form.body || "One line about what you offer.",
    cta: form.cta || "Learn more", badge: form.sponsor.trim() ? `Sponsored · ${form.sponsor.trim()}` : "Sponsored",
  };

  return (
    <section className="sponsored" aria-label="Sponsored placements">
      <div className="sponsored-head">
        <div>
          <h2 className="h3">Sponsored placements</h2>
          <p className="small dim">
            Reviewed, prepaid placements in free Way rooms and chats. Never shown in a paid or private room.
          </p>
        </div>
        <div className="sponsored-balance" aria-label="Advertiser balance">
          <span className="caption">Balance</span>
          <b>{wallet ? inr(wallet.balance_paise) : "—"}</b>
          <div className="sponsored-fund">
            <input type="number" min={1} step={1} placeholder="Add (₹)" value={topupInr || ""}
                   onChange={(e) => setTopupInr(Number(e.target.value))} />
            <button type="button" className="sponsored-btn" disabled={checkingOut || topupInr < 1}
                    onClick={() => void addBalance()}>{checkingOut ? "Opening…" : "Add balance"}</button>
          </div>
        </div>
      </div>

      {error && <p className="small sponsored-error" role="alert">{error}</p>}
      {!loaded ? <p className="small dim" role="status">Loading campaigns…</p> : campaigns.length === 0 ? (
        <p className="small">No campaigns yet.</p>
      ) : (
        <ul className="sponsored-list">
          {campaigns.map((c) => (
            <li key={c.id} className="sponsored-row">
              <div className="sponsored-row-head">
                <b>{c.title}</b>
                <span className={`sponsored-pill${c.status === "active" ? " is-live" : ""}`}>{c.status}</span>
                <span className="dim small">{inr(c.budget_paise)} budget · {inr(c.spent_paise)} spent</span>
              </div>
              <div className="sponsored-actions">
                {c.status !== "active" && c.status !== "paused" && (
                  <button type="button" className="sponsored-btn" disabled={busy} onClick={() => setFundFor(c.id)}>Fund</button>
                )}
                {c.status === "active" && (
                  <button type="button" className="sponsored-btn" disabled={busy} onClick={() => patch(c.id, { status: "paused" })}>Pause</button>
                )}
                {c.status === "paused" && (
                  <button type="button" className="sponsored-btn" disabled={busy} onClick={() => setFundFor(c.id)}>Fund to resume</button>
                )}
              </div>
              {fundFor === c.id && (
                <div className="sponsored-fund">
                  <input type="number" min={1} step={1} placeholder="Amount (₹)" value={fundAmountInr || ""}
                         onChange={(e) => setFundAmountInr(Number(e.target.value))} />
                  <button type="button" className="sponsored-btn is-primary" disabled={busy || fundAmountInr < 1} onClick={() => void fund(c.id)}>
                    Fund from balance
                  </button>
                  <button type="button" className="sponsored-btn" onClick={() => setFundFor(null)}>Cancel</button>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}

      <div className="sponsored-create">
        <h3>Create a campaign</h3>
        <div className="sponsored-grid">
          <label>Sponsor / Brand ({form.sponsor.length}/30)
            <input maxLength={30} placeholder="e.g. Acme Labs" value={form.sponsor} onChange={(e) => setForm((f) => ({ ...f, sponsor: e.target.value }))} />
          </label>
          <label>Headline ({form.title.length}/50)
            <input maxLength={50} placeholder="Short value hook" value={form.title} onChange={(e) => setForm((f) => ({ ...f, title: e.target.value }))} />
          </label>
          <label>Body ({form.body.length}/120)
            <input maxLength={120} placeholder="One clear sentence" value={form.body} onChange={(e) => setForm((f) => ({ ...f, body: e.target.value }))} />
          </label>
          <label>Call to action ({form.cta.length}/20)
            <input maxLength={20} value={form.cta} onChange={(e) => setForm((f) => ({ ...f, cta: e.target.value }))} />
          </label>
          <label>Destination URL (checked)
            <input type="url" placeholder="https://example.com/?utm_source=kell" value={form.target_url} onChange={(e) => setForm((f) => ({ ...f, target_url: e.target.value }))} />
          </label>
          <label>Target Goal
            <select value={form.target_goal_id} onChange={(e) => setForm((f) => ({ ...f, target_goal_id: e.target.value }))}>
              <option value="">All free Way rooms</option>
              {goals.map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}
            </select>
          </label>
          <label>CPC bid (₹, recommended)
            <input type="number" min={0} step="0.5" value={form.cpc_inr || ""} onChange={(e) => setForm((f) => ({ ...f, cpc_inr: Number(e.target.value) }))} />
          </label>
          <label>CPM bid (₹ / 1k views)
            <input type="number" min={0} step="1" value={form.cpm_inr || ""} onChange={(e) => setForm((f) => ({ ...f, cpm_inr: Number(e.target.value) }))} />
          </label>
          <label>Daily cap (₹)
            <input type="number" min={0} step="10" value={form.daily_cap_inr || ""} onChange={(e) => setForm((f) => ({ ...f, daily_cap_inr: Number(e.target.value) }))} />
          </label>
          <label>Hourly cap (₹)
            <input type="number" min={0} step="5" value={form.hourly_cap_inr || ""} onChange={(e) => setForm((f) => ({ ...f, hourly_cap_inr: Number(e.target.value) }))} />
          </label>
          <label>Pacing
            <select value={form.pacing} onChange={(e) => setForm((f) => ({ ...f, pacing: e.target.value }))}>
              <option value="even">Even through the day</option>
              <option value="asap">As fast as possible</option>
            </select>
          </label>
          <label>Views per person / 24h
            <input type="number" min={1} max={50} value={form.frequency} onChange={(e) => setForm((f) => ({ ...f, frequency: Number(e.target.value) }))} />
          </label>
          <label>Starts at (optional)
            <input type="datetime-local" value={form.starts_at} onChange={(e) => setForm((f) => ({ ...f, starts_at: e.target.value }))} />
          </label>
          <label>Ends at (optional)
            <input type="datetime-local" value={form.ends_at} onChange={(e) => setForm((f) => ({ ...f, ends_at: e.target.value }))} />
          </label>
        </div>
        <div className="sponsored-creative">
          <FilePick id="ad-creative" accept="image/*" read as="url" compact label="Creative image"
                    value={creative?.name} onClear={() => setCreative(null)}
                    onChange={(_e, results) => {
                      const r = results[0];
                      if (r?.result && typeof r.result === "string") setCreative({ url: r.result, name: r.file.name });
                    }} />
          {creative && <img src={creative.url} alt="Creative preview" className="sponsored-creative-img" />}
        </div>
        <button type="button" className="sponsored-btn is-primary" disabled={busy || !form.title.trim()} onClick={() => void create()}>
          Create draft
        </button>
      </div>

      <div className="sponsored-preview" aria-label="Preview">
        <p className="caption">Preview</p>
        <div className="sponsored-card">
          {creative && <img src={creative.url} alt="" className="sponsored-creative-img" />}
          <p className="sponsored-card-badge">{preview.badge}</p>
          <p className="sponsored-card-title">{preview.title}</p>
          <p className="sponsored-card-body">{preview.body}</p>
          <span className="sponsored-card-cta">{preview.cta}</span>
        </div>
      </div>
    </section>
  );
}
