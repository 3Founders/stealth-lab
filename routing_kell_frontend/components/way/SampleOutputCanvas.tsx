"use client";

import { useEffect, useMemo, useState } from "react";
import ArtifactView, { SourceView } from "@/components/chat/ArtifactView";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import { springVars } from "@/lib/chat/spring";
import type { ArtifactFile } from "@/lib/chat/run-files";
import "@/components/chat/artifact-canvas.css";

export interface SampleRunData {
  run_id: string;
  inputs: Record<string, string>;
  output_kind: string;
  preview: string;
  content?: string;
  html?: string;
  finished_at?: string | null;
}

const EXT_FOR_KIND: Record<string, string> = {
  html: "sample_output.html",
  latex: "sample_output.tex",
  csv: "sample_output.csv",
  json: "sample_output.json",
  markdown: "sample_output.md",
};

/**
 * Unified sample output canvas on `/way/[id]`.
 *
 * Delegates rendering directly to the shared `ArtifactView` (PapaParse CSV, react-json-view-lite
 * JSON tree, react-markdown + KaTeX, HtmlViewer, Latex Beamer, pdf.js) and follows `docs/design.md`
 * (no-stroke soft elevation) + `docs/ios_animation.md` (`--dg-apple` sheet & sliding pill).
 */
export default function SampleOutputCanvas({
  title,
  sample,
}: {
  title: string;
  sample: SampleRunData;
}) {
  const [view, setView] = useState<"rendered" | "source">("rendered");
  const [expanded, setExpanded] = useState(false);
  const [copied, setCopied] = useState(false);
  const slideInline = useSlideHighlight();
  const slideModal = useSlideHighlight();
  const vars = useMemo(() => springVars(), []);

  const kind = (sample.output_kind || (sample.html ? "html" : "markdown")).toLowerCase();
  const source = sample.content || sample.html || sample.preview || "";

  const artifactFile = useMemo<ArtifactFile>(
    () => ({
      name: EXT_FOR_KIND[kind] || "sample_output.md",
      url: "",
      inlineText: kind === "html" ? (sample.html || source) : source,
    }),
    [kind, sample.html, source],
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
      <div className="kc-toolbar-group">
        <span className="kc-badge">{kind}</span>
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
          aria-label={`${title} — sample output canvas`}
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
