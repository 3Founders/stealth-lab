"use client";

import { useEffect, useState } from "react";
import {
  fetchStudioChildSuggestions,
  type StudioChildSuggestion,
} from "@/lib/slice28-client";

/**
 * Debounced, revision-aware Creator Studio child procedure suggester.
 * - Previews diff, incremental quote, latency impact, and missing mappings.
 * - Disables automatic insertion whenever mappings are uncertain or conditional.
 * - Never silently replaces dependencies; requires explicit creator acceptance.
 */
export default function ChildSuggestionDrawer({
  parentProcedureId,
  draftRevision,
  stepIntent,
  upstreamInputs,
  onAcceptStep,
}: {
  parentProcedureId: string;
  draftRevision: number;
  stepIntent: string;
  upstreamInputs: Record<string, string>;
  onAcceptStep: (markdownStep: string, suggestion: StudioChildSuggestion) => void;
}) {
  const [items, setItems] = useState<StudioChildSuggestion[]>([]);
  const [loading, setLoading] = useState(false);
  // Default in /studio: keep the person's submitted draft as written; suggestions stay collapsed until opted in.
  const [open, setOpen] = useState(false);

  useEffect(() => {
    const query = stepIntent.trim();
    if (!query || query.length < 3) {
      setItems([]);
      return;
    }
    let cancelled = false;
    const timer = setTimeout(async () => {
      setLoading(true);
      const res = await fetchStudioChildSuggestions({
        parent_procedure_id: parentProcedureId || "draft-parent",
        draft_revision: draftRevision,
        step_intent: query,
        upstream_guaranteed_inputs: upstreamInputs,
        locator_scheme: "proc",
        limit: 6,
      });
      if (!cancelled) {
        setLoading(false);
        if (res && res.draft_revision === draftRevision) {
          setItems(res.items);
        }
      }
    }, 350);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [parentProcedureId, draftRevision, stepIntent, upstreamInputs]);

  if (!loading && items.length === 0) return null;

  return (
    <aside
      aria-label="Suggested child procedures"
      style={{
        marginTop: 12,
        padding: 12,
        borderRadius: 10,
        border: "1px solid var(--border, #e5e7eb)",
        background: "var(--surface-2, #fafafa)",
      }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
        <span className="caption" style={{ fontWeight: 500 }}>
          Keeping your draft as written (default) · {items.length} optional child suggestion{items.length === 1 ? "" : "s"}
        </span>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          {loading && <span className="caption">Checking contracts…</span>}
          <button type="button" className="kf-nav-pill" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
            {open ? "Hide suggestions" : "View optional suggestions"}
          </button>
        </div>
      </div>
      {open && (
      <ul style={{ listStyle: "none", padding: 0, margin: "10px 0 0", display: "flex", flexDirection: "column", gap: 8 }}>
        {items.map((item) => (
          <li
            key={item.procedure_id}
            style={{ padding: 10, borderRadius: 8, border: "1px solid var(--border, #e5e7eb)", background: "#fff" }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
              <span style={{ fontWeight: 600, fontSize: 13 }}>{item.title}</span>
              <span className="caption">
                +₹{(item.incremental_price_paise / 100).toFixed(0)} · ~{Math.round(item.incremental_latency_ms / 1000)}s
              </span>
            </div>
            <code style={{ display: "block", fontSize: 12, marginTop: 4, opacity: 0.85 }}>
              {item.preview_markdown_step}
            </code>
            {item.missing_mappings.length > 0 && (
              <p className="caption" style={{ color: "#b45309", margin: "4px 0 0" }}>
                Missing upstream inputs: {item.missing_mappings.join(", ")} (auto-insert disabled)
              </p>
            )}
            <div style={{ marginTop: 6 }}>
              <button
                type="button"
                className="kf-nav-pill"
                disabled={!item.auto_insert_allowed}
                onClick={() => onAcceptStep(item.preview_markdown_step, item)}
              >
                {item.auto_insert_allowed ? "Insert child step" : "Map inputs first"}
              </button>
            </div>
          </li>
        ))}
      </ul>
      )}
    </aside>
  );
}
