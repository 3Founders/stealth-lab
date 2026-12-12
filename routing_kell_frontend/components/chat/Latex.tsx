"use client";
import katex from "katex";
import "katex/dist/katex.min.css";
import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import PdfViewer from "@/components/chat/PdfViewer";
import { compileLatexToPdf, type CompiledLatexResult } from "@/lib/latex-compile";
import { parseLatex, type Block, type Inline, type LatexDoc, type MathRenderer } from "@/lib/chat/latex";

/**
 * LaTeX source, typeset: the canvas's counterpart of Markdown.tsx for documents written in LaTeX. Maths goes through KaTeX (which escapes its own
 * output and, with trust off, cannot make links or run anything); everything else is built as React elements, never raw HTML. See
 * lib/chat/latex.ts for what is read and what is not.
 */
const typeset: MathRenderer = (src, display, macros) =>
  katex.renderToString(src, { displayMode: display, throwOnError: false, strict: "ignore", trust: false, output: "html", macros: { ...macros }, maxSize: 20, maxExpand: 500 });

const safeHref = (h: string): string | null => { try { const u = new URL(h, "https://example.invalid"); return u.protocol === "http:" || u.protocol === "https:" ? h : null; } catch { return null; } };

function Inl({ nodes, doc }: { nodes: Inline[]; doc: LatexDoc }): ReactNode {
  return nodes.map((n, i) => {
    switch (n.t) {
      case "text": return <Fragment key={i}>{n.s}</Fragment>;
      case "b": return <strong key={i}><Inl nodes={n.c} doc={doc} /></strong>;
      case "i": return <em key={i}><Inl nodes={n.c} doc={doc} /></em>;
      case "u": return <u key={i}><Inl nodes={n.c} doc={doc} /></u>;
      case "tt": return <code key={i}><Inl nodes={n.c} doc={doc} /></code>;
      case "sc": return <span key={i} className="dg-tex-sc"><Inl nodes={n.c} doc={doc} /></span>;
      case "sf": return <span key={i} className="dg-tex-sf"><Inl nodes={n.c} doc={doc} /></span>;
      case "fn": return <span key={i} className="dg-tex-fn" title={flat(n.c)}>⁽ⁿ⁾<span className="dg-tex-fn-text"> [{flat(n.c)}]</span></span>;
      case "br": return <br key={i} />;
      case "math": return <span key={i} className="dg-tex-m" dangerouslySetInnerHTML={{ __html: typeset(n.s, false, {}) }} />;
      case "link": { const h = safeHref(n.href); return h ? <a key={i} href={h} target="_blank" rel="noopener noreferrer"><Inl nodes={n.c} doc={doc} /></a> : <Fragment key={i}><Inl nodes={n.c} doc={doc} /></Fragment>; }
      case "ref": { const v = doc.labels[n.label]; return <span key={i} className="dg-tex-ref" data-missing={v === undefined || undefined}>{n.paren ? `(${v ?? "?"})` : (v ?? "??")}</span>; }
      case "cite": return <span key={i} className="dg-tex-ref">[{n.keys.map((k) => doc.cites[k] ?? "?").join(", ")}]</span>;
    }
  });
}

const flat = (c: Inline[]): string => c.map((n) => (n.t === "text" ? n.s : "c" in n ? flat(n.c as Inline[]) : n.t === "math" ? n.s : "")).join("");

function Blk({ b, doc }: { b: Block; doc: LatexDoc }): ReactNode {
  switch (b.t) {
    case "title":
      return (
        <header className="dg-tex-title">
          {b.title.length > 0 && <h1><Inl nodes={b.title} doc={doc} /></h1>}
          {b.author.length > 0 && <p className="dg-tex-author"><Inl nodes={b.author} doc={doc} /></p>}
          {b.date.length > 0 && <p className="dg-tex-date"><Inl nodes={b.date} doc={doc} /></p>}
        </header>
      );
    case "h": {
      const Tag = (b.level <= 1 ? "h2" : b.level === 2 ? "h3" : "h4") as "h2";
      return <Tag className={`dg-tex-h dg-tex-h${Math.min(b.level, 4)}`}>{b.num && <span className="dg-tex-num">{b.num}</span>}<Inl nodes={b.c} doc={doc} /></Tag>;
    }
    case "p": return <p><Inl nodes={b.c} doc={doc} /></p>;
    case "list": {
      const items = b.items.map((it, i) => (
        <li key={i}>{it.label && <b className="dg-tex-dt"><Inl nodes={it.label} doc={doc} /> </b>}<Blks bs={it.c} doc={doc} /></li>
      ));
      return b.kind === "ol" ? <ol>{items}</ol> : b.kind === "dl" ? <ul className="dg-tex-dl">{items}</ul> : <ul>{items}</ul>;
    }
    case "math": return <div className="dg-tex-display" dangerouslySetInnerHTML={{ __html: b.html }} />;
    case "thm":
      return (
        <div className={`dg-tex-thm${b.proof ? " is-proof" : ""}`}>
          <b className="dg-tex-thm-head">{b.name}{b.num ? ` ${b.num}` : ""}{b.note && <span> (<Inl nodes={b.note} doc={doc} />)</span>}.</b>{" "}
          <Blks bs={b.c} doc={doc} inline />
          {b.proof && <span className="dg-tex-qed" aria-hidden="true">∎</span>}
        </div>
      );
    case "table":
      return (
        <div className="dg-tex-table-wrap">
          <table className="dg-tex-table">
            <tbody>
              {b.rows.map((row, r) => (
                <tr key={r}>
                  {row.map((c, k) => (
                    <td key={k} colSpan={c.span} data-a={c.align} data-t={c.top || undefined} data-b={c.bottom || undefined} data-l={c.left || undefined} data-r={c.right || undefined}>
                      <Inl nodes={c.c} doc={doc} />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    case "float":
      return (
        <figure className={`dg-tex-float dg-tex-${b.kind}`}>
          <Blks bs={b.c} doc={doc} />
          {b.caption && <figcaption><b>{b.kind === "table" ? "Table" : "Figure"} {b.num}.</b> <Inl nodes={b.caption} doc={doc} /></figcaption>}
        </figure>
      );
    case "image": return <div className="dg-tex-image" role="img" aria-label={b.name}>picture: {b.name}</div>;
    case "pre": return <pre className="dg-md-pre"><code>{b.s}</code></pre>;
    case "quote": return <blockquote><Blks bs={b.c} doc={doc} /></blockquote>;
    case "center": return <div className="dg-tex-center"><Blks bs={b.c} doc={doc} /></div>;
    case "abstract": return <div className="dg-tex-abstract"><b>Abstract</b><Blks bs={b.c} doc={doc} /></div>;
    case "toc":
      return (
        <nav className="dg-tex-toc" aria-label="Contents">
          <b>Contents</b>
          <ul>{b.items.filter((h) => h.level >= 1 && h.level <= 3).map((h, i) => <li key={i} style={{ paddingLeft: `${(h.level - 1) * 16}px` }}>{h.num && <span className="dg-tex-num">{h.num}</span>}<Inl nodes={h.c} doc={doc} /></li>)}</ul>
        </nav>
      );
    case "bib":
      return (
        <section className="dg-tex-bib">
          <h2 className="dg-tex-h dg-tex-h1">References</h2>
          <ol>{b.items.map((it) => <li key={it.key} value={it.num}><Inl nodes={it.c} doc={doc} /></li>)}</ol>
        </section>
      );
  }
}

function Blks({ bs, doc, inline }: { bs: Block[]; doc: LatexDoc; inline?: boolean }): ReactNode {
  return bs.map((b, i) => (inline && b.t === "p" && i === 0 ? <span key={i}><Inl nodes={b.c} doc={doc} /></span> : <Blk key={i} b={b} doc={doc} />));
}

/* ------------------------------------------------------------------------------------------------ Beamer decks */
type Slide = { title: string; body: string; notes: string[] };
type Outline = { kind: "section" | "slide"; title: string; slide?: number };

/** The text of the `{...}` group that starts at `s[i]`, and the index just after it. Escaped braces do not count. */
function group(s: string, i: number): [string, number] | null {
  if (s[i] !== "{") return null;
  let depth = 0;
  for (let j = i; j < s.length; j += 1) {
    if (s[j] === "\\") { j += 1; continue; }
    if (s[j] === "{") depth += 1;
    else if (s[j] === "}" && --depth === 0) return [s.slice(i + 1, j), j + 1];
  }
  return null;
}

/** Beamer is a document made of `\begin{frame}` blocks. Reading them as one flowing paper loses the slides, so they are split here:
 *  the preamble (macros, \title) is kept for every slide, `\note{...}` is lifted out, and what Beamer adds on top of LaTeX
 *  (blocks, columns, \pause, \alert) is reduced to what the page reader understands. */
export function splitBeamer(text: string): { preamble: string; slides: Slide[]; outline: Outline[] } | null {
  if (!/\\begin\{frame\}/.test(text)) return null;
  const src = text.replace(/\r\n?/g, "\n").replace(/(^|[^\\])%.*$/gm, "$1");
  const d = src.indexOf("\\begin{document}");
  const preamble = d >= 0 ? src.slice(0, d) : "";
  const body = d >= 0 ? src.slice(d) : src;
  const slides: Slide[] = [];
  const outline: Outline[] = [];
  const re = /\\begin\{frame\}|\\section\*?\{([^}]*)\}/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(body))) {
    if (m[1] !== undefined) { outline.push({ kind: "section", title: m[1].trim() }); continue; }
    const end = body.indexOf("\\end{frame}", re.lastIndex);
    if (end < 0) break;
    let inner = body.slice(re.lastIndex, end);
    re.lastIndex = end + "\\end{frame}".length;
    let title = "";
    inner = inner.replace(/^\s*(\[[^\]]*\]|<[^>]*>)*/, "");
    const lead = inner.match(/^\s*/)![0].length;
    const g = group(inner, lead);
    if (g) { title = g[0]; inner = inner.slice(g[1]); const sub = group(inner, inner.match(/^\s*/)![0].length); if (sub) inner = inner.slice(sub[1]); }
    const ft = inner.match(/\\frametitle\s*\{/);
    if (ft && ft.index !== undefined) {
      const fg = group(inner, ft.index + ft[0].length - 1);
      if (fg) { if (!title) title = fg[0]; inner = inner.slice(0, ft.index) + inner.slice(fg[1]); }
    }
    const notes: string[] = [];
    for (;;) {                                           // lift every \note{...} out of the slide
      const n = inner.match(/\\note\s*(\[[^\]]*\])?\s*\{/);
      if (!n || n.index === undefined) break;
      const ng = group(inner, n.index + n[0].length - 1);
      if (!ng) break;
      notes.push(ng[0].trim());
      inner = inner.slice(0, n.index) + inner.slice(ng[1]);
    }
    inner = inner
      .replace(/\\titlepage\b/g, "\\maketitle")
      .replace(/\\(pause|centering|vfill|vspace\*?\{[^}]*\}|framebreak)\b/g, "")
      .replace(/\\alert\s*\{/g, "\\textbf{")
      .replace(/\\begin\{(?:block|alertblock|exampleblock)\}\s*\{([^}]*)\}/g, "\n\n\\textbf{$1}\n\n")
      .replace(/\\end\{(?:block|alertblock|exampleblock)\}/g, "\n\n")
      .replace(/\\(?:begin|end)\{columns\}(\[[^\]]*\])?/g, "\n\n")
      .replace(/\\begin\{column\}(\[[^\]]*\])?\s*\{[^}]*\}/g, "\n\n")
      .replace(/\\end\{column\}/g, "\n\n")
      .replace(/\\column\s*\{[^}]*\}/g, "\n\n");
    slides.push({ title: title.trim(), body: inner.trim(), notes });
    outline.push({ kind: "slide", title: title.trim() || `Slide ${slides.length}`, slide: slides.length - 1 });
  }
  return slides.length ? { preamble, slides, outline } : null;
}

function BeamerDeck({ deck }: { deck: NonNullable<ReturnType<typeof splitBeamer>> }) {
  const root = useRef<HTMLDivElement>(null);
  const cards = useMemo(() => deck.slides.map((s) => {
    const source = `${deck.preamble}\n\\begin{document}\n${s.body}\n\\end{document}`;
    try { return { doc: parseLatex(source, typeset), source }; } catch { return { doc: null, source }; }
  }), [deck]);
  const jump = (i: number) => root.current?.querySelector<HTMLElement>(`[data-slide="${i}"]`)?.scrollIntoView({ behavior: "smooth", block: "start" });
  // Arrow keys move through the slides: Left / Right / PageUp / PageDown go to the previous / next one, Home / End to the first / last.
  // Up / Down are left to the browser, which scrolls a long slide.
  const onKey = (e: React.KeyboardEvent) => {
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    const slides = [...(root.current?.querySelectorAll<HTMLElement>("[data-slide]") ?? [])];
    if (!slides.length) return;
    const scroller = root.current?.closest<HTMLElement>(".dg-canvas-file") ?? root.current?.closest<HTMLElement>(".dg-canvas-doc") ?? null;
    const top = scroller ? scroller.getBoundingClientRect().top : 0;
    const rel = slides.map((s) => s.getBoundingClientRect().top - top);
    let current = 0;                                // the last slide whose top has reached the top edge
    rel.forEach((r, i) => { if (r <= 8) current = i; });
    let to: number;
    if (e.key === "ArrowRight" || e.key === "PageDown") to = Math.min(slides.length - 1, current + 1);
    else if (e.key === "ArrowLeft" || e.key === "PageUp") to = rel[current] < -8 ? current : Math.max(0, current - 1);   // mid-slide: back to its start first
    else if (e.key === "Home") to = 0;
    else if (e.key === "End") to = slides.length - 1;
    else return;
    e.preventDefault();
    jump(to);
  };
  return (
    <div className="dg-tex-deck" ref={root} tabIndex={0} onKeyDown={onKey} aria-label="Slides (arrow keys change slide)">
      {deck.outline.length >= 3 && (
        <nav className="dg-tex-outline" aria-label="Slides">
          {deck.outline.map((o, i) => o.kind === "section"
            ? <span key={i} className="dg-tex-outline-sec">{o.title}</span>
            : <button key={i} type="button" onClick={() => jump(o.slide!)}>{(o.slide ?? 0) + 1}. {o.title}</button>)}
        </nav>
      )}
      {deck.slides.map((s, i) => (
        <section key={i} className="dg-tex-frame" data-slide={i} aria-label={s.title || `Slide ${i + 1}`}>
          <span className="dg-tex-frame-no">{i + 1} / {deck.slides.length}</span>
          {s.title && <h3 className="dg-tex-frame-title">{s.title}</h3>}
          <div className="dg-tex-frame-body">
            {cards[i].doc ? <Blks bs={cards[i].doc!.blocks} doc={cards[i].doc!} /> : <pre className="dg-md-pre"><code>{s.body}</code></pre>}
          </div>
          {s.notes.length > 0 && (
            <details className="dg-tex-note"><summary>Speaker notes</summary>{s.notes.map((n, k) => <p key={k}>{n}</p>)}</details>
          )}
        </section>
      ))}
    </div>
  );
}

export default function Latex({ text, title = "Document.tex" }: { text: string; title?: string }) {
  const deck = useMemo(() => { try { return splitBeamer(text); } catch { return null; } }, [text]);
  const doc = useMemo(() => {
    if (deck) return null;
    try { return parseLatex(text, typeset); } catch { return null; }
  }, [text, deck]);

  const [mode, setMode] = useState<"pdf" | "preview">("pdf");
  const [status, setStatus] = useState<"idle" | "compiling" | "ready" | "error">("idle");
  const [compiled, setCompiled] = useState<CompiledLatexResult | null>(null);
  const [pdfUrl, setPdfUrl] = useState<string>("");
  const [retryNonce, setRetryNonce] = useState(0);

  useEffect(() => {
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
    }, 350);

    return () => {
      window.clearTimeout(timer);
      ctrl.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [text, title, retryNonce]);

  const downloadPdf = useCallback(() => {
    if (!compiled?.pdfBlob) return;
    const href = URL.createObjectURL(compiled.pdfBlob);
    const a = document.createElement("a");
    a.href = href;
    a.download = title.replace(/\.tex$/i, "") + ".pdf";
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(href), 10_000);
  }, [compiled, title]);

  if (!text.trim()) return null;

  const fallbackPreview = deck ? (
    <article className="dg-tex" lang="en"><BeamerDeck deck={deck} /></article>
  ) : !doc ? (
    <pre className="dg-md-pre"><code>{text}</code></pre>
  ) : (
    <article className="dg-tex" lang="en">
      <Blks bs={doc.blocks} doc={doc} />
      {doc.errors > 0 && <p className="dg-tex-warn small dim" role="status">Some of this document was too complex to show in fast preview; switch to PDF for full TeX output.</p>}
    </article>
  );

  return (
    <div className="dg-tex-shell">
      <div className="kc-toolbar" role="toolbar" aria-label={`LaTeX viewer controls for ${title}`}>
        <div className="kc-toolbar-group">
          <button
            type="button"
            className="kc-pill"
            aria-pressed={mode === "pdf"}
            onClick={() => setMode("pdf")}
          >
            PDF
          </button>
          <button
            type="button"
            className="kc-pill"
            aria-pressed={mode === "preview"}
            onClick={() => setMode("preview")}
          >
            Fast preview
          </button>
        </div>
        <div className="kc-toolbar-group">
          {status === "compiling" && <span className="kc-meta" aria-live="polite">Compiling TeX…</span>}
          {status === "ready" && compiled && (
            <span className="kc-meta">
              {compiled.engine}
              {compiled.cached ? " · cached" : compiled.durationMs > 0 ? ` · ${(compiled.durationMs / 1000).toFixed(1)}s` : ""}
              {compiled.packagesDownloaded.length > 0 ? ` · fetched ${compiled.packagesDownloaded.join(", ")}` : ""}
            </span>
          )}
          {status === "ready" && compiled?.pdfBlob && (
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

      {status === "error" && compiled?.error && mode === "pdf" && (
        <div className="dg-tex-compile-err" role="status">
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

      {mode === "pdf" && status === "ready" && pdfUrl ? (
        <PdfViewer src={pdfUrl} title={title.replace(/\.tex$/i, "") + ".pdf"} />
      ) : (
        fallbackPreview
      )}
    </div>
  );
}
