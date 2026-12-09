"use client";
import { useCallback, useEffect, useState } from "react";
import AnimatedHeading from "@/components/AnimatedHeading";
import {
  modelsApi, priceLine, spendLine, suggestedBaseUrl,
  type ModelsPage, type ModelListing, type StoredKey,
} from "@/lib/models-api";
import { getSession, onSessionChange, type Session } from "@/lib/session";

const input = {
  width: "100%", padding: "8px 10px", border: "1px solid var(--rule, #ddd)", borderRadius: 6,
  font: "inherit", fontSize: 14, background: "transparent", color: "inherit",
} as const;
const row = { display: "grid", gap: 10, gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))" } as const;
const card = {
  display: "grid", gap: 16, padding: 22, border: "1px solid var(--rule, #ddd)", borderRadius: 12,
} as const;
const button = { font: "inherit", fontSize: 13, padding: "6px 14px", border: "1px solid var(--rule, #ddd)",
  borderRadius: 999, background: "transparent", color: "inherit", cursor: "pointer" } as const;
const muted = { fontSize: 13, opacity: 0.7, lineHeight: 1.6, margin: 0 } as const;

/**
 * Your models (/account/models): kell's models, your keys, and the models you brought (S03 §3.6).
 *
 * The two rules of this page, said where a person needs them rather than in a help article:
 *   * kell's models need no key. A Way runs on them unless it names another, and a Way that names one runs on that one
 *     or says it could not (it is never quietly swapped for a cheaper model).
 *   * a key stored here can be decrypted by kell while a run uses it. That is the price of running on kell's servers,
 *     and a Way's step runs there, not in the browser.
 */
export default function ModelsPageView() {
  const [session, setSession] = useState<Session | null | undefined>(undefined);
  const [data, setData] = useState<ModelsPage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    getSession().then((s) => { if (live) setSession(s); });
    const off = onSessionChange((s) => { if (live) setSession(s); });
    return () => { live = false; off(); };
  }, []);

  const load = useCallback(async () => {
    setError(null);
    try {
      setData(await modelsApi.load());
    } catch (e) {
      const status = (e as { status?: number }).status;
      setError(status === 401 ? "Your session has ended. Sign in again." : String((e as Error)?.message || e));
    }
  }, []);
  useEffect(() => { if (session) void load(); }, [session, load]);

  return (
    <>
      <section className="page-hero frame grid">
        <div className="marker caption" style={{ gridColumn: "1 / -1" }}><b>ACCOUNT</b></div>
        <h1 className="display"><AnimatedHeading>Your models</AnimatedHeading></h1>
        <p className="lead">What runs your Ways, what you can bring, and what it has cost.</p>
      </section>
      <section className="frame grid" style={{ paddingBottom: 120 }}>
        <div style={{ gridColumn: "1 / span 12", display: "grid", gap: 28 }}>
          {session === undefined && <p style={muted} role="status">Checking your session…</p>}
          {session === null && <p style={muted}>Sign in to see and change your models.</p>}
          {error && <p role="alert" style={{ ...muted, color: "var(--bad, #b00)" }}>{error}</p>}
          {session && data && (
            <>
              <PlatformSection data={data} />
              <KeysSection data={data} busy={busy} setBusy={setBusy} reload={load} setError={setError} />
              <ListingsSection data={data} busy={busy} setBusy={setBusy} reload={load} setError={setError} />
            </>
          )}
        </div>
      </section>
    </>
  );
}

function PlatformSection({ data }: { data: ModelsPage }) {
  return (
    <section style={card} aria-labelledby="models-platform">
      <div>
        <h2 className="h3" id="models-platform">kell&apos;s models</h2>
        <p style={muted}>{data.platform.rule}</p>
      </div>
      <p style={muted}>
        Default: <b>{data.platform.default.provider}</b>
        {data.platform.default.base_url ? <> ({data.platform.default.base_url})</> : null}. You need no key for these.
      </p>
      <ul style={{ display: "grid", gap: 6, margin: 0, padding: 0, listStyle: "none" }}>
        {data.platform.providers.map((p) => (
          <li key={p.provider} style={{ display: "flex", gap: 10, flexWrap: "wrap", fontSize: 14 }}>
            <b>{p.name}</b>
            <code style={{ opacity: 0.7 }}>{p.base_url}</code>
          </li>
        ))}
      </ul>
    </section>
  );
}

const EMPTY_KEY: { provider: string; base_url: string; api_key: string; label: string;
  scope: "chat" | "runs" | "way"; way_row_id: string } = {
  provider: "", base_url: "", api_key: "", label: "", scope: "runs", way_row_id: "",
};

function KeysSection({ data, busy, setBusy, reload, setError }: {
  data: ModelsPage; busy: boolean; setBusy: (v: boolean) => void; reload: () => Promise<void>;
  setError: (v: string | null) => void;
}) {
  const [form, setForm] = useState({ ...EMPTY_KEY });

  const save = async () => {
    setBusy(true); setError(null);
    try {
      await modelsApi.addKey({
        provider: form.provider.trim(), base_url: form.base_url.trim(), api_key: form.api_key,
        label: form.label.trim(), scope: form.scope,
        way_row_id: form.scope === "way" ? form.way_row_id.trim() || null : null,
      });
      setForm({ ...EMPTY_KEY });       // the key is not kept in this page's state once it is stored
      await reload();
    } catch (e) {
      setError(String((e as Error)?.message || e));
    } finally { setBusy(false); }
  };

  const revoke = async (key: StoredKey) => {
    setBusy(true); setError(null);
    try { await modelsApi.revokeKey(key.id); await reload(); }
    catch (e) { setError(String((e as Error)?.message || e)); }
    finally { setBusy(false); }
  };

  return (
    <section style={card} aria-labelledby="models-keys">
      <div>
        <h2 className="h3" id="models-keys">Your keys</h2>
        <p style={muted}>{data.notice}</p>
      </div>

      {data.keys.length === 0 ? <p style={muted}>No keys yet.</p> : (
        <ul style={{ display: "grid", gap: 12, margin: 0, padding: 0, listStyle: "none" }}>
          {data.keys.map((k) => (
            <li key={k.id} style={{ display: "grid", gap: 4, paddingTop: 12, borderTop: "1px solid var(--rule, #eee)" }}>
              <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "baseline" }}>
                <b>{k.provider}</b>
                <code>{k.key_hint}</code>
                <span style={muted}>{k.label || "no label"}</span>
                <span style={muted}>
                  {k.scope === "way" ? "for one Way" : k.scope === "chat" ? "for chat" : "for your runs"}
                </span>
              </div>
              <span style={muted}>sent only to {k.base_url}</span>
              <span style={muted}>{spendLine(k.spend)}</span>
              <div>
                <button type="button" style={button} disabled={busy} onClick={() => void revoke(k)}>Revoke</button>
              </div>
            </li>
          ))}
        </ul>
      )}

      <div style={{ display: "grid", gap: 10 }}>
        <h3 className="h3" style={{ fontSize: 15 }}>Add a key</h3>
        <div style={row}>
          <label style={muted}>Provider
            <input style={input} value={form.provider} list="models-providers" placeholder="deepinfra"
              onChange={(e) => {
                const provider = e.target.value;
                setForm((f) => ({ ...f, provider, base_url: f.base_url || suggestedBaseUrl(provider, data.platform.providers) }));
              }} />
          </label>
          <label style={muted}>Base URL
            <input style={input} value={form.base_url} placeholder="https://api.deepinfra.com/v1/openai"
              onChange={(e) => setForm((f) => ({ ...f, base_url: e.target.value }))} />
          </label>
          <label style={muted}>Key
            <input style={input} type="password" value={form.api_key} autoComplete="off"
              onChange={(e) => setForm((f) => ({ ...f, api_key: e.target.value }))} />
          </label>
          <label style={muted}>Label (optional)
            <input style={input} value={form.label} placeholder="personal"
              onChange={(e) => setForm((f) => ({ ...f, label: e.target.value }))} />
          </label>
          <label style={muted}>Used for
            <select style={input} value={form.scope}
              onChange={(e) => setForm((f) => ({ ...f, scope: e.target.value as typeof f.scope }))}>
              <option value="runs">your runs</option>
              <option value="chat">chat</option>
              <option value="way">one Way</option>
            </select>
          </label>
          {form.scope === "way" && (
            <label style={muted}>The Way it belongs to
              <input style={input} value={form.way_row_id} placeholder="the Way's procedure id"
                onChange={(e) => setForm((f) => ({ ...f, way_row_id: e.target.value }))} />
            </label>
          )}
        </div>
        <datalist id="models-providers">
          {data.platform.providers.map((p) => <option key={p.provider} value={p.provider}>{p.name}</option>)}
        </datalist>
        <div>
          <button type="button" style={button} disabled={busy || !form.provider.trim() || !form.base_url.trim() || !form.api_key}
            onClick={() => void save()}>
            {busy ? "Saving…" : "Save key"}
          </button>
        </div>
      </div>
    </section>
  );
}

const EMPTY_MODEL = { model: "", display_name: "", context_tokens: "", input_per_mtok: "", output_per_mtok: "" };

function ListingsSection({ data, busy, setBusy, reload, setError }: {
  data: ModelsPage; busy: boolean; setBusy: (v: boolean) => void; reload: () => Promise<void>;
  setError: (v: string | null) => void;
}) {
  const [form, setForm] = useState({ ...EMPTY_MODEL });
  const num = (v: string) => (v.trim() === "" ? null : Number(v));

  const save = async () => {
    setBusy(true); setError(null);
    try {
      await modelsApi.addListing({
        model: form.model.trim(), display_name: form.display_name.trim(),
        context_tokens: num(form.context_tokens), input_per_mtok: num(form.input_per_mtok),
        output_per_mtok: num(form.output_per_mtok),
      });
      setForm({ ...EMPTY_MODEL });
      await reload();
    } catch (e) {
      setError(String((e as Error)?.message || e));
    } finally { setBusy(false); }
  };

  const revoke = async (m: ModelListing) => {
    setBusy(true); setError(null);
    try { await modelsApi.revokeListing(m.id); await reload(); }
    catch (e) { setError(String((e as Error)?.message || e)); }
    finally { setBusy(false); }
  };

  return (
    <section style={card} aria-labelledby="models-yours">
      <div>
        <h2 className="h3" id="models-yours">Your models</h2>
        <p style={muted}>
          A model you have access to elsewhere. Give both prices and a Way can be priced from it; leave them blank and
          it stays usable but <b>unpriced</b> — a Way may not be priced from an unpriced model.
        </p>
      </div>

      {data.models.length === 0 ? <p style={muted}>No models of your own yet.</p> : (
        <ul style={{ display: "grid", gap: 12, margin: 0, padding: 0, listStyle: "none" }}>
          {data.models.map((m) => (
            <li key={m.id} style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "baseline",
              paddingTop: 12, borderTop: "1px solid var(--rule, #eee)" }}>
              <b>{m.display_name || m.model}</b>
              <code>{m.model}</code>
              <span style={muted}>{priceLine(m)}</span>
              {m.context_tokens ? <span style={muted}>{m.context_tokens.toLocaleString("en-IN")} tokens of context</span> : null}
              <button type="button" style={button} disabled={busy} onClick={() => void revoke(m)}>Remove</button>
            </li>
          ))}
        </ul>
      )}

      <div style={{ display: "grid", gap: 10 }}>
        <h3 className="h3" style={{ fontSize: 15 }}>Add a model</h3>
        <div style={row}>
          <label style={muted}>Model id
            <input style={input} value={form.model} placeholder="acme/large-1"
              onChange={(e) => setForm((f) => ({ ...f, model: e.target.value }))} />
          </label>
          <label style={muted}>Name (optional)
            <input style={input} value={form.display_name}
              onChange={(e) => setForm((f) => ({ ...f, display_name: e.target.value }))} />
          </label>
          <label style={muted}>Context tokens (optional)
            <input style={input} type="number" value={form.context_tokens}
              onChange={(e) => setForm((f) => ({ ...f, context_tokens: e.target.value }))} />
          </label>
          <label style={muted}>$ per Mtok in (optional)
            <input style={input} type="number" step="0.01" value={form.input_per_mtok}
              onChange={(e) => setForm((f) => ({ ...f, input_per_mtok: e.target.value }))} />
          </label>
          <label style={muted}>$ per Mtok out (optional)
            <input style={input} type="number" step="0.01" value={form.output_per_mtok}
              onChange={(e) => setForm((f) => ({ ...f, output_per_mtok: e.target.value }))} />
          </label>
        </div>
        <div>
          <button type="button" style={button} disabled={busy || !form.model.trim()} onClick={() => void save()}>
            {busy ? "Saving…" : "Save model"}
          </button>
        </div>
      </div>
    </section>
  );
}
