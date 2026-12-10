"use client";
/**
 * "Sponsored placements" on /account/billing (slice09spec 3.5 #4).
 *
 * A campaign is prepaid and reviewed: creating one leaves it `draft`; the server activates it only when a
 * CAPTURED Razorpay payment funds it. This panel never invents a budget - funding asks for the payment id
 * Razorpay returned, and the backend verifies it. A `url_guard` refusal is shown inline under the field.
 */
import { useCallback, useEffect, useState } from "react";
import { MCP_ORIGIN } from "@/lib/connector";
import { getAccessToken } from "@/lib/session";

type Campaign = {
  id: string; title: string; body?: string; status: string; target_kind: string; target_url?: string | null;
  budget_paise: number; spent_paise: number; daily_cap_paise?: number | null;
  bid_cpm_paise?: number; bid_cpc_paise?: number;
};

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

export default function SponsoredPlacements() {
  const [campaigns, setCampaigns] = useState<Campaign[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [form, setForm] = useState({ title: "", body: "", target_url: "", bid_cpm_paise: 0, bid_cpc_paise: 0 });
  const [fundFor, setFundFor] = useState<string | null>(null);
  const [fund, setFund] = useState({ amount_paise: 0, payment_id: "" });

  const load = useCallback(async () => {
    const res = await call<{ campaigns: Campaign[] }>("/v1/ads/campaigns");
    if (res.ok && res.body) setCampaigns(res.body.campaigns || []);
    if (res.status === 404) setError("Ads are not enabled on this deployment.");
    setLoaded(true);
  }, []);
  useEffect(() => { void load(); }, [load]);

  const create = async () => {
    setBusy(true); setError(null);
    const res = await call<Campaign>("/v1/ads/campaigns", {
      method: "POST",
      body: { title: form.title, body: form.body, target_kind: form.target_url ? "external" : "goal",
              target_url: form.target_url || undefined,
              bid_cpm_paise: Number(form.bid_cpm_paise) || 0, bid_cpc_paise: Number(form.bid_cpc_paise) || 0 },
    });
    setBusy(false);
    if (!res.ok) { setError((res.body as { detail?: string } | null)?.detail || `The campaign could not be created (${res.status}).`); return; }
    setForm({ title: "", body: "", target_url: "", bid_cpm_paise: 0, bid_cpc_paise: 0 });
    await load();
  };

  const patch = async (id: string, status: string) => {
    setBusy(true); setError(null);
    const res = await call(`/v1/ads/campaigns/${encodeURIComponent(id)}`, { method: "PATCH", body: { status } });
    setBusy(false);
    if (!res.ok) setError((res.body as { detail?: string } | null)?.detail || `Could not update the campaign (${res.status}).`);
    await load();
  };

  const fundCampaign = async (id: string) => {
    setBusy(true); setError(null);
    const res = await call(`/v1/ads/campaigns/${encodeURIComponent(id)}/fund`, {
      method: "POST", body: { amount_paise: Number(fund.amount_paise) || 0, payment_id: fund.payment_id.trim() },
    });
    setBusy(false);
    if (!res.ok) { setError((res.body as { detail?: string } | null)?.detail || `Funding was refused (${res.status}).`); return; }
    setFundFor(null); setFund({ amount_paise: 0, payment_id: "" });
    await load();
  };

  return (
    <section className="profile-card" aria-label="Sponsored placements">
      <h2 className="h3">Sponsored placements</h2>
      <p className="small dim">
        A campaign is reviewed and prepaid. It starts only when a captured Razorpay payment funds it; editing the
        status cannot activate one. Sponsored cards are never shown in a paid room.
      </p>
      {error && <p className="small" role="alert" style={{ color: "var(--danger, #b42318)" }}>{error}</p>}
      {!loaded ? <p className="small dim" role="status">Loading campaigns…</p> : campaigns.length === 0 ? (
        <p className="small">No campaigns yet.</p>
      ) : (
        <ul className="small" style={{ listStyle: "none", padding: 0, display: "grid", gap: 8 }}>
          {campaigns.map((c) => (
            <li key={c.id} style={{ border: "1px solid var(--rule)", padding: "8px 10px" }}>
              <div style={{ display: "flex", gap: 8, alignItems: "baseline", flexWrap: "wrap" }}>
                <b>{c.title}</b>
                <span className="dim">{c.status}</span>
                <span className="dim">{inr(c.budget_paise)} budget · {inr(c.spent_paise)} spent</span>
              </div>
              <div style={{ display: "flex", gap: 8, marginTop: 6, flexWrap: "wrap" }}>
                {c.status !== "active" && c.status !== "paused" && (
                  <button type="button" className="btn-line" disabled={busy} onClick={() => setFundFor(c.id)}>Fund</button>
                )}
                {c.status === "active" && <button type="button" className="btn-line" disabled={busy} onClick={() => patch(c.id, "paused")}>Pause</button>}
                {c.status === "paused" && <button type="button" className="btn-line" disabled={busy} onClick={() => setFundFor(c.id)}>Fund to resume</button>}
              </div>
              {fundFor === c.id && (
                <div style={{ display: "grid", gap: 6, marginTop: 8 }}>
                  <input type="number" min={1} placeholder="Amount (paise)" value={fund.amount_paise || ""}
                         onChange={(e) => setFund((f) => ({ ...f, amount_paise: Number(e.target.value) }))} />
                  <input placeholder="Captured Razorpay payment id (pay_…)" value={fund.payment_id}
                         onChange={(e) => setFund((f) => ({ ...f, payment_id: e.target.value }))} />
                  <div style={{ display: "flex", gap: 8 }}>
                    <button type="button" className="btn-ink" disabled={busy} onClick={() => void fundCampaign(c.id)}>Book payment</button>
                    <button type="button" className="btn-line" onClick={() => setFundFor(null)}>Cancel</button>
                  </div>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
      <details style={{ marginTop: 10 }}>
        <summary className="small">Create a campaign</summary>
        <div style={{ display: "grid", gap: 6, marginTop: 8 }}>
          <input placeholder="Title" value={form.title} onChange={(e) => setForm((f) => ({ ...f, title: e.target.value }))} />
          <input placeholder="Body (optional)" value={form.body} onChange={(e) => setForm((f) => ({ ...f, body: e.target.value }))} />
          <input placeholder="External URL (optional, checked by url_guard)" value={form.target_url}
                 onChange={(e) => setForm((f) => ({ ...f, target_url: e.target.value }))} />
          <div style={{ display: "flex", gap: 8 }}>
            <input type="number" min={0} placeholder="CPM (paise)" value={form.bid_cpm_paise || ""}
                   onChange={(e) => setForm((f) => ({ ...f, bid_cpm_paise: Number(e.target.value) }))} />
            <input type="number" min={0} placeholder="CPC (paise)" value={form.bid_cpc_paise || ""}
                   onChange={(e) => setForm((f) => ({ ...f, bid_cpc_paise: Number(e.target.value) }))} />
          </div>
          <button type="button" className="btn-ink" disabled={busy || !form.title.trim()} onClick={() => void create()}>
            Create draft
          </button>
        </div>
      </details>
    </section>
  );
}
