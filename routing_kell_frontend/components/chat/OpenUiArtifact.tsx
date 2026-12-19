"use client";

import { useMemo, useState, type ReactNode } from "react";

type DslNode = {
  type: string;
  args: unknown[];
};

function parseArgList(raw: string): unknown[] {
  const out: unknown[] = [];
  let cur = "";
  let depth = 0;
  let inStr = false;
  for (let i = 0; i < raw.length; i += 1) {
    const ch = raw[i];
    if (ch === '"' && raw[i - 1] !== "\\") {
      inStr = !inStr;
      cur += ch;
    } else if (!inStr && (ch === "[" || ch === "(" || ch === "{")) {
      depth += 1;
      cur += ch;
    } else if (!inStr && (ch === "]" || ch === ")" || ch === "}")) {
      depth -= 1;
      cur += ch;
    } else if (!inStr && depth === 0 && ch === ",") {
      out.push(parseValue(cur.trim()));
      cur = "";
    } else {
      cur += ch;
    }
  }
  if (cur.trim()) out.push(parseValue(cur.trim()));
  return out;
}

function parseValue(token: string): unknown {
  if (!token) return "";
  if (token.startsWith('"') && token.endsWith('"')) return token.slice(1, -1);
  if (token.startsWith("[") && token.endsWith("]")) {
    return parseArgList(token.slice(1, -1));
  }
  if (token.startsWith("@ToAssistant(") && token.endsWith(")")) {
    const inner = token.slice("@ToAssistant(".length, -1).trim();
    return { __action: "ToAssistant", prompt: parseValue(inner) };
  }
  const fnMatch = /^([A-Za-z_][A-Za-z0-9_]*)\(([\s\S]*)\)$/.exec(token);
  if (fnMatch) {
    return { type: fnMatch[1], args: parseArgList(fnMatch[2]) } as DslNode;
  }
  if (/^-?\d+(\.\d+)?$/.test(token)) return Number(token);
  if (token === "true") return true;
  if (token === "false") return false;
  return { __ref: token };
}

function stripFences(raw: string): string {
  const trimmed = raw.trim();
  const m = /^```(?:openui|oui)?\s*\r?\n([\s\S]*?)\r?\n```$/i.exec(trimmed);
  return m ? m[1] : trimmed;
}

function parseOpenUiLang(source: string): Map<string, DslNode> {
  const env = new Map<string, DslNode>();
  for (const rawLine of stripFences(source).split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith("//") || line.startsWith("#")) continue;
    const eq = line.indexOf("=");
    if (eq === -1) continue;
    const id = line.slice(0, eq).trim();
    const expr = parseValue(line.slice(eq + 1).trim());
    if (expr && typeof expr === "object" && "type" in expr) {
      env.set(id, expr as DslNode);
    }
  }
  return env;
}

export default function OpenUiArtifact({ text, name }: { text: string; name: string }) {
  const [formState, setFormState] = useState<Record<string, string>>({});
  const [lastAction, setLastAction] = useState<string | null>(null);
  const [showDsl, setShowDsl] = useState(false);

  const env = useMemo(() => parseOpenUiLang(text), [text]);
  const root = env.get("root");

  const resolve = (val: unknown): unknown => {
    if (val && typeof val === "object" && "__ref" in val) {
      return env.get((val as { __ref: string }).__ref) ?? null;
    }
    return val;
  };

  const triggerAction = (msg: string) => {
    setLastAction(msg);
  };

  const renderNode = (raw: unknown, key: string | number): ReactNode => {
    const node = resolve(raw) as DslNode | null;
    if (!node || typeof node !== "object" || !("type" in node)) return null;

    switch (node.type) {
      case "Stack": {
        const children = Array.isArray(node.args[0]) ? node.args[0] : [];
        const horizontal = node.args[1] === "horizontal";
        return (
          <div
            key={key}
            style={{
              display: "flex",
              flexDirection: horizontal ? "row" : "column",
              flexWrap: horizontal ? "wrap" : "nowrap",
              gap: 12,
            }}
          >
            {children.map((c, idx) => renderNode(c, `${key}-${idx}`))}
          </div>
        );
      }
      case "TextContent": {
        const content = String(node.args[0] ?? "");
        const size = String(node.args[1] ?? "medium");
        return (
          <div
            key={key}
            style={{
              fontSize: size.includes("large") ? 17 : size === "small" ? 12.5 : 14,
              fontWeight: size.includes("large") || size.includes("heavy") ? 600 : 400,
              color: size === "small" ? "var(--text-2)" : "var(--ink)",
              lineHeight: 1.45,
            }}
          >
            {content}
          </div>
        );
      }
      case "MetricRow": {
        const items = Array.isArray(node.args[0]) ? node.args[0] : [];
        return (
          <div
            key={key}
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(120px, 1fr))",
              gap: 10,
            }}
          >
            {items.map((c, idx) => renderNode(c, `${key}-m-${idx}`))}
          </div>
        );
      }
      case "Metric":
        return (
          <div
            key={key}
            style={{
              padding: "12px 14px",
              borderRadius: 14,
              background: "var(--surface)",
              boxShadow: "var(--shadow-card)",
              display: "grid",
              gap: 3,
            }}
          >
            <span style={{ fontSize: 11, textTransform: "uppercase", letterSpacing: "0.05em", color: "var(--grey)" }}>
              {String(node.args[0] ?? "")}
            </span>
            <span style={{ fontSize: 19, fontWeight: 600, fontVariantNumeric: "tabular-nums" }}>
              {String(node.args[1] ?? "")}
            </span>
          </div>
        );
      case "BarChart": {
        const bars = Array.isArray(node.args[0]) ? node.args[0] : [];
        return (
          <div
            key={key}
            style={{
              display: "grid",
              gap: 10,
              padding: "14px 16px",
              borderRadius: 14,
              background: "var(--surface)",
              boxShadow: "var(--shadow-card)",
            }}
          >
            {bars.map((c, idx) => renderNode(c, `${key}-b-${idx}`))}
          </div>
        );
      }
      case "Bar": {
        const label = String(node.args[0] ?? "");
        const pct = Math.max(4, Math.min(100, Number(node.args[1] ?? 50)));
        const val = String(node.args[2] ?? "");
        const accent = String(node.args[3] ?? "ink");
        return (
          <div key={key} style={{ display: "grid", gap: 5 }}>
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: 13 }}>
              <span style={{ color: "var(--text-2)" }}>{label}</span>
              <b>{val}</b>
            </div>
            <div style={{ height: 9, borderRadius: 999, background: "var(--paper)", overflow: "hidden" }}>
              <div
                style={{
                  width: `${pct}%`,
                  height: "100%",
                  borderRadius: 999,
                  background: accent === "yellow" ? "var(--yellow)" : "var(--ink)",
                }}
              />
            </div>
          </div>
        );
      }
      case "Form": {
        const actionsNode = node.args[1];
        const fields = Array.isArray(node.args[2]) ? node.args[2] : [];
        return (
          <form
            key={key}
            onSubmit={(e) => {
              e.preventDefault();
              const summary =
                Object.entries(formState)
                  .map(([k, v]) => `${k}=${v}`)
                  .join(", ") || "submitted";
              triggerAction(`Form submitted: ${summary}`);
            }}
            style={{
              display: "grid",
              gap: 10,
              padding: "14px 16px",
              borderRadius: 14,
              background: "var(--surface)",
              boxShadow: "var(--shadow-card)",
            }}
          >
            {fields.map((f, idx) => renderNode(f, `${key}-f-${idx}`))}
            {renderNode(actionsNode, `${key}-act`)}
          </form>
        );
      }
      case "FormControl":
        return (
          <label key={key} style={{ display: "grid", gap: 5, fontSize: 12.5, fontWeight: 500 }}>
            <span>{String(node.args[0] ?? "")}</span>
            {renderNode(node.args[1], `${key}-inp`)}
          </label>
        );
      case "Input": {
        const fieldName = String(node.args[0] ?? "field");
        const placeholder = String(node.args[1] ?? "");
        return (
          <input
            key={key}
            value={formState[fieldName] ?? ""}
            placeholder={placeholder}
            onChange={(e) => setFormState((prev) => ({ ...prev, [fieldName]: e.target.value }))}
            style={{
              width: "100%",
              minHeight: 40,
              padding: "8px 12px",
              border: 0,
              borderRadius: 10,
              background: "var(--paper)",
              color: "var(--ink)",
              font: "inherit",
              fontSize: 13.5,
              boxShadow: "inset 0 0 0 1px var(--rule)",
            }}
          />
        );
      }
      case "Buttons": {
        const btns = Array.isArray(node.args[0]) ? node.args[0] : [];
        return (
          <div key={key} style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            {btns.map((b, idx) => renderNode(b, `${key}-btn-${idx}`))}
          </div>
        );
      }
      case "Button": {
        const label = String(node.args[0] ?? "Action");
        const act = node.args[1] as { __action?: string; prompt?: string } | undefined;
        const variant = String(node.args[2] ?? "secondary");
        const isPrimary = variant === "primary";
        return (
          <button
            key={key}
            type={isPrimary ? "submit" : "button"}
            onClick={(e) => {
              if (!isPrimary) e.preventDefault();
              triggerAction(act?.prompt || label);
            }}
            style={{
              border: 0,
              borderRadius: 999,
              padding: "8px 16px",
              fontSize: 13,
              fontWeight: 500,
              cursor: "pointer",
              background: isPrimary ? "var(--ink)" : "var(--surface)",
              color: isPrimary ? "var(--paper)" : "var(--ink)",
              boxShadow: "var(--shadow-btn)",
            }}
          >
            {label}
          </button>
        );
      }
      default:
        return null;
    }
  };

  if (!root) {
    return <pre className="dg-way-viewsrc"><code>{text}</code></pre>;
  }

  return (
    <div
      style={{
        display: "grid",
        gap: 14,
        padding: 16,
        borderRadius: 16,
        background: "var(--paper)",
        color: "var(--ink)",
      }}
      aria-label={`OpenUI Lang view of ${name}`}
    >
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
        <span
          style={{
            display: "inline-flex",
            alignItems: "center",
            padding: "3px 10px",
            borderRadius: 999,
            background: "var(--soft)",
            color: "var(--ink)",
            fontSize: 11.5,
            fontWeight: 600,
          }}
        >
          OpenUI Lang · Native React
        </span>
        <button
          type="button"
          className="dg-cv-chip"
          onClick={() => setShowDsl((v) => !v)}
        >
          {showDsl ? "Hide DSL" : "Inspect DSL"}
        </button>
      </div>

      {renderNode(root, "root")}

      {lastAction && (
        <div
          role="status"
          style={{
            padding: "9px 12px",
            borderRadius: 12,
            background: "var(--soft)",
            color: "var(--ink)",
            fontSize: 12.5,
          }}
        >
          <b>@ToAssistant dispatched:</b> {lastAction}
        </div>
      )}

      {showDsl && (
        <pre className="dg-way-viewsrc" style={{ margin: 0 }}>
          <code>{text}</code>
        </pre>
      )}
    </div>
  );
}
