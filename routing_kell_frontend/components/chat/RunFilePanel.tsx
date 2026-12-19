"use client";
// A run's output file in the right-hand canvas: the same pane the docs canvas uses, showing one file the run produced.
// It is read-only and belongs to the run (not a document you edit), so it is not a DocPanel entry: the head names the
// file, the body renders it as what it is (components/chat/ArtifactView.tsx), and Download uses the licence-checked route.
//
// Every file gets a `Rendered | Source` toggle (docs/blinkit/slice02spec.md §3.7): a rendered view that hides the bytes
// is how a person cannot tell a broken render from a broken file. The source is read from the same licence-checked
// route, so the toggle never becomes a second, ungated way to the file.
//
// Slice 11 turns this into the Artifact Studio (docs/blinkit/slice11spec.md §3.2, §3.5, §3.6): one header with
// Copy / Print / Pop-out / Download / Fullscreen, a pill strip for a run's other artifacts (`[` / `]`), an optional
// version stepper and Diff, and a selection-to-Refine pill that hands a quote back to the run without leaving Canvas.
import { useCallback, useEffect, useRef, useState } from "react";
import ArtifactView, { SourceView } from "@/components/chat/ArtifactView";
import PanelShell from "@/components/chat/PanelShell";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import { framedPage } from "@/components/chat/pageDoc";
import { downloadArtifact } from "@/lib/api";
import { artifactKind, fetchArtifact, type ArtifactFile, type ArtifactKind } from "@/lib/chat/run-files";
import { diffLines, type DiffLine } from "@/lib/chat/intake";

/** The tonal badge in the head. Deliberately the person's word for the format, not the MIME type. */
const KIND: Record<ArtifactKind, string> = {
  image: "Image", pdf: "PDF", html: "HTML", openui: "OpenUI", markdown: "Markdown", latex: "LaTeX",
  csv: "CSV", json: "JSON", text: "Text", video: "Video", audio: "Audio", binary: "File",
};

/** What may be printed as a document, and what may be opened in its own tab. */
const PRINTABLE = new Set<ArtifactKind>(["html", "markdown", "latex"]);
const POPOUT = new Set<ArtifactKind>(["html", "pdf", "image"]);

const esc = (s: string): string => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

const typing = (t: EventTarget | null): boolean => {
  const el = t as HTMLElement | null;
  return !!el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.isContentEditable);
};

/** A page of its own for Print: the sandboxed page for HTML, a quiet typographic sheet for prose. */
const printDoc = (kind: ArtifactKind, text: string, title: string): string =>
  kind === "html"
    ? framedPage(text, title, true)
    : `<!DOCTYPE html><html><head><meta charset="utf-8"><title>${esc(title)}</title><style>`
      + `:root{color-scheme:light}body{margin:0;background:#fff;color:#171717}`
      + `pre{margin:0;padding:28px 34px;font:400 13px/1.65 ui-monospace,"Cascadia Mono",Consolas,monospace;white-space:pre-wrap;overflow-wrap:anywhere}`
      + `@media print{pre{padding:0}}`
      + `</style></head><body><pre>${esc(text)}</pre>`
      + `<script>addEventListener("load",function(){setTimeout(function(){print()},350)})</script></body></html>`;

export default function RunFilePanel({ file, files, versions, onSelectFile, onRefineSelection, onClose }: {
  file: ArtifactFile;
  /** Every output of the run, for the switcher strip (S11 §3.2). One file means no strip. */
  files?: ArtifactFile[];
  /** Prior versions of this artifact, oldest first, with the current one last (S11 §3.2). */
  versions?: ArtifactFile[];
  onSelectFile?: (file: ArtifactFile) => void;
  onRefineSelection?: (quote: string, fileName: string) => void;
  onClose: () => void;
}) {
  const [version, setVersion] = useState(Math.max(0, (versions?.length ?? 1) - 1));
  const active = versions?.[version] ?? file;
  const kind = artifactKind(active);
  const hasVersions = !!versions && versions.length > 1;
  const [dir, setDir] = useState<"next" | "prev">("next");
  const prevFileIdx = useRef<number>(-1);
  const slide = useSlideHighlight();

  const [fullscreen, setFullscreen] = useState(false);
  const [view, setView] = useState<"rendered" | "source" | "diff">("rendered");
  const [source, setSource] = useState<{ text: string; error: string | null } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [diff, setDiff] = useState<DiffLine[] | null>(null);
  const [quote, setQuote] = useState<{ text: string; x: number; y: number } | null>(null);
  const body = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (files && files.length > 1) {
      const nextIdx = files.findIndex((f) => f.name === file.name && f.url === file.url);
      if (nextIdx >= 0 && prevFileIdx.current >= 0 && nextIdx !== prevFileIdx.current) {
        setDir(nextIdx > prevFileIdx.current ? "next" : "prev");
      }
      if (nextIdx >= 0) prevFileIdx.current = nextIdx;
    }
    setSource(null);
    setError(null);
    setQuote(null);
    setDiff(null);
    setView("rendered");
    setVersion(Math.max(0, (versions?.length ?? 1) - 1));
  }, [file.url, file.name, files, versions?.length, versions?.[0]?.url]);

  // Reading text is lazy: a rendered picture or PDF never needs it, and the route is the licence-checked one.
  const read = useCallback(async (target: ArtifactFile = active): Promise<string> => {
    if (target === active && source?.text !== undefined) return source.text;
    const got = await fetchArtifact(target);
    return got.text ?? "";
  }, [active, source]);

  const loadSource = useCallback(async () => {
    try {
      const text = await read();
      setSource({ text, error: null });
    } catch (e) {
      setSource({ text: "", error: String((e as Error)?.message || e) });
    }
  }, [read]);

  useEffect(() => {
    if (view === "source" && source === null) void loadSource();
  }, [view, source, loadSource]);

  // Diff is read only when it is asked for, and only when there is a previous version to compare.
  useEffect(() => {
    if (view !== "diff" || !hasVersions || diff !== null) return;
    let gone = false;
    (async () => {
      try {
        const before = await read(versions![Math.max(0, version - 1)]);
        const after = await read(versions![version]);
        if (!gone) setDiff(diffLines(before, after));
      } catch (e) {
        if (!gone) setError(String((e as Error)?.message || e));
      }
    })();
    return () => { gone = true; };
  }, [view, hasVersions, diff, read, versions, version]);

  const download = () => {
    setError(null);
    if (typeof active.inlineText === "string") {
      const blob = new Blob([active.inlineText], { type: active.media_type || "text/plain;charset=utf-8" });
      const href = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = href;
      a.download = active.name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(href), 1000);
      return;
    }
    void downloadArtifact(active.url, active.name).catch((e) => setError(String((e as Error)?.message || e)));
  };

  const copy = async () => {
    setError(null);
    try {
      const text = await read();
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch (e) {
      setError(String((e as Error)?.message || e));
    }
  };

  const print = async () => {
    setError(null);
    try {
      const text = await read();
      const w = window.open("", "_blank");
      if (!w) { setError("Allow pop-ups to print this file."); return; }
      w.opener = null;
      w.document.open();
      w.document.write(printDoc(kind, text, active.name));
      w.document.close();
    } catch (e) {
      setError(String((e as Error)?.message || e));
    }
  };

  const popOut = async () => {
    setError(null);
    try {
      const got = await fetchArtifact(active);
      const blob = kind === "html"
        ? new Blob([framedPage(got.text ?? "", active.name)], { type: "text/html;charset=utf-8" })
        : got.blob ?? new Blob([got.text ?? ""], { type: active.media_type || "text/plain;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const w = window.open(url, "_blank");
      if (w) w.opener = null; else setError("Allow pop-ups to open this file in a new tab.");
      window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
    } catch (e) {
      setError(String((e as Error)?.message || e));
    }
  };

  // -- multi-artifact switcher and shortcuts ---------------------------------------------------------
  const switchArtifact = useCallback((step: number) => {
    if (!onSelectFile || !files || files.length < 2) return;
    const at = files.findIndex((f) => f.name === active.name && f.url === active.url);
    const next = files[(at + step + files.length) % files.length];
    if (next) {
      setDir(step >= 0 ? "next" : "prev");
      onSelectFile(next);
    }
  }, [active, files, onSelectFile]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (typing(e.target) || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === "[") { e.preventDefault(); switchArtifact(-1); return; }
      if (e.key === "]") { e.preventDefault(); switchArtifact(1); return; }
      if (e.key === "1") { e.preventDefault(); setView("rendered"); return; }
      if (e.key === "2") { e.preventDefault(); setView("source"); return; }
      if (e.key === "3" && hasVersions) { e.preventDefault(); setView("diff"); return; }
      if (e.key.toLowerCase() === "f") { e.preventDefault(); setFullscreen((f) => !f); }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [switchArtifact, hasVersions]);

  // -- selection-to-refine pill ----------------------------------------------------------------------
  const onSelect = () => {
    const sel = typeof window.getSelection === "function" ? window.getSelection() : null;
    const text = sel?.toString().trim() ?? "";
    const box = body.current;
    if (!text || text.length < 3 || !sel || sel.rangeCount === 0 || !box || !box.contains(sel.anchorNode)) {
      setQuote(null);
      return;
    }
    const r = sel.getRangeAt(0).getBoundingClientRect();
    const b = box.getBoundingClientRect();
    setQuote({ text, x: Math.max(96, Math.min(b.width - 96, r.left - b.left + r.width / 2)), y: Math.max(0, r.top - b.top - 44) });
  };

  const selectable = view === "source" || kind === "markdown" || kind === "text" || kind === "latex";

  // -- arrow keys ------------------------------------------------------------------------------------
  // Focus has to be IN the canvas for arrows to do anything there; otherwise they scroll the chat behind it. So when a file (or its
  // view) opens, focus moves to its content (an HTML page takes it itself, in HtmlViewer), unless the person is typing somewhere.
  const fileBox = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (kind === "html" && view === "rendered") return;
    const a = document.activeElement as HTMLElement | null;
    // Only a field inside the canvas is protected: the room's chat composer is always focused, and staying there is what left the
    // arrows scrolling the chat instead of the file.
    if (a && a.closest(".dg-canvas") && typing(a)) return;
    const t = window.setTimeout(() => {
      const inner = fileBox.current?.querySelector<HTMLElement>("[tabindex='0'], iframe");
      (inner ?? fileBox.current)?.focus({ preventScroll: true });
    }, 60);
    return () => window.clearTimeout(t);
  }, [active.name, active.url, kind, view]);

  /** Left / Right (and Home / End) move between the siblings of a group of controls, like a tab list. */
  const roving = (e: React.KeyboardEvent<HTMLElement>, pick: (to: number, count: number) => void) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight" && e.key !== "Home" && e.key !== "End") return;
    const items = [...e.currentTarget.querySelectorAll<HTMLElement>("button:not(:disabled)")];
    const at = items.indexOf(document.activeElement as HTMLElement);
    if (at < 0 || !items.length) return;
    e.preventDefault();
    const to = e.key === "Home" ? 0 : e.key === "End" ? items.length - 1 : (at + (e.key === "ArrowRight" ? 1 : -1) + items.length) % items.length;
    items[to].focus();
    pick(to, items.length);
  };

  return (
    <PanelShell open label={`Output: ${active.name}`} wide={PRINTABLE.has(kind) || kind === "pdf" || kind === "csv"}
                fullscreen={fullscreen} onFullscreenChange={setFullscreen} onClose={onClose}>
      <div className="dg-canvas-head">
        <div className="dg-canvas-headrow">
          <div className="dg-canvas-ver">
            <span className="dg-cv-label dg-cv-file" title={active.name}>{active.name}</span>
            <span className="dg-cv-kind" data-kind={kind}>{KIND[kind]}</span>
            {active.author && (
              <span className="dg-cv-kind" title="Who made this file">
                Made by @{active.author.username || active.author.name || active.author.display_name || "a member"}
              </span>
            )}
          </div>
          <div className="dg-canvas-tools">
            <div className="dg-cv-switch" role="group" aria-label="Show this file as it is, or its bytes"
                 ref={slide("button.dg-cv-chip", '[aria-pressed="true"]')}
                 onKeyDown={(e) => roving(e, (to) => setView(((["rendered", "source", "diff"] as const)[to]) ?? "rendered"))}>
              <button type="button" className="dg-cv-chip" aria-pressed={view === "rendered"}
                      onClick={() => { setDir("prev"); setView("rendered"); }}>Rendered</button>
              <button type="button" className="dg-cv-chip" aria-pressed={view === "source"}
                      onClick={() => { setDir(view === "diff" ? "prev" : "next"); setView("source"); }}>Source</button>
              {hasVersions && (
                <button type="button" className="dg-cv-chip" aria-pressed={view === "diff"}
                        onClick={() => { setDir("next"); setView("diff"); }}>Diff</button>
              )}
            </div>
            {hasVersions && (
              <div className="dg-rf-versions" role="group" aria-label="Version">
                <button type="button" className="dg-cv-chip dg-cv-sq" aria-label="Previous version" disabled={version <= 0}
                        onClick={() => { setDir("prev"); setVersion((v) => Math.max(0, v - 1)); }}>‹</button>
                <span className="dg-rf-version">v{version + 1} / {versions!.length}</span>
                <button type="button" className="dg-cv-chip dg-cv-sq" aria-label="Next version" disabled={version >= versions!.length - 1}
                        onClick={() => { setDir("next"); setVersion((v) => Math.min(versions!.length - 1, v + 1)); }}>›</button>
              </div>
            )}
            <button type="button" className="dg-cv-chip" onClick={() => void copy()}>{copied ? "✓ Copied" : "Copy"}</button>
            {PRINTABLE.has(kind) && <button type="button" className="dg-cv-chip" onClick={() => void print()}>Print / PDF</button>}
            {POPOUT.has(kind) && <button type="button" className="dg-cv-chip dg-cv-pop" onClick={() => void popOut()}>Pop-out</button>}
            <button type="button" className="dg-cv-chip" onClick={download}>Download</button>
            <button type="button" className="dg-cv-chip dg-cv-sq" aria-label={fullscreen ? "Exit fullscreen" : "Fullscreen"}
                    aria-pressed={fullscreen} title="Fullscreen (f)"
                    onClick={() => setFullscreen((f) => !f)}>
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                {fullscreen ? <path d="M9 3v6H3M15 3v6h6M9 21v-6H3M15 21v-6h6" /> : <path d="M3 9V3h6M21 9V3h-6M3 15v6h6M21 15v6h-6" />}
              </svg>
            </button>
          </div>
        </div>
        <button type="button" className="dg-cv-close" aria-label="Close" onClick={onClose}>
          <svg fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="2" width="14" height="14" aria-hidden="true"><path strokeLinecap="round" strokeLinejoin="round" d="M6 18 18 6M6 6l12 12" /></svg>
        </button>
      </div>

      {/* S11 3.2: a run's other artifacts (including previous steps), one click or [ / ] away. */}
      {files && files.length > 1 && (
        <div className="dg-rf-switch">
          <button type="button" className="dg-cv-chip dg-cv-sq" aria-label="Previous step file" title="Previous file ([)"
                  onClick={() => switchArtifact(-1)}>‹</button>
          <div className="dg-rf-strip" style={{ display: "inline-flex", gap: 6, flex: "1 1 auto", minWidth: 0, overflowX: "auto", scrollbarWidth: "none" }}
               role="tablist" aria-label="Artifacts in this run"
               ref={slide("button.dg-rf-chip", '[aria-selected="true"]')}
               onKeyDown={(e) => roving(e, (to) => { const f = files[to]; if (f) onSelectFile?.(f); })}>
            {files.map((f, fi) => {
              const on = f.name === active.name && f.url === active.url;
              const stepMatch = /^inline:\/\/step-(\d+)\//.exec(f.url || "");
              const label = stepMatch ? `Step ${stepMatch[1]} · ${f.name}` : f.name;
              return (
                <button key={`${f.name}:${f.url}:${fi}`} type="button" role="tab" aria-selected={on}
                        className="dg-rf-chip" title={label} tabIndex={on ? 0 : -1} onClick={() => onSelectFile?.(f)}>{label}</button>
              );
            })}
          </div>
          <button type="button" className="dg-cv-chip dg-cv-sq" aria-label="Next step file" title="Next file (])"
                  onClick={() => switchArtifact(1)}>›</button>
        </div>
      )}

      {error && <p className="dg-way-error" role="alert">{error}</p>}
      <div className="dg-canvas-body" ref={body} onMouseUp={selectable ? onSelect : undefined}
           onScroll={() => quote && setQuote(null)}>
        <div key={`${active.url}:${active.name}:${version}:${view}`} className="dg-canvas-file dg-canvas-stage" ref={fileBox} tabIndex={-1} data-kind={kind} data-view={view} data-dir={dir}>
          {view === "rendered" ? (
            <ArtifactView key={`${active.url}:${active.name}`} file={active} variant="canvas" onViewSource={() => setView("source")} />
          ) : view === "diff" ? (
            diff === null ? (
              <p className="dg-way-note" aria-busy="true">Comparing versions…</p>
            ) : (
              <pre className="dg-rf-diff" tabIndex={0} aria-label="Diff across versions">
                {diff.map((line, i) => (
                  <div key={i} className="dg-rf-diff-line" data-kind={line.kind}>
                    <span aria-hidden="true">{line.kind === "add" ? "+" : line.kind === "del" ? "−" : " "}</span>
                    <code>{line.text || "\u200b"}</code>
                  </div>
                ))}
              </pre>
            )
          ) : source === null ? (
            <p className="dg-way-note" aria-busy="true">Reading {active.name}…</p>
          ) : source.error ? (
            <p className="dg-way-viewerr" role="alert">This file could not be read: {source.error}</p>
          ) : (
            <SourceView text={source.text} kind={kind} name={active.name} />
          )}
        </div>
        {quote && (
          <div className="dg-rf-refine" style={{ left: quote.x, top: quote.y }} role="toolbar" aria-label="Selection actions">
            {onRefineSelection && (
              <button type="button" onClick={() => { onRefineSelection(quote.text, active.name); setQuote(null); }}>
                Refine in step →
              </button>
            )}
            <button type="button" onClick={() => { void navigator.clipboard?.writeText(quote.text); setQuote(null); }}>Copy quote</button>
            <button type="button" className="dg-cv-sq" aria-label="Dismiss" onClick={() => setQuote(null)}>×</button>
          </div>
        )}
      </div>
    </PanelShell>
  );
}
