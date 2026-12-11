"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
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
 * Live Tools & Models Catalog Explorer drawer inside Creator Studio (Slice 12.2).
 * Queries public `GET /v1/tools/catalog` and `GET /v1/models/catalog` with 1-click handle copy.
 */
export default function CatalogExplorer({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [tab, setTab] = useState<"tools" | "models">("tools");
  const [query, setQuery] = useState("");
  const [tools, setTools] = useState<CatalogToolItem[]>([]);
  const [models, setModels] = useState<CatalogModelItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [copied, setCopied] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  useEffect(() => {
    if (!open) return;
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
  }, [open, tab, query]);

  if (!open) return null;

  const copyHandle = async (handle: string) => {
    try {
      await navigator.clipboard.writeText(handle);
      setCopied(handle);
      window.setTimeout(() => setCopied((cur) => (cur === handle ? null : cur)), 1600);
    } catch { /* clipboard unavailable */ }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Tools and Models Catalog"
      onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 90,
        background: "color-mix(in srgb, var(--ink) 28%, transparent)",
        backdropFilter: "blur(6px)",
        display: "grid",
        placeItems: "center",
        padding: 20,
      }}
      data-lenis-prevent=""
    >
      <div
        style={{
          width: "min(780px, 96vw)",
          maxHeight: "84vh",
          display: "flex",
          flexDirection: "column",
          gap: 14,
          padding: 20,
          borderRadius: 18,
          background: "var(--paper)",
          boxShadow: "var(--shadow-card)",
          overflow: "hidden",
        }}
        data-lenis-prevent=""
      >
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <h3 style={{ margin: 0, fontSize: 18, fontWeight: 500 }}>Catalog</h3>
            <div className="st-seg" role="tablist" aria-label="Catalog kind">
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
            <button type="button" className="st-btn" onClick={onClose}>Close</button>
          </div>
        </div>

        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={tab === "tools" ? "Search 20,000+ tools (web, exa, github, linear, youtube)…" : "Search models (auto, deepseek, qwen, kimi, glm)…"}
          style={{
            width: "100%",
            padding: "10px 14px",
            border: 0,
            borderRadius: 10,
            background: "var(--surface)",
            color: "var(--ink)",
            boxShadow: "var(--shadow-btn)",
            font: "inherit",
            fontSize: 14,
            boxSizing: "border-box",
          }}
        />

        <div style={{ overflowY: "auto", display: "grid", gap: 10, paddingRight: 4 }} data-lenis-prevent="">
          {loading && <p className="small dim" role="status" style={{ margin: 0 }}>Searching catalog…</p>}
          {!loading && tab === "tools" && tools.map((item) => (
            <div
              key={`${item.server}-${item.url}`}
              style={{
                padding: "12px 14px",
                borderRadius: 12,
                background: "var(--soft)",
                display: "grid",
                gap: 8,
              }}
            >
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
          {!loading && tab === "models" && models.map((m) => (
            <div
              key={m.id}
              style={{
                padding: "12px 14px",
                borderRadius: 12,
                background: "var(--soft)",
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
      </div>
    </div>
  );
}
