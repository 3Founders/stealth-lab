"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import AnimatedHeading from "@/components/AnimatedHeading";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import EndpointVerificationModal from "@/components/studio/EndpointVerificationModal";
import { trustLabel } from "@/components/studio/CatalogInspectDrawer";
import "@/components/studio/studio.css";
import {
  modelsApi, priceLine, spendLine,
  type ModelsPage, type ModelListing, type StoredKey,
} from "@/lib/models-api";
import { springVars } from "@/lib/chat/spring";
import { getAccessToken, getSession, onSessionChange, type Session } from "@/lib/session";
import { submissionsApi, type SubmissionRow } from "@/lib/submissions-api";
import "./models.css";

const QUICK_PRESETS: ReadonlyArray<{ provider: string; name: string; base_url: string; auth_url?: string }> = [
  { provider: "hinoki", name: "Hinoki", base_url: "https://inference.hinoki.security/v1", auth_url: "https://hinoki.security" },
  { provider: "deepinfra", name: "DeepInfra", base_url: "https://api.deepinfra.com/v1/openai", auth_url: "https://deepinfra.com/dash/api_keys" },
  { provider: "together", name: "Together AI", base_url: "https://api.together.xyz/v1" },
  { provider: "groq", name: "Groq", base_url: "https://api.groq.com/openai/v1" },
  { provider: "fireworks", name: "Fireworks AI", base_url: "https://api.fireworks.ai/inference/v1" },
  { provider: "custom", name: "Custom URL", base_url: "" },
];

/**
 * Your models (/account/models) — Slice 17 §4.2B Unified 3-Step Progressive Wizard.
 * Replaces the split "Add a key" + "Add a model" forms with one linked flow (Preset/URL + Key ->
 * Live Probe -> Pick Model & Pricing -> Verification Passport) strictly following docs/design.md
 * (zero-stroke soft elevation) and docs/ios_animation.md (useSlideHighlight, --dg-apple).
 */
export default function ModelsPageView() {
  const [session, setSession] = useState<Session | null | undefined>(undefined);
  const [data, setData] = useState<ModelsPage | null>(null);
  const [ways, setWays] = useState<SubmissionRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState<string | null>(null);
  const [verifyTarget, setVerifyTarget] = useState<{ id: string; label: string; url: string } | null>(null);
  const [showKeys, setShowKeys] = useState(false);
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

  const copyHandle = async (handle: string) => {
    try {
      await navigator.clipboard.writeText(handle);
      setCopied(handle);
      window.setTimeout(() => setCopied((cur) => (cur === handle ? null : cur)), 1600);
    } catch { /* clipboard unavailable */ }
  };

  const revokeKey = async (key: StoredKey) => {
    setBusy(true); setError(null);
    try { await modelsApi.revokeKey(key.id); await load(); }
    catch (e) { setError(String((e as Error)?.message || e)); }
    finally { setBusy(false); }
  };

  const revokeModel = async (m: ModelListing) => {
    setBusy(true); setError(null);
    try { await modelsApi.revokeListing(m.id); await load(); }
    catch (e) { setError(String((e as Error)?.message || e)); }
    finally { setBusy(false); }
  };

  return (
    <div className="mdl-page" style={vars}>
      <section className="page-hero frame grid">
        <div className="marker caption" style={{ gridColumn: "1 / -1" }}><b>ACCOUNT · MODELS</b></div>
        <h1 className="display"><AnimatedHeading>Your models</AnimatedHeading></h1>
        <p className="lead">
          Connect any OpenAI-compatible provider (like Hinoki, DeepInfra, or your own vLLM host), verify its passport,
          and use <code>[model][&lt;id&gt;]</code> inside any <code>procedure.md</code>.
        </p>
      </section>

      <section className="frame grid" style={{ paddingBottom: 120 }}>
        <div className="mdl-stack">
          {session === undefined && <p className="mdl-muted" role="status">Checking your session…</p>}
          {session === null && <p className="mdl-muted">Sign in to connect and verify custom models.</p>}
          {error && <p role="alert" className="mdl-alert">{error}</p>}

          {session && data && (
            <>
              <UnifiedAddModelWizard
                data={data}
                ways={ways}
                busy={busy}
                setBusy={setBusy}
                setError={setError}
                onSaved={async (created) => {
                  await load();
                  if (created) setVerifyTarget(created);
                }}
              />

              <section className="mdl-card" aria-labelledby="models-yours">
                <div className="mdl-card-head">
                  <div>
                    <h2 className="h3" id="models-yours">Your models</h2>
                    <p className="mdl-muted">
                      Click any handle to copy it into <code>procedure.md</code>, or open its Passport to run a smoke test and verify your domain.
                    </p>
                  </div>
                  <Link href="/studio?tab=catalog" className="mdl-btn">Open Studio Catalog ↗</Link>
                </div>

                {data.models.length === 0 ? (
                  <p className="mdl-muted">No custom models added yet. Connect a provider above (e.g. Hinoki) in under 60 seconds.</p>
                ) : (
                  <ul className="mdl-list">
                    {data.models.map((m) => {
                      const badge = trustLabel("creator", m.trust_tier);
                      const handle = `[model][${m.model}]`;
                      const boundKey = data.keys.find((k) => k.id === m.provider_key);
                      return (
                        <li key={m.id} className="mdl-item">
                          <div className="mdl-item-row" style={{ justifyContent: "space-between" }}>
                            <div className="mdl-item-row">
                              <b>{m.display_name || m.model}</b>
                              <span className="st-trust-badge" data-tier={badge.key}>{badge.text}</span>
                              {m.retention_policy === "zero_data_retention" && (
                                <span className="st-trust-badge" data-tier="zdr">ZDR</span>
                              )}
                              {m.visibility && <span className="mdl-pill">{m.visibility}</span>}
                              <span className="mdl-muted">{priceLine(m)}</span>
                            </div>
                            <div className="mdl-item-row">
                              <button type="button" className="sw-tool-chip" onClick={() => void copyHandle(handle)}>
                                {copied === handle ? "✓ Copied" : handle}
                              </button>
                              <button
                                type="button"
                                className="mdl-btn"
                                onClick={() =>
                                  setVerifyTarget({
                                    id: m.id,
                                    label: m.display_name || m.model,
                                    url: m.base_url || boundKey?.base_url || "",
                                  })
                                }
                              >
                                {m.trust_tier === "verified" ? "Passport" : "Verify & Smoke Test"}
                              </button>
                              <button type="button" className="mdl-btn" disabled={busy} onClick={() => void revokeModel(m)}>
                                Remove
                              </button>
                            </div>
                          </div>
                          <span className="mdl-muted">
                            {boundKey ? `Routed via ${boundKey.provider} (${boundKey.base_url})` : m.base_url || "Platform / BYOK"}
                            {m.context_tokens ? ` · ${m.context_tokens.toLocaleString("en-IN")} ctx` : ""}
                          </span>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </section>

              <section className="mdl-card" aria-labelledby="models-keys">
                <div className="mdl-card-head">
                  <div>
                    <h2 className="h3" id="models-keys">Saved provider keys ({data.keys.length})</h2>
                    <p className="mdl-muted">{data.notice}</p>
                  </div>
                  <button type="button" className="mdl-btn" onClick={() => setShowKeys((v) => !v)}>
                    {showKeys ? "Hide keys" : "Manage keys"}
                  </button>
                </div>
                {showKeys && (
                  data.keys.length === 0 ? (
                    <p className="mdl-muted">No provider keys stored yet.</p>
                  ) : (
                    <ul className="mdl-list">
                      {data.keys.map((k) => (
                        <li key={k.id} className="mdl-item">
                          <div className="mdl-item-row" style={{ justifyContent: "space-between" }}>
                            <div className="mdl-item-row">
                              <b>{k.provider}</b>
                              <code>{k.key_hint}</code>
                              <span className="mdl-muted">{k.label || "no label"}</span>
                              <span className="mdl-pill">
                                {k.scope === "way" ? "for one Way" : k.scope === "chat" ? "for chat" : "for runs"}
                              </span>
                            </div>
                            <button type="button" className="mdl-btn" disabled={busy} onClick={() => void revokeKey(k)}>
                              Revoke
                            </button>
                          </div>
                          <span className="mdl-muted">Sent only to {k.base_url} · {spendLine(k.spend)}</span>
                        </li>
                      ))}
                    </ul>
                  )
                )}
              </section>

              <section className="mdl-card" aria-labelledby="models-platform">
                <div>
                  <h2 className="h3" id="models-platform">keळ&apos;s built-in models</h2>
                  <p className="mdl-muted">{data.platform.rule}</p>
                </div>
                <p className="mdl-muted">
                  Default: <b>{data.platform.default.provider}</b>
                  {data.platform.default.base_url ? <> ({data.platform.default.base_url})</> : null}. Use <code>[model][auto]</code> for zero-key runs.
                </p>
              </section>
            </>
          )}
        </div>
      </section>

      <EndpointVerificationModal
        open={Boolean(verifyTarget)}
        initialKind="model"
        initialStep={3}
        initialEndpointId={verifyTarget?.id || null}
        initialLabel={verifyTarget?.label || ""}
        initialUrl={verifyTarget?.url || ""}
        onClose={() => setVerifyTarget(null)}
        onPublished={() => void load()}
      />
    </div>
  );
}

function UnifiedAddModelWizard({
  data,
  ways,
  busy,
  setBusy,
  setError,
  onSaved,
}: {
  data: ModelsPage;
  ways: SubmissionRow[];
  busy: boolean;
  setBusy: (v: boolean) => void;
  setError: (v: string | null) => void;
  onSaved: (created?: { id: string; label: string; url: string }) => Promise<void>;
}) {
  const [wizardStep, setWizardStep] = useState<1 | 2>(1);
  const [provider, setProvider] = useState("hinoki");
  const [baseUrl, setBaseUrl] = useState("https://inference.hinoki.security/v1");
  const [authUrl, setAuthUrl] = useState("https://hinoki.security");
  const [apiKey, setApiKey] = useState("");
  const [existingKeyId, setExistingKeyId] = useState("");
  const [probing, setProbing] = useState(false);
  const [probeMsg, setProbeMsg] = useState("");
  const [probedModels, setProbedModels] = useState<string[]>([]);

  // Step 2: Pick model & pricing
  const [modelId, setModelId] = useState("");
  const [displayName, setDisplayName] = useState("Hinoki");
  const [visibility, setVisibility] = useState<"public" | "private">("public");
  const [scope, setScope] = useState<"runs" | "way" | "chat">("runs");
  const [wayRowId, setWayRowId] = useState("");
  const [inputPerMtok, setInputPerMtok] = useState("");
  const [outputPerMtok, setOutputPerMtok] = useState("");
  const [contextTokens, setContextTokens] = useState("");
  const [showAdvanced, setShowAdvanced] = useState(false);

  const highlightSteps = useSlideHighlight();
  const slideSteps = highlightSteps(".st-seg-btn", '[aria-selected="true"]');
  const highlightVis = useSlideHighlight();
  const slideVis = highlightVis(".st-seg-btn", '[aria-pressed="true"]');

  const selectPreset = (p: (typeof QUICK_PRESETS)[number]) => {
    setProvider(p.provider === "custom" ? "" : p.provider);
    setBaseUrl(p.base_url);
    setAuthUrl(p.auth_url || "");
    setDisplayName(p.provider === "custom" ? "" : p.name);
    setProbedModels([]);
    setProbeMsg("");
  };

  const runProbe = async () => {
    const clean = baseUrl.trim();
    if (!clean || probing) return;
    setProbing(true);
    setProbeMsg("");
    setError(null);
    try {
      const res = await modelsApi.probe(clean, apiKey || undefined);
      setProbedModels(res.models);
      if (res.models.length > 0 && !modelId) setModelId(res.models[0]);
      setProbeMsg(
        res.auth_required && res.models.length === 0
          ? "Endpoint reachable (401) — paste your API key above and click Probe Models again to list models, or continue to type a model ID."
          : `Reachable — discovered ${res.models.length} model${res.models.length === 1 ? "" : "s"}.`,
      );
    } catch (e) {
      setProbeMsg(String((e as Error)?.message || e));
    } finally {
      setProbing(false);
    }
  };

  const saveAll = async () => {
    if (!modelId.trim()) return;
    setBusy(true);
    setError(null);
    try {
      let keyId: string | null = existingKeyId || null;
      const isDeepInfra =
        provider.trim().toLowerCase() === "deepinfra" || baseUrl.trim().toLowerCase().includes("api.deepinfra.com");
      if (!isDeepInfra && !keyId && !apiKey.trim()) {
        setError("Non-DeepInfra model endpoints require your own API key.");
        setBusy(false);
        return;
      }
      if (!isDeepInfra && !keyId && apiKey.trim()) {
        const cleanProv = (provider.trim() || "custom").toLowerCase().replace(/[^a-z0-9_-]+/g, "");
        const savedKey = await modelsApi.addKey({
          provider: cleanProv,
          base_url: baseUrl.trim(),
          api_key: apiKey.trim(),
          label: displayName.trim() || cleanProv,
          scope,
          way_row_id: scope === "way" ? wayRowId.trim() || null : null,
          auth_url: authUrl.trim() || null,
        });
        keyId = savedKey.id;
      }
      const num = (v: string) => (v.trim() === "" ? null : Number(v));
      const created = await modelsApi.addListing({
        model: modelId.trim(),
        display_name: displayName.trim() || modelId.trim(),
        context_tokens: num(contextTokens),
        input_per_mtok: num(inputPerMtok),
        output_per_mtok: num(outputPerMtok),
        provider_key: isDeepInfra ? null : keyId,
        base_url: isDeepInfra ? "https://api.deepinfra.com/v1/openai" : baseUrl.trim() || null,
        visibility,
        use_platform_keys: isDeepInfra,
      });
      setApiKey("");
      setModelId("");
      setWizardStep(1);
      await onSaved({
        id: created.id,
        label: created.display_name || created.model,
        url: baseUrl.trim(),
      });
    } catch (e) {
      setError(String((e as Error)?.message || e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="mdl-card" aria-labelledby="models-wizard">
      <div className="mdl-card-head">
        <div>
          <h2 className="h3" id="models-wizard">Connect &amp; publish a model</h2>
          <p className="mdl-muted">
            One unified flow: connect your endpoint (Hinoki, DeepInfra, vLLM…), pick a model, then run a live canary smoke test to earn a Verified badge.
          </p>
        </div>
        <div className="st-seg" role="tablist" aria-label="Model wizard step" ref={slideSteps}>
          <button type="button" role="tab" className="st-seg-btn" aria-selected={wizardStep === 1} onClick={() => setWizardStep(1)}>
            1. Connect Endpoint
          </button>
          <button type="button" role="tab" className="st-seg-btn" aria-selected={wizardStep === 2} onClick={() => setWizardStep(2)}>
            2. Model &amp; Pricing
          </button>
        </div>
      </div>

      {wizardStep === 1 && (
        <div className="mdl-form">
          <div className="st-preset-row" role="group" aria-label="Provider presets">
            {QUICK_PRESETS.map((p) => {
              const active = p.provider === "custom" ? !QUICK_PRESETS.slice(0, -1).some((x) => x.provider === provider) : provider === p.provider;
              return (
                <button
                  key={p.provider}
                  type="button"
                  className="sw-tool-chip"
                  data-active={active ? "true" : undefined}
                  onClick={() => selectPreset(p)}
                >
                  {p.name}
                </button>
              );
            })}
          </div>

          <div className="mdl-grid">
            <label className="mdl-field">Provider slug
              <input className="mdl-input" value={provider} placeholder="hinoki" onChange={(e) => setProvider(e.target.value)} />
            </label>
            <label className="mdl-field">Base URL (OpenAI-compatible)
              <input className="mdl-input" value={baseUrl} placeholder="https://inference.hinoki.security/v1" onChange={(e) => setBaseUrl(e.target.value)} />
            </label>
            <label className="mdl-field">API Key (encrypted at rest; never sent to sandboxes)
              <input className="mdl-input" type="password" autoComplete="off" value={apiKey} placeholder="Paste key (or pick a saved key below)" onChange={(e) => setApiKey(e.target.value)} />
            </label>
          </div>

          {data.keys.length > 0 && !apiKey && (
            <label className="mdl-field">Or reuse a saved key
              <select className="mdl-input" value={existingKeyId} onChange={(e) => setExistingKeyId(e.target.value)}>
                <option value="">Use new API key above…</option>
                {data.keys.map((k) => (
                  <option key={k.id} value={k.id}>{k.provider} · {k.key_hint} ({k.base_url})</option>
                ))}
              </select>
            </label>
          )}

          <div className="mdl-item-row" style={{ justifyContent: "space-between" }}>
            <div className="mdl-item-row">
              <button type="button" className="mdl-btn" disabled={busy || probing || !baseUrl.trim()} onClick={() => void runProbe()}>
                {probing ? "Probing…" : "Probe Models"}
              </button>
              {probeMsg && <span className="mdl-muted" role="status">{probeMsg}</span>}
            </div>
            <button type="button" className="mdl-btn mdl-btn-primary" disabled={!baseUrl.trim()} onClick={() => setWizardStep(2)}>
              Continue to Pick Model →
            </button>
          </div>

          {probedModels.length > 0 && (
            <div className="st-preset-row" aria-label="models discovered on this endpoint">
              {probedModels.slice(0, 14).map((mid) => (
                <button
                  key={mid}
                  type="button"
                  className="sw-tool-chip"
                  data-active={modelId === mid ? "true" : undefined}
                  onClick={() => {
                    setModelId(mid);
                    setWizardStep(2);
                  }}
                >
                  {modelId === mid ? `✓ ${mid}` : mid}
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      {wizardStep === 2 && (
        <div className="mdl-form">
          {probedModels.length > 0 && (
            <div style={{ display: "grid", gap: 6 }}>
              <span className="st-passport-label">Discovered models (click to select)</span>
              <div className="st-preset-row">
                {probedModels.slice(0, 12).map((mid) => (
                  <button key={mid} type="button" className="sw-tool-chip" data-active={modelId === mid ? "true" : undefined} onClick={() => setModelId(mid)}>
                    {modelId === mid ? `✓ ${mid}` : mid}
                  </button>
                ))}
              </div>
            </div>
          )}

          <div className="mdl-grid">
            <label className="mdl-field">Model ID (exact handle for [model][&lt;id&gt;])
              <input className="mdl-input" value={modelId} placeholder="hinoki/auto" onChange={(e) => setModelId(e.target.value)} />
            </label>
            <label className="mdl-field">Display Name
              <input className="mdl-input" value={displayName} placeholder="Hinoki Router" onChange={(e) => setDisplayName(e.target.value)} />
            </label>
            <label className="mdl-field">Input $ / MTok (optional)
              <input className="mdl-input" type="number" step="0.01" value={inputPerMtok} placeholder="Leave blank for free/unpriced" onChange={(e) => setInputPerMtok(e.target.value)} />
            </label>
            <label className="mdl-field">Output $ / MTok (optional)
              <input className="mdl-input" type="number" step="0.01" value={outputPerMtok} placeholder="Leave blank for free/unpriced" onChange={(e) => setOutputPerMtok(e.target.value)} />
            </label>
          </div>

          <div className="mdl-item-row" style={{ justifyContent: "space-between" }}>
            <div className="st-seg" role="group" aria-label="Visibility" ref={slideVis}>
              <button type="button" className="st-seg-btn" aria-pressed={visibility === "public"} onClick={() => setVisibility("public")}>
                Public in Catalog
              </button>
              <button type="button" className="st-seg-btn" aria-pressed={visibility === "private"} onClick={() => setVisibility("private")}>
                Private (my Ways)
              </button>
            </div>
            <button type="button" className="mdl-btn" onClick={() => setShowAdvanced((v) => !v)}>
              {showAdvanced ? "Hide Advanced" : "Advanced (Scope & Context)"}
            </button>
          </div>

          {showAdvanced && (
            <div className="mdl-grid">
              <label className="mdl-field">Key Scope
                <select className="mdl-input" value={scope} onChange={(e) => setScope(e.target.value as typeof scope)}>
                  <option value="runs">All runs &amp; public Ways</option>
                  <option value="way">One specific Way</option>
                  <option value="chat">Chat only</option>
                </select>
              </label>
              {scope === "way" && (
                <label className="mdl-field">Bound Way
                  <select className="mdl-input" value={wayRowId} onChange={(e) => setWayRowId(e.target.value)}>
                    <option value="">Choose one of your Ways…</option>
                    {ways.map((w) => <option key={w.id} value={w.id}>{w.goal_name}</option>)}
                  </select>
                </label>
              )}
              <label className="mdl-field">Context Window (tokens)
                <input className="mdl-input" type="number" value={contextTokens} placeholder="128000" onChange={(e) => setContextTokens(e.target.value)} />
              </label>
              <label className="mdl-field">Auth / API-Keys Page URL
                <input className="mdl-input" type="url" value={authUrl} placeholder="https://hinoki.ai" onChange={(e) => setAuthUrl(e.target.value)} />
              </label>
            </div>
          )}

          <div className="mdl-item-row" style={{ justifyContent: "space-between" }}>
            <button type="button" className="mdl-btn" onClick={() => setWizardStep(1)}>← Back</button>
            <button
              type="button"
              className="mdl-btn mdl-btn-primary"
              disabled={busy || !modelId.trim()}
              onClick={() => void saveAll()}
            >
              {busy ? "Saving…" : "Save & Open Verification Passport →"}
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
