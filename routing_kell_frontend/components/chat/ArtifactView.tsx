"use client";
// One output file, rendered as what it is: a picture, a PDF, a page in the sandboxed browser, Markdown, LaTeX, a table,
// JSON, or plain text. Used by the right-hand canvas (RunFilePanel) and by anything else that shows a run's file, so a
// file looks the same wherever it is opened and is fetched once, with the session's token (lib/chat/run-files.ts).
// A `.md`/`.txt` whose text is a JSON reply is drawn as the document the step declared (asDocument), the same rule the
// server applies, so the canvas never shows the envelope as prose.
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import Papa from "papaparse";
import { JsonView, allExpanded, collapseAllNested } from "react-json-view-lite";
import ReactMarkdown from "react-markdown";
import rehypeKatex from "rehype-katex";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import "katex/dist/katex.min.css";
import HtmlViewer from "@/components/chat/HtmlViewer";
import Latex from "@/components/chat/Latex";
import OpenUiArtifact from "@/components/chat/OpenUiArtifact";
import PdfViewer from "@/components/chat/PdfViewer";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import { artifactKind, asDocument, fetchArtifact, isBinaryKind, type ArtifactFile, type ArtifactKind } from "@/lib/chat/run-files";
import "@/components/chat/artifact-canvas.css";

/* ------------------------------------------------------------------------------------------------ CSV */
const NUM = /^\(?[-+]?[$€£₹]?\s?[\d,]*\.?\d+%?\)?$/;
const toNumber = (s: string): number => {
  const neg = /^\(.*\)$/.test(s.trim()) || s.trim().startsWith("-");
  const n = parseFloat(s.replace(/[^\d.]/g, ""));
  return Number.isNaN(n) ? 0 : neg ? -n : n;
};

/** A CSV as a table. Deliberately a small reader, not a CSV library: Way outputs are machine-written, so quoted commas
 *  and doubled quotes are handled and anything stranger falls back to the raw text rather than guessing. Sticky header,
 *  click a column to sort, a search box, numbers right-aligned, and Copy TSV for a spreadsheet. */
export function CsvTable({ text }: { text: string }) {
  const rows = useMemo(() => parseCsv(text), [text]);
  const [sort, setSort] = useState<{ col: number; dir: 1 | -1 } | null>(null);
  const [find, setFind] = useState("");
  const [copied, setCopied] = useState(false);
  const head = rows[0] ?? [];
  const body = useMemo(() => rows.slice(1), [rows]);
  const numeric = useMemo(() => head.map((_, c) => {
    const cells = body.map((r) => (r[c] ?? "").trim()).filter(Boolean);
    return cells.length > 0 && cells.every((v) => NUM.test(v));
  }), [head, body]);
  const shown = useMemo(() => {
    const q = find.trim().toLowerCase();
    let out = q ? body.filter((r) => r.some((c) => c.toLowerCase().includes(q))) : body;
    if (sort) {
      const { col, dir } = sort;
      out = [...out].sort((a, b) => (numeric[col]
        ? toNumber(a[col] ?? "") - toNumber(b[col] ?? "")
        : (a[col] ?? "").localeCompare(b[col] ?? "", undefined, { numeric: true })) * dir);
    }
    return out;
  }, [body, find, sort, numeric]);
  if (!rows.length) return <pre className="dg-way-viewsrc"><code>{text}</code></pre>;

  const copy = async () => {
    const tsv = [head, ...shown].map((r) => r.map((c) => c.replace(/[\t\r\n]+/g, " ")).join("\t")).join("\n");
    try { await navigator.clipboard.writeText(tsv); setCopied(true); window.setTimeout(() => setCopied(false), 1500); } catch { /* clipboard blocked */ }
  };
  const click = (c: number) => setSort((s) => (s?.col === c ? (s.dir === 1 ? { col: c, dir: -1 } : null) : { col: c, dir: 1 }));
  return (
    <div className="dg-csv">
      <div className="dg-csv-bar">
        <input type="search" className="dg-csv-find" placeholder="Filter rows…" aria-label="Filter rows" value={find} onChange={(e) => setFind(e.target.value)} />
        <span className="dg-csv-count" aria-live="polite">{find ? `${shown.length} of ${body.length} rows` : `${body.length} ${body.length === 1 ? "row" : "rows"}`}</span>
        <button type="button" className="dg-cv-chip" onClick={() => void copy()}>{copied ? "✓ Copied" : "Copy TSV"}</button>
      </div>
      <div className="dg-way-viewtable" tabIndex={0} aria-label="Table (arrow keys scroll)">
        <table>
          <thead>
            <tr>
              {head.map((h, i) => (
                <th key={i} data-num={numeric[i] || undefined} data-sort={sort?.col === i ? (sort.dir === 1 ? "asc" : "desc") : undefined}
                    aria-sort={sort?.col === i ? (sort.dir === 1 ? "ascending" : "descending") : "none"}>
                  <button type="button" className="dg-csv-th" onClick={() => click(i)}>{h}</button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>{shown.map((r, i) => <tr key={i}>{head.map((_, j) => <td key={j} data-num={numeric[j] || undefined}>{r[j] ?? ""}</td>)}</tr>)}</tbody>
        </table>
      </div>
    </div>
  );
}

function parseCsv(text: string): string[][] {
  const parsed = Papa.parse<string[]>(text, { skipEmptyLines: true });
  return (parsed.data || [])
    .map((row) => (Array.isArray(row) ? row.map((c) => String(c ?? "")) : []))
    .filter((r) => r.some((c) => c.trim().length > 0));
}

const JSON_STYLES = {
  container: "kc-json-container",
  basicChildStyle: "kc-json-child",
  childFieldsContainer: "kc-json-child",
  label: "kc-json-label",
  clickableLabel: "kc-json-label",
  nullValue: "kc-json-null",
  undefinedValue: "kc-json-null",
  stringValue: "kc-json-str",
  booleanValue: "kc-json-bool",
  numberValue: "kc-json-num",
  otherValue: "kc-json-str",
  punctuation: "kc-json-punct",
  collapseIcon: "kc-json-btn",
  expandIcon: "kc-json-btn",
  collapsedContent: "kc-json-punct",
  noQuotesForStringValues: false,
  quotesForFieldNames: false,
  ariaLables: { collapseJson: "Collapse", expandJson: "Expand" },
  stringifyStringValues: false,
};

export function JsonTree({ text }: { text: string }) {
  const [expandAll, setExpandAll] = useState(true);
  const [copied, setCopied] = useState(false);
  const parsed = useMemo(() => {
    try { return { ok: true as const, value: JSON.parse(text) }; }
    catch { return { ok: false as const, value: null }; }
  }, [text]);

  if (!parsed.ok || parsed.value === null || typeof parsed.value !== "object") {
    return <pre className="dg-way-viewsrc"><code>{text}</code></pre>;
  }

  const copyJson = async () => {
    try {
      await navigator.clipboard.writeText(JSON.stringify(parsed.value, null, 2));
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch { /* clipboard blocked */ }
  };

  return (
    <div className="kc-json">
      <div className="kc-toolbar">
        <div className="kc-toolbar-group">
          <button type="button" className="kc-pill" onClick={() => setExpandAll((v) => !v)}>
            {expandAll ? "Collapse all" : "Expand all"}
          </button>
          <button type="button" className="kc-pill" onClick={() => void copyJson()}>
            {copied ? "✓ Copied" : "Copy JSON"}
          </button>
        </div>
      </div>
      <div className="kc-json-tree">
        <JsonView
          data={parsed.value}
          shouldExpandNode={expandAll ? allExpanded : collapseAllNested}
          style={JSON_STYLES}
        />
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------------------------------------ Source */
type Lang = "html" | "latex" | "json" | "markdown" | "plain";
const LANG: Record<string, Lang> = { html: "html", latex: "latex", json: "json", markdown: "markdown" };
const MAX_LINES = 5000;

/** Light token colouring: tags, commands, keys, headings. Not a parser: anything it does not recognise is plain text. */
function highlight(line: string, lang: Lang): ReactNode {
  const pieces = (re: RegExp, cls: (m: RegExpExecArray) => string | null): ReactNode[] => {
    const out: ReactNode[] = [];
    let last = 0, m: RegExpExecArray | null, k = 0;
    re.lastIndex = 0;
    while ((m = re.exec(line))) {
      if (m[0] === "") { re.lastIndex += 1; continue; }
      const c = cls(m);
      if (m.index > last) out.push(line.slice(last, m.index));
      out.push(c ? <span key={k++} className={c}>{m[0]}</span> : m[0]);
      last = m.index + m[0].length;
    }
    if (last < line.length) out.push(line.slice(last));
    return out;
  };
  if (lang === "html") return pieces(/<\/?[A-Za-z][^>\s]*|\/?>|<!--.*?-->|<!--.*$/g, (m) => (m[0].startsWith("<!--") ? "dg-tk-c" : "dg-tk-t"));
  if (lang === "latex") return pieces(/%.*$|\\[A-Za-z@]+\*?/g, (m) => (m[0].startsWith("%") ? "dg-tk-c" : "dg-tk-t"));
  if (lang === "json") return pieces(/"(?:[^"\\]|\\.)*"(?=\s*:)/g, () => "dg-tk-t");
  if (lang === "markdown") return /^\s{0,3}#{1,6}\s/.test(line) ? <span className="dg-tk-t">{line}</span> : line;
  return line;
}

/** The file's bytes as text, with a line-number gutter you cannot select, token colours, a wrap switch and a line filter. */
export function SourceView({ text, kind, name }: { text: string; kind: ArtifactKind; name: string }) {
  const [wrap, setWrap] = useState(true);
  const [find, setFind] = useState("");
  const lang = LANG[kind] ?? "plain";
  const all = useMemo(() => text.split("\n"), [text]);
  const q = find.trim().toLowerCase();
  const lines = useMemo(() => {
    const numbered = all.slice(0, MAX_LINES).map((l, i) => ({ n: i + 1, l }));
    return q ? numbered.filter((x) => x.l.toLowerCase().includes(q)) : numbered;
  }, [all, q]);
  if (!text) return <p className="dg-way-note">{name} has no readable text. Use Download.</p>;
  return (
    <div className="dg-src" data-wrap={wrap || undefined}>
      <div className="dg-src-bar">
        <input type="search" className="dg-csv-find" placeholder="Filter lines…" aria-label="Filter lines" value={find} onChange={(e) => setFind(e.target.value)} />
        <span className="dg-csv-count">{q ? `${lines.length} of ${all.length} lines` : `${all.length} lines`}</span>
        <button type="button" className="dg-cv-chip" aria-pressed={wrap} onClick={() => setWrap((w) => !w)}>Wrap lines</button>
      </div>
      <pre className="dg-src-body" tabIndex={0} aria-label={`Source of ${name}`}>
        {lines.map(({ n, l }) => (
          <div key={n} className="dg-src-line"><span className="dg-src-no" aria-hidden="true">{n}</span><code>{highlight(l, lang) || "\u200b"}</code></div>
        ))}
        {all.length > MAX_LINES && !q && <div className="dg-src-line"><span className="dg-src-no" aria-hidden="true">…</span><code>{all.length - MAX_LINES} more lines. Use Download for the whole file.</code></div>}
      </pre>
    </div>
  );
}

/* ------------------------------------------------------------------------------------------------ Markdown */
/** Headings (## and ###) outside code fences, for the Contents pill. */
export function headingsOf(md: string): string[] {
  let fence = false;
  const out: string[] = [];
  for (const line of md.split("\n")) {
    if (/^\s*(```|~~~)/.test(line)) { fence = !fence; continue; }
    const m = !fence && /^#{2,3}\s+(.+?)\s*#*\s*$/.exec(line);
    if (m) out.push(m[1].replace(/[*_`]/g, ""));
  }
  return out;
}

function MarkdownDoc({ text }: { text: string }) {
  const box = useRef<HTMLDivElement>(null);
  const heads = useMemo(() => headingsOf(text), [text]);
  const [tocOpen, setTocOpen] = useState(false);
  const [activeHead, setActiveHead] = useState<string | null>(null);
  const slide = useSlideHighlight();
  const flashTimer = useRef<number | null>(null);

  useEffect(() => () => { if (flashTimer.current) window.clearTimeout(flashTimer.current); }, []);

  const jump = (title: string) => {
    setActiveHead(title);
    const hit = [...(box.current?.querySelectorAll("h1, h2, h3, h4, .dg-md-h") ?? [])].find((h) => (h.textContent || "").trim() === title);
    if (!hit) return;
    const reduced = typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    hit.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "start" });
    hit.classList.remove("dg-toc-landed");
    void (hit as HTMLElement).offsetWidth;
    hit.classList.add("dg-toc-landed");
    if (flashTimer.current) window.clearTimeout(flashTimer.current);
    flashTimer.current = window.setTimeout(() => hit.classList.remove("dg-toc-landed"), 900);
  };

  return (
    <div className="dg-prose" ref={box}>
      {heads.length >= 4 && (
        <nav className="dg-toc" data-open={tocOpen ? "true" : "false"} aria-label="Contents">
          <button
            type="button"
            className="dg-toc-toggle"
            aria-expanded={tocOpen}
            onClick={() => setTocOpen((o) => !o)}
          >
            <span className="dg-toc-title">
              <span className="dg-toc-glyph" aria-hidden="true">≡</span>
              <span>Contents</span>
              <span className="dg-toc-count">{heads.length}</span>
            </span>
            <svg className="dg-toc-chev" viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M4 6l4 4 4-4" />
            </svg>
          </button>
          <div className="dg-toc-body" aria-hidden={!tocOpen}>
            <div className="dg-toc-inner">
              <ul className="dg-toc-list" ref={slide("button", "button[aria-current='location']")}>
                {heads.map((h, i) => (
                  <li key={i}>
                    <button
                      type="button"
                      tabIndex={tocOpen ? 0 : -1}
                      aria-current={activeHead === h ? "location" : undefined}
                      onClick={() => jump(h)}
                    >
                      {h}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          </div>
        </nav>
      )}
      <div className="kc-md">
        <ReactMarkdown remarkPlugins={[remarkGfm, remarkMath]} rehypePlugins={[rehypeKatex]}>
          {text}
        </ReactMarkdown>
      </div>
    </div>
  );
}

type State = { src: string; text: string; error: string | null };

export default function ArtifactView({ file, variant = "deck", onViewSource }: {
  file: ArtifactFile;
  /** "canvas" gives prose the canvas's own measure and type; "deck" uses the step page's. */
  variant?: "deck" | "canvas";
  /** Lets a page's script-error banner switch the canvas to the file's Source. */
  onViewSource?: () => void;
}) {
  const kind: ArtifactKind = artifactKind(file);
  const hasInline = typeof file.inlineText === "string";
  const [state, setState] = useState<State>(() => ({
    src: "",
    text: hasInline ? file.inlineText! : "",
    error: null,
  }));

  useEffect(() => {
    // A file that cannot be shown in a page is not fetched at all: Download is the honest next step.
    if (kind === "binary") return;
    if (typeof file.inlineText === "string") {
      setState({ src: "", text: file.inlineText, error: null });
      return;
    }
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
      ? <PdfViewer src={state.src} title={file.name} />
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

  if (kind === "html") return <HtmlViewer html={state.text} title={file.name} onViewSource={onViewSource} />;
  if (kind === "openui" || /^root\s*=\s*[A-Z][A-Za-z0-9_]*\(/m.test(state.text.trim())) {
    return <OpenUiArtifact text={state.text} name={file.name} />;
  }
  // A `.md` that holds a JSON reply is drawn as the document the step declared (lib/chat/run-files.ts::asDocument).
  // The server does the same before sending; this covers a deployment older than that change.
  const doc = asDocument(state.text, file.name);
  if (kind === "markdown") {
    return variant === "canvas"
      ? <div className="dg-canvas-doc" tabIndex={0} aria-label={file.name}><MarkdownDoc text={doc} /></div>
      : <div className="dg-way-slide-out kc-md"><ReactMarkdown remarkPlugins={[remarkGfm, remarkMath]} rehypePlugins={[rehypeKatex]}>{doc}</ReactMarkdown></div>;
  }
  if (kind === "latex") {
    return variant === "canvas"
      ? <div className="dg-canvas-doc" tabIndex={0} aria-label={file.name}><Latex text={state.text} title={file.name} pdfUrl={file.pdfUrl} /></div>
      : <div className="dg-way-slide-out"><Latex text={state.text} title={file.name} pdfUrl={file.pdfUrl} /></div>;
  }
  if (kind === "csv") return <CsvTable text={state.text} />;
  if (kind === "json") return <JsonTree text={state.text} />;
  return <pre className="dg-way-viewsrc"><code>{doc}</code></pre>;
}
