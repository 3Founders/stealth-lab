"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import { MCP_ORIGIN } from "@/lib/connector";

interface CatalogToolItem {
  server: string;
  slug: string;
  title: string;
  description: string;
  url: string;
  tools: string[];
  source?: string;
}

interface CatalogModelItem {
  id: string;
  name: string;
  family: string;
  tier: string;
  origin: string;
  context_tokens: number | null;
  handle: string;
  notes: string;
}

/**
 * Live Tools & Models Catalog Explorer inside Creator Studio (Slice 12.2).
 * Queries public `GET /v1/tools/catalog` and `GET /v1/models/catalog` with 1-click handle copy.
 * Supports both embedded page mode (Studio sidebar tab) and modal sheet mode.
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
  const [query, setQuery] = useState("");
  const [tools, setTools] = useState<CatalogToolItem[]>([]);
  const [models, setModels] = useState<CatalogModelItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [copied, setCopied] = useState<string | null>(null);
  // docs/ios_animation.md §4.2: sliding pill highlight for Tools & MCP | Models tab bar
  const highlight = useSlideHighlight();
  const slideTabs = highlight(".st-seg-btn", '[aria-selected="true"]');

  useEffect(() => {
    if (embedded || !open || !onClose) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [embedded, open, onClose]);

  useEffect(() => {
    if (!active) return;
    let alive = true;
    const timer = window.setTimeout(async () => {
      setLoading(true);
      try {
        const q = query.trim();
        if (tab === "tools") {
          const res = await fetch(`${MCP_ORIGIN}/v1/tools/catalog?q=${encodeURIComponent(q)}&limit=18`);
          if (res.ok && alive) {
            const body = (await res.json()) as { items?: CatalogToolItem[] };
            setTools(Array.isArray(body.items) ? body.items : []);
          }
        } else {
          const res = await fetch(`${MCP_ORIGIN}/v1/models/catalog?q=${encodeURIComponent(q)}&limit=25`);
          if (res.ok && alive) {
            const body = (await res.json()) as { models?: CatalogModelItem[] };
            setModels(Array.isArray(body.models) ? body.models : []);
          }
        }
      } catch { /* best-effort */ }
      finally {
        if (alive) setLoading(false);
      }
    }, query.trim() ? 180 : 0);
    return () => { alive = false; window.clearTimeout(timer); };
  }, [active, tab, query]);

  if (!active) return null;

  const copyHandle = async (handle: string) => {
    try {
      await navigator.clipboard.writeText(handle);
      setCopied(handle);
      window.setTimeout(() => setCopied((cur) => (cur === handle ? null : cur)), 1600);
    } catch { /* clipboard unavailable */ }
  };

  const results = (
    <div className={embedded ? "st-catalog-list" : "st-catalog-list st-catalog-list-modal"} data-lenis-prevent={embedded ? undefined : ""}>
      {loading && <p className="small dim" role="status" style={{ margin: 0 }}>Searching catalog…</p>}
      {!loading && tab === "tools" && tools.length === 0 && (
        <p className="small dim" style={{ margin: 0 }}>No tools matched your search.</p>
      )}
      {!loading && tab === "tools" && tools.map((item) => (
        <div key={`${item.server}-${item.url}`} className="st-catalog-item">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", gap: 8, flexWrap: "wrap" }}>
            <b style={{ fontSize: 14 }}>{item.title}</b>
            <span className="small dim">{item.source === "kell_registry" ? "Kell Verified" : "MCP Catalog"}</span>
          </div>
          {item.description && <p className="small dim" style={{ margin: 0 }}>{item.description}</p>}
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
      ))}
      {!loading && tab === "models" && models.length === 0 && (
        <p className="small dim" style={{ margin: 0 }}>No models matched your search.</p>
      )}
      {!loading && tab === "models" && models.map((m) => (
        <div
          key={m.id}
          className="st-catalog-item"
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 12,
            flexWrap: "wrap",
          }}
        >
          <div style={{ display: "grid", gap: 2 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <b style={{ fontSize: 14 }}>{m.name}</b>
              <span className="sw-tool-badge">{m.origin}</span>
              <span className="sw-tool-badge">{m.tier}</span>
            </div>
            {m.notes && <span className="small dim">{m.notes}</span>}
          </div>
          <button
            type="button"
            className="sw-tool-chip"
            onClick={() => void copyHandle(m.handle)}
          >
            {copied === m.handle ? "✓ Copied" : m.handle}
          </button>
        </div>
      ))}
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
      <Link href={tab === "tools" ? "/account/tools" : "/account/models"} className="st-btn">
        {tab === "tools" ? "+ Add custom tool" : "+ Add custom model"}
      </Link>
    </>
  );

  const searchInput = (
    <input
      className="st-catalog-search"
      value={query}
      onChange={(e) => setQuery(e.target.value)}
      placeholder={tab === "tools" ? "Search 20,000+ tools (web, exa, github, linear, youtube)…" : "Search models (auto, deepseek, qwen, kimi, glm)…"}
      aria-label={tab === "tools" ? "Search tools catalog" : "Search models catalog"}
    />
  );

  if (embedded) {
    return (
      <div className="st-catalog-page">
        <div className="st-section-head">
          <div>
            <h2>Models, tools, &amp; MCP</h2>
            <p className="small dim" style={{ margin: "4px 0 0" }}>
              Browse verified MCP tools and models, click any handle to copy it into your <code>procedure.md</code>.
            </p>
          </div>
          <div className="st-catalog-head-actions">{controls}</div>
        </div>
        {searchInput}
        {results}
      </div>
    );
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Tools and Models Catalog"
      className="st-catalog-scrim"
      onClick={(e) => { if (e.target === e.currentTarget) onClose?.(); }}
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
            <Link href={tab === "tools" ? "/account/tools" : "/account/models"} className="st-btn">
              {tab === "tools" ? "+ Add custom tool" : "+ Add custom model"}
            </Link>
            {onClose && <button type="button" className="st-btn" onClick={onClose}>Close</button>}
          </div>
        </div>

        {searchInput}
        {results}
      </div>
    </div>
  );
}
