"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { pageDoc } from "@/components/chat/pageDoc";

/**
 * An HTML page an agent made, shown edge to edge in a sandbox with no same-origin access: it cannot read this site, your account or
 * your storage (`allow-same-origin` is never combined with `allow-scripts`). Above it, one slim bar: the screen size (Fit, Desktop,
 * Tablet, Phone), zoom, and reload. A script error inside the page does not hide it: a banner says so and offers the Source
 * (docs/blinkit/slice11spec.md §3.3). There is no pretend browser window around it.
 */
export type ViewerMode = "browser" | "page";          // kept so older callers compile; both draw the same clean viewer
export type Viewport = "fit" | "desktop" | "tablet" | "phone";
const WIDTHS: Record<Exclude<Viewport, "fit">, number> = { desktop: 1280, tablet: 768, phone: 390 };
const LABEL: Record<Viewport, string> = { fit: "Fit", desktop: "Desktop", tablet: "Tablet", phone: "Phone" };
const ZOOM_MIN = 50, ZOOM_MAX = 150, ZOOM_STEP = 10;
const KEYS = ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "];
const SIDEWAYS = new Set(["ArrowLeft", "ArrowRight", "PageUp", "PageDown", "Home", "End"]);

export default function HtmlViewer({ html, title, onViewSource }: {
  html: string; title: string; mode?: ViewerMode; onViewSource?: () => void;
}) {
  const [viewport, setViewport] = useState<Viewport>("fit");
  const [zoom, setZoom] = useState(100);
  const [reloads, setReloads] = useState(0);
  const [scriptError, setScriptError] = useState<{ message: string; line: number } | null>(null);
  const [deck, setDeck] = useState<{ count: number; index: number } | null>(null);
  const [box, setBox] = useState({ w: 0, h: 0 });
  const stage = useRef<HTMLDivElement>(null);
  const frame = useRef<HTMLIFrameElement>(null);

  // How much room the page has, so a wide page can be shown scaled down instead of cut off.
  useEffect(() => {
    const el = stage.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const read = () => setBox({ w: el.clientWidth, h: el.clientHeight });
    const ro = new ResizeObserver(read);
    ro.observe(el);
    read();
    return () => ro.disconnect();
  }, []);

  // The page reports its own script errors and slide-deck state (components/chat/pageDoc.ts); only this viewer's frame is believed.
  useEffect(() => {
    const onMessage = (e: MessageEvent) => {
      const d = e.data as { type?: string; message?: string; line?: number; count?: number; index?: number } | null;
      if (!d || e.source !== frame.current?.contentWindow) return;
      if (d.type === "kell:canvas-error") {
        setScriptError((prev) => prev ?? { message: String(d.message || "Script error"), line: Number(d.line) || 0 });
      } else if (d.type === "kell:deck-info" && typeof d.count === "number" && d.count > 1) {
        setDeck({ count: d.count, index: Math.max(0, Math.min(d.count - 1, Number(d.index) || 0)) });
      }
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, []);
  useEffect(() => { setScriptError(null); setDeck(null); }, [html, reloads]);
  const navDeck = (delta: -1 | 1) => {
    frame.current?.contentWindow?.postMessage({ type: "kell:deck-nav", delta }, "*");
  };

  // Zoom is applied once per animation frame, so holding Ctrl and spinning the wheel costs one render per frame.
  const pending = useRef<number | null>(null);
  const nudge = useCallback((to: number | ((z: number) => number)) => {
    const apply = (z: number) => Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, typeof to === "function" ? to(z) : to));
    if (pending.current !== null) cancelAnimationFrame(pending.current);
    pending.current = requestAnimationFrame(() => { pending.current = null; setZoom(apply); });
  }, []);
  useEffect(() => () => { if (pending.current !== null) cancelAnimationFrame(pending.current); }, []);
  useEffect(() => {
    const el = stage.current;
    if (!el) return;
    const wheel = (e: WheelEvent) => { if (!e.ctrlKey) return; e.preventDefault(); nudge((z) => z + (e.deltaY < 0 ? ZOOM_STEP : -ZOOM_STEP)); };
    el.addEventListener("wheel", wheel, { passive: false });
    return () => el.removeEventListener("wheel", wheel);
  }, [nudge]);

  // Arrow keys: a page (a slide deck above all) listens for them, so the frame takes focus as soon as it has loaded and when the
  // stage is clicked. If focus is on the viewer around the frame instead, the key is handed to the page (components/chat/pageDoc.ts).
  const focusFrame = useCallback(() => { frame.current?.focus({ preventScroll: true }); }, []);
  // On load the frame takes focus, but never from someone who is typing (the canvas editor re-renders this page on every edit).
  const focusOnLoad = useCallback(() => {
    const a = document.activeElement as HTMLElement | null;
    // Only an editor INSIDE the canvas (the canvas doc's own textarea) is protected. The room's chat composer is always focused, and
    // leaving focus there is exactly why the arrows did nothing after a deck opened.
    if (a && a.closest(".dg-canvas") && (a.tagName === "INPUT" || a.tagName === "TEXTAREA" || a.tagName === "SELECT" || a.isContentEditable)) return;
    // Half-written text in the chat box is not interrupted either; an empty box gives way to the page.
    if (a && (a.tagName === "TEXTAREA" || a.tagName === "INPUT") && (a as HTMLInputElement).value) return;
    focusFrame();
  }, [focusFrame]);
  // Whatever else holds focus (the room's chat box is refocused by many things), an arrow aimed at the page still reaches it: a key that
  // lands on the document, on the canvas's own chrome, or in an EMPTY chat box is handed to the page. Text being typed, any field inside
  // the canvas, and keys a control already handled are left alone.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || !KEYS.includes(e.key)) return;
      const t = e.target as HTMLElement | null;
      const win = frame.current?.contentWindow;
      if (!t || !win || !stage.current || stage.current.offsetParent === null || t === frame.current) return;
      const field = /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || t.isContentEditable;
      const inCanvas = !!t.closest?.(".dg-canvas");
      const ok = field
        ? !inCanvas && SIDEWAYS.has(e.key) && !(t as HTMLInputElement).value        // an empty chat box has no use for them
        : t === document.body || inCanvas;
      if (!ok) return;
      e.preventDefault();
      win.postMessage({ type: "kell:key", key: e.key, shift: e.shiftKey }, "*");
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);
  const onStageKey = (e: React.KeyboardEvent) => {
    if (e.target !== e.currentTarget || e.altKey || e.ctrlKey || e.metaKey || !KEYS.includes(e.key)) return;
    e.preventDefault();
    frame.current?.contentWindow?.postMessage({ type: "kell:key", key: e.key, shift: e.shiftKey }, "*");
  };

  const avail = Math.max(240, box.w);
  const logicalW = viewport === "fit" ? Math.round(avail / (zoom / 100)) : WIDTHS[viewport];
  // A preset wider than the panel is shrunk to fit it, then zoom is applied on top.
  const scale = (viewport === "fit" ? 1 : Math.min(1, avail / logicalW)) * (zoom / 100);
  const shownW = Math.round(logicalW * scale);
  const logicalH = box.h && scale ? Math.ceil(box.h / scale) : 600;

  return (
    <div className="dg-hv" data-viewport={viewport}>
      <div className="dg-hv-bar">
        <div className="dg-hv-seg" role="group" aria-label="Screen size">
          {(Object.keys(LABEL) as Viewport[]).map((v) => (
            <button key={v} type="button" aria-pressed={viewport === v} onClick={() => setViewport(v)}>{LABEL[v]}</button>
          ))}
        </div>
        <div className="dg-hv-seg" role="group" aria-label="Zoom">
          <button type="button" aria-label="Zoom out" disabled={zoom <= ZOOM_MIN} onClick={() => nudge((z) => z - ZOOM_STEP)}>−</button>
          <button type="button" className="dg-hv-zoom" aria-label="Reset zoom" title="Reset zoom" onClick={() => nudge(100)}>{zoom}%</button>
          <button type="button" aria-label="Zoom in" disabled={zoom >= ZOOM_MAX} onClick={() => nudge((z) => z + ZOOM_STEP)}>+</button>
        </div>
        {deck && deck.count > 1 && (
          <div className="dg-hv-seg" role="group" aria-label="Slide navigation">
            <button type="button" aria-label="Previous slide" disabled={deck.index <= 0} onClick={() => navDeck(-1)}>‹</button>
            <span className="dg-hv-zoom" style={{ display: "inline-flex", alignItems: "center", justifyContent: "center", fontSize: 12, padding: "0 6px" }}>
              {deck.index + 1} / {deck.count}
            </span>
            <button type="button" aria-label="Next slide" disabled={deck.index >= deck.count - 1} onClick={() => navDeck(1)}>›</button>
          </div>
        )}
        <button type="button" className="dg-hv-btn" aria-label="Reload" title="Reload" onClick={() => setReloads((n) => n + 1)}>
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-3-6.7M21 4v5h-5" /></svg>
        </button>
      </div>
      {scriptError && (
        <div className="dg-hv-error" role="status">
          <span>Script error: {scriptError.message}{scriptError.line ? ` (line ${scriptError.line})` : ""}</span>
          {onViewSource && <button type="button" onClick={onViewSource}>Switch to Source</button>}
          <button type="button" aria-label="Dismiss" onClick={() => setScriptError(null)}>×</button>
        </div>
      )}
      <div className="dg-hv-stage" ref={stage} tabIndex={0} aria-label={`${title} (arrow keys move through the page)`}
           onKeyDown={onStageKey} onMouseDown={(e) => { if (e.target === e.currentTarget) focusFrame(); }}>
        <div className="dg-hv-sheet" style={{ width: viewport === "fit" && zoom <= 100 ? "100%" : shownW, height: "100%" }}>
          <iframe
            ref={frame} key={`${title}:${reloads}`} title={title} className="dg-canvas-frame dg-hv-frame" srcDoc={pageDoc(html)} onLoad={focusOnLoad}
            sandbox="allow-scripts allow-downloads allow-forms" referrerPolicy="no-referrer"
            style={
              viewport === "fit" && zoom === 100
                ? { width: "100%", height: "100%" }
                : { width: logicalW, height: logicalH, transform: `scale(${scale})` }
            }
          />
        </div>
      </div>
    </div>
  );
}
