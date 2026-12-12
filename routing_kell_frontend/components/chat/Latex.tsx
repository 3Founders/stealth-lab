"use client";

import { useCallback, useEffect, useState } from "react";
import PdfViewer from "@/components/chat/PdfViewer";
import { compileLatexToPdf, type CompiledLatexResult } from "@/lib/latex-compile";

/**
 * PDF-only LaTeX renderer for Kell Canvas and Example Outputs.
 *
 * If a pre-rendered `pdfUrl` is already persisted on the output, displays it immediately via `<PdfViewer />`.
 * Otherwise compiles the TeX source server-side (`POST /v1/latex/compile` using Tectonic / pdflatex / xelatex
 * inside an isolated sandbox) and renders the resulting PDF directly — no client-side "fast preview" fallback.
 */
export default function Latex({
  text,
  title = "Document.tex",
  pdfUrl: preRenderedPdfUrl,
}: {
  text: string;
  title?: string;
  pdfUrl?: string | null;
}) {
  const [status, setStatus] = useState<"idle" | "compiling" | "ready" | "error">(
    preRenderedPdfUrl ? "ready" : "idle",
  );
  const [compiled, setCompiled] = useState<CompiledLatexResult | null>(null);
  const [pdfUrl, setPdfUrl] = useState<string>(preRenderedPdfUrl || "");
  const [retryNonce, setRetryNonce] = useState(0);

  useEffect(() => {
    if (preRenderedPdfUrl) {
      setPdfUrl(preRenderedPdfUrl);
      setStatus("ready");
      return;
    }

    const trimmed = text.trim();
    if (!trimmed) {
      setStatus("idle");
      setCompiled(null);
      setPdfUrl("");
      return;
    }

    const ctrl = new AbortController();
    let objectUrl = "";
    setStatus("compiling");

    const timer = window.setTimeout(() => {
      void (async () => {
        try {
          const res = await compileLatexToPdf(text, {
            title,
            signal: ctrl.signal,
            bypassCache: retryNonce > 0,
          });
          if (ctrl.signal.aborted) return;
          setCompiled(res);
          if (res.ok && res.pdfBlob && typeof URL !== "undefined" && typeof URL.createObjectURL === "function") {
            objectUrl = URL.createObjectURL(res.pdfBlob);
            setPdfUrl(objectUrl);
            setStatus("ready");
          } else {
            setPdfUrl("");
            setStatus("error");
          }
        } catch (e) {
          if (ctrl.signal.aborted || (e as Error)?.name === "AbortError") return;
          setPdfUrl("");
          setCompiled({
            ok: false,
            engine: "auto",
            pdfBlob: null,
            cached: false,
            packagesDownloaded: [],
            warnings: [],
            error: String((e as Error)?.message || "Could not reach the LaTeX compiler."),
            logTail: "",
            durationMs: 0,
          });
          setStatus("error");
        }
      })();
    }, 200);

    return () => {
      window.clearTimeout(timer);
      ctrl.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [text, title, preRenderedPdfUrl, retryNonce]);

  const pdfFileName = title.replace(/\.tex$/i, "") + ".pdf";

  const downloadPdf = useCallback(() => {
    if (compiled?.pdfBlob) {
      const href = URL.createObjectURL(compiled.pdfBlob);
      const a = document.createElement("a");
      a.href = href;
      a.download = pdfFileName;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.setTimeout(() => URL.revokeObjectURL(href), 10_000);
      return;
    }
    if (pdfUrl) {
      const a = document.createElement("a");
      a.href = pdfUrl;
      a.download = pdfFileName;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      document.body.appendChild(a);
      a.click();
      a.remove();
    }
  }, [compiled, pdfUrl, pdfFileName]);

  if (!text.trim() && !preRenderedPdfUrl) return null;

  return (
    <div className="dg-tex-shell">
      <div className="kc-toolbar" role="toolbar" aria-label={`PDF controls for ${title}`}>
        <div className="kc-toolbar-group">
          <span className="kc-meta">
            {status === "compiling"
              ? "Compiling PDF…"
              : status === "ready"
                ? compiled
                  ? `${compiled.engine}${compiled.cached ? " · cached" : compiled.durationMs > 0 ? ` · ${(compiled.durationMs / 1000).toFixed(1)}s` : ""}${compiled.packagesDownloaded.length > 0 ? ` · fetched ${compiled.packagesDownloaded.join(", ")}` : ""}`
                  : "Rendered PDF"
                : status === "error"
                  ? "PDF compile failed"
                  : "PDF"}
          </span>
        </div>
        <div className="kc-toolbar-group">
          {status === "ready" && (compiled?.pdfBlob || pdfUrl) && (
            <button type="button" className="kc-pill" onClick={downloadPdf}>
              Download PDF
            </button>
          )}
          {status === "error" && (
            <button type="button" className="kc-pill" onClick={() => setRetryNonce((n) => n + 1)}>
              Retry compile
            </button>
          )}
        </div>
      </div>

      {status === "compiling" && (
        <div className="dg-tex-compile-err" role="status" aria-live="polite">
          <p className="small">Compiling LaTeX to PDF…</p>
        </div>
      )}

      {status === "error" && compiled?.error && (
        <div className="dg-tex-compile-err" role="alert">
          <p className="small">
            <strong>LaTeX compile notice:</strong> {compiled.error}
          </p>
          {compiled.logTail && (
            <details className="dg-tex-note">
              <summary>Compiler log</summary>
              <pre className="dg-md-pre"><code>{compiled.logTail}</code></pre>
            </details>
          )}
        </div>
      )}

      {status === "ready" && pdfUrl && (
        <PdfViewer src={pdfUrl} title={pdfFileName} />
      )}
    </div>
  );
}
