"use client";

import { useEffect, useState } from "react";
import Latex from "@/components/chat/Latex";
import Markdown from "@/components/chat/Markdown";

export interface SampleRunData {
  run_id: string;
  inputs: Record<string, string>;
  output_kind: string;
  preview: string;
  content?: string;
  html?: string;
  finished_at?: string | null;
}

function formatJson(raw: string): string {
  try {
    return JSON.stringify(JSON.parse(raw), null, 2);
  } catch {
    return raw;
  }
}

function parseCsvRows(raw: string): string[][] {
  return raw
    .trim()
    .split(/\r?\n/)
    .slice(0, 60)
    .map((line) => line.split(",").map((cell) => cell.trim().replace(/^"|"$/g, "")));
}

export default function SampleOutputCanvas({
  title,
  sample,
}: {
  title: string;
  sample: SampleRunData;
}) {
  const [view, setView] = useState<"rendered" | "source">("rendered");
  const [expanded, setExpanded] = useState(false);
  const [copied, setCopied] = useState(false);

  const kind = (sample.output_kind || (sample.html ? "html" : "markdown")).toLowerCase();
  const source = sample.content || sample.html || sample.preview || "";

  useEffect(() => {
    if (!expanded) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setExpanded(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [expanded]);

  const copySource = async () => {
    try {
      await navigator.clipboard.writeText(source);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch { /* clipboard unavailable */ }
  };

  const renderBody = (tall: boolean) => {
    if (view === "source") {
      return (
        <pre
          style={{
            margin: 0,
            padding: 16,
            maxHeight: tall ? "calc(100vh - 130px)" : 520,
            overflow: "auto",
            fontSize: 12.5,
            lineHeight: 1.55,
            background: "var(--bg-soft, #f7f7f8)",
            borderRadius: 12,
            whiteSpace: "pre-wrap",
            wordBreak: "break-word",
          }}
        >
          <code>{kind === "json" ? formatJson(source) : source}</code>
        </pre>
      );
    }

    if (kind === "html" && (sample.html || source)) {
      return (
        <iframe
          title={`${title} — sample outcome`}
          srcDoc={sample.html || source}
          sandbox="allow-scripts"
          referrerPolicy="no-referrer"
          style={{
            width: "100%",
            height: tall ? "calc(100vh - 130px)" : 540,
            border: 0,
            borderRadius: 12,
            background: "#fff",
            boxShadow: "var(--shadow-card)",
          }}
        />
      );
    }

    if (kind === "latex") {
      return (
        <div
          style={{
            padding: 20,
            maxHeight: tall ? "calc(100vh - 130px)" : 540,
            overflow: "auto",
            borderRadius: 12,
            background: "#fff",
            boxShadow: "var(--shadow-card)",
          }}
        >
          <Latex text={source} />
        </div>
      );
    }

    if (kind === "csv") {
      const rows = parseCsvRows(source);
      const [head, ...body] = rows;
      return (
        <div
          style={{
            maxHeight: tall ? "calc(100vh - 130px)" : 520,
            overflow: "auto",
            borderRadius: 12,
            background: "#fff",
            boxShadow: "var(--shadow-card)",
            padding: 12,
          }}
        >
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
            {head && (
              <thead>
                <tr>
                  {head.map((c, i) => (
                    <th key={i} style={{ textAlign: "left", padding: "6px 10px", fontWeight: 600 }}>
                      {c}
                    </th>
                  ))}
                </tr>
              </thead>
            )}
            <tbody>
              {body.map((r, ri) => (
                <tr key={ri} style={{ background: ri % 2 ? "var(--bg-soft, #f7f7f8)" : "transparent" }}>
                  {r.map((c, ci) => (
                    <td key={ci} style={{ padding: "6px 10px" }}>
                      {c}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    }

    if (kind === "json") {
      return (
        <pre
          style={{
            margin: 0,
            padding: 16,
            maxHeight: tall ? "calc(100vh - 130px)" : 520,
            overflow: "auto",
            fontSize: 12.5,
            lineHeight: 1.55,
            background: "#fff",
            boxShadow: "var(--shadow-card)",
            borderRadius: 12,
          }}
        >
          <code>{formatJson(source)}</code>
        </pre>
      );
    }

    return (
      <div
        style={{
          padding: 20,
          maxHeight: tall ? "calc(100vh - 130px)" : 540,
          overflow: "auto",
          borderRadius: 12,
          background: "#fff",
          boxShadow: "var(--shadow-card)",
        }}
      >
        <Markdown text={source} />
      </div>
    );
  };

  const toolbar = (isModal: boolean) => (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        justifyContent: "space-between",
        gap: 10,
        flexWrap: "wrap",
        marginBottom: 10,
      }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <span
          style={{
            fontSize: 11,
            fontWeight: 600,
            textTransform: "uppercase",
            letterSpacing: ".05em",
            padding: "3px 9px",
            borderRadius: 999,
            background: "var(--bg-soft, #f2f2f5)",
          }}
        >
          {kind}
        </span>
        <div
          role="tablist"
          aria-label="Inspect mode"
          style={{
            display: "inline-flex",
            padding: 2,
            borderRadius: 999,
            background: "var(--bg-soft, #f2f2f5)",
            gap: 2,
          }}
        >
          {(["rendered", "source"] as const).map((m) => (
            <button
              key={m}
              type="button"
              role="tab"
              aria-selected={view === m}
              onClick={() => setView(m)}
              style={{
                border: 0,
                borderRadius: 999,
                padding: "4px 11px",
                fontSize: 12,
                fontWeight: 500,
                cursor: "pointer",
                background: view === m ? "#fff" : "transparent",
                boxShadow: view === m ? "var(--shadow-btn, 0 1px 2px rgba(0,0,0,.08))" : "none",
                color: "inherit",
              }}
            >
              {m === "rendered" ? "Preview" : "Source"}
            </button>
          ))}
        </div>
      </div>
      <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
        <button
          type="button"
          onClick={() => void copySource()}
          style={{
            border: 0,
            borderRadius: 999,
            padding: "5px 12px",
            fontSize: 12,
            fontWeight: 500,
            cursor: "pointer",
            background: "var(--bg-soft, #f2f2f5)",
            color: "inherit",
          }}
        >
          {copied ? "Copied" : "Copy"}
        </button>
        <button
          type="button"
          onClick={() => setExpanded(!isModal)}
          style={{
            border: 0,
            borderRadius: 999,
            padding: "5px 12px",
            fontSize: 12,
            fontWeight: 500,
            cursor: "pointer",
            background: "var(--bg-soft, #f2f2f5)",
            color: "inherit",
          }}
        >
          {isModal ? "Close" : "Expand canvas"}
        </button>
      </div>
    </div>
  );

  if (!source) return null;

  return (
    <div>
      {toolbar(false)}
      {renderBody(false)}
      {expanded && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={`${title} — sample output canvas`}
          onClick={(e) => {
            if (e.target === e.currentTarget) setExpanded(false);
          }}
          style={{
            position: "fixed",
            inset: 0,
            zIndex: 1000,
            background: "rgba(18, 18, 22, 0.56)",
            backdropFilter: "blur(6px)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            padding: 20,
          }}
        >
          <div
            style={{
              width: "min(1180px, 96vw)",
              maxHeight: "94vh",
              background: "var(--bg, #fafafa)",
              borderRadius: 18,
              padding: 18,
              boxShadow: "0 24px 60px rgba(0, 0, 0, 0.28)",
              display: "flex",
              flexDirection: "column",
            }}
          >
            {toolbar(true)}
            {renderBody(true)}
          </div>
        </div>
      )}
    </div>
  );
}
