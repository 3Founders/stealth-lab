"use client";

import { useCallback, useEffect, useMemo, useState, type CSSProperties } from "react";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import { springVars } from "@/lib/chat/spring";
import "./open-ui-lab.css";

type ScenarioId = "estimator" | "audit" | "intake";
type ViewMode = "all" | "copilotkit" | "thesys" | "designmd";
type DesignPresetId = "parchment" | "obsidian" | "noir" | "signal";

type HostEvent = {
  id: string;
  source: "CopilotKit (iframe)" | "Thesys OpenUI (DSL)" | "DESIGN.md (tokens)";
  action: string;
  detail: string;
  time: string;
};

/* ============================================================================
 * PROTOTYPE A: CopilotKit OpenIntelligentUI (`generateSandboxedUi` + iframe)
 * ============================================================================ */

interface SandboxedUiPayload {
  initialHeight: number;
  placeholderMessages: string[];
  css: string;
  html: string;
  jsFunctions: string;
  jsExpressions: string;
}

const COPILOT_PAYLOADS: Record<ScenarioId, SandboxedUiPayload> = {
  estimator: {
    initialHeight: 330,
    placeholderMessages: ["Compiling Way cost & latency estimator…", "Wiring interactive sliders…"],
    css: `
      *{box-sizing:border-box;font-family:Inter,system-ui,sans-serif}
      body{margin:0;padding:14px;background:#F8F6EF;color:#171717}
      .card{background:#fff;border-radius:14px;padding:14px;box-shadow:0 6px 20px rgba(23,23,23,.06);display:grid;gap:12px}
      .row{display:flex;justify-content:space-between;align-items:center;font-size:13px}
      input[type=range]{width:100%;accent-color:#171717}
      .grid{display:grid;grid-template-columns:1fr 1fr;gap:8px}
      .kpi{background:#F8F6EF;border-radius:10px;padding:10px}
      .kpi small{display:block;font-size:11px;color:#777773;text-transform:uppercase}
      .kpi b{font-size:18px}
      button{border:0;border-radius:999px;padding:9px 16px;background:#171717;color:#F8F6EF;font-weight:600;font-size:12.5px;cursor:pointer}
      button:hover{opacity:.9}
    `,
    html: `
      <div class="card">
        <div class="row"><b>Way Run Estimator</b><span id="tier" style="background:#FFF1A8;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600">DeepSeek-V4.1-Flash</span></div>
        <div>
          <div class="row"><span>Steps in procedure</span><b id="stepsVal">7 steps</b></div>
          <input id="steps" type="range" min="2" max="30" value="7" />
        </div>
        <div>
          <div class="row"><span>Avg context per step</span><b id="tokVal">12k tokens</b></div>
          <input id="tok" type="range" min="2" max="64" value="12" />
        </div>
        <div class="grid">
          <div class="kpi"><small>Est. Cost / Run</small><b id="cost">₹1.80</b></div>
          <div class="kpi"><small>Est. Latency</small><b id="lat">38s</b></div>
        </div>
        <button id="applyBtn" type="button">Apply budget cap to Way</button>
      </div>
    `,
    jsFunctions: `
      function recompute(){
        var s = Number(document.getElementById('steps').value);
        var t = Number(document.getElementById('tok').value);
        document.getElementById('stepsVal').textContent = s + ' steps';
        document.getElementById('tokVal').textContent = t + 'k tokens';
        var cost = (s * t * 0.021).toFixed(2);
        var lat = Math.round(s * (2.4 + t * 0.18));
        document.getElementById('cost').textContent = '₹' + cost;
        document.getElementById('lat').textContent = lat + 's';
        return { steps: s, tokens_k: t, cost_inr: Number(cost), latency_s: lat };
      }
    `,
    jsExpressions: `
      document.getElementById('steps').addEventListener('input', recompute);
      document.getElementById('tok').addEventListener('input', recompute);
      document.getElementById('applyBtn').addEventListener('click', function(){
        var data = recompute();
        window.parent.postMessage({ source: 'kell-openui-sandbox', action: 'apply_budget_cap', detail: data.steps + ' steps · ₹' + data.cost_inr + ' · ' + data.latency_s + 's' }, '*');
      });
      recompute();
    `,
  },
  audit: {
    initialHeight: 330,
    placeholderMessages: ["Preparing security audit matrix…", "Loading severity filters…"],
    css: `
      *{box-sizing:border-box;font-family:Inter,system-ui,sans-serif}
      body{margin:0;padding:14px;background:#F8F6EF;color:#171717}
      .card{background:#fff;border-radius:14px;padding:14px;box-shadow:0 6px 20px rgba(23,23,23,.06);display:grid;gap:10px}
      .pills{display:flex;gap:6px}
      .pill{border:0;border-radius:999px;padding:4px 10px;background:#F8F6EF;font-size:11.5px;cursor:pointer;font-weight:500}
      .pill.on{background:#FFD21F}
      .item{display:flex;justify-content:space-between;align-items:center;padding:8px 10px;border-radius:10px;background:#F8F6EF;font-size:12.5px}
      .sev{font-size:11px;font-weight:600;padding:2px 7px;border-radius:999px;background:rgba(185,28,28,.12);color:#991b1b}
      .sev.med{background:#FFF1A8;color:#171717}
      .cta{border:0;border-radius:999px;padding:8px 14px;background:#171717;color:#F8F6EF;font-size:12px;font-weight:600;cursor:pointer}
    `,
    html: `
      <div class="card">
        <div class="pills">
          <button class="pill on" data-f="all">All (3)</button>
          <button class="pill" data-f="high">High (2)</button>
          <button class="pill" data-f="med">Medium (1)</button>
        </div>
        <div id="rows" style="display:grid;gap:6px"></div>
        <button id="approve" class="cta" type="button">Approve selected findings for PR</button>
      </div>
    `,
    jsFunctions: `
      var items = [
        { id:'CF-01', title:'x-forwarded-host override', sev:'high' },
        { id:'CF-03', title:'Image redirect SSRF bypass', sev:'high' },
        { id:'CF-05', title:'filterInternalHeaders allowlist gap', sev:'med' }
      ];
      function render(filter){
        var el = document.getElementById('rows');
        el.innerHTML = items.filter(function(x){ return filter==='all' || x.sev===filter; }).map(function(x){
          return '<div class="item"><span><b>'+x.id+'</b> · '+x.title+'</span><span class="sev '+(x.sev==='med'?'med':'')+'">'+x.sev.toUpperCase()+'</span></div>';
        }).join('');
      }
    `,
    jsExpressions: `
      document.querySelectorAll('.pill').forEach(function(b){
        b.addEventListener('click', function(){
          document.querySelectorAll('.pill').forEach(function(x){x.classList.remove('on')});
          b.classList.add('on');
          render(b.getAttribute('data-f'));
        });
      });
      document.getElementById('approve').addEventListener('click', function(){
        window.parent.postMessage({ source: 'kell-openui-sandbox', action: 'approve_findings', detail: '3 verified findings queued for patch PR' }, '*');
      });
      render('all');
    `,
  },
  intake: {
    initialHeight: 330,
    placeholderMessages: ["Building sandboxed intake widget…"],
    css: `
      *{box-sizing:border-box;font-family:Inter,system-ui,sans-serif}
      body{margin:0;padding:14px;background:#F8F6EF;color:#171717}
      .card{background:#fff;border-radius:14px;padding:14px;box-shadow:0 6px 20px rgba(23,23,23,.06);display:grid;gap:10px}
      label{display:grid;gap:4px;font-size:12px;font-weight:500}
      input{border:0;border-radius:10px;padding:9px 11px;background:#F8F6EF;font:inherit;box-shadow:inset 0 0 0 1px rgba(23,23,23,.14)}
      button{border:0;border-radius:999px;padding:9px 16px;background:#171717;color:#F8F6EF;font-weight:600;font-size:12.5px;cursor:pointer}
    `,
    html: `
      <form id="f" class="card">
        <b>Launch Procedure Intake</b>
        <label>Target GitHub Repo<input id="repo" value="vercel/next.js" /></label>
        <label>Focus Directory<input id="dir" value="packages/next/src/server" /></label>
        <button type="submit">Start Way Run →</button>
      </form>
    `,
    jsFunctions: ``,
    jsExpressions: `
      document.getElementById('f').addEventListener('submit', function(e){
        e.preventDefault();
        var repo = document.getElementById('repo').value;
        var dir = document.getElementById('dir').value;
        window.parent.postMessage({ source: 'kell-openui-sandbox', action: 'start_way_run', detail: repo + ' (' + dir + ')' }, '*');
      });
    `,
  },
};

function buildSandboxSrcDoc(p: SandboxedUiPayload): string {
  return `<!doctype html><html><head><meta charset="utf-8"><style>${p.css}</style></head><body>${p.html}<script>${p.jsFunctions}\n${p.jsExpressions}<\/script></body></html>`;
}

/* ============================================================================
 * PROTOTYPE B: Thesys OpenUI (`OpenUI Lang` line-oriented DSL -> React)
 * ============================================================================ */

const THESYS_DSL: Record<ScenarioId, string> = {
  estimator: `root = Stack([header, metrics, chart, actions], "vertical")
header = TextContent("Way Cost & Latency Breakdown", "large")
metrics = MetricRow([m1, m2, m3])
m1 = Metric("Est. Cost", "₹1.80")
m2 = Metric("P50 Latency", "38s")
m3 = Metric("Preflight", "Pass ✓")
chart = BarChart([b1, b2, b3])
b1 = Bar("DeepSeek-V4.1-Flash", 24, "₹0.42", "yellow")
b2 = Bar("Hinoki Security Sweep", 62, "₹0.96", "ink")
b3 = Bar("Sandbox Verify", 38, "₹0.42", "ink")
actions = Buttons([btn1, btn2])
btn1 = Button("Pin DeepSeek-V4.1-Flash", @ToAssistant("Pin DeepSeek-V4.1-Flash across model steps"), "primary")
btn2 = Button("Add retry guard", @ToAssistant("Add 1-retry policy to sandbox steps"), "secondary")`,
  audit: `root = Stack([header, metrics, chart, actions], "vertical")
header = TextContent("Verified Security Findings", "large")
metrics = MetricRow([m1, m2, m3])
m1 = Metric("Confirmed", "7")
m2 = Metric("Disproved", "3")
m3 = Metric("Chains", "3")
chart = BarChart([b1, b2, b3])
b1 = Bar("Header Spoofing (CF-01)", 85, "High", "yellow")
b2 = Bar("SSRF Redirect (CF-03)", 78, "High", "yellow")
b3 = Bar("Allowlist Gap (CF-05)", 48, "Med", "ink")
actions = Buttons([btn1, btn2])
btn1 = Button("Draft patch PR", @ToAssistant("Draft minimal patches for CF-01 and CF-03"), "primary")
btn2 = Button("Export SOC 2 PDF", @ToAssistant("Export verified findings as SOC 2 report"), "secondary")`,
  intake: `root = Stack([header, form], "vertical")
header = TextContent("Configure Security Audit Run", "large")
form = Form("audit-intake", actions, [f1, f2])
f1 = FormControl("Repository URL", Input("repo", "https://github.com/vercel/next.js"))
f2 = FormControl("Priority Subdirectory", Input("subdir", "packages/next/src/server"))
actions = Buttons([submitBtn])
submitBtn = Button("Start Way Run", @ToAssistant("Launch security audit run with intake values"), "primary")`,
};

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

function parseOpenUiLang(source: string): Map<string, DslNode> {
  const env = new Map<string, DslNode>();
  for (const rawLine of source.split(/\r?\n/)) {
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

function OpenUiRenderer({
  dsl,
  onAction,
}: {
  dsl: string;
  onAction: (action: string, detail: string) => void;
}) {
  const [formState, setFormState] = useState<Record<string, string>>({});
  const env = useMemo(() => parseOpenUiLang(dsl), [dsl]);

  const resolve = (val: unknown): unknown => {
    if (val && typeof val === "object" && "__ref" in val) {
      return env.get((val as { __ref: string }).__ref) ?? null;
    }
    return val;
  };

  const renderNode = (raw: unknown, key: string | number): React.ReactNode => {
    const node = resolve(raw) as DslNode | null;
    if (!node || typeof node !== "object" || !("type" in node)) return null;

    switch (node.type) {
      case "Stack": {
        const children = Array.isArray(node.args[0]) ? node.args[0] : [];
        const dir = node.args[1] === "horizontal" ? "row" : "col";
        return (
          <div key={key} className="oui-stack" data-dir={dir}>
            {children.map((c, idx) => renderNode(c, `${key}-${idx}`))}
          </div>
        );
      }
      case "TextContent": {
        const text = String(node.args[0] ?? "");
        return (
          <div key={key} style={{ fontSize: node.args[1] === "large" ? 15 : 13, fontWeight: node.args[1] === "large" ? 600 : 400 }}>
            {text}
          </div>
        );
      }
      case "MetricRow": {
        const items = Array.isArray(node.args[0]) ? node.args[0] : [];
        return (
          <div key={key} className="oui-metric-grid">
            {items.map((c, idx) => renderNode(c, `${key}-m-${idx}`))}
          </div>
        );
      }
      case "Metric":
        return (
          <div key={key} className="oui-metric">
            <span className="oui-metric-label">{String(node.args[0] ?? "")}</span>
            <span className="oui-metric-val">{String(node.args[1] ?? "")}</span>
          </div>
        );
      case "BarChart": {
        const bars = Array.isArray(node.args[0]) ? node.args[0] : [];
        return (
          <div key={key} className="oui-bar-list">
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
          <div key={key} className="oui-bar-row">
            <div className="oui-bar-head">
              <span>{label}</span>
              <b>{val}</b>
            </div>
            <div className="oui-bar-track">
              <div className="oui-bar-fill" data-accent={accent} style={{ width: `${pct}%` }} />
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
            className="oui-form"
            onSubmit={(e) => {
              e.preventDefault();
              const summary = Object.entries(formState)
                .map(([k, v]) => `${k}=${v}`)
                .join(", ") || "default intake values";
              onAction("@ToAssistant(FormSubmit)", summary);
            }}
          >
            {fields.map((f, idx) => renderNode(f, `${key}-f-${idx}`))}
            {renderNode(actionsNode, `${key}-act`)}
          </form>
        );
      }
      case "FormControl": {
        const label = String(node.args[0] ?? "");
        return (
          <label key={key} className="oui-field">
            <span>{label}</span>
            {renderNode(node.args[1], `${key}-inp`)}
          </label>
        );
      }
      case "Input": {
        const name = String(node.args[0] ?? "field");
        const placeholder = String(node.args[1] ?? "");
        return (
          <input
            key={key}
            className="oui-input"
            value={formState[name] ?? ""}
            placeholder={placeholder}
            onChange={(e) => setFormState((prev) => ({ ...prev, [name]: e.target.value }))}
          />
        );
      }
      case "Buttons": {
        const btns = Array.isArray(node.args[0]) ? node.args[0] : [];
        return (
          <div key={key} className="oui-stack" data-dir="row">
            {btns.map((b, idx) => renderNode(b, `${key}-btn-${idx}`))}
          </div>
        );
      }
      case "Button": {
        const label = String(node.args[0] ?? "Action");
        const act = node.args[1] as { __action?: string; prompt?: string } | undefined;
        const variant = String(node.args[2] ?? "secondary");
        return (
          <button
            key={key}
            type={variant === "primary" ? "submit" : "button"}
            className={variant === "primary" ? "oui-primary-btn" : "oui-pill-btn"}
            onClick={(e) => {
              if (variant !== "primary") e.preventDefault();
              onAction("@ToAssistant", act?.prompt || label);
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

  const root = env.get("root");
  if (!root) {
    return <p className="oui-card-desc">Waiting for <code>root = ...</code> binding in OpenUI Lang stream…</p>;
  }
  return <>{renderNode(root, "root")}</>;
}

/* ============================================================================
 * PROTOTYPE C: DESIGN.md Token Compiler (wzc520pyfm/open-intelligent-ui)
 * ============================================================================ */

const DESIGN_MD_PRESETS: Record<DesignPresetId, { label: string; md: string }> = {
  parchment: {
    label: "Kell Parchment",
    md: `# DESIGN.md — Kell Warm Parchment
- bg: #F8F6EF
- surface: #FFFFFF
- ink: #171717
- accent: #FFD21F
- on-accent: #171717
- radius: 16px
- btn-radius: 999px
- font: Inter, system-ui, sans-serif
> Prose: Zero 1px strokes. Separate surfaces with warm parchment layering and soft elevation shadows.`,
  },
  obsidian: {
    label: "Kell Obsidian",
    md: `# DESIGN.md — Kell Warm Obsidian
- bg: #15140F
- surface: #1E1D17
- ink: #F1EEE5
- accent: #FFD21F
- on-accent: #15140F
- radius: 16px
- btn-radius: 999px
- font: Inter, system-ui, sans-serif
> Prose: Deep warm obsidian canvas, crisp cream typography, sunlit yellow primary highlight.`,
  },
  noir: {
    label: "Editorial Noir",
    md: `# DESIGN.md — Editorial Noir
- bg: #0B0B0D
- surface: #16161A
- ink: #F4F4F6
- accent: #E5E7EB
- on-accent: #0B0B0D
- radius: 8px
- btn-radius: 6px
- font: Georgia, serif
> Prose: High-contrast monograph grid with tight corners and serif headlines.`,
  },
  signal: {
    label: "Signal Cobalt",
    md: `# DESIGN.md — Signal Cobalt
- bg: #EEF3FA
- surface: #FFFFFF
- ink: #0F2342
- accent: #193A70
- on-accent: #FFFFFF
- radius: 12px
- btn-radius: 10px
- font: ui-monospace, SFMono-Regular, monospace
> Prose: Technical telemetry sheet with cobalt signal accents and tabular monospace metrics.`,
  },
};

function parseDesignMd(md: string): Record<string, string> {
  const tokens: Record<string, string> = {};
  for (const line of md.split(/\r?\n/)) {
    const m = /^-\s*([a-z-]+)\s*:\s*(.+)$/.exec(line.trim());
    if (m) tokens[m[1]] = m[2].trim();
  }
  return tokens;
}

function designToCssVars(tokens: Record<string, string>): CSSProperties {
  return {
    "--dm-bg": tokens.bg || "#F8F6EF",
    "--dm-surface": tokens.surface || "#FFFFFF",
    "--dm-ink": tokens.ink || "#171717",
    "--dm-accent": tokens.accent || "#FFD21F",
    "--dm-on-accent": tokens["on-accent"] || "#171717",
    "--dm-radius": tokens.radius || "16px",
    "--dm-btn-radius": tokens["btn-radius"] || "999px",
    "--dm-font": tokens.font || "inherit",
  } as CSSProperties;
}

/* ============================================================================
 * MAIN 3-WAY COMPARISON LAB
 * ============================================================================ */

export default function OpenUiLab() {
  const [scenario, setScenario] = useState<ScenarioId>("estimator");
  const [view, setView] = useState<ViewMode>("all");
  const [designPreset, setDesignPreset] = useState<DesignPresetId>("parchment");
  const [streamStep, setStreamStep] = useState(100);
  const [showCopilotSrc, setShowCopilotSrc] = useState(false);
  const [showDslEditor, setShowDslEditor] = useState(false);
  const [showDesignMd, setShowDesignMd] = useState(false);
  const [customDsl, setCustomDsl] = useState<string>(THESYS_DSL.estimator);
  const [events, setEvents] = useState<HostEvent[]>([]);
  const [designChecks, setDesignChecks] = useState<Record<string, boolean>>({
    preflight: true,
    zdr: false,
    retry: true,
  });

  const slideView = useSlideHighlight();
  const slideScenario = useSlideHighlight();

  const logEvent = useCallback((source: HostEvent["source"], action: string, detail: string) => {
    const now = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    setEvents((prev) => [{ id: `${Date.now()}-${Math.random()}`, source, action, detail, time: now }, ...prev].slice(0, 12));
  }, []);

  // Reset DSL & replay smooth progressive stream whenever scenario changes.
  useEffect(() => {
    setCustomDsl(THESYS_DSL[scenario]);
    setStreamStep(0);
    const id = window.setInterval(() => {
      setStreamStep((s) => {
        if (s >= 100) {
          window.clearInterval(id);
          return 100;
        }
        return s + 12;
      });
    }, 85);
    return () => window.clearInterval(id);
  }, [scenario]);

  // Listen to Prototype A's sandboxed iframe postMessage bridge.
  useEffect(() => {
    const onMsg = (e: MessageEvent) => {
      if (e.data && e.data.source === "kell-openui-sandbox") {
        logEvent("CopilotKit (iframe)", String(e.data.action || "event"), String(e.data.detail || ""));
      }
    };
    window.addEventListener("message", onMsg);
    return () => window.removeEventListener("message", onMsg);
  }, [logEvent]);

  const replayStream = () => {
    setStreamStep(0);
    const id = window.setInterval(() => {
      setStreamStep((s) => {
        if (s >= 100) {
          window.clearInterval(id);
          return 100;
        }
        return s + 10;
      });
    }, 90);
  };

  // Progressive OpenUI Lang lines based on streamStep.
  const streamedDsl = useMemo(() => {
    const lines = customDsl.split(/\r?\n/);
    const visibleCount = Math.max(1, Math.ceil((lines.length * streamStep) / 100));
    return lines.slice(0, visibleCount).join("\n");
  }, [customDsl, streamStep]);

  const designTokens = useMemo(() => parseDesignMd(DESIGN_MD_PRESETS[designPreset].md), [designPreset]);
  const designVars = useMemo(() => designToCssVars(designTokens), [designTokens]);

  const copilotPayload = COPILOT_PAYLOADS[scenario];
  const copilotSrcDoc = useMemo(() => buildSandboxSrcDoc(copilotPayload), [copilotPayload]);

  const showA = view === "all" || view === "copilotkit";
  const showB = view === "all" || view === "thesys";
  const showC = view === "all" || view === "designmd";

  return (
    <main className="oui-page" style={springVars()}>
      <header className="oui-header">
        <div className="oui-title-group">
          <span className="oui-kicker">Interactive Comparison Lab · /labs/open-ui</span>
          <h1 className="oui-title">Open Intelligent UI — 3 Architectures Side-by-Side</h1>
          <p className="oui-sub">
            Compare CopilotKit&apos;s sandboxed iframe generator, Thesys OpenUI Lang&apos;s typed React DSL, and
            <code> DESIGN.md</code> swap-and-skin composition on the exact same Kell prompts.
          </p>
        </div>

        <button type="button" className="oui-primary-btn" onClick={replayStream}>
          ↻ Replay streaming
        </button>
      </header>

      <div className="oui-toolbar">
        <div
          className="oui-seg dg-slide"
          role="tablist"
          aria-label="Scenario"
          ref={slideScenario('button.oui-seg-btn', '[aria-selected="true"]')}
        >
          {(
            [
              { id: "estimator", label: "1. Cost & Latency Estimator" },
              { id: "audit", label: "2. Security Audit Triage" },
              { id: "intake", label: "3. Way Run Intake" },
            ] as const
          ).map((sc) => (
            <button
              key={sc.id}
              type="button"
              role="tab"
              className="oui-seg-btn"
              aria-selected={scenario === sc.id}
              onClick={() => setScenario(sc.id)}
            >
              {sc.label}
            </button>
          ))}
        </div>

        <div
          className="oui-seg dg-slide"
          role="tablist"
          aria-label="Architecture view"
          ref={slideView('button.oui-seg-btn', '[aria-selected="true"]')}
        >
          {(
            [
              { id: "all", label: "All 3" },
              { id: "copilotkit", label: "A · CopilotKit" },
              { id: "thesys", label: "B · Thesys OpenUI" },
              { id: "designmd", label: "C · DESIGN.md" },
            ] as const
          ).map((v) => (
            <button
              key={v.id}
              type="button"
              role="tab"
              className="oui-seg-btn"
              aria-selected={view === v.id}
              onClick={() => setView(v.id)}
            >
              {v.label}
            </button>
          ))}
        </div>
      </div>

      <section className="oui-grid" data-single={view !== "all" || undefined}>
        {/* PROTOTYPE A: CopilotKit OpenIntelligentUI */}
        {showA && (
          <article className="oui-card">
            <div className="oui-card-head">
              <div className="oui-card-meta">
                <span className="oui-badge" data-tone="cobalt">A · CopilotKit OpenIntelligentUI</span>
                <h2 className="oui-card-title">Sandboxed Iframe (`generateSandboxedUi`)</h2>
                <p className="oui-card-desc">
                  Streams CSS → HTML → JS into an isolated <code>sandbox=&quot;allow-scripts&quot;</code> iframe with a{" "}
                  <code>postMessage</code> host bridge. Arbitrary widgets, zero XSS.
                </p>
              </div>
              <button
                type="button"
                className="oui-pill-btn"
                data-active={showCopilotSrc || undefined}
                onClick={() => setShowCopilotSrc((v) => !v)}
              >
                {showCopilotSrc ? "Hide payload" : "Inspect"}
              </button>
            </div>

            <div className="oui-stage">
              <div className="oui-stream-pill">
                <span className="oui-stream-dot" />
                {streamStep < 45
                  ? copilotPayload.placeholderMessages[0]
                  : streamStep < 85
                    ? "Streaming HTML & JS expressions…"
                    : "Mounted in isolated iframe sandbox"}
              </div>

              {streamStep >= 45 ? (
                <div className="oui-iframe-wrap">
                  <iframe
                    key={`${scenario}-${streamStep >= 100 ? "ready" : "mid"}`}
                    title="CopilotKit OpenIntelligentUI sandbox"
                    className="oui-iframe"
                    sandbox="allow-scripts"
                    srcDoc={copilotSrcDoc}
                    style={{ height: copilotPayload.initialHeight }}
                  />
                </div>
              ) : (
                <div className="oui-metric" style={{ minHeight: 120, placeContent: "center" }}>
                  <span className="oui-card-desc">{copilotPayload.placeholderMessages[0]}</span>
                </div>
              )}

              {showCopilotSrc && (
                <pre className="oui-code">
                  {JSON.stringify(
                    {
                      tool: "generateSandboxedUi",
                      initialHeight: copilotPayload.initialHeight,
                      css_bytes: copilotPayload.css.length,
                      html_bytes: copilotPayload.html.length,
                      js_bytes: copilotPayload.jsFunctions.length + copilotPayload.jsExpressions.length,
                    },
                    null,
                    2,
                  )}
                </pre>
              )}
            </div>
          </article>
        )}

        {/* PROTOTYPE B: Thesys OpenUI Lang */}
        {showB && (
          <article className="oui-card">
            <div className="oui-card-head">
              <div className="oui-card-meta">
                <span className="oui-badge" data-tone="ok">B · Thesys OpenUI Lang</span>
                <h2 className="oui-card-title">Typed Line DSL → Native React</h2>
                <p className="oui-card-desc">
                  Zero iframes. Streams compact <code>id = Component(...)</code> bindings into native React primitives
                  with <code>@ToAssistant</code> actions.
                </p>
              </div>
              <button
                type="button"
                className="oui-pill-btn"
                data-active={showDslEditor || undefined}
                onClick={() => setShowDslEditor((v) => !v)}
              >
                {showDslEditor ? "Hide DSL" : "Edit DSL"}
              </button>
            </div>

            <div className="oui-stage">
              <div className="oui-stream-pill">
                <span className="oui-stream-dot" />
                {streamStep < 100
                  ? `Streaming OpenUI Lang (${streamStep}%)…`
                  : "Rendered natively via OpenUI Lang bindings"}
              </div>

              <OpenUiRenderer
                dsl={streamedDsl}
                onAction={(act, detail) => logEvent("Thesys OpenUI (DSL)", act, detail)}
              />

              {showDslEditor && (
                <textarea
                  className="oui-dsl-editor"
                  value={customDsl}
                  onChange={(e) => setCustomDsl(e.target.value)}
                  aria-label="Live OpenUI Lang DSL editor"
                />
              )}
            </div>
          </article>
        )}

        {/* PROTOTYPE C: DESIGN.md Token Compiler */}
        {showC && (
          <article className="oui-card">
            <div className="oui-card-head">
              <div className="oui-card-meta">
                <span className="oui-badge">C · DESIGN.md Compiler</span>
                <h2 className="oui-card-title">Swap-and-Skin Token Composition</h2>
                <p className="oui-card-desc">
                  Parses <code>DESIGN.md</code> into live CSS vars + LLM system prompt. Swap themes below to reskin the
                  generated UI instantaneously.
                </p>
              </div>
              <button
                type="button"
                className="oui-pill-btn"
                data-active={showDesignMd || undefined}
                onClick={() => setShowDesignMd((v) => !v)}
              >
                {showDesignMd ? "Hide spec" : "DESIGN.md"}
              </button>
            </div>

            <div className="oui-controls">
              {(Object.keys(DESIGN_MD_PRESETS) as DesignPresetId[]).map((presetKey) => (
                <button
                  key={presetKey}
                  type="button"
                  className="oui-pill-btn"
                  data-active={designPreset === presetKey || undefined}
                  onClick={() => setDesignPreset(presetKey)}
                >
                  {DESIGN_MD_PRESETS[presetKey].label}
                </button>
              ))}
            </div>

            <div className="oui-stage">
              <div className="oui-design-surface" style={designVars}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                  <b style={{ fontSize: 15 }}>
                    {scenario === "estimator"
                      ? "Editorial Way Budget Sheet"
                      : scenario === "audit"
                        ? "Executive Security Sign-off"
                        : "Live Procedure Intake"}
                  </b>
                  <span style={{ fontSize: 11, opacity: 0.72 }}>{DESIGN_MD_PRESETS[designPreset].label}</span>
                </div>

                <div className="oui-design-card">
                  <span style={{ fontSize: 11, opacity: 0.7, textTransform: "uppercase" }}>
                    Active Execution Controls
                  </span>
                  {(
                    [
                      { key: "preflight", label: "Require kernel preflight before apply" },
                      { key: "zdr", label: "Strict Zero-Data-Retention routing" },
                      { key: "retry", label: "Auto-retry transient 502/503/137 exits" },
                    ] as const
                  ).map((opt) => (
                    <label
                      key={opt.key}
                      style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12.5, cursor: "pointer" }}
                    >
                      <input
                        type="checkbox"
                        checked={designChecks[opt.key]}
                        onChange={(e) =>
                          setDesignChecks((prev) => ({ ...prev, [opt.key]: e.target.checked }))
                        }
                      />
                      <span>{opt.label}</span>
                    </label>
                  ))}
                </div>

                <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className="oui-design-cta"
                    onClick={() =>
                      logEvent(
                        "DESIGN.md (tokens)",
                        "commit_layout_config",
                        `${DESIGN_MD_PRESETS[designPreset].label} · preflight=${designChecks.preflight}, zdr=${designChecks.zdr}`,
                      )
                    }
                  >
                    Apply to Way
                  </button>
                </div>
              </div>

              {showDesignMd && <pre className="oui-code">{DESIGN_MD_PRESETS[designPreset].md}</pre>}
            </div>
          </article>
        )}
      </section>

      <section className="oui-log" aria-label="Host Action Bus Log">
        <div className="oui-log-head">
          <b style={{ fontSize: 13.5 }}>Host Action Bus (click any button inside A, B, or C to test round-trip actions)</b>
          {events.length > 0 && (
            <button type="button" className="oui-pill-btn" onClick={() => setEvents([])}>
              Clear log
            </button>
          )}
        </div>
        {events.length === 0 ? (
          <p className="oui-card-desc">
            No actions yet — try dragging sliders &amp; clicking &quot;Apply budget cap&quot; in A, clicking a button or
            editing the DSL in B, or toggling controls &amp; swapping themes in C.
          </p>
        ) : (
          <div className="oui-log-items">
            {events.map((ev) => (
              <div key={ev.id} className="oui-log-row">
                <span className="oui-badge">{ev.source}</span>
                <b>{ev.action}</b>
                <code>{ev.detail}</code>
                <span style={{ marginLeft: "auto", fontSize: 11, color: "var(--grey)" }}>{ev.time}</span>
              </div>
            ))}
          </div>
        )}
      </section>
    </main>
  );
}
