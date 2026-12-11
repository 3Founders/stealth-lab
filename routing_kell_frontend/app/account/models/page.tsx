"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import AnimatedHeading from "@/components/AnimatedHeading";
import {
  modelsApi, priceLine, spendLine, suggestedBaseUrl,
  type ModelsPage, type ModelListing, type StoredKey,
} from "@/lib/models-api";
import { springVars } from "@/lib/chat/spring";
import { getAccessToken, getSession, onSessionChange, type Session } from "@/lib/session";
import { submissionsApi, type SubmissionRow } from "@/lib/submissions-api";
import "./models.css";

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
  const [ways, setWays] = useState<SubmissionRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const vars = useMemo(() => springVars(), []);
  const subApi = useMemo(() => submissionsApi({ token: getAccessToken }), []);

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

  useEffect(() => {
    if (!session) return;
    void load();
    void subApi.list().then(setWays).catch(() => setWays([]));
  }, [session, load, subApi]);

  return (
    <div className="mdl-page" style={vars}>
      <section className="page-hero frame grid">
        <div className="marker caption" style={{ gridColumn: "1 / -1" }}><b>ACCOUNT</b></div>
        <h1 className="display"><AnimatedHeading>Your models</AnimatedHeading></h1>
        <p className="lead">What runs your Ways, what you can bring, and what it has cost.</p>
      </section>
      <section className="frame grid" style={{ paddingBottom: 120 }}>
        <div className="mdl-stack">
          {session === undefined && <p className="mdl-muted" role="status">Checking your session…</p>}
          {session === null && <p className="mdl-muted">Sign in to see and change your models.</p>}
          {error && <p role="alert" className="mdl-alert">{error}</p>}
          {session && data && (
            <>
              <PlatformSection data={data} />
              <KeysSection data={data} ways={ways} busy={busy} setBusy={setBusy} reload={load} setError={setError} />
              <ListingsSection data={data} busy={busy} setBusy={setBusy} reload={load} setError={setError} />
            </>
          )}
        </div>
      </section>
    </div>
  );
}

function PlatformSection({ data }: { data: ModelsPage }) {
  return (
    <section className="mdl-card" aria-labelledby="models-platform">
      <div>
        <h2 className="h3" id="models-platform">kell&apos;s models</h2>
        <p className="mdl-muted">{data.platform.rule}</p>
      </div>
      <p className="mdl-muted">
        Default: <b>{data.platform.default.provider}</b>
        {data.platform.default.base_url ? <> ({data.platform.default.base_url})</> : null}. You need no key for these.
      </p>
      <ul className="mdl-list">
        {data.platform.providers.map((p) => (
          <li key={p.provider} className="mdl-item">
            <div className="mdl-item-row">
              <b>{p.name}</b>
              <code className="mdl-muted">{p.base_url}</code>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

const EMPTY_KEY: { provider: string; base_url: string; api_key: string; label: string;
  scope: "chat" | "runs" | "way"; way_row_id: string; auth_url: string } = {
  provider: "", base_url: "", api_key: "", label: "", scope: "runs", way_row_id: "", auth_url: "",
};

function KeysSection({ data, ways, busy, setBusy, reload, setError }: {
  data: ModelsPage; ways: SubmissionRow[]; busy: boolean; setBusy: (v: boolean) => void; reload: () => Promise<void>;
  setError: (v: string | null) => void;
}) {
  const [form, setForm] = useState({ ...EMPTY_KEY });
  const [detecting, setDetecting] = useState(false);
  const [detected, setDetected] = useState("");
  const [probed, setProbed] = useState<string[]>([]);

  const detect = async () => {
    const target = form.base_url.trim();
    if (!target || detecting) return;
    setDetecting(true); setDetected(""); setProbed([]);
    try {
      const p = await modelsApi.probe(target);
      setProbed(p.models);
      setDetected(p.auth_required
        ? `Reachable — this endpoint needs a key${p.models.length ? ` (${p.models.length} models need auth to list)` : ""}.`
        : `Reachable — ${p.models.length} model${p.models.length === 1 ? "" : "s"} found.`);
    } catch (e) {
      setDetected(String((e as Error)?.message || e));
    } finally { setDetecting(false); }
  };

  const save = async () => {
    setBusy(true); setError(null);
    try {
      await modelsApi.addKey({
        provider: form.provider.trim(), base_url: form.base_url.trim(), api_key: form.api_key,
        label: form.label.trim(), scope: form.scope,
        way_row_id: form.scope === "way" ? form.way_row_id.trim() || null : null,
        auth_url: form.auth_url.trim() || null,
      });
      setForm({ ...EMPTY_KEY });       // the key is not kept in this page's state once it is stored
      setDetected(""); setProbed([]);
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
    <section className="mdl-card" aria-labelledby="models-keys">
      <div>
        <h2 className="h3" id="models-keys">Your keys</h2>
        <p className="mdl-muted">{data.notice}</p>
      </div>

      {data.keys.length === 0 ? <p className="mdl-muted">No keys yet.</p> : (
        <ul className="mdl-list">
          {data.keys.map((k) => (
            <li key={k.id} className="mdl-item">
              <div className="mdl-item-row">
                <b>{k.provider}</b>
                <code>{k.key_hint}</code>
                <span className="mdl-muted">{k.label || "no label"}</span>
                <span className="mdl-pill">
                  {k.scope === "way" ? "for one Way" : k.scope === "chat" ? "for chat" : "for your runs"}
                </span>
              </div>
              <span className="mdl-muted">sent only to {k.base_url}</span>
              {k.auth_url ? (
                <a className="mdl-muted" href={k.auth_url} target="_blank" rel="noreferrer">Get a key</a>
              ) : null}
              <span className="mdl-muted">{spendLine(k.spend)}</span>
              <div>
                <button type="button" className="mdl-btn" disabled={busy} onClick={() => void revoke(k)}>Revoke</button>
              </div>
            </li>
          ))}
        </ul>
      )}

      <div className="mdl-form">
        <h3 className="h3" style={{ fontSize: 15 }}>Add a key</h3>
        <div className="mdl-grid">
          <label className="mdl-field">Provider
            <input className="mdl-input" value={form.provider} list="models-providers" placeholder="deepinfra"
              onChange={(e) => {
                const provider = e.target.value;
                setForm((f) => ({ ...f, provider, base_url: f.base_url || suggestedBaseUrl(provider, data.platform.providers) }));
              }} />
          </label>
          <label className="mdl-field">Base URL
            <input className="mdl-input" value={form.base_url} placeholder="https://api.deepinfra.com/v1/openai"
              onChange={(e) => setForm((f) => ({ ...f, base_url: e.target.value }))} />
          </label>
          <label className="mdl-field">Key
            <input className="mdl-input" type="password" value={form.api_key} autoComplete="off"
              onChange={(e) => setForm((f) => ({ ...f, api_key: e.target.value }))} />
          </label>
          <label className="mdl-field">Auth / API-keys URL (optional)
            <input className="mdl-input" type="url" value={form.auth_url} placeholder="https://dashboard.example.ai"
              onChange={(e) => setForm((f) => ({ ...f, auth_url: e.target.value }))} />
          </label>
          <label className="mdl-field">Label (optional)
            <input className="mdl-input" value={form.label} placeholder="personal"
              onChange={(e) => setForm((f) => ({ ...f, label: e.target.value }))} />
          </label>
          <label className="mdl-field">Used for
            <select className="mdl-input" value={form.scope}
              onChange={(e) => setForm((f) => ({ ...f, scope: e.target.value as typeof f.scope }))}>
              <option value="runs">your runs</option>
              <option value="chat">chat</option>
              <option value="way">one Way</option>
            </select>
          </label>
          {form.scope === "way" && (
            <label className="mdl-field">The Way it belongs to
              {ways.length > 0 ? (
                <select
                  className="mdl-input"
                  value={form.way_row_id}
                  onChange={(e) => setForm((f) => ({ ...f, way_row_id: e.target.value }))}
                >
                  <option value="">Choose one of your Ways…</option>
                  {ways.map((w) => (
                    <option key={w.id} value={w.id}>{w.goal_name}</option>
                  ))}
                </select>
              ) : (
                <input className="mdl-input" value={form.way_row_id} placeholder="the Way's procedure id"
                  onChange={(e) => setForm((f) => ({ ...f, way_row_id: e.target.value }))} />
              )}
            </label>
          )}
        </div>
        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
          <button type="button" className="mdl-btn" disabled={busy || detecting || !form.base_url.trim()}
                  onClick={() => void detect()}>
            {detecting ? "Detecting…" : "Detect models"}
          </button>
          {detected && <span className="mdl-muted" role="status">{detected}</span>}
        </div>
        {probed.length > 0 && (
          <ul className="mdl-list" aria-label="models discovered on this endpoint">
            {probed.slice(0, 12).map((id) => (
              <li key={id} className="mdl-item"><code>{id}</code></li>
            ))}
          </ul>
        )}
        <datalist id="models-providers">
          {data.platform.providers.map((p) => <option key={p.provider} value={p.provider}>{p.name}</option>)}
        </datalist>
        <div>
          <button
            type="button"
            className="mdl-btn mdl-btn-primary"
            disabled={busy || !form.provider.trim() || !form.base_url.trim() || !form.api_key}
            onClick={() => void save()}
          >
            {busy ? "Saving…" : "Save key"}
          </button>
        </div>
      </div>
    </section>
  );
}

const EMPTY_MODEL: {
  model: string; display_name: string; context_tokens: string;
  input_per_mtok: string; output_per_mtok: string; visibility: "private" | "public";
} = {
  model: "", display_name: "", context_tokens: "", input_per_mtok: "", output_per_mtok: "", visibility: "private",
};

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
        output_per_mtok: num(form.output_per_mtok), visibility: form.visibility,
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
    <section className="mdl-card" aria-labelledby="models-yours">
      <div>
        <h2 className="h3" id="models-yours">Your models</h2>
        <p className="mdl-muted">
          A model you have access to elsewhere. Give both prices and a Way can be priced from it; leave them blank and
          it stays usable but <b>unpriced</b> — a Way may not be priced from an unpriced model.
        </p>
      </div>

      {data.models.length === 0 ? <p className="mdl-muted">No models of your own yet.</p> : (
        <ul className="mdl-list">
          {data.models.map((m) => (
            <li key={m.id} className="mdl-item">
              <div className="mdl-item-row">
                <b>{m.display_name || m.model}</b>
                <code>{m.model}</code>
                {m.visibility && <span className="mdl-pill">{m.visibility}</span>}
                <span className="mdl-muted">{priceLine(m)}</span>
                {m.context_tokens ? <span className="mdl-muted">{m.context_tokens.toLocaleString("en-IN")} tokens of context</span> : null}
                <button type="button" className="mdl-btn" disabled={busy} onClick={() => void revoke(m)}>Remove</button>
              </div>
            </li>
          ))}
        </ul>
      )}

      <div className="mdl-form">
        <h3 className="h3" style={{ fontSize: 15 }}>Add a model</h3>
        <div className="mdl-grid">
          <label className="mdl-field">Model id
            <input className="mdl-input" value={form.model} placeholder="acme/large-1"
              onChange={(e) => setForm((f) => ({ ...f, model: e.target.value }))} />
          </label>
          <label className="mdl-field">Name (optional)
            <input className="mdl-input" value={form.display_name}
              onChange={(e) => setForm((f) => ({ ...f, display_name: e.target.value }))} />
          </label>
          <label className="mdl-field">Context tokens (optional)
            <input className="mdl-input" type="number" value={form.context_tokens}
              onChange={(e) => setForm((f) => ({ ...f, context_tokens: e.target.value }))} />
          </label>
          <label className="mdl-field">$ per Mtok in (optional)
            <input className="mdl-input" type="number" step="0.01" value={form.input_per_mtok}
              onChange={(e) => setForm((f) => ({ ...f, input_per_mtok: e.target.value }))} />
          </label>
          <label className="mdl-field">$ per Mtok out (optional)
            <input className="mdl-input" type="number" step="0.01" value={form.output_per_mtok}
              onChange={(e) => setForm((f) => ({ ...f, output_per_mtok: e.target.value }))} />
          </label>
          <label className="mdl-field">Visibility
            <select className="mdl-input" value={form.visibility}
              onChange={(e) => setForm((f) => ({ ...f, visibility: e.target.value as "private" | "public" }))}>
              <option value="private">Private (only my runs)</option>
              <option value="public">Public (list in catalog &amp; Ways)</option>
            </select>
          </label>
        </div>
        <div>
          <button type="button" className="mdl-btn mdl-btn-primary" disabled={busy || !form.model.trim()} onClick={() => void save()}>
            {busy ? "Saving…" : "Save model"}
          </button>
        </div>
      </div>
    </section>
  );
}
