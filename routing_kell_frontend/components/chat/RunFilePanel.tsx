"use client";
// A run's output file in the right-hand canvas: the same pane the docs canvas uses, showing one file the run produced.
// It is read-only and belongs to the run (not a document you edit), so it is not a DocPanel entry: the head names the
// file, the body renders it as what it is (components/chat/ArtifactView.tsx), and Download uses the licence-checked route.
import { useState } from "react";
import ArtifactView from "@/components/chat/ArtifactView";
import PanelShell from "@/components/chat/PanelShell";
import { downloadArtifact } from "@/lib/api";
import { artifactKind, type ArtifactFile } from "@/lib/chat/run-files";

const KIND: Record<string, string> = {
  image: "image", pdf: "PDF", html: "page", markdown: "Markdown", latex: "LaTeX",
  csv: "CSV", json: "JSON", text: "text", binary: "file",
};

export default function RunFilePanel({ file, onClose }: { file: ArtifactFile; onClose: () => void }) {
  const kind = artifactKind(file);
  const [error, setError] = useState<string | null>(null);
  const download = () => {
    setError(null);
    void downloadArtifact(file.url, file.name).catch((e) => setError(String((e as Error)?.message || e)));
  };
  return (
    <PanelShell open label={`Output: ${file.name}`}>
      <div className="dg-canvas-head">
        <div className="dg-canvas-headrow">
          <div className="dg-canvas-ver" dir="ltr">
            <span className="dg-cv-label dg-cv-file" title={file.name}>{file.name}</span>
            <span className="dg-cv-kind">{KIND[kind] || "file"}</span>
          </div>
          <div className="dg-canvas-tools">
            <button type="button" className="dg-cv-chip" onClick={download}>Download</button>
          </div>
        </div>
        <button type="button" className="dg-cv-close" aria-label="Close" onClick={onClose}>
          <svg fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="2" width="14" height="14" aria-hidden="true"><path strokeLinecap="round" strokeLinejoin="round" d="M6 18 18 6M6 6l12 12" /></svg>
        </button>
      </div>
      {error && <p className="dg-way-error" role="alert">{error}</p>}
      <div className="dg-canvas-body">
        <div className="dg-canvas-file" data-kind={kind}>
          <ArtifactView file={file} variant="canvas" />
        </div>
      </div>
    </PanelShell>
  );
}
