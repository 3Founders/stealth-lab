"use client";

import dynamic from "next/dynamic";
import { useMemo } from "react";

const EmbedPdfViewer = dynamic(
  () => import("@embedpdf/react-pdf-viewer").then((mod) => mod.PDFViewer),
  {
    ssr: false,
    loading: () => <p className="dg-way-note" aria-busy="true">Loading PDF viewer…</p>,
  },
);

function canRunEmbedPdf(): boolean {
  if (typeof window === "undefined") return false;
  // jsdom and environments without Web Workers / WebAssembly fall back cleanly to native <embed>.
  if (typeof Worker === "undefined" || typeof WebAssembly === "undefined") return false;
  if (typeof navigator !== "undefined" && /jsdom/i.test(navigator.userAgent || "")) return false;
  return true;
}

/**
 * Standard PDF viewer powered by EmbedPDF (PDFium WebAssembly, Apache-2.0 / MIT):
 * continuous multi-page scroll, sharp text selection & copy, Ctrl+F search, thumbnails,
 * outline/bookmarks, zoom/fit-width, print, and download.
 *
 * Falls back cleanly to native `<embed>` in jsdom / environments without Web Workers or WASM.
 */
export default function PdfViewer({ src, title }: { src: string; title: string }) {
  const supported = useMemo(() => canRunEmbedPdf(), []);
  const config = useMemo(
    () => ({
      src,
      theme: { preference: "system" as const },
    }),
    [src],
  );

  if (!supported) {
    return <embed className="dg-way-viewpdf" src={src} type="application/pdf" title={title} />;
  }

  return (
    <div
      className="kc-pdf kc-embedpdf"
      aria-label={title}
      data-lenis-prevent=""
      style={{
        width: "100%",
        height: "min(78vh, 840px)",
        minHeight: 540,
        borderRadius: 12,
        overflow: "hidden",
      }}
    >
      <EmbedPdfViewer
        key={src}
        config={config}
        style={{ width: "100%", height: "100%" }}
      />
    </div>
  );
}
