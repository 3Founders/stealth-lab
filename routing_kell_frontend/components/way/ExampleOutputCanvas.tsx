"use client";

import { useEffect, useMemo, useState } from "react";
import ArtifactView, { SourceView } from "@/components/chat/ArtifactView";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import { springVars } from "@/lib/chat/spring";
import type { ArtifactFile } from "@/lib/chat/run-files";
import "@/components/chat/artifact-canvas.css";

export interface ExampleOutputItem {
  step: number;
  title: string;
  output_kind: string;
  content: string;
  html?: string | null;
  pdf_url?: string | null;
}

export interface ExampleRunData {
  run_id: string;
  inputs: Record<string, string>;
  output_kind: string;
  preview: string;
  content?: string;
  html?: string;
  outputs?: ExampleOutputItem[];
  primary_index?: number;
  finished_at?: string | null;
}

const EXT_FOR_KIND: Record<string, string> = {
  html: "example_output.html",
  latex: "example_output.tex",
  tex: "example_output.tex",
  csv: "example_output.csv",
  json: "example_output.json",
  markdown: "example_output.md",
};

const LATEX_DOC_RE = /\\documentclass\b|\\begin\{document\}/;
const LATEX_FENCE_RE = /```(?:latex|tex)\s*\n([\s\S]*?)```/i;

/** Detect raw or fenced LaTeX documents even when an example step stored `output_kind: "markdown"`. */
export function resolveExampleContent(
  rawKind: string,
  rawSource: string,
): { kind: string; source: string } {
  const k = (rawKind || "markdown").toLowerCase();
  const src = rawSource || "";
  if (k === "latex" || k === "tex") {
    const fenced = LATEX_FENCE_RE.exec(src);
    return { kind: "latex", source: fenced ? fenced[1].trim() : src };
  }
  if (k === "markdown" || k === "text" || k === "plain") {
    const fenced = LATEX_FENCE_RE.exec(src);
    if (fenced && LATEX_DOC_RE.test(fenced[1])) {
      return { kind: "latex", source: fenced[1].trim() };
    }
    if (LATEX_DOC_RE.test(src)) {
      return { kind: "latex", source: src };
    }
  }
  return { kind: k, source: src };
}

function fileNameForExample(kind: string, deliverableTitle?: string): string {
  const base = (deliverableTitle || "")
    .trim()
    .replace(/[^a-zA-Z0-9._ -]+/g, "")
    .replace(/\s+/g, "_")
    .slice(0, 64);
  if (kind === "latex" && base) return base.endsWith(".tex") ? base : `${base}.tex`;
  return EXT_FOR_KIND[kind] || "example_output.md";
}

/**
 * Unified example output canvas on `/way/[id]`.
 *
 * Delegates rendering directly to the shared `ArtifactView` (PapaParse CSV, react-json-view-lite
 * JSON tree, react-markdown + KaTeX, HtmlViewer, Latex PDF/Beamer, pdf.js) and follows `docs/design.md`
 * (no-stroke soft elevation) + `docs/ios_animation.md` (`--dg-apple` sheet & sliding pill).
 */
export default function ExampleOutputCanvas({
  title,
  example,
}: {
  title: string;
  example: ExampleRunData;
}) {
  const [view, setView] = useState<"rendered" | "source">("rendered");
  const [expanded, setExpanded] = useState(false);
  const [copied, setCopied] = useState(false);
  const slideInline = useSlideHighlight();
  const slideModal = useSlideHighlight();
  const vars = useMemo(() => springVars(), []);

  const outputs = useMemo<ExampleOutputItem[]>(() => {
    if (Array.isArray(example.outputs) && example.outputs.length > 0) {
      return example.outputs.filter((o) => Boolean(o?.content || o?.html));
    }
    const fallbackKind = (example.output_kind || (example.html ? "html" : "markdown")).toLowerCase();
    const fallbackSource = example.content || example.html || example.preview || "";
    if (!fallbackSource) return [];
    return [{ step: 1, title: title || "Outcome", output_kind: fallbackKind, content: fallbackSource, html: example.html }];
  }, [example, title]);

  const initialIdx = useMemo(() => {
    const p = typeof example.primary_index === "number" ? example.primary_index : 0;
    return p >= 0 && p < outputs.length ? p : 0;
  }, [example.primary_index, outputs.length]);

  const [activeIdx, setActiveIdx] = useState(initialIdx);
  useEffect(() => {
    setActiveIdx(initialIdx);
  }, [initialIdx, example.run_id]);

  const active = outputs[activeIdx] ?? outputs[0];
  const rawKind = (active?.output_kind || (active?.html ? "html" : "markdown")).toLowerCase();
  const rawSource = active?.content || active?.html || "";
  const resolved = useMemo(() => resolveExampleContent(rawKind, rawSource), [rawKind, rawSource]);
  const kind = resolved.kind;
  const source = resolved.source;

  const artifactFile = useMemo<ArtifactFile>(
    () => ({
      name: fileNameForExample(kind, active?.title || title),
      url: "",
      inlineText: kind === "html" ? (active?.html || source) : source,
      pdfUrl: active?.pdf_url || undefined,
    }),
    [kind, active?.html, active?.pdf_url, active?.title, title, source],
  );

  useEffect(() => {
    if (!expanded) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setExpanded(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [expanded]);

  const copySource = async () => {
    try {
      await navigator.clipboard.writeText(source);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch { /* clipboard unavailable */ }
  };

  const renderBody = (tall: boolean) => {
    if (view === "source") {
      return (
        <div
          className={`kc-surface kc-surface-pad${tall ? " kc-surface-tall" : ""}`}
          data-lenis-prevent=""
        >
          <SourceView
            text={source}
            kind={kind === "html" || kind === "latex" || kind === "json" || kind === "markdown" || kind === "csv" ? kind : "text"}
            name={artifactFile.name}
          />
        </div>
      );
    }
    if (kind === "html") {
      return (
        <div
          className="kc-surface"
          data-lenis-prevent=""
          style={{ height: tall ? "calc(100vh - 140px)" : 540, display: "flex", flexDirection: "column" }}
        >
          <ArtifactView file={artifactFile} variant="canvas" onViewSource={() => setView("source")} />
        </div>
      );
    }
    return (
      <div
        className={`kc-surface kc-surface-pad${tall ? " kc-surface-tall" : ""}`}
        data-lenis-prevent=""
      >
        <ArtifactView file={artifactFile} variant="canvas" onViewSource={() => setView("source")} />
      </div>
    );
  };

  const toolbar = (isModal: boolean) => (
    <div className="kc-toolbar">
      <div className="kc-toolbar-group" style={{ flexWrap: "wrap" }}>
        <span className="kc-badge">{kind}</span>
        {outputs.length > 1 && (
          <div className="kc-toolbar-group" style={{ gap: 6 }}>
            <button
              type="button"
              className="kc-pill"
              aria-label="Previous deliverable"
              disabled={activeIdx <= 0}
              onClick={() => setActiveIdx((i) => Math.max(0, i - 1))}
            >
              ‹
            </button>
            <select
              aria-label="Select example deliverable"
              className="kc-pill"
              value={activeIdx}
              onChange={(e) => setActiveIdx(Number(e.target.value))}
              style={{ maxWidth: 260, textOverflow: "ellipsis" }}
            >
              {outputs.map((o, i) => (
                <option key={`${o.step}-${i}`} value={i}>
                  Step {o.step}: {o.title}
                </option>
              ))}
            </select>
            <button
              type="button"
              className="kc-pill"
              aria-label="Next deliverable"
              disabled={activeIdx >= outputs.length - 1}
              onClick={() => setActiveIdx((i) => Math.min(outputs.length - 1, i + 1))}
            >
              ›
            </button>
          </div>
        )}
        <div
          className="kc-seg"
          role="tablist"
          aria-label="Inspect mode"
          ref={(isModal ? slideModal : slideInline)(".kc-seg-btn", '[aria-selected="true"]')}
        >
          {(["rendered", "source"] as const).map((m) => (
            <button
              key={m}
              type="button"
              role="tab"
              aria-selected={view === m}
              className="kc-seg-btn"
              onClick={() => setView(m)}
            >
              {m === "rendered" ? "Preview" : "Source"}
            </button>
          ))}
        </div>
      </div>
      <div className="kc-toolbar-group">
        <button type="button" className="kc-pill" onClick={() => void copySource()}>
          {copied ? "✓ Copied" : "Copy"}
        </button>
        <button type="button" className="kc-pill" onClick={() => setExpanded(!isModal)}>
          {isModal ? "Close" : "Expand canvas"}
        </button>
      </div>
    </div>
  );

  if (!source) return null;

  return (
    <div className="kc-shell" style={vars} data-lenis-prevent="">
      {toolbar(false)}
      {renderBody(false)}
      {expanded && (
        <div
          className="kc-modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label={`${title} — example output canvas`}
          style={vars}
          data-lenis-prevent=""
          onClick={(e) => {
            if (e.target === e.currentTarget) setExpanded(false);
          }}
        >
          <div className="kc-modal-sheet" data-lenis-prevent="">
            {toolbar(true)}
            {renderBody(true)}
          </div>
        </div>
      )}
    </div>
  );
}
