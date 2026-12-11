"use client";
// One output file, rendered as what it is: a picture, a PDF, a page in the sandboxed browser, Markdown, LaTeX, a table,
// JSON, or plain text. Used by the right-hand canvas (RunFilePanel) and by anything else that shows a run's file, so a
// file looks the same wherever it is opened and is fetched once, with the session's token (lib/chat/run-files.ts).
// A `.md`/`.txt` whose text is a JSON reply is drawn as the document the step declared (asDocument), the same rule the
// server applies, so the canvas never shows the envelope as prose.
import { useEffect, useState } from "react";
import HtmlViewer from "@/components/chat/HtmlViewer";
import Latex from "@/components/chat/Latex";
import Markdown from "@/components/chat/Markdown";
import { artifactKind, asDocument, fetchArtifact, isBinaryKind, type ArtifactFile, type ArtifactKind } from "@/lib/chat/run-files";

/** A CSV as a table. Deliberately a small reader, not a CSV library: Way outputs are machine-written, so quoted commas
 *  and doubled quotes are handled and anything stranger falls back to the raw text rather than guessing. */
function CsvTable({ text }: { text: string }) {
  const rows = parseCsv(text);
  if (!rows.length) return <pre className="dg-way-viewsrc"><code>{text}</code></pre>;
  const [head, ...body] = rows;
  return (
    <div className="dg-way-viewtable">
      <table>
        <thead><tr>{head.map((h, i) => <th key={i}>{h}</th>)}</tr></thead>
        <tbody>{body.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>)}</tbody>
      </table>
    </div>
  );
}

function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let quoted = false;
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"' && text[i + 1] === '"') { cell += '"'; i += 1; }
      else if (ch === '"') quoted = false;
      else cell += ch;
      continue;
    }
    if (ch === '"') { quoted = true; continue; }
    if (ch === ",") { row.push(cell); cell = ""; continue; }
    if (ch === "\n") { row.push(cell); rows.push(row); row = []; cell = ""; continue; }
    if (ch !== "\r") cell += ch;
  }
  if (cell.length || row.length) { row.push(cell); rows.push(row); }
  return rows.filter((r) => r.some((c) => c.trim().length > 0));
}

type State = { src: string; text: string; error: string | null };

export default function ArtifactView({ file, variant = "deck" }: {
  file: ArtifactFile;
  /** "canvas" gives prose the canvas's own measure and type; "deck" uses the step page's. */
  variant?: "deck" | "canvas";
}) {
  const kind: ArtifactKind = artifactKind(file);
  const [state, setState] = useState<State>({ src: "", text: "", error: null });

  useEffect(() => {
    // A file that cannot be shown in a page is not fetched at all: Download is the honest next step.
    if (kind === "binary") return;
    let gone = false;
    let url = "";
    setState({ src: "", text: "", error: null });
    void (async () => {
      try {
        const { blob, text } = await fetchArtifact(file);
        if (gone) return;
        if (isBinaryKind(kind)) {
          if (!blob) throw new Error("the file came back empty");
          url = URL.createObjectURL(blob);
          setState({ src: url, text: "", error: null });
        } else {
          setState({ src: "", text: text ?? "", error: null });
        }
      } catch (e) {
        if (!gone) setState({ src: "", text: "", error: String((e as Error)?.message || e) });
      }
    })();
    return () => { gone = true; if (url) URL.revokeObjectURL(url); };
    // By value, not by object: the deck rebuilds `file` on every poll, and a new object must not re-fetch the bytes.
  }, [file.url, file.name, file.media_type, file.text, file.inlineText, kind]);

  if (kind === "binary" || (!isBinaryKind(kind) && state.text.includes("\0"))) {
    return <p className="dg-way-note">{file.name} cannot be shown in the page. Use Download to open it.</p>;
  }
  if (state.error) return <p className="dg-way-viewerr" role="alert">This file could not be read: {state.error}</p>;

  if (kind === "image") {
    // eslint-disable-next-line @next/next/no-img-element
    return state.src
      ? <img className="dg-way-viewimg" src={state.src} alt={file.name} />
      : <p className="dg-way-note" aria-busy="true">Reading {file.name}…</p>;
  }
  if (kind === "pdf") {
    return state.src
      ? <embed className="dg-way-viewpdf" src={state.src} type="application/pdf" title={file.name} />
      : <p className="dg-way-note" aria-busy="true">Reading {file.name}…</p>;
  }
  // A video or a voice-over plays in place (S02 §3.7). The bytes come from the licence-checked route as a Blob, so the
  // element never needs a header the browser cannot send; seeking works because the route answers HTTP Range.
  if (kind === "video") {
    return state.src
      ? <video className="dg-way-viewvideo" src={state.src} controls playsInline preload="metadata">{file.name}</video>
      : <p className="dg-way-note" aria-busy="true">Reading {file.name}…</p>;
  }
  if (kind === "audio") {
    return state.src
      ? <audio className="dg-way-viewaudio" src={state.src} controls preload="metadata" aria-label={file.name} />
      : <p className="dg-way-note" aria-busy="true">Reading {file.name}…</p>;
  }
  if (!state.text) return <p className="dg-way-note" aria-busy="true">Reading {file.name}…</p>;

  if (kind === "html") return <HtmlViewer html={state.text} title={file.name} mode="browser" />;
  // A `.md` that holds a JSON reply is drawn as the document the step declared (lib/chat/run-files.ts::asDocument).
  // The server does the same before sending; this covers a deployment older than that change.
  const doc = asDocument(state.text, file.name);
  if (kind === "markdown") {
    return variant === "canvas"
      ? <div className="dg-canvas-doc" tabIndex={0} aria-label={file.name}><Markdown text={doc} /></div>
      : <div className="dg-way-slide-out"><Markdown text={doc} /></div>;
  }
  if (kind === "latex") {
    return variant === "canvas"
      ? <div className="dg-canvas-doc" tabIndex={0} aria-label={file.name}><Latex text={state.text} /></div>
      : <div className="dg-way-slide-out"><Latex text={state.text} /></div>;
  }
  if (kind === "csv") return <CsvTable text={state.text} />;
  if (kind === "json") {
    try {
      return <pre className="dg-way-viewsrc"><code>{JSON.stringify(JSON.parse(state.text), null, 2)}</code></pre>;
    } catch {
      return <pre className="dg-way-viewsrc"><code>{state.text}</code></pre>;   // not valid JSON: show it as it came
    }
  }
  return <pre className="dg-way-viewsrc"><code>{doc}</code></pre>;
}
