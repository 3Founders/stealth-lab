"use client";

import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { MCP_ORIGIN } from "@/lib/connector";

export interface InspectPayload {
  id: string;
  listing_id?: string;
  kind: "tool" | "model";
  slug?: string;
  title: string;
  description: string;
  url?: string;
  auth_url?: string | null;
  pricing_model?: string;
  unit_price_paise?: number;
  context_tokens?: number | null;
  input_per_mtok?: number | null;
  output_per_mtok?: number | null;
  passport: {
    source?: string;
    trust_tier?: string;
    domain_verified?: boolean;
    domain_verified_at?: string | null;
    retention_policy?: string;
    processing_region?: string | null;
    privacy_url?: string | null;
    docs_url?: string | null;
    maintainer_contact?: string | null;
    manifest_sha256?: string | null;
    last_smoke_test_at?: string | null;
    last_smoke_test_ok?: boolean | null;
  };
  telemetry: {
    calls_7d: number;
    success_rate_7d: number | null;
    p50_ms_7d: number | null;
  };
  tools?: Array<{ name: string; definition_sha256: string }>;
  snippet: string;
}

export function trustLabel(source?: string, tier?: string): { text: string; key: string } {
  if (source === "platform") return { text: "Platform", key: "platform" };
  switch (tier) {
    case "verified":
      return { text: "Verified", key: "verified" };
    case "creator_attested":
      return { text: "Creator-Attested", key: "creator_attested" };
    case "drift_pending":
      return { text: "Update Pending", key: "drift_pending" };
    case "quarantined":
      return { text: "Quarantined", key: "quarantined" };
    default:
      return { text: "Unreviewed", key: "unreviewed" };
  }
}

export function retentionLabel(policy?: string): string {
  switch (policy) {
    case "zero_data_retention":
      return "Zero Data Retention";
    case "ephemeral_30d":
      return "Ephemeral (≤30d)";
    case "retains_for_training":
      return "May retain for training";
    default:
      return "Retention undisclosed";
  }
}

export default function CatalogInspectDrawer({
  target,
  onClose,
}: {
  target: { kind: "tool" | "model"; id: string; title?: string } | null;
  onClose: () => void;
}) {
  const [data, setData] = useState<InspectPayload | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState<string | null>(null);

  useEffect(() => {
    if (!target) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [target, onClose]);

  useEffect(() => {
    if (!target) {
      setData(null);
      return;
    }
    let alive = true;
    setLoading(true);
    setError(null);
    const endpoint =
      target.kind === "tool"
        ? `${MCP_ORIGIN}/v1/tools/catalog/${encodeURIComponent(target.id)}/inspect`
        : `${MCP_ORIGIN}/v1/models/catalog/${encodeURIComponent(target.id)}/inspect`;

    fetch(endpoint)
      .then(async (res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return (await res.json()) as InspectPayload;
      })
      .then((payload) => {
        if (alive) setData(payload);
      })
      .catch((err) => {
        if (alive) setError(err instanceof Error ? err.message : "Could not load passport");
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [target]);

  if (!target) return null;

  const copyText = async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(key);
      window.setTimeout(() => setCopied((cur) => (cur === key ? null : cur)), 1600);
    } catch {
      /* clipboard unavailable */
    }
  };

  const badge = data ? trustLabel(data.passport.source, data.passport.trust_tier) : null;

  const drawer = (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={`Inspect ${target.title || target.id}`}
      className="st-catalog-scrim"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
      data-lenis-prevent=""
    >
      <div className="st-inspect-drawer" data-lenis-prevent="">
        <div className="st-inspect-head">
          <div>
            <h3 style={{ margin: 0, fontSize: 18, fontWeight: 500 }}>{data?.title || target.title || target.id}</h3>
            {badge && (
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 6 }}>
                <span className="st-trust-badge" data-tier={badge.key}>
                  {badge.text}
                </span>
                {data?.passport.retention_policy === "zero_data_retention" && (
                  <span className="st-trust-badge" data-tier="zdr">
                    ZDR
                  </span>
                )}
                {data?.passport.domain_verified && (
                  <span className="st-trust-badge" data-tier="verified">
                    Domain Verified
                  </span>
                )}
              </div>
            )}
          </div>
          <button type="button" className="st-btn" onClick={onClose}>
            Close
          </button>
        </div>

        <div className="st-inspect-body" data-lenis-prevent="">
          {loading && (
            <p className="small dim" role="status">
              Loading Verification Passport…
            </p>
          )}
          {error && <p className="small" style={{ color: "#b91c1c" }}>{error}</p>}
          {data && !loading && (
            <>
              <p className="small" style={{ margin: 0, lineHeight: 1.55 }}>
                {data.description}
              </p>

              <div className="st-passport-grid">
                <div className="st-passport-cell">
                  <span className="st-passport-label">Data Handling</span>
                  <strong>{retentionLabel(data.passport.retention_policy)}</strong>
                  {data.passport.processing_region && (
                    <span className="small dim">Region: {data.passport.processing_region}</span>
                  )}
                </div>
                <div className="st-passport-cell">
                  <span className="st-passport-label">7-Day Telemetry</span>
                  {data.telemetry.calls_7d > 0 ? (
                    <strong>
                      {data.telemetry.success_rate_7d !== null
                        ? `${Math.round(data.telemetry.success_rate_7d * 1000) / 10}% ok`
                        : "Active"}
                      {data.telemetry.p50_ms_7d !== null ? ` · ${data.telemetry.p50_ms_7d}ms p50` : ""}
                    </strong>
                  ) : (
                    <strong>New · Ready</strong>
                  )}
                  <span className="small dim">{data.telemetry.calls_7d} calls (7d)</span>
                </div>
                <div className="st-passport-cell">
                  <span className="st-passport-label">Pricing</span>
                  {data.kind === "tool" ? (
                    <strong>
                      {data.pricing_model === "per_call" && (data.unit_price_paise || 0) > 0
                        ? `₹${((data.unit_price_paise || 0) / 100).toFixed(2)} / call`
                        : data.pricing_model === "byo_only"
                          ? "User BYOK / OAuth"
                          : "Free · Zero keys"}
                    </strong>
                  ) : (
                    <strong>
                      {data.input_per_mtok != null && data.output_per_mtok != null
                        ? data.input_per_mtok === 0 && data.output_per_mtok === 0
                          ? "Platform Managed"
                          : `₹${data.input_per_mtok} / ₹${data.output_per_mtok} per MTok`
                        : "Managed / BYOK"}
                    </strong>
                  )}
                  {data.context_tokens && (
                    <span className="small dim">{Math.round(data.context_tokens / 1000)}k context</span>
                  )}
                </div>
                <div className="st-passport-cell">
                  <span className="st-passport-label">Cryptographic Pin</span>
                  <strong style={{ fontFamily: "var(--font-mono, monospace)", fontSize: 12 }}>
                    {data.passport.manifest_sha256 ? data.passport.manifest_sha256.slice(0, 14) + "…" : "Gateway Pinned"}
                  </strong>
                  {data.url && (
                    <span className="small dim" style={{ wordBreak: "break-all" }}>
                      {data.url}
                    </span>
                  )}
                </div>
              </div>

              {(data.passport.privacy_url || data.passport.docs_url || data.passport.maintainer_contact) && (
                <div style={{ display: "flex", gap: 12, flexWrap: "wrap", fontSize: 13 }}>
                  {data.passport.privacy_url && (
                    <a href={data.passport.privacy_url} target="_blank" rel="noreferrer" className="st-link">
                      Privacy Policy ↗
                    </a>
                  )}
                  {data.passport.docs_url && (
                    <a href={data.passport.docs_url} target="_blank" rel="noreferrer" className="st-link">
                      Documentation ↗
                    </a>
                  )}
                  {data.passport.maintainer_contact && (
                    <span className="small dim">Maintainer: {data.passport.maintainer_contact}</span>
                  )}
                </div>
              )}

              {data.kind === "tool" && data.tools && data.tools.length > 0 && (
                <div style={{ display: "grid", gap: 8 }}>
                  <span className="st-passport-label">Pinned Callable Tools ({data.tools.length})</span>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                    {data.tools.map((t) => {
                      const handle = `tool:${data.slug || data.id}/${t.name}`;
                      return (
                        <button
                          key={handle}
                          type="button"
                          className="sw-tool-chip"
                          onClick={() => void copyText(handle, handle)}
                        >
                          {copied === handle ? "✓ Copied" : handle}
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}

              <div style={{ display: "grid", gap: 8 }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span className="st-passport-label">procedure.md Snippet</span>
                  <button
                    type="button"
                    className="st-btn"
                    onClick={() => void copyText("snippet", data.snippet)}
                  >
                    {copied === "snippet" ? "✓ Copied snippet" : "Copy snippet"}
                  </button>
                </div>
                <pre className="st-snippet-pre">{data.snippet}</pre>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );

  return typeof document !== "undefined" ? createPortal(drawer, document.body) : drawer;
}
