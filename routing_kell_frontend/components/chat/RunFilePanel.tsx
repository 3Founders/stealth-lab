"use client";
// A run's output file in the right-hand canvas: the same pane the docs canvas uses, showing one file the run produced.
// It is read-only and belongs to the run (not a document you edit), so it is not a DocPanel entry: the head names the
// file, the body renders it as what it is (components/chat/ArtifactView.tsx), and Download uses the licence-checked route.
//
// Every file gets a `Rendered | Source` toggle (docs/blinkit/slice02spec.md §3.7): a rendered view that hides the bytes
// is how a person cannot tell a broken render from a broken file. The source is read from the same licence-checked
// route, so the toggle never becomes a second, ungated way to the file.
import { useEffect, useState } from "react";
import ArtifactView from "@/components/chat/ArtifactView";
import PanelShell from "@/components/chat/PanelShell";
import { downloadArtifact } from "@/lib/api";
import { artifactKind, fetchArtifact, type ArtifactFile } from "@/lib/chat/run-files";

const KIND: Record<string, string> = {
  image: "image", pdf: "PDF", html: "page", markdown: "Markdown", latex: "LaTeX",
  csv: "CSV", json: "JSON", text: "text", video: "video", audio: "audio", binary: "file",
};

export default function RunFilePanel({ file, onClose }: { file: ArtifactFile; onClose: () => void }) {
  const kind = artifactKind(file);
  const [error, setError] = useState<string | null>(null);
  const [view, setView] = useState<"rendered" | "source">("rendered");
  const [source, setSource] = useState<{ text: string; error: string | null } | null>(null);

  useEffect(() => {
    setSource(null);
    setError(null);
  }, [file.url, file.name]);

  const download = () => {
    setError(null);
    if (typeof file.inlineText === "string") {
      const blob = new Blob([file.inlineText], { type: file.media_type || "text/plain;charset=utf-8" });
      const href = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = href;
      a.download = file.name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(href), 1000);
      return;
    }
    void downloadArtifact(file.url, file.name).catch((e) => setError(String((e as Error)?.message || e)));
  };

  // Only read when asked: most files are looked at, not inspected.
  useEffect(() => {
    if (view !== "source" || source !== null) return;
    let gone = false;
    void fetchArtifact(file)
      .then(({ text }) => { if (!gone) setSource({ text: text ?? "", error: null }); })
      .catch((e) => { if (!gone) setSource({ text: "", error: String((e as Error)?.message || e) }); });
    return () => { gone = true; };
  }, [view, source, file]);

  return (
    <PanelShell open label={`Output: ${file.name}`}>
      <div className="dg-canvas-head">
        <div className="dg-canvas-headrow">
          <div className="dg-canvas-ver" dir="ltr">
            <span className="dg-cv-label dg-cv-file" title={file.name}>{file.name}</span>
            <span className="dg-cv-kind">{KIND[kind] || "file"}</span>
            {file.author && (
              <span className="dg-cv-kind" title="Who made this file">
                Made by @{file.author.username || file.author.name || file.author.display_name || "a member"}
              </span>
            )}
          </div>
          <div className="dg-canvas-tools">
            <div className="dg-cv-switch" role="group" aria-label="Show this file as it is, or its bytes">
              <button type="button" className="dg-cv-chip" aria-pressed={view === "rendered"}
                      onClick={() => setView("rendered")}>Rendered</button>
              <button type="button" className="dg-cv-chip" aria-pressed={view === "source"}
                      onClick={() => setView("source")}>Source</button>
            </div>
            <button type="button" className="dg-cv-chip" onClick={download}>Download</button>
          </div>
        </div>
        <button type="button" className="dg-cv-close" aria-label="Close" onClick={onClose}>
          <svg fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="2" width="14" height="14" aria-hidden="true"><path strokeLinecap="round" strokeLinejoin="round" d="M6 18 18 6M6 6l12 12" /></svg>
        </button>
      </div>
      {error && <p className="dg-way-error" role="alert">{error}</p>}
      <div className="dg-canvas-body">
        <div className="dg-canvas-file" data-kind={kind} data-view={view}>
          {view === "rendered" ? (
            <ArtifactView file={file} variant="canvas" />
          ) : source === null ? (
            <p className="dg-way-note" aria-busy="true">Reading {file.name}…</p>
          ) : source.error ? (
            <p className="dg-way-viewerr" role="alert">This file could not be read: {source.error}</p>
          ) : (
            // A binary's "source" is its bytes, not prose: saying so is more honest than drawing mojibake.
            <pre className="dg-way-viewsrc"><code>{source.text || `${file.name} is a ${KIND[kind] || "binary"} file: it has no readable text. Use Download.`}</code></pre>
          )}
        </div>
      </div>
    </PanelShell>
  );
}
