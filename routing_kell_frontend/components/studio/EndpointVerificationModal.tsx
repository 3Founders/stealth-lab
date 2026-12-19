"use client";

import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import { MCP_ORIGIN } from "@/lib/connector";
import { getAccessToken } from "@/lib/session";

type EndpointKind = "tool" | "model";
type RetentionPolicy = "zero_data_retention" | "ephemeral_30d" | "retains_for_training" | "unknown";

const MODEL_PRESETS: ReadonlyArray<{ provider: string; name: string; base_url: string }> = [
  { provider: "hinoki", name: "Hinoki", base_url: "https://inference.hinoki.security/v1" },
  { provider: "deepinfra", name: "DeepInfra", base_url: "https://api.deepinfra.com/v1/openai" },
  { provider: "together", name: "Together AI", base_url: "https://api.together.xyz/v1" },
  { provider: "groq", name: "Groq", base_url: "https://api.groq.com/openai/v1" },
  { provider: "fireworks", name: "Fireworks AI", base_url: "https://api.fireworks.ai/inference/v1" },
];

interface ProbeResult {
  ok: boolean;
  code?: string | null;
  error?: string | null;
  hint?: string | null;
  endpoint_kind?: EndpointKind;
  kind?: "remote_mcp" | "https";
  shape?: string;
  url?: string;
  auth_required?: boolean;
  oauth_supported?: boolean;
  tools?: Array<{ name: string; description?: string }>;
  models?: string[];
  vet?: { allowed: boolean; risk: string; findings: Array<{ code: string; detail: string }> };
}

interface DomainChallenge {
  host: string;
  nonce: string;
  well_known_url: string;
  dns_txt_record: string;
}

/**
 * Unified 3-step Creator Verification Screen (Slice 17 §§4.1–4.2):
 *   Step 1: Preset (Hinoki, DeepInfra, …) or Paste https:// URL (+ optional key) -> live 6-shape Auto-Probe
 *   Step 2: Register, Access & Price (binds key + model/tool atomically)
 *   Step 3: Verification Passport (ZDR, live Canary Smoke Test, Attest & Publish, optional Domain Proof)
 */
export default function EndpointVerificationModal({
  open,
  initialKind = "tool",
  initialUrl = "",
  initialModelId = "",
  initialEndpointId = null,
  initialStep = 1,
  initialLabel = "",
  onClose,
  onPublished,
}: {
  open: boolean;
  initialKind?: EndpointKind;
  initialUrl?: string;
  initialModelId?: string;
  initialEndpointId?: string | null;
  initialStep?: 1 | 2 | 3;
  initialLabel?: string;
  onClose: () => void;
  onPublished?: (info?: { kind: EndpointKind; handle: string; url: string }) => void;
}) {
  const [kind, setKind] = useState<EndpointKind>(initialKind);
  const [step, setStep] = useState<1 | 2 | 3>(initialStep);
  const [providerSlug, setProviderSlug] = useState("");
  const [url, setUrl] = useState(initialUrl);
  const [probing, setProbing] = useState(false);
  const [probe, setProbe] = useState<ProbeResult | null>(null);

  // Step 2: Register, Access & Price
  const [label, setLabel] = useState(initialLabel);
  const [modelId, setModelId] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [usePlatformKeys, setUsePlatformKeys] = useState(false);
  const [deepinfraMatches, setDeepinfraMatches] = useState<string[]>([]);
  const [pricingModel, setPricingModel] = useState<"free" | "per_call" | "byo_only" | "platform_keys">("free");
  const [unitPriceRupees, setUnitPriceRupees] = useState("0.25");
  const [inputPerMtok, setInputPerMtok] = useState("0.50");
  const [outputPerMtok, setOutputPerMtok] = useState("1.50");
  const [visibility, setVisibility] = useState<"private" | "public">("public");
  const [manualToolName, setManualToolName] = useState("run");
  const [registering, setRegistering] = useState(false);
  const [registeredId, setRegisteredId] = useState<string | null>(initialEndpointId);

  // Step 3: Passport, Smoke Test & Domain Proof
  const [description, setDescription] = useState("");
  const [retentionPolicy, setRetentionPolicy] = useState<RetentionPolicy>("zero_data_retention");
  const [processingRegion, setProcessingRegion] = useState("US/EU");
  const [privacyUrl, setPrivacyUrl] = useState("");
  const [maintainerContact, setMaintainerContact] = useState("");
  const [attestedAccurate, setAttestedAccurate] = useState(true);
  const [smokeStatus, setSmokeStatus] = useState<{ ok: boolean; latency_ms?: number; detail: string } | null>(null);
  const [smoking, setSmoking] = useState(false);
  const [attesting, setAttesting] = useState(false);
  const [trustTier, setTrustTier] = useState<string>("unreviewed");
  const [challenge, setChallenge] = useState<DomainChallenge | null>(null);
  const [verifyingDomain, setVerifyingDomain] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const highlight = useSlideHighlight();
  const slideKind = highlight(".st-seg-btn", '[aria-selected="true"]');

  useEffect(() => {
    if (!open) return;
    setKind(initialKind);
    setStep(initialStep);
    setRegisteredId(initialEndpointId);
    if (initialUrl) setUrl(initialUrl);
    if (initialModelId) setModelId(initialModelId);
    if (initialLabel) setLabel(initialLabel);
    setError(null);
    setSmokeStatus(null);
    setChallenge(null);
  }, [open, initialKind, initialUrl, initialModelId, initialEndpointId, initialStep, initialLabel]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  useEffect(() => {
    if (!open || kind !== "model" || !usePlatformKeys) return;
    let live = true;
    const timer = window.setTimeout(() => {
      const q = modelId.trim();
      const params = new URLSearchParams({ q: q || "deepinfra", limit: "12" });
      void fetch(`${MCP_ORIGIN}/v1/models/catalog?${params.toString()}`)
        .then((r) => (r.ok ? r.json() : null))
        .then((body: { models?: Array<{ id: string; origin?: string }> } | null) => {
          if (!live || !body?.models) return;
          const ids = body.models
            .filter((m) => m.origin === "DEEPINFRA")
            .map((m) => m.id)
            .slice(0, 10);
          setDeepinfraMatches(ids);
        })
        .catch(() => {
          /* best-effort */
        });
    }, 150);
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [open, kind, usePlatformKeys, modelId]);

  if (!open) return null;

  const authedFetch = async (path: string, init: RequestInit = {}) => {
    const token = await getAccessToken();
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
      ...(init.headers as Record<string, string> | undefined),
    };
    if (token) headers.Authorization = `Bearer ${token}`;
    return fetch(`${MCP_ORIGIN}${path}`, { ...init, headers });
  };

  const applyModelPreset = (preset: { provider: string; name: string; base_url: string }) => {
    setKind("model");
    setProviderSlug(preset.provider);
    setLabel(preset.name);
    setUrl(preset.base_url);
    setProbe(null);
    setError(null);
    if (preset.provider === "deepinfra") {
      setUsePlatformKeys(true);
      setPricingModel("platform_keys");
    } else {
      setUsePlatformKeys(false);
      if (pricingModel === "platform_keys") setPricingModel("free");
    }
  };

  const runProbe = async () => {
    const clean = url.trim();
    if (!clean) return;
    setError(null);
    setProbing(true);
    try {
      const res = await authedFetch("/v1/endpoints/probe", {
        method: "POST",
        body: JSON.stringify({
          url: clean,
          kind_hint: kind,
          ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
        }),
      });
      const body = (await res.json()) as ProbeResult & { detail?: string };
      if (!res.ok) {
        setError(body.detail || `Probe failed (HTTP ${res.status})`);
        return;
      }
      setProbe(body);
      if (body.endpoint_kind) setKind(body.endpoint_kind);
      if (body.ok) {
        try {
          const host = new URL(clean).hostname.replace(/^www\./, "");
          if (!label) setLabel(host.split(".")[0] || host);
        } catch {
          /* ignore */
        }
        if (body.models && body.models.length > 0 && !modelId) {
          setModelId(body.models[0]);
        }
        if (body.auth_required && !apiKey.trim() && body.endpoint_kind === "tool") {
          setPricingModel("byo_only");
        }
      } else {
        setError(body.error || "Endpoint rejected by security probe.");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not reach probe endpoint");
    } finally {
      setProbing(false);
    }
  };

  const registerEndpoint = async () => {
    setError(null);
    setRegistering(true);
    try {
      if (kind === "tool") {
        const toolKind = probe?.kind || "remote_mcp";
        const unitPaise = pricingModel === "per_call" ? Math.max(0, Math.round(Number(unitPriceRupees || 0) * 100)) : 0;
        const payload: Record<string, unknown> = {
          label: label.trim() || "Custom Tool",
          kind: toolKind,
          url: url.trim(),
          visibility,
          pricing_model: pricingModel,
          unit_price_paise: unitPaise,
          auto_approve: true,
        };
        if (toolKind === "https" && (!probe?.tools || probe.tools.length === 0)) {
          payload.manual_tools = [
            {
              name: manualToolName.trim() || "run",
              description: description.trim() || `Invoke ${label.trim() || url.trim()}`,
              inputSchema: { type: "object", properties: { query: { type: "string" } } },
            },
          ];
        }
        const res = await authedFetch("/v1/tools", { method: "POST", body: JSON.stringify(payload) });
        const body = (await res.json()) as { id?: string; detail?: string | { message?: string } };
        if (!res.ok || !body.id) {
          const msg = typeof body.detail === "string" ? body.detail : body.detail?.message || `HTTP ${res.status}`;
          setError(msg);
          return;
        }
        if (apiKey.trim()) {
          await authedFetch(`/v1/tools/${body.id}/credentials`, {
            method: "POST",
            body: JSON.stringify({ secret: apiKey.trim(), kind: "bearer" }),
          });
        }
        setRegisteredId(body.id);
        setStep(3);
      } else {
        let providerKeyId: string | null = null;
        const usingKellKeys = usePlatformKeys || pricingModel === "platform_keys";
        if (!usingKellKeys && apiKey.trim()) {
          const derivedProvider =
            providerSlug || (label.trim() || "custom").toLowerCase().replace(/[^a-z0-9_-]+/g, "") || "custom";
          const keyRes = await authedFetch("/v1/account/models/keys", {
            method: "POST",
            body: JSON.stringify({
              provider: derivedProvider,
              base_url: url.trim().replace(/\/+$/, ""),
              api_key: apiKey.trim(),
              label: label.trim() || derivedProvider,
              scope: "runs",
            }),
          });
          const keyBody = (await keyRes.json()) as { id?: string; detail?: string };
          if (!keyRes.ok) {
            setError(keyBody.detail || `Key save failed (HTTP ${keyRes.status})`);
            return;
          }
          providerKeyId = keyBody.id || null;
        }
        const mRes = await authedFetch("/v1/account/models/listings", {
          method: "POST",
          body: JSON.stringify({
            model: modelId.trim() || label.trim(),
            display_name: label.trim() || modelId.trim(),
            input_per_mtok: !usingKellKeys && pricingModel === "per_call" ? Number(inputPerMtok || 0) : null,
            output_per_mtok: !usingKellKeys && pricingModel === "per_call" ? Number(outputPerMtok || 0) : null,
            provider_key: usingKellKeys ? null : providerKeyId,
            base_url: usingKellKeys
              ? "https://api.deepinfra.com/v1/openai"
              : url.trim().replace(/\/+$/, "") || null,
            visibility,
            use_platform_keys: usingKellKeys,
          }),
        });
        const mBody = (await mRes.json()) as { id?: string; detail?: string };
        if (!mRes.ok || !mBody.id) {
          setError(mBody.detail || `Model registration failed (HTTP ${mRes.status})`);
          return;
        }
        setRegisteredId(mBody.id);
        setStep(3);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Registration failed");
    } finally {
      setRegistering(false);
    }
  };

  const runSmokeTest = async () => {
    if (!registeredId) return;
    setError(null);
    setSmoking(true);
    try {
      const res = await authedFetch(`/v1/endpoints/${kind}/${registeredId}/smoke-test`, { method: "POST" });
      const body = (await res.json()) as { ok?: boolean; latency_ms?: number; tool_count?: number; error?: string; detail?: string };
      if (!res.ok) {
        setSmokeStatus({ ok: false, detail: body.detail || `HTTP ${res.status}` });
        return;
      }
      setSmokeStatus({
        ok: Boolean(body.ok),
        latency_ms: body.latency_ms,
        detail: body.ok
          ? kind === "tool"
            ? `Passed semantic vet & manifest pin (${body.tool_count || 0} tools · ${body.latency_ms || 0}ms)`
            : `Passed 3-probe behavioral fingerprint (${body.latency_ms || 0}ms)`
          : body.error || "Smoke test failed",
      });
    } catch (err) {
      setSmokeStatus({ ok: false, detail: err instanceof Error ? err.message : "Smoke test error" });
    } finally {
      setSmoking(false);
    }
  };

  const submitAttestation = async () => {
    if (!registeredId) return;
    setError(null);
    setAttesting(true);
    try {
      const res = await authedFetch(`/v1/endpoints/${kind}/${registeredId}/attest`, {
        method: "POST",
        body: JSON.stringify({
          description: description.trim(),
          maintainer_contact: maintainerContact.trim(),
          privacy_url: privacyUrl.trim() || null,
          retention_policy: retentionPolicy,
          processing_region: processingRegion.trim(),
          visibility,
          pricing_model: kind === "tool" ? pricingModel : undefined,
          unit_price_paise:
            kind === "tool" && pricingModel === "per_call" ? Math.round(Number(unitPriceRupees || 0) * 100) : undefined,
          base_url: kind === "model" ? url.trim() || undefined : undefined,
          attested_accurate: attestedAccurate,
        }),
      });
      const body = (await res.json()) as { trust_tier?: string; detail?: string };
      if (!res.ok) {
        setError(body.detail || `Attestation failed (HTTP ${res.status})`);
        return;
      }
      setTrustTier(body.trust_tier || "creator_attested");
      const firstTool = probe?.tools?.[0]?.name || manualToolName.trim() || "run";
      onPublished?.({
        kind,
        handle: kind === "model" ? modelId.trim() || label.trim() : `tool:${registeredId}/${firstTool}`,
        url: url.trim(),
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Attestation failed");
    } finally {
      setAttesting(false);
    }
  };

  const requestDomainChallenge = async () => {
    if (!registeredId) return;
    setError(null);
    const res = await authedFetch(`/v1/endpoints/${kind}/${registeredId}/domain-challenge`, { method: "POST" });
    const body = (await res.json()) as DomainChallenge & { detail?: string };
    if (!res.ok) {
      setError(body.detail || "Could not generate domain challenge");
      return;
    }
    setChallenge(body);
  };

  const verifyDomain = async (method: "well_known" | "dns_txt") => {
    if (!registeredId) return;
    setError(null);
    setVerifyingDomain(true);
    try {
      const res = await authedFetch(`/v1/endpoints/${kind}/${registeredId}/verify-domain`, {
        method: "POST",
        body: JSON.stringify({ method }),
      });
      const body = (await res.json()) as { verified?: boolean; trust_tier?: string; detail?: string };
      if (!res.ok || !body.verified) {
        setError(body.detail || "Domain proof not found yet");
        return;
      }
      setTrustTier("verified");
      onPublished?.();
    } finally {
      setVerifyingDomain(false);
    }
  };

  const modal = (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Register and Verify Endpoint"
      className="st-catalog-scrim"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
      data-lenis-prevent=""
    >
      <div className="st-verify-sheet" data-lenis-prevent="">
        <div className="st-inspect-head">
          <div>
            <h3 style={{ margin: 0, fontSize: 18, fontWeight: 500 }}>
              {initialEndpointId ? `Verify ${label || kind}` : "Register & Verify Endpoint"}
            </h3>
            <p className="small dim" style={{ margin: "4px 0 0" }}>
              Step {step} of 3 · {step === 1 ? "Connect & Auto-Probe" : step === 2 ? "Access & Pricing" : "Passport & Verification"}
            </p>
          </div>
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            {step === 1 && !initialEndpointId && (
              <div className="st-seg" role="tablist" aria-label="Endpoint kind" ref={slideKind}>
                <button type="button" role="tab" className="st-seg-btn" aria-selected={kind === "tool"} onClick={() => setKind("tool")}>
                  Tool / MCP
                </button>
                <button type="button" role="tab" className="st-seg-btn" aria-selected={kind === "model"} onClick={() => setKind("model")}>
                  Custom Model
                </button>
              </div>
            )}
            <button type="button" className="st-btn" onClick={onClose}>
              Close
            </button>
          </div>
        </div>

        <div className="st-inspect-body" data-lenis-prevent="">
          {error && (
            <div className="st-verify-alert" data-tone="error" role="alert">
              {error}
            </div>
          )}

          {step === 1 && (
            <div style={{ display: "grid", gap: 14 }}>
              {kind === "model" && (
                <div style={{ display: "grid", gap: 6 }}>
                  <span className="st-passport-label">Quick Presets (OpenAI-Compatible)</span>
                  <div className="st-preset-row">
                    {MODEL_PRESETS.map((p) => (
                      <button
                        key={p.provider}
                        type="button"
                        className="sw-tool-chip"
                        data-active={providerSlug === p.provider ? "true" : undefined}
                        onClick={() => applyModelPreset(p)}
                      >
                        {p.name}
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {kind === "model" && (providerSlug === "deepinfra" || url.toLowerCase().includes("api.deepinfra.com")) && (
                <div className="st-verify-alert" data-tone="ok" style={{ display: "grid", gap: 10 }}>
                  <label style={{ display: "flex", alignItems: "center", gap: 8, cursor: "pointer", fontSize: 13.5, fontWeight: 500 }}>
                    <input
                      type="checkbox"
                      checked={usePlatformKeys}
                      onChange={(e) => {
                        const checked = e.target.checked;
                        setUsePlatformKeys(checked);
                        setPricingModel(checked ? "platform_keys" : "free");
                      }}
                    />
                    <span>Use keळ&apos;s DeepInfra keys (billed to users per run — no API key needed)</span>
                  </label>
                  {usePlatformKeys && (
                    <>
                      <label className="st-field-label">
                        <span>DeepInfra Model Name (just enter the model ID)</span>
                        <input
                          className="st-catalog-search"
                          value={modelId}
                          onChange={(e) => {
                            setModelId(e.target.value);
                            if (!label || label === "DeepInfra") setLabel(e.target.value);
                          }}
                          placeholder="e.g. Qwen/Qwen3.6-27B or deepseek-ai/DeepSeek-V4.1-Flash-1214"
                        />
                      </label>
                      {deepinfraMatches.length > 0 && (
                        <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                          {deepinfraMatches.map((mid) => (
                            <button
                              key={mid}
                              type="button"
                              className="sw-tool-chip"
                              onClick={() => {
                                setModelId(mid);
                                setLabel(mid);
                              }}
                            >
                              {modelId === mid ? `✓ ${mid}` : mid}
                            </button>
                          ))}
                        </div>
                      )}
                    </>
                  )}
                </div>
              )}

              {!(kind === "model" && usePlatformKeys) && (
                <label className="st-field-label">
                  <span>{kind === "tool" ? "MCP, OpenAPI, or HTTPS Tool URL" : "OpenAI-Compatible Model Base URL"}</span>
                  <div style={{ display: "flex", gap: 8 }}>
                    <input
                      className="st-catalog-search"
                      value={url}
                      onChange={(e) => {
                        const nextUrl = e.target.value;
                        setUrl(nextUrl);
                        if (kind === "model" && nextUrl.toLowerCase().includes("api.deepinfra.com")) {
                          setProviderSlug("deepinfra");
                          setUsePlatformKeys(true);
                          setPricingModel("platform_keys");
                        } else {
                          setProviderSlug("");
                        }
                      }}
                      placeholder={kind === "tool" ? "https://mcp.example.com/mcp" : "https://inference.hinoki.security/v1"}
                    />
                    <button type="button" className="st-btn st-btn-primary" disabled={probing || !url.trim()} onClick={() => void runProbe()}>
                      {probing ? "Probing…" : "Probe"}
                    </button>
                  </div>
                </label>
              )}

              {!(kind === "model" && usePlatformKeys) && (kind === "model" || probe?.auth_required) && (
                <label className="st-field-label">
                  <span>API Key (optional — pass now to fetch live models from auth-gated endpoints like Hinoki)</span>
                  <input
                    className="st-catalog-search"
                    type="password"
                    autoComplete="off"
                    value={apiKey}
                    onChange={(e) => setApiKey(e.target.value)}
                    placeholder="Paste API key, then click Probe to list models"
                  />
                </label>
              )}

              {probe && (
                <div className="st-verify-alert" data-tone={probe.ok ? "ok" : "error"}>
                  <strong>
                    {probe.ok
                      ? `✓ Reachable (${probe.shape || kind})`
                      : `✕ Rejected (${probe.code || "blocked"})`}
                  </strong>
                  {probe.hint && <p className="small" style={{ margin: "4px 0 0" }}>{probe.hint}</p>}
                  {probe.tools && probe.tools.length > 0 && (
                    <p className="small dim" style={{ margin: "6px 0 0" }}>
                      Discovered {probe.tools.length} tool(s): {probe.tools.slice(0, 6).map((t) => t.name).join(", ")}
                    </p>
                  )}
                  {probe.models && probe.models.length > 0 && (
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 8 }}>
                      {probe.models.slice(0, 10).map((mid) => (
                        <button
                          key={mid}
                          type="button"
                          className="sw-tool-chip"
                          onClick={() => setModelId(mid)}
                        >
                          {modelId === mid ? `✓ ${mid}` : mid}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              )}

              <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
                <button
                  type="button"
                  className="st-btn st-btn-primary"
                  disabled={kind === "model" && usePlatformKeys ? !modelId.trim() : !probe?.ok}
                  onClick={() => setStep(2)}
                >
                  Continue to Access &amp; Pricing →
                </button>
              </div>
            </div>
          )}

          {step === 2 && (
            <div style={{ display: "grid", gap: 14 }}>
              <div className="st-passport-grid">
                <label className="st-field-label">
                  <span>Display Name</span>
                  <input className="st-catalog-search" value={label} onChange={(e) => setLabel(e.target.value)} placeholder="e.g. Hinoki" />
                </label>
                {kind === "model" ? (
                  <label className="st-field-label">
                    <span>Model ID (used as [model][&lt;id&gt;] in procedure.md)</span>
                    <input className="st-catalog-search" value={modelId} onChange={(e) => setModelId(e.target.value)} placeholder="e.g. hinoki/auto" />
                  </label>
                ) : (
                  probe?.kind === "https" && (!probe.tools || probe.tools.length === 0) && (
                    <label className="st-field-label">
                      <span>Tool Function Name</span>
                      <input className="st-catalog-search" value={manualToolName} onChange={(e) => setManualToolName(e.target.value)} placeholder="run" />
                    </label>
                  )
                )}
              </div>

              {kind === "model" && probe?.models && probe.models.length > 0 && (
                <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                  {probe.models.slice(0, 12).map((mid) => (
                    <button key={mid} type="button" className="sw-tool-chip" onClick={() => setModelId(mid)}>
                      {modelId === mid ? `✓ ${mid}` : mid}
                    </button>
                  ))}
                </div>
              )}

              <div className="st-passport-grid">
                <label className="st-field-label">
                  <span>Who Pays?</span>
                  <select
                    className="st-catalog-search"
                    value={pricingModel}
                    onChange={(e) => {
                      const val = e.target.value as "free" | "per_call" | "byo_only" | "platform_keys";
                      setPricingModel(val);
                      setUsePlatformKeys(val === "platform_keys");
                    }}
                  >
                    {kind === "model" && (providerSlug === "deepinfra" || url.toLowerCase().includes("api.deepinfra.com")) && (
                      <option value="platform_keys">Use keळ&apos;s keys (billed to users per run)</option>
                    )}
                    <option value="free">Free / Creator pays</option>
                    <option value="per_call">{kind === "tool" ? "Pay-per-call (₹)" : "Pay-per-MTok ($ USD)"}</option>
                    <option value="byo_only">User BYOK / OAuth</option>
                  </select>
                </label>
                <label className="st-field-label">
                  <span>Visibility</span>
                  <select className="st-catalog-search" value={visibility} onChange={(e) => setVisibility(e.target.value as "private" | "public")}>
                    <option value="public">Public in Studio Catalog</option>
                    <option value="private">Private (my Ways only)</option>
                  </select>
                </label>
              </div>

              {pricingModel === "per_call" && kind === "tool" && (
                <label className="st-field-label">
                  <span>Price per Call (₹ INR)</span>
                  <input className="st-catalog-search" type="number" step="0.05" min="0" value={unitPriceRupees} onChange={(e) => setUnitPriceRupees(e.target.value)} />
                </label>
              )}

              {pricingModel === "per_call" && kind === "model" && (
                <div className="st-passport-grid">
                  <label className="st-field-label">
                    <span>Input $ / MTok (USD)</span>
                    <input className="st-catalog-search" type="number" step="0.05" min="0" value={inputPerMtok} onChange={(e) => setInputPerMtok(e.target.value)} />
                  </label>
                  <label className="st-field-label">
                    <span>Output $ / MTok (USD)</span>
                    <input className="st-catalog-search" type="number" step="0.05" min="0" value={outputPerMtok} onChange={(e) => setOutputPerMtok(e.target.value)} />
                  </label>
                </div>
              )}

              {pricingModel === "platform_keys" && kind === "model" ? (
                <div className="st-verify-alert" data-tone="ok">
                  Runs via <b>keळ&apos;s DeepInfra keys</b>. Live DeepInfra token pricing and context window are attached automatically, and users pay for usage per run.
                </div>
              ) : (
                <label className="st-field-label">
                  <span>
                    {kind === "model"
                      ? "Provider API Key (required for non-DeepInfra endpoints — stored AES-256-GCM encrypted in keळ vault)"
                      : "Provider API Key (stored AES-256-GCM encrypted in keळ vault, never sent to sandboxes)"}
                  </span>
                  <input
                    className="st-catalog-search"
                    type="password"
                    autoComplete="off"
                    value={apiKey}
                    onChange={(e) => setApiKey(e.target.value)}
                    placeholder={kind === "model" || probe?.auth_required ? "Paste your API key" : "Leave blank if keyless"}
                  />
                </label>
              )}

              <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
                <button type="button" className="st-btn" onClick={() => setStep(1)}>
                  ← Back
                </button>
                <button
                  type="button"
                  className="st-btn st-btn-primary"
                  disabled={
                    registering ||
                    (kind === "model" && (!modelId.trim() || (!usePlatformKeys && pricingModel !== "platform_keys" && !apiKey.trim())))
                  }
                  onClick={() => void registerEndpoint()}
                >
                  {registering ? "Registering…" : "Save & Open Passport →"}
                </button>
              </div>
            </div>
          )}

          {step === 3 && (
            <div style={{ display: "grid", gap: 14 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <span className="st-trust-badge" data-tier={trustTier}>
                  Current tier: {trustTier.replace("_", " ")}
                </span>
                <button type="button" className="st-btn" disabled={smoking} onClick={() => void runSmokeTest()}>
                  {smoking ? "Running Canary…" : "Run Canary Smoke Test"}
                </button>
              </div>

              {smokeStatus && (
                <div className="st-verify-alert" data-tone={smokeStatus.ok ? "ok" : "error"}>
                  {smokeStatus.ok ? "✓ " : "✕ "}
                  {smokeStatus.detail}
                </div>
              )}

              <label className="st-field-label">
                <span>Short Description</span>
                <input
                  className="st-catalog-search"
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  placeholder="What does this endpoint do for a Way?"
                />
              </label>

              <div className="st-passport-grid">
                <label className="st-field-label">
                  <span>Data Retention (ZDR Contract)</span>
                  <select className="st-catalog-search" value={retentionPolicy} onChange={(e) => setRetentionPolicy(e.target.value as RetentionPolicy)}>
                    <option value="zero_data_retention">Zero Data Retention (ZDR)</option>
                    <option value="ephemeral_30d">Ephemeral logs (≤30 days)</option>
                    <option value="retains_for_training">Retains for training</option>
                    <option value="unknown">Undisclosed</option>
                  </select>
                </label>
                <label className="st-field-label">
                  <span>Processing Region</span>
                  <input className="st-catalog-search" value={processingRegion} onChange={(e) => setProcessingRegion(e.target.value)} placeholder="US / EU / IN" />
                </label>
              </div>

              <div className="st-passport-grid">
                <label className="st-field-label">
                  <span>Privacy Policy URL</span>
                  <input className="st-catalog-search" value={privacyUrl} onChange={(e) => setPrivacyUrl(e.target.value)} placeholder="https://hinoki.ai/privacy" />
                </label>
                <label className="st-field-label">
                  <span>Maintainer Contact</span>
                  <input className="st-catalog-search" value={maintainerContact} onChange={(e) => setMaintainerContact(e.target.value)} placeholder="security@example.com" />
                </label>
              </div>

              <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
                <input type="checkbox" checked={attestedAccurate} onChange={(e) => setAttestedAccurate(e.target.checked)} />
                <span>I attest this endpoint accurately declares its data retention and contains no hidden prompt directives.</span>
              </label>

              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <button type="button" className="st-btn" onClick={() => void requestDomainChallenge()}>
                  Upgrade to Verified (Domain Proof)
                </button>
                <button
                  type="button"
                  className="st-btn st-btn-primary"
                  disabled={attesting || !attestedAccurate}
                  onClick={() => void submitAttestation()}
                >
                  {attesting ? "Publishing…" : "Attest & Publish to Catalog"}
                </button>
              </div>

              {challenge && (
                <div className="st-verify-alert" data-tone="ok">
                  <strong>Prove ownership of {challenge.host}</strong>
                  <p className="small" style={{ margin: "6px 0" }}>
                    Host <code>{challenge.nonce}</code> at <code>{challenge.well_known_url}</code> OR add DNS TXT:
                    <br />
                    <code>{challenge.dns_txt_record}</code>
                  </p>
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 8 }}>
                    <button type="button" className="st-btn" disabled={verifyingDomain} onClick={() => void verifyDomain("well_known")}>
                      Verify /.well-known
                    </button>
                    <button type="button" className="st-btn" disabled={verifyingDomain} onClick={() => void verifyDomain("dns_txt")}>
                      Verify DNS TXT
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );

  return typeof document !== "undefined" ? createPortal(modal, document.body) : modal;
}
