"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import { MCP_ORIGIN } from "@/lib/connector";
import { formatInrPaise, formatModelMtokUsd } from "@/lib/money";
import CatalogInspectDrawer, { trustLabel } from "./CatalogInspectDrawer";
import EndpointVerificationModal from "./EndpointVerificationModal";

interface CatalogToolItem {
  id?: string;
  server: string;
  slug: string;
  title: string;
  description: string;
  url: string;
  tools: string[];
  source?: string;
  trust_tier?: string;
  retention_policy?: string;
  pricing_model?: string;
  unit_price_paise?: number;
  domain_verified?: boolean;
  calls_7d?: number;
  success_rate_7d?: number | null;
  p50_ms_7d?: number | null;
}

interface CatalogModelItem {
  id: string;
  listing_id?: string;
  name: string;
  family: string;
  tier: string;
  origin: string;
  source?: string;
  trust_tier?: string;
  retention_policy?: string;
  domain_verified?: boolean;
  context_tokens: number | null;
  input_per_mtok?: number | null;
  output_per_mtok?: number | null;
  calls_7d?: number;
  success_rate_7d?: number | null;
  p50_ms_7d?: number | null;
  handle: string;
  notes: string;
}

type TrustFilter = "all" | "platform" | "verified" | "zdr";

function formatToolPrice(item: CatalogToolItem): string {
  if (item.pricing_model === "per_call" && (item.unit_price_paise || 0) > 0) {
    return `${formatInrPaise(item.unit_price_paise, { alwaysDecimals: true, zeroLabel: "₹0.00" })} / call`;
  }
  if (item.pricing_model === "byo_only") return "BYOK / OAuth";
  return "Free";
}

function formatModelPrice(m: CatalogModelItem): string {
  if (m.input_per_mtok != null && m.output_per_mtok != null) {
    return formatModelMtokUsd(m.input_per_mtok, m.output_per_mtok, "Managed");
  }
  return m.source === "platform" ? "Platform" : "Custom";
}

function formatTelemetry(calls?: number, rate?: number | null, p50?: number | null): string {
  if (!calls || calls <= 0) return "New";
  const parts: string[] = [];
  if (rate != null) parts.push(`${Math.round(rate * 1000) / 10}% ok`);
  if (p50 != null) parts.push(`${p50}ms p50`);
  parts.push(calls >= 1000 ? `${(calls / 1000).toFixed(1)}k runs` : `${calls} runs`);
  return parts.join(" · ");
}

/**
 * Verified Tools & Models Catalog Explorer inside Creator Studio (Slice 17 §4).
 * Queries callable-only `GET /v1/tools/catalog` and `GET /v1/models/catalog` with Trust Passport
 * badges, ZDR filters, live 7d telemetry, Liquid Glass Inspect Drawer, and inline Verification Modal.
 */
export default function CatalogExplorer({
  open = true,
  onClose,
  embedded = false,
}: {
  open?: boolean;
  onClose?: () => void;
  embedded?: boolean;
}) {
  const active = embedded || open;
  const [tab, setTab] = useState<"tools" | "models">("tools");
  const [trust, setTrust] = useState<TrustFilter>("all");
  const [query, setQuery] = useState("");
  const [tools, setTools] = useState<CatalogToolItem[]>([]);
  const [models, setModels] = useState<CatalogModelItem[]>([]);
  const [modelsTotal, setModelsTotal] = useState<number>(0);
  const [modelsHasMore, setModelsHasMore] = useState<boolean>(false);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [copied, setCopied] = useState<string | null>(null);
  const [inspectTarget, setInspectTarget] = useState<{ kind: "tool" | "model"; id: string; title: string } | null>(null);
  const [verifyOpen, setVerifyOpen] = useState(false);
  const [refreshTick, setRefreshTick] = useState(0);

  // docs/ios_animation.md §4.2: sliding pill highlights for Tools/Models & Trust Filter bars
  const highlightTabs = useSlideHighlight();
  const slideTabs = highlightTabs(".st-seg-btn", '[aria-selected="true"]');
  const highlightFilters = useSlideHighlight();
  const slideFilters = highlightFilters(".st-seg-btn", '[aria-pressed="true"]');

  useEffect(() => {
    if (embedded || !open || !onClose) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !inspectTarget && !verifyOpen) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [embedded, open, onClose, inspectTarget, verifyOpen]);

  const fetchCatalog = useCallback(async (offset = 0, append = false) => {
    if (append) {
      setLoadingMore(true);
    } else {
      setLoading(true);
    }
    try {
      const q = query.trim();
      const limit = tab === "models" ? "40" : "20";
      const params = new URLSearchParams({ q, trust, limit, offset: String(offset) });
      if (tab === "tools") {
        const res = await fetch(`${MCP_ORIGIN}/v1/tools/catalog?${params.toString()}`);
        if (res.ok) {
          const body = (await res.json()) as { items?: CatalogToolItem[] };
          setTools(Array.isArray(body.items) ? body.items : []);
        }
      } else {
        const res = await fetch(`${MCP_ORIGIN}/v1/models/catalog?${params.toString()}`);
        if (res.ok) {
          const body = (await res.json()) as {
            models?: CatalogModelItem[];
            total?: number;
            has_more?: boolean;
          };
          const incoming = Array.isArray(body.models) ? body.models : [];
          setModels((prev) => {
            if (!append) return incoming;
            const seen = new Set(prev.map((m) => m.id));
            return [...prev, ...incoming.filter((m) => !seen.has(m.id))];
          });
          setModelsTotal(typeof body.total === "number" ? body.total : incoming.length);
          setModelsHasMore(
            typeof body.has_more === "boolean"
              ? body.has_more
              : typeof body.total === "number"
                ? offset + incoming.length < body.total
                : false,
          );
        }
      }
    } catch {
      /* best-effort */
    } finally {
      if (append) {
        setLoadingMore(false);
      } else {
        setLoading(false);
      }
    }
  }, [tab, trust, query]);

  useEffect(() => {
    if (!active) return;
    const timer = window.setTimeout(() => {
      void fetchCatalog(0, false);
    }, query.trim() ? 180 : 0);
    return () => window.clearTimeout(timer);
  }, [active, fetchCatalog, refreshTick, query]);

  if (!active) return null;

  const copyHandle = async (handle: string) => {
    try {
      await navigator.clipboard.writeText(handle);
      setCopied(handle);
      window.setTimeout(() => setCopied((cur) => (cur === handle ? null : cur)), 1600);
    } catch {
      /* clipboard unavailable */
    }
  };

  const results = (
    <div className={embedded ? "st-catalog-list" : "st-catalog-list st-catalog-list-modal"} data-lenis-prevent={embedded ? undefined : ""}>
      {loading && (
        <p className="small dim" role="status" style={{ margin: 0 }}>
          Loading verified catalog…
        </p>
      )}
      {!loading && tab === "tools" && tools.length === 0 && (
        <p className="small dim" style={{ margin: 0 }}>
          No verified tools matched this filter. Click <b>+ Register &amp; Verify</b> to add your own MCP or HTTPS endpoint.
        </p>
      )}
      {!loading &&
        tab === "tools" &&
        tools.map((item) => {
          const badge = trustLabel(item.source, item.trust_tier);
          const telem = formatTelemetry(item.calls_7d, item.success_rate_7d, item.p50_ms_7d);
          return (
            <div key={item.id || `${item.server}-${item.url}`} className="st-catalog-item">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <b style={{ fontSize: 14 }}>{item.title}</b>
                  <span className="st-trust-badge" data-tier={badge.key}>
                    {badge.text}
                  </span>
                  {item.retention_policy === "zero_data_retention" && (
                    <span className="st-trust-badge" data-tier="zdr">
                      ZDR
                    </span>
                  )}
                  <span className="st-price-pill">{formatToolPrice(item)}</span>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <span className="st-telemetry-row">{telem}</span>
                  <button
                    type="button"
                    className="st-btn"
                    onClick={() => setInspectTarget({ kind: "tool", id: item.id || item.slug, title: item.title })}
                  >
                    Inspect
                  </button>
                </div>
              </div>
              {item.description && (
                <p className="small dim" style={{ margin: "6px 0 8px" }}>
                  {item.description}
                </p>
              )}
              <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                {(item.tools || []).slice(0, 6).map((t) => {
                  const handle = `tool:${item.server}/${t}`;
                  return (
                    <button
                      key={handle}
                      type="button"
                      className="sw-tool-chip"
                      onClick={() => void copyHandle(handle)}
                      title={`Copy ${handle}`}
                    >
                      <span>{copied === handle ? "✓ Copied" : handle}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          );
        })}

      {!loading && tab === "models" && models.length === 0 && (
        <p className="small dim" style={{ margin: 0 }}>
          No models matched this filter. Click <b>+ Register &amp; Verify</b> to publish your own OpenAI-compatible endpoint.
        </p>
      )}
      {!loading &&
        tab === "models" &&
        models.map((m) => {
          const badge = trustLabel(m.source || (m.origin === "PLATFORM" ? "platform" : "creator"), m.trust_tier);
          const telem = formatTelemetry(m.calls_7d, m.success_rate_7d, m.p50_ms_7d);
          return (
            <div key={m.id} className="st-catalog-item">
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
                <div style={{ display: "grid", gap: 4 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <b style={{ fontSize: 14 }}>{m.name}</b>
                    <span className="st-trust-badge" data-tier={badge.key}>
                      {badge.text}
                    </span>
                    {m.origin === "DEEPINFRA" && (
                      <span className="st-price-pill">DeepInfra · {m.tier}</span>
                    )}
                    {m.retention_policy === "zero_data_retention" && (
                      <span className="st-trust-badge" data-tier="zdr">
                        ZDR
                      </span>
                    )}
                    <span className="st-price-pill">{formatModelPrice(m)}</span>
                    {m.context_tokens && <span className="st-telemetry-row">{Math.round(m.context_tokens / 1000)}k ctx</span>}
                  </div>
                  {m.notes && <span className="small dim">{m.notes}</span>}
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <span className="st-telemetry-row">{telem}</span>
                  <button
                    type="button"
                    className="st-btn"
                    onClick={() => setInspectTarget({ kind: "model", id: m.id, title: m.name })}
                  >
                    Inspect
                  </button>
                  <button type="button" className="sw-tool-chip" onClick={() => void copyHandle(m.handle)}>
                    {copied === m.handle ? "✓ Copied" : m.handle}
                  </button>
                </div>
              </div>
            </div>
          );
        })}
      {!loading && tab === "models" && models.length > 0 && modelsHasMore && (
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, paddingTop: 6 }}>
          <span className="small dim">
            Showing {models.length} of {modelsTotal} models (includes live DeepInfra catalog)
          </span>
          <button
            type="button"
            className="st-btn"
            disabled={loadingMore}
            onClick={() => void fetchCatalog(models.length, true)}
          >
            {loadingMore ? "Loading…" : "Load more models"}
          </button>
        </div>
      )}
    </div>
  );

  const filterBar = (
    <div className="st-catalog-filters">
      <div className="st-seg" role="group" aria-label="Trust filter" ref={slideFilters}>
        {(
          [
            ["all", "All"],
            ["platform", "Platform"],
            ["verified", "Verified"],
            ["zdr", "ZDR Only"],
          ] as const
        ).map(([val, lbl]) => (
          <button
            key={val}
            type="button"
            className="st-seg-btn"
            aria-pressed={trust === val}
            onClick={() => setTrust(val)}
          >
            {lbl}
          </button>
        ))}
      </div>
      <Link href={tab === "tools" ? "/account/tools" : "/account/models"} className="small dim st-link">
        Manage keys &amp; credentials ↗
      </Link>
    </div>
  );

  const controls = (
    <>
      <div className="st-seg" role="tablist" aria-label="Catalog kind" ref={slideTabs}>
        <button type="button" role="tab" className="st-seg-btn" aria-selected={tab === "tools"} onClick={() => setTab("tools")}>
          Tools &amp; MCP
        </button>
        <button type="button" role="tab" className="st-seg-btn" aria-selected={tab === "models"} onClick={() => setTab("models")}>
          Models
        </button>
      </div>
      <button type="button" className="st-btn st-btn-primary" onClick={() => setVerifyOpen(true)}>
        + Register &amp; Verify
      </button>
    </>
  );

  const searchInput = (
    <input
      className="st-catalog-search"
      value={query}
      onChange={(e) => setQuery(e.target.value)}
      placeholder={
        tab === "tools"
          ? "Search verified tools & MCP endpoints (web, exa, github, linear, notion)…"
          : "Search platform & creator-verified models (auto, deepseek, glm, qwen)…"
      }
      aria-label={tab === "tools" ? "Search tools catalog" : "Search models catalog"}
    />
  );

  const overlays = (
    <>
      <CatalogInspectDrawer target={inspectTarget} onClose={() => setInspectTarget(null)} />
      <EndpointVerificationModal
        open={verifyOpen}
        initialKind={tab === "tools" ? "tool" : "model"}
        onClose={() => setVerifyOpen(false)}
        onPublished={() => setRefreshTick((n) => n + 1)}
      />
    </>
  );

  if (embedded) {
    return (
      <div className="st-catalog-page">
        <div className="st-section-head">
          <div>
            <h2>Models, tools, &amp; MCP</h2>
            <p className="small dim" style={{ margin: "4px 0 0" }}>
              Live callable tools and models backed by cryptographic pins, ZDR contracts, and 7-day telemetry.
            </p>
          </div>
          <div className="st-catalog-head-actions">{controls}</div>
        </div>
        {searchInput}
        {filterBar}
        {results}
        {overlays}
      </div>
    );
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Tools and Models Catalog"
      className="st-catalog-scrim"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose?.();
      }}
      data-lenis-prevent=""
    >
      <div className="st-catalog-sheet" data-lenis-prevent="">
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <h3 style={{ margin: 0, fontSize: 18, fontWeight: 500 }}>Models, tools, &amp; MCP</h3>
            <div className="st-seg" role="tablist" aria-label="Catalog kind" ref={slideTabs}>
              <button type="button" role="tab" className="st-seg-btn" aria-selected={tab === "tools"} onClick={() => setTab("tools")}>
                Tools &amp; MCP
              </button>
              <button type="button" role="tab" className="st-seg-btn" aria-selected={tab === "models"} onClick={() => setTab("models")}>
                Models
              </button>
            </div>
          </div>
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <button type="button" className="st-btn st-btn-primary" onClick={() => setVerifyOpen(true)}>
              + Register &amp; Verify
            </button>
            {onClose && (
              <button type="button" className="st-btn" onClick={onClose}>
                Close
              </button>
            )}
          </div>
        </div>

        {searchInput}
        {filterBar}
        {results}
        {overlays}
      </div>
    </div>
  );
}
