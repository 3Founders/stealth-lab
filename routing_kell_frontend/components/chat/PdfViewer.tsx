"use client";

import { useEffect, useRef, useState } from "react";

type PdfDocProxy = {
  numPages: number;
  getPage: (n: number) => Promise<{
    getViewport: (opts: { scale: number }) => { width: number; height: number };
    render: (opts: { canvasContext: CanvasRenderingContext2D; viewport: { width: number; height: number } }) => {
      promise: Promise<void>;
      cancel: () => void;
    };
  }>;
  destroy?: () => Promise<void> | void;
};

/**
 * Mozilla pdf.js canvas PDF reader, loaded lazily so it adds zero bytes to non-PDF pages.
 * Falls back cleanly to native `<embed>` if pdf.js cannot initialize (e.g. jsdom / offline worker).
 */
export default function PdfViewer({ src, title }: { src: string; title: string }) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [doc, setDoc] = useState<PdfDocProxy | null>(null);
  const [page, setPage] = useState(1);
  const [numPages, setNumPages] = useState(0);
  const [scale, setScale] = useState(1.2);
  const [fallback, setFallback] = useState(false);

  useEffect(() => {
    let cancelled = false;
    let loaded: PdfDocProxy | null = null;
    setDoc(null);
    setPage(1);
    setNumPages(0);
    setFallback(false);

    if (typeof window === "undefined" || typeof HTMLCanvasElement === "undefined") {
      setFallback(true);
      return;
    }

    void (async () => {
      try {
        const pdfjs = await import("pdfjs-dist");
        if (pdfjs.GlobalWorkerOptions && !pdfjs.GlobalWorkerOptions.workerSrc) {
          pdfjs.GlobalWorkerOptions.workerSrc = `https://unpkg.com/pdfjs-dist@${pdfjs.version}/build/pdf.worker.min.mjs`;
        }
        const task = pdfjs.getDocument({ url: src });
        const pdf = (await task.promise) as unknown as PdfDocProxy;
        if (cancelled) {
          void pdf.destroy?.();
          return;
        }
        loaded = pdf;
        setDoc(pdf);
        setNumPages(pdf.numPages);
      } catch {
        if (!cancelled) setFallback(true);
      }
    })();

    return () => {
      cancelled = true;
      void loaded?.destroy?.();
    };
  }, [src]);

  useEffect(() => {
    if (!doc || !canvasRef.current) return;
    let cancelled = false;
    let renderTask: { promise: Promise<void>; cancel: () => void } | null = null;

    void (async () => {
      try {
        const p = await doc.getPage(page);
        if (cancelled || !canvasRef.current) return;
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        const vp = p.getViewport({ scale: scale * dpr });
        const canvas = canvasRef.current;
        canvas.width = Math.ceil(vp.width);
        canvas.height = Math.ceil(vp.height);
        canvas.style.width = `${Math.ceil(vp.width / dpr)}px`;
        canvas.style.height = `${Math.ceil(vp.height / dpr)}px`;
        const ctx = canvas.getContext("2d");
        if (!ctx) return;
        renderTask = p.render({ canvasContext: ctx, viewport: vp });
        await renderTask.promise;
      } catch {
        // cancelled or transient render error
      }
    })();

    return () => {
      cancelled = true;
      try { renderTask?.cancel(); } catch { /* ignore */ }
    };
  }, [doc, page, scale]);

  if (fallback) {
    return <embed className="dg-way-viewpdf" src={src} type="application/pdf" title={title} />;
  }

  return (
    <div className="kc-pdf">
      <div className="kc-toolbar" role="toolbar" aria-label={`PDF controls for ${title}`}>
        <div className="kc-toolbar-group">
          <button
            type="button"
            className="kc-pill"
            disabled={page <= 1}
            onClick={() => setPage((p) => Math.max(1, p - 1))}
          >
            ← Prev
          </button>
          <span className="kc-meta">
            {numPages > 0 ? `Page ${page} of ${numPages}` : "Loading PDF…"}
          </span>
          <button
            type="button"
            className="kc-pill"
            disabled={numPages === 0 || page >= numPages}
            onClick={() => setPage((p) => Math.min(numPages, p + 1))}
          >
            Next →
          </button>
        </div>
        <div className="kc-toolbar-group">
          <button
            type="button"
            className="kc-pill"
            aria-label="Zoom out"
            onClick={() => setScale((s) => Math.max(0.6, +(s - 0.2).toFixed(2)))}
          >
            −
          </button>
          <span className="kc-meta">{Math.round((scale / 1.2) * 100)}%</span>
          <button
            type="button"
            className="kc-pill"
            aria-label="Zoom in"
            onClick={() => setScale((s) => Math.min(2.4, +(s + 0.2).toFixed(2)))}
          >
            +
          </button>
        </div>
      </div>
      <div className="kc-pdf-stage">
        <canvas ref={canvasRef} className="kc-pdf-canvas" aria-label={title} />
      </div>
    </div>
  );
}
