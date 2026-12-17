import type { StepIn, StepInput } from "@/lib/submissions-api";

export type WayVisibility = "public" | "unlisted" | "private";
export type WayPricingMode = "free" | "auto_paid";
export type WayDataClass = "standard" | "strict_zdr";

export interface WayDraft {
  goal: string;
  description: string;
  specializes?: string;
  forked_from_id?: string;
  visibility?: WayVisibility;
  pricing?: WayPricingMode;
  data_class?: WayDataClass;
  verify?: string;
  steps: StepIn[];
}

export const INITIAL_STUDIO_DRAFT: WayDraft = {
  goal: "",
  description: "",
  specializes: "",
  visibility: "public",
  pricing: "auto_paid",
  data_class: "standard",
  verify: "$.verified == true",
  steps: [
    { kind: "human", title: "", description: "", assignee: "buyer", inputs: [] },
    { kind: "automated", title: "", prompt: "", locator: "", model: "auto", inputs: [] },
  ],
};

function slugify(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .slice(0, 64);
}

function formatInputToken(inp: StepInput): string {
  const label = (inp.label || inp.key || "").trim();
  if (!label) return "";
  const tags: string[] = [];
  if (inp.kind === "file") tags.push(inp.accept?.trim() ? `file:${inp.accept.trim()}` : "file");
  if (inp.required === false) tags.push("optional");
  return tags.length ? `${label} (${tags.join(", ")})` : label;
}

function parseInputList(raw: string): StepInput[] {
  const out: StepInput[] = [];
  // Split by comma outside parentheses
  const parts: string[] = [];
  let depth = 0;
  let buf = "";
  for (const ch of raw) {
    if (ch === "(") depth += 1;
    else if (ch === ")" && depth > 0) depth -= 1;
    if (ch === "," && depth === 0) {
      parts.push(buf);
      buf = "";
    } else {
      buf += ch;
    }
  }
  if (buf.trim()) parts.push(buf);

  for (const part of parts) {
    const trimmed = part.trim();
    if (!trimmed) continue;
    const paren = trimmed.match(/^(.*?)\s*\(([^)]+)\)\s*$/);
    const label = (paren ? paren[1] : trimmed).trim();
    const meta = (paren ? paren[2] : "").toLowerCase();
    if (!label) continue;
    const optional = /\boptional\b/i.test(meta);
    const cleanedMeta = meta.replace(/,?\s*\boptional\b\s*,?/gi, ",").replace(/^,+|,+$/g, "").trim();
    const imageMatch = cleanedMeta.match(/^image(?::(.+))?$/);
    const fileMatch = cleanedMeta.match(/^file(?::(.+))?$/);
    const isFile = Boolean(fileMatch || imageMatch);
    const accept = fileMatch?.[1]
      ? fileMatch[1].trim()
      : imageMatch
        ? (imageMatch[1]?.trim() || ".png,.jpg,.jpeg,.webp,.gif")
        : undefined;
    out.push({
      key: slugify(label) || `input_${out.length + 1}`,
      label,
      kind: isFile ? "file" : "text",
      ...(accept ? { accept } : {}),
      required: !optional,
    });
  }
  return out;
}

function parseNetwork(raw: string): StepIn["network"] | undefined {
  const v = raw.trim().toLowerCase().replace(/_/g, "-");
  if (v === "deny-all" || v === "github") return v;
  return v === "public-only" ? "public_only" : undefined;
}

function parseSandbox(raw: string): StepIn["sandbox"] | undefined {
  const v = raw.trim().toLowerCase();
  return v === "agent37" || v === "modal" || v === "e2b" || v === "daytona" ? v : undefined;
}

/**
 * Parse an inline `- inputs: { key: $.parent_path, key2: "literal" }` binding map
 * (respecting commas inside single- or double-quoted string literals).
 */
export function parseInputBindings(raw: string): Record<string, string> | null {
  const trimmed = raw.trim();
  if (!trimmed.startsWith("{") || !trimmed.endsWith("}")) return null;
  const inner = trimmed.slice(1, -1).trim();
  if (!inner) return null;
  const pairs: string[] = [];
  let cur = "";
  let quote: '"' | "'" | null = null;
  let escaped = false;
  for (let i = 0; i < inner.length; i++) {
    const ch = inner[i];
    if (escaped) {
      cur += ch;
      escaped = false;
      continue;
    }
    if (quote) {
      cur += ch;
      if (ch === "\\") {
        escaped = true;
      } else if (ch === quote) {
        quote = null;
      }
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      cur += ch;
    } else if (ch === ",") {
      if (cur.trim()) pairs.push(cur.trim());
      cur = "";
    } else {
      cur += ch;
    }
  }
  if (cur.trim()) pairs.push(cur.trim());
  const out: Record<string, string> = {};
  for (const pair of pairs) {
    const idx = pair.indexOf(":");
    if (idx <= 0) continue;
    const k = pair.slice(0, idx).trim().replace(/^["']|["']$/g, "");
    const v = pair.slice(idx + 1).trim();
    if (/^[A-Za-z_][A-Za-z0-9_.-]{0,63}$/.test(k) && v) {
      out[k] = v;
    }
  }
  return Object.keys(out).length > 0 ? out : null;
}

function formatInputBindings(bindings: Record<string, string>): string {
  return `{ ${Object.entries(bindings)
    .map(([k, v]) => `${k}: ${v}`)
    .join(", ")} }`;
}

const KELL_WAY_LOCATOR_RE = /^(?:https?:\/\/(?:www\.)?kell\.org\.in)?\/(?:way|solution|proc)\/([0-9a-fA-F-]{36}|[A-Za-z0-9_-]+)\/?(?:[?#].*)?$|^db:(?:\/\/)?procedures?\/([^/\s?#]+)/i;

function locatorValue(loc: StepIn["locator"]): string {
  if (!loc) return "";
  return typeof loc === "string" ? loc : loc.value || "";
}

/**
 * Serialize the Guided Form draft into canonical Simple Markdown (`procedure.md`).
 * Pure function: safe to run on every keystroke.
 */
export function draftToProcedureMd(draft: WayDraft): string {
  const lines: string[] = [];
  const title = draft.goal.trim() || "Untitled Way";
  lines.push(`# ${title}`);
  if (draft.description.trim()) {
    lines.push(draft.description.trim());
  }
  if (draft.specializes?.trim()) {
    lines.push(`Specializes: ${draft.specializes.trim()}`);
  }
  if (draft.visibility && draft.visibility !== "public") {
    lines.push(`Visibility: ${draft.visibility}`);
  }
  if (draft.pricing === "free") {
    lines.push("Pricing: free");
  }
  if (draft.data_class === "strict_zdr") {
    lines.push("Data-Class: strict_zdr");
  }

  const allNeeds: string[] = [];
  for (const s of draft.steps) {
    for (const inp of s.inputs || []) {
      const tok = formatInputToken(inp);
      if (tok && !allNeeds.includes(tok)) allNeeds.push(tok);
    }
  }
  if (allNeeds.length > 0) {
    lines.push(`Inputs: ${allNeeds.join(", ")}`);
  }

  lines.push("");
  lines.push("## Steps");

  const steps = draft.steps.length > 0 ? draft.steps : INITIAL_STUDIO_DRAFT.steps;
  steps.forEach((step, idx) => {
    const n = idx + 1;
    const coord = (step.coord || "").trim().replace(/\.$/, "") || String(n);
    const heading = (step.title || "").trim() || `Step ${coord}`;
    if (step.kind === "human") {
      const target = step.assignee === "reviewer" ? "human:expert" : "human:self";
      lines.push(`${coord}. [${heading}][human][${target}]`);
      if (step.assignee === "reviewer") {
        lines.push("   - assignee: reviewer");
      } else {
        lines.push("   - assignee: buyer");
      }
      const desc = (step.description || "").trim();
      if (desc) {
        for (const [li, ln] of desc.split(/\r?\n/).entries()) {
          lines.push(li === 0 ? `   - do: ${ln}` : `     ${ln}`);
        }
      }
      if (step.ttl?.trim()) {
        lines.push(`   - ttl: ${step.ttl.trim()}`);
      }
    } else if (step.sub_goal?.trim()) {
      const rawSub = step.sub_goal.trim();
      if (KELL_WAY_LOCATOR_RE.test(rawSub)) {
        lines.push(`${coord}. [${heading}][procedure][${rawSub}]`);
      } else {
        const subTarget = rawSub.startsWith("goal:") || rawSub.startsWith("procedure:")
          ? rawSub
          : `goal:${rawSub}`;
        lines.push(`${coord}. [${heading}][goal][${subTarget}]`);
      }
      if (typeof step.budget_pct === "number" && step.budget_pct > 0) {
        lines.push(`   - budget_pct: ${step.budget_pct}`);
      }
      if (step.prompt?.trim()) {
        lines.push(`   - prompt: ${step.prompt.trim()}`);
      }
    } else if (KELL_WAY_LOCATOR_RE.test(locatorValue(step.locator).trim())) {
      // A nested published Way (S10 §3.10): its HTTPS URL (or legacy db:// address) runs as a
      // `[procedure]` child room via the kernel's authenticated internal bridge.
      lines.push(`${coord}. [${heading}][procedure][${locatorValue(step.locator).trim()}]`);
      if (step.prompt?.trim()) {
        lines.push(`   - prompt: ${step.prompt.trim()}`);
      }
    } else if (/^(db:\/\/goals?\/|goal:\/\/|goal:)/i.test(locatorValue(step.locator).trim())) {
      lines.push(`${coord}. [${heading}][goal][${locatorValue(step.locator).trim()}]`);
      if (step.prompt?.trim()) {
        lines.push(`   - prompt: ${step.prompt.trim()}`);
      }
    } else if (
      (typeof step.locator === "object" && step.locator?.type === "tool") ||
      /^tool:(?:\/\/)?/i.test(locatorValue(step.locator).trim())
    ) {
      const toolUri = locatorValue(step.locator).trim().replace(/^tool:(?:\/\/)?/i, "");
      lines.push(`${coord}. [${heading}][tool][${toolUri}]`);
      if (step.sweep?.trim()) {
        lines.push(`   - sweep: ${step.sweep.trim()}`);
      }
      if (step.prompt?.trim()) {
        for (const [li, ln] of step.prompt.trim().split(/\r?\n/).entries()) {
          lines.push(li === 0 ? `   - prompt: ${ln}` : `     ${ln}`);
        }
      }
      if (step.context_group?.trim()) {
        lines.push(`   - group: ${step.context_group.trim()}`);
      }
    } else {
      const modelTarget = (step.model || "").trim() || "auto";
      const harnessTok = (step.harness || "").trim().toLowerCase();
      const harnessTag = harnessTok && harnessTok !== "none" ? `[${harnessTok}]` : "";
      lines.push(`${coord}. [${heading}][model][${modelTarget}]${harnessTag}`);
      if (step.sweep?.trim()) {
        lines.push(`   - sweep: ${step.sweep.trim()}`);
      }
      const prompt = (step.prompt || "").trim();
      if (prompt) {
        const promptLines = prompt.split(/\r?\n/);
        if (promptLines.length > 1) {
          lines.push("   - prompt: |");
          for (const ln of promptLines) {
            lines.push(ln ? `     ${ln}` : "");
          }
        } else {
          lines.push(`   - prompt: ${promptLines[0]}`);
        }
      }
      const loc = locatorValue(step.locator).trim();
      if (loc) {
        lines.push(`   - locator: ${loc}`);
      }
      if (step.network && step.network !== "deny-all") {
        lines.push(`   - network: ${step.network}`);
      }
      if (step.sandbox) {
        lines.push(`   - sandbox: ${step.sandbox}`);
      }
      if (step.context_group?.trim()) {
        lines.push(`   - group: ${step.context_group.trim()}`);
      }
    }

    if (step.outputs?.trim()) {
      lines.push(`   - outputs: ${step.outputs.trim()}`);
    }
    if (step.check?.trim()) {
      lines.push(`   - check: ${step.check.trim()}`);
    }
    if (step.input_bindings && Object.keys(step.input_bindings).length > 0) {
      lines.push(`   - inputs: ${formatInputBindings(step.input_bindings)}`);
    } else {
      const stepNeeds = (step.inputs || []).map(formatInputToken).filter(Boolean);
      if (stepNeeds.length > 0) {
        lines.push(`   - inputs: ${stepNeeds.join(", ")}`);
      }
    }
  });

  // Emit `## Example` whenever any human step or input supplies a sample value for sample runs.
  const exampleLines: string[] = [];
  const seenEx = new Set<string>();
  steps.forEach((step, idx) => {
    const coord = (step.coord || "").trim().replace(/\.$/, "") || String(idx + 1);
    const heading = (step.title || "").trim() || `Step ${coord}`;
    for (const inp of step.inputs || []) {
      const ex = (inp.example || "").trim();
      const lbl = (inp.label || inp.key || "").trim();
      if (ex && lbl && !seenEx.has(lbl.toLowerCase())) {
        seenEx.add(lbl.toLowerCase());
        exampleLines.push(`- ${lbl}: ${ex}`);
      }
    }
    if (step.kind === "human" && step.example_response?.trim()) {
      const key = `Step ${coord} (${heading})`;
      if (!seenEx.has(key.toLowerCase())) {
        seenEx.add(key.toLowerCase());
        exampleLines.push(`- ${key}: ${step.example_response.trim()}`);
      }
    }
  });
  if (exampleLines.length > 0) {
    lines.push("", "## Example", ...exampleLines);
  }

  return lines.join("\n") + "\n";
}

/**
 * Serialize the Guided Form draft into `goal.md`.
 */
export function draftToGoalMd(draft: WayDraft): string {
  const title = draft.goal.trim() || "Untitled Goal";
  const lines: string[] = [`# ${title}`];
  if (draft.specializes?.trim()) {
    lines.push(`Specializes: ${draft.specializes.trim()}`);
  }
  if (draft.description.trim()) {
    lines.push("", draft.description.trim());
  }
  const verifyChecks = (draft.verify || "")
    .split(/\r?\n/)
    .map((x) => x.trim())
    .filter(Boolean);
  lines.push("", "## Verify");
  if (verifyChecks.length === 0) {
    lines.push("1. [Verify final outcome][model][auto]", "   - check: $.verified == true");
  } else {
    verifyChecks.forEach((chk, i) => {
      lines.push(`${i + 1}. [Verify outcome ${i + 1}][model][auto]`, `   - check: ${chk}`);
    });
  }
  return lines.join("\n") + "\n";
}

/**
 * Parse `procedure.md` back into a `WayDraft` so edits in the Markdown pane
 * immediately reflect in the Guided Form (StackEdit-style live sync).
 */
export function parseProcedureMd(md: string, prev?: WayDraft): WayDraft {
  const lines = md.replace(/\r\n/g, "\n").split("\n");
  let goal = "";
  const descLines: string[] = [];
  let specializes = "";
  let visibility: WayVisibility = "public";
  let pricing: WayPricingMode = "auto_paid";
  let data_class: WayDataClass = "standard";
  let topNeeds: StepInput[] = [];
  const steps: StepIn[] = [];
  let inSteps = false;
  let inExample = false;
  const examplePairs: Array<{ label: string; value: string }> = [];
  let current: StepIn | null = null;
  let activeField: "prompt" | "description" | null = null;
  let activeBlock = false;
  let activeFieldIndent = 0;
  let activeBlockBaseIndent: number | null = null;

  const closeActiveField = () => {
    if (current && activeField) {
      if (activeField === "prompt" && current.prompt) {
        current.prompt = current.prompt.replace(/\n+$/, "");
      } else if (activeField === "description" && current.description) {
        current.description = current.description.replace(/\n+$/, "");
      }
    }
    activeField = null;
    activeBlock = false;
    activeBlockBaseIndent = null;
  };

  const pushCurrent = () => {
    if (current) {
      closeActiveField();
      steps.push(current);
      current = null;
    }
  };

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    const leadingSpaces = rawLine.match(/^(\s*)/)?.[1].length ?? 0;

    // Inside a YAML block scalar (`- prompt: |` or `- do: |`): consume all blank lines and
    // deeper-indented continuation lines (including bullets, numbered lists, and colons) BEFORE
    // checking step headers or metadata keys.
    if (current && activeField && activeBlock) {
      if (!trimmed) {
        if (activeField === "prompt") {
          if (current.prompt) current.prompt = `${current.prompt}\n`;
        } else {
          if (current.description) current.description = `${current.description}\n`;
        }
        continue;
      }
      if (leadingSpaces > activeFieldIndent) {
        if (activeBlockBaseIndent === null) activeBlockBaseIndent = leadingSpaces;
        const stripN = Math.min(leadingSpaces, activeBlockBaseIndent);
        const cont = rawLine.slice(stripN);
        if (activeField === "prompt") {
          current.prompt = current.prompt ? `${current.prompt}\n${cont}` : cont;
        } else {
          current.description = current.description ? `${current.description}\n${cont}` : cont;
        }
        continue;
      }
      closeActiveField();
    }

    if (/^#\s+/.test(trimmed) && !goal) {
      const h = trimmed.replace(/^#\s+/, "").trim();
      goal = h === "Untitled Way" || h === "Untitled Goal" ? "" : h;
      continue;
    }

    if (!inSteps) {
      if (/^goal:\s*/i.test(trimmed)) {
        goal = trimmed.replace(/^goal:\s*/i, "").trim();
        continue;
      }
      if (/^specializes:\s*/i.test(trimmed)) {
        specializes = trimmed.replace(/^specializes:\s*/i, "").trim();
        continue;
      }
      if (/^visibility:\s*/i.test(trimmed)) {
        const v = trimmed.replace(/^visibility:\s*/i, "").trim().toLowerCase();
        if (v === "public" || v === "unlisted" || v === "private") visibility = v;
        continue;
      }
      if (/^pricing:\s*/i.test(trimmed)) {
        const p = trimmed.replace(/^pricing:\s*/i, "").trim().toLowerCase();
        pricing = p === "free" ? "free" : "auto_paid";
        continue;
      }
      if (/^data-?class:\s*/i.test(trimmed)) {
        const dc = trimmed.replace(/^data-?class:\s*/i, "").trim().toLowerCase();
        data_class = dc === "strict_zdr" || dc === "strict" ? "strict_zdr" : "standard";
        continue;
      }
      if (/^(?:inputs?|needs):\s*/i.test(trimmed)) {
        topNeeds = parseInputList(trimmed.replace(/^(?:inputs?|needs):\s*/i, ""));
        continue;
      }
    }

    if (/^##\s+steps\b/i.test(trimmed)) {
      inSteps = true;
      inExample = false;
      continue;
    }

    if (/^##\s+examples?\b/i.test(trimmed)) {
      pushCurrent();
      inSteps = false;
      inExample = true;
      continue;
    }

    if (/^##\s+/.test(trimmed)) {
      pushCurrent();
      inSteps = false;
      inExample = false;
      continue;
    }

    if (inExample) {
      const kv = trimmed.match(/^[-*]\s+([^:]{1,100}):\s*(.+)$/);
      if (kv) examplePairs.push({ label: kv[1].trim(), value: kv[2].trim() });
      continue;
    }

    // Numbered or parallel-branch step: `1. [Title][kind][target]`, `2a. [Title]...`, `2a.1. [Title]...`
    const stepMatch = rawLine.match(/^\s*(\d+[a-z]?(?:\.\d+[a-z]?)*)\.\s+(.*)$/i);
    if (stepMatch) {
      inSteps = true;
      pushCurrent();
      const rawCoord = stepMatch[1].trim().toLowerCase();
      const expectedSeq = String(steps.length + 1);
      const customCoord = rawCoord !== expectedSeq ? rawCoord : undefined;
      const rest = stepMatch[2].trim();
      const bracketMatch = rest.match(/^\[([^\]]*)\](?:\[([^\]]*)\])?(?:\[([^\]]*)\])?(?:\[([^\]]*)\])?(.*)$/);
      if (bracketMatch) {
        const rawTitle = bracketMatch[1].trim();
        const kindTok = (bracketMatch[2] || "").trim().toLowerCase();
        const targetTok = (bracketMatch[3] || "").trim();
        const harnessTok = (bracketMatch[4] || "").trim().toLowerCase();
        const isHuman = kindTok === "human" || /^human:/i.test(targetTok);
        const isNestedWay = kindTok === "procedure" || KELL_WAY_LOCATOR_RE.test(targetTok);
        const isSubGoal = !isNestedWay && (kindTok === "goal" || /^(goal:|procedure:|db:\/\/goals?\/)/i.test(targetTok));
        const isAgent = kindTok === "agent";
        const isTool = kindTok === "tool" || /^tool:(?:\/\/)?/i.test(targetTok);
        const title = /^Step\s+\d+[a-z]?$/i.test(rawTitle) ? "" : rawTitle;
        if (isHuman) {
          current = {
            ...(customCoord ? { coord: customCoord } : {}),
            kind: "human",
            title,
            description: "",
            assignee: /expert|reviewer/i.test(targetTok) ? "reviewer" : "buyer",
            inputs: [],
          };
        } else if (isNestedWay) {
          current = {
            ...(customCoord ? { coord: customCoord } : {}),
            kind: "automated",
            title,
            prompt: "",
            locator: targetTok,
            sub_goal: targetTok,
            inputs: [],
          };
        } else if (isSubGoal) {
          current = {
            ...(customCoord ? { coord: customCoord } : {}),
            kind: "automated",
            title,
            prompt: "",
            sub_goal: targetTok,
            inputs: [],
          };
        } else if (isTool || isAgent) {
          current = {
            ...(customCoord ? { coord: customCoord } : {}),
            kind: "automated",
            title,
            prompt: "",
            locator:
              isTool && /^https?:\/\//i.test(targetTok)
                ? { type: "tool", value: targetTok }
                : isAgent && /^https?:\/\//i.test(targetTok)
                  ? { type: "agent", value: targetTok }
                  : targetTok,
            inputs: [],
          };
        } else {
          current = {
            ...(customCoord ? { coord: customCoord } : {}),
            kind: "automated",
            title,
            prompt: "",
            locator: "",
            model: targetTok || "auto",
            ...(harnessTok && harnessTok !== "none" ? { harness: harnessTok } : {}),
            inputs: [],
          };
        }
      } else {
        const title = /^Step\s+\d+[a-z]?$/i.test(rest) ? "" : rest;
        current = {
          ...(customCoord ? { coord: customCoord } : {}),
          kind: "automated",
          title,
          prompt: "",
          locator: "",
          model: "auto",
          inputs: [],
        };
      }
      continue;
    }

    if (current) {
      const propMatch = rawLine.match(/^\s+-\s*([a-zA-Z_-]+)\s*:\s*(.*)$/);
      if (propMatch) {
        const key = propMatch[1].toLowerCase();
        const val = propMatch[2].trim();
        if (key === "prompt") {
          const isBlock = /^[|>][-+]?$/.test(val);
          current.prompt = isBlock ? "" : val;
          activeField = "prompt";
          activeBlock = isBlock;
          activeFieldIndent = leadingSpaces;
          activeBlockBaseIndent = null;
        } else if (key === "do" || key === "description") {
          const isBlock = /^[|>][-+]?$/.test(val);
          current.description = isBlock ? "" : val;
          activeField = "description";
          activeBlock = isBlock;
          activeFieldIndent = leadingSpaces;
          activeBlockBaseIndent = null;
        } else if (key === "locator") {
          current.locator = val;
          closeActiveField();
        } else if (key === "network") {
          const net = parseNetwork(val);
          if (net) current.network = net;
          closeActiveField();
        } else if (key === "sandbox") {
          const sb = parseSandbox(val);
          if (sb) current.sandbox = sb;
          closeActiveField();
        } else if (key === "harness") {
          const h = val.trim().toLowerCase();
          if (h && h !== "none") current.harness = h;
          closeActiveField();
        } else if (key === "group" || key === "context_group") {
          current.context_group = val;
          closeActiveField();
        } else if (key === "sweep" || key === "each" || key === "for_each") {
          current.sweep = val;
          closeActiveField();
        } else if (key === "check" || key === "assert") {
          if (val) {
            current.check = current.check ? `${current.check} and ${val}` : val;
          }
          closeActiveField();
        } else if (key === "outputs") {
          current.outputs = val;
          closeActiveField();
        } else if (key === "assignee") {
          current.assignee = val.toLowerCase() === "reviewer" ? "reviewer" : "buyer";
          closeActiveField();
        } else if (key === "ttl") {
          current.ttl = val;
          closeActiveField();
        } else if (key === "budget_pct") {
          const n = Number(val);
          if (!Number.isNaN(n) && n > 0) current.budget_pct = Math.min(100, Math.max(1, Math.round(n)));
          closeActiveField();
        } else if (key === "needs" || key === "inputs" || key === "input") {
          // Explicit `{ key: $.parent_path, key2: "literal" }` binding map (e.g. on `[procedure]`
          // child steps): preserve as `input_bindings` instead of turning into buyer intake fields.
          const bindings = parseInputBindings(val);
          if (bindings) {
            current.input_bindings = { ...(current.input_bindings || {}), ...bindings };
          } else if (!(val.startsWith("{") && val.includes("$."))) {
            current.inputs = parseInputList(val);
          }
          closeActiveField();
        } else {
          closeActiveField();
        }
        continue;
      }

      if (activeField && /^\s{4,}\S/.test(rawLine)) {
        const cont = rawLine.trim();
        if (activeField === "prompt") {
          current.prompt = current.prompt ? `${current.prompt}\n${cont}` : cont;
        } else {
          current.description = current.description ? `${current.description}\n${cont}` : cont;
        }
        continue;
      }
    } else if (!inSteps && trimmed && !/^-\s+/.test(trimmed)) {
      descLines.push(trimmed);
    }
  }

  pushCurrent();

  if (topNeeds.length > 0 && steps.length > 0 && !steps.some((s) => (s.inputs || []).length > 0)) {
    steps[0] = { ...steps[0], inputs: topNeeds };
  }

  // Hydrate `## Example` values back onto matching StepInputs and human steps.
  if (examplePairs.length > 0 && steps.length > 0) {
    for (const { label, value } of examplePairs) {
      const low = label.toLowerCase();
      const slug = slugify(label);
      const stepRef = label.match(/^step\s+(\d+[a-z]?(?:\.\d+[a-z]?)*)\b/i);
      if (stepRef) {
        const wantCoord = stepRef[1].toLowerCase();
        const target = steps.find((s, idx) => ((s.coord || String(idx + 1)).toLowerCase() === wantCoord));
        if (target && target.kind === "human") {
          target.example_response = value;
          continue;
        }
      }
      let matched = false;
      for (const s of steps) {
        for (const inp of s.inputs || []) {
          if (
            (inp.label && inp.label.toLowerCase() === low) ||
            (inp.key && (inp.key.toLowerCase() === low || inp.key.toLowerCase() === slug)) ||
            (inp.label && slugify(inp.label) === slug)
          ) {
            inp.example = value;
            matched = true;
          }
        }
      }
      if (!matched) {
        const byTitle = steps.find((s) => s.kind === "human" && s.title && s.title.toLowerCase() === low);
        if (byTitle) byTitle.example_response = value;
      }
    }
  }

  return {
    goal,
    description: descLines.join("\n"),
    specializes,
    forked_from_id: prev?.forked_from_id,
    visibility,
    pricing,
    data_class,
    verify: prev?.verify ?? "$.verified == true",
    steps: steps.length > 0 ? steps : [{ kind: "automated", title: "", prompt: "", locator: "", model: "auto", inputs: [] }],
  };
}

/**
 * Parse `goal.md` into the existing `WayDraft` (updating goal title, specializes,
 * description, and verify checks while preserving the procedure's steps).
 */
export function parseGoalMd(md: string, current: WayDraft): WayDraft {
  const lines = md.replace(/\r\n/g, "\n").split("\n");
  let goal = current.goal;
  let specializes = current.specializes || "";
  const descLines: string[] = [];
  const verifyLines: string[] = [];
  let inVerify = false;
  let seenHeading = false;

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (/^#\s+/.test(trimmed) && !seenHeading) {
      seenHeading = true;
      const h = trimmed.replace(/^#\s+/, "").trim();
      goal = h === "Untitled Goal" || h === "Untitled Way" ? "" : h;
      continue;
    }
    if (!inVerify && /^specializes:\s*/i.test(trimmed)) {
      specializes = trimmed.replace(/^specializes:\s*/i, "").trim();
      continue;
    }
    if (/^##\s+verify\b/i.test(trimmed)) {
      inVerify = true;
      continue;
    }
    if (/^##\s+/.test(trimmed)) {
      inVerify = false;
      continue;
    }
    if (inVerify) {
      const checkMatch = rawLine.match(/^\s*-\s*(?:check|assert)\s*:\s*(.*)$/i);
      if (checkMatch && checkMatch[1].trim()) {
        verifyLines.push(checkMatch[1].trim());
      }
    } else if (trimmed) {
      descLines.push(trimmed);
    }
  }

  return {
    ...current,
    goal,
    specializes,
    description: descLines.join("\n"),
    verify: verifyLines.length > 0 ? verifyLines.join("\n") : current.verify,
  };
}

/**
 * Serialize a `WayDraft` into an Agent Skill (`SKILL.md`) with YAML frontmatter,
 * declared MCP/HTTPS tools, and executable workflow steps.
 */
export function draftToSkillMd(draft: WayDraft): string {
  const name = slugify(draft.goal.trim() || "untitled-skill").replace(/_/g, "-") || "untitled-skill";
  const desc = (draft.description || draft.goal || "Executable multi-step skill workflow.").replace(/\r?\n/g, " ").trim();
  const tools = Array.from(
    new Set(
      draft.steps
        .map((s) => locatorValue(s.locator).trim())
        .filter((v) => /^tool:\/\//i.test(v) || (v && !/^https?:\/\//i.test(v))),
    ),
  );

  const lines: string[] = [
    "---",
    `name: ${name}`,
    `description: ${desc}`,
  ];
  if (draft.specializes?.trim()) {
    lines.push(`specializes: ${draft.specializes.trim()}`);
  }
  if (tools.length > 0) {
    lines.push("tools:");
    for (const t of tools) lines.push(`  - ${t}`);
  }
  lines.push("---", "");
  lines.push(`# ${draft.goal.trim() || "Untitled Skill"}`);
  if (draft.description.trim()) {
    lines.push("", draft.description.trim());
  }
  lines.push("", "## Workflow");

  const steps = draft.steps.length > 0 ? draft.steps : INITIAL_STUDIO_DRAFT.steps;
  steps.forEach((step, idx) => {
    const n = idx + 1;
    const heading = (step.title || "").trim() || `Step ${n}`;
    if (step.kind === "human") {
      lines.push(`${n}. **${heading}** (human:${step.assignee === "reviewer" ? "expert" : "self"})`);
      if (step.description?.trim()) lines.push(`   ${step.description.trim()}`);
    } else {
      const loc = locatorValue(step.locator).trim();
      const tag = /^tool:\/\//i.test(loc) ? loc : step.sub_goal?.trim() || (step.model?.trim() || "auto");
      lines.push(`${n}. **${heading}** (\`${tag}\`)`);
      if (step.prompt?.trim()) lines.push(`   ${step.prompt.trim()}`);
      if (loc && !/^tool:\/\//i.test(loc)) lines.push(`   - locator: ${loc}`);
    }
    const stepNeeds = (step.inputs || []).map(formatInputToken).filter(Boolean);
    if (stepNeeds.length > 0) lines.push(`   - inputs: ${stepNeeds.join(", ")}`);
    if (step.outputs?.trim()) lines.push(`   - outputs: ${step.outputs.trim()}`);
    if (step.check?.trim()) lines.push(`   - check: ${step.check.trim()}`);
  });

  if (draft.verify?.trim()) {
    lines.push("", "## Verify");
    for (const chk of draft.verify.split(/\r?\n/).map((x) => x.trim()).filter(Boolean)) {
      lines.push(`- ${chk}`);
    }
  }
  return lines.join("\n") + "\n";
}

/**
 * Parse an Agent Skill (`SKILL.md`) with YAML frontmatter and numbered/bulleted steps
 * into a `WayDraft` so creators can drop or paste any SKILL.md and get a live Way.
 */
export function parseSkillMd(md: string, prev?: WayDraft): WayDraft {
  const normalized = md.replace(/\r\n/g, "\n");
  let body = normalized;
  let fmName = "";
  let fmDesc = "";
  let fmSpecializes = "";
  const fmTools: string[] = [];

  const fmMatch = normalized.match(/^---\n([\s\S]*?)\n---\n?([\s\S]*)$/);
  if (fmMatch) {
    const fmBlock = fmMatch[1];
    body = fmMatch[2];
    let inTools = false;
    for (const line of fmBlock.split("\n")) {
      const t = line.trim();
      if (/^name:\s*/i.test(t)) {
        fmName = t.replace(/^name:\s*/i, "").replace(/^["']|["']$/g, "").trim();
        inTools = false;
      } else if (/^description:\s*/i.test(t)) {
        fmDesc = t.replace(/^description:\s*/i, "").replace(/^["']|["']$/g, "").trim();
        inTools = false;
      } else if (/^specializes:\s*/i.test(t)) {
        fmSpecializes = t.replace(/^specializes:\s*/i, "").replace(/^["']|["']$/g, "").trim();
        inTools = false;
      } else if (/^(?:tools|mcp_tools|allowed-tools):\s*(.*)$/i.test(t)) {
        const inline = t.replace(/^(?:tools|mcp_tools|allowed-tools):\s*/i, "").trim();
        inTools = true;
        if (inline) {
          for (const tok of inline.replace(/^\[|\]$/g, "").split(",")) {
            const clean = tok.trim().replace(/^["']|["']$/g, "");
            if (clean) fmTools.push(clean);
          }
          inTools = false;
        }
      } else if (inTools && /^-\s+/.test(t)) {
        const clean = t.replace(/^-\s+/, "").replace(/^["']|["']$/g, "").trim();
        if (clean) fmTools.push(clean);
      } else if (/^[a-zA-Z_-]+:/.test(t)) {
        inTools = false;
      }
    }
  }

  let heading = "";
  const descLines: string[] = [];
  const verifyLines: string[] = [];
  const steps: StepIn[] = [];
  let section: "intro" | "workflow" | "verify" = "intro";
  let current: StepIn | null = null;

  const pushCurrent = () => {
    if (current) {
      steps.push(current);
      current = null;
    }
  };

  for (const rawLine of body.split("\n")) {
    const trimmed = rawLine.trim();
    if (/^#\s+/.test(trimmed) && !heading) {
      const h = trimmed.replace(/^#\s+/, "").trim();
      heading = h === "Untitled Skill" || h === "Untitled Way" ? "" : h;
      continue;
    }
    if (/^##\s+(?:workflow|steps|procedure|instructions)\b/i.test(trimmed)) {
      pushCurrent();
      section = "workflow";
      continue;
    }
    if (/^##\s+verify\b/i.test(trimmed)) {
      pushCurrent();
      section = "verify";
      continue;
    }
    if (/^##\s+/.test(trimmed)) {
      pushCurrent();
      section = "workflow";
      continue;
    }

    if (section === "verify") {
      const chk = trimmed.replace(/^-\s*(?:check:\s*)?/i, "").trim();
      if (chk) verifyLines.push(chk);
      continue;
    }

    const numMatch = rawLine.match(/^\s*\d+\.\s+(.*)$/);
    if (numMatch) {
      section = "workflow";
      pushCurrent();
      const rest = numMatch[1].trim();
      const boldTag = rest.match(/^\*\*([^*]+)\*\*(?:\s*\(`?([^)`]+)`?\))?(?:\s*[-:—]\s*(.*))?$/);
      if (boldTag) {
        const title = boldTag[1].trim();
        const tag = (boldTag[2] || "").trim();
        const extra = (boldTag[3] || "").trim();
        if (/^human:/i.test(tag)) {
          current = {
            kind: "human",
            title,
            description: extra,
            assignee: /expert|reviewer/i.test(tag) ? "reviewer" : "buyer",
            inputs: [],
          };
        } else if (/^tool:\/\//i.test(tag) || (!/^auto$/i.test(tag) && tag.includes("/"))) {
          current = {
            kind: "automated",
            title,
            prompt: extra,
            locator: tag,
            inputs: [],
          };
        } else if (/^goal:|^procedure:/i.test(tag)) {
          current = {
            kind: "automated",
            title,
            prompt: extra,
            sub_goal: tag,
            inputs: [],
          };
        } else {
          current = {
            kind: "automated",
            title,
            prompt: extra,
            model: tag || "auto",
            locator: "",
            inputs: [],
          };
        }
      } else {
        const cleanTitle = rest.replace(/^\*\*|\*\*$/g, "").trim();
        current = {
          kind: "automated",
          title: cleanTitle.slice(0, 80),
          prompt: cleanTitle,
          model: "auto",
          locator: "",
          inputs: [],
        };
      }
      continue;
    }

    if (current) {
      const propMatch = rawLine.match(/^\s+-\s*([a-zA-Z_-]+)\s*:\s*(.*)$/);
      if (propMatch) {
        const k = propMatch[1].toLowerCase();
        const v = propMatch[2].trim();
        if (k === "locator" || k === "tool") current.locator = v;
        else if (k === "needs" || k === "inputs") current.inputs = parseInputList(v);
        else if (k === "outputs") current.outputs = v;
        else if (k === "check" || k === "assert") current.check = v;
        else if (k === "model") current.model = v;
        else if (k === "network") { const net = parseNetwork(v); if (net) current.network = net; }
        else if (k === "sandbox") { const sb = parseSandbox(v); if (sb) current.sandbox = sb; }
        continue;
      }
      if (trimmed) {
        if (current.kind === "human") {
          current.description = current.description ? `${current.description}\n${trimmed}` : trimmed;
        } else {
          current.prompt = current.prompt ? `${current.prompt}\n${trimmed}` : trimmed;
        }
      }
    } else if (section === "intro" && trimmed) {
      descLines.push(trimmed);
    }
  }
  pushCurrent();

  // If frontmatter declared MCP tools and no step referenced them yet, attach the first tool to the first automated step.
  if (fmTools.length > 0 && steps.length > 0 && !steps.some((s) => locatorValue(s.locator))) {
    const autoIdx = steps.findIndex((s) => s.kind === "automated");
    if (autoIdx >= 0) steps[autoIdx] = { ...steps[autoIdx], locator: fmTools[0] };
  }

  const goalTitle = heading || (fmName ? fmName.replace(/[-_]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase()) : "");
  const description = descLines.join("\n") || fmDesc;

  return {
    goal: goalTitle,
    description,
    specializes: fmSpecializes || prev?.specializes || "",
    visibility: prev?.visibility ?? "public",
    pricing: prev?.pricing ?? "auto_paid",
    data_class: prev?.data_class ?? "standard",
    verify: verifyLines.length > 0 ? verifyLines.join("\n") : (prev?.verify ?? "$.verified == true"),
    steps: steps.length > 0
      ? steps
      : [
        { kind: "human", title: "Provide task details", description: "Describe what you want this skill to run on.", assignee: "buyer", inputs: [{ key: "input", label: "Task input", kind: "text", required: true }] },
        { kind: "automated", title: goalTitle || "Run skill", prompt: description || body.trim().slice(0, 600), locator: fmTools[0] || "", model: "auto", inputs: [] },
      ],
  };
}

/** Auto-detect whether an uploaded Markdown file is a SKILL.md, goal.md, or procedure.md and parse it. */
export function parseUploadedMarkdown(filename: string, raw: string, prev?: WayDraft): { kind: "procedure" | "goal" | "skill"; draft: WayDraft } {
  const lower = filename.toLowerCase();
  const trimmed = raw.trimStart();
  const hasStepsHeader = /^##\s+steps\b/im.test(raw);
  if (lower.includes("skill") || (!hasStepsHeader && (trimmed.startsWith("---\n") || trimmed.startsWith("---\r\n")))) {
    return { kind: "skill", draft: parseSkillMd(raw, prev) };
  }
  if (lower.includes("goal") || (/^##\s+verify\b/im.test(raw) && !hasStepsHeader)) {
    return { kind: "goal", draft: parseGoalMd(raw, prev ?? INITIAL_STUDIO_DRAFT) };
  }
  return { kind: "procedure", draft: parseProcedureMd(raw, prev) };
}

export interface StudioTemplate {
  id: string;
  label: string;
  tag: string;
  draft: WayDraft;
}

/**
 * Compact, trace-extraction-grounded prompt for any LLM (Gemini, Claude, ChatGPT, Cursor)
 * to convert a working session into a reusable Kell `procedure.md`.
 * Full syntax lives at `https://www.kell.org.in/syntax.md` (`goal.md` is auto-generated by Studio).
 */
export const KELL_WAY_AUTHOR_PROMPT = `<task>
Look back over our entire conversation above and turn what we just solved and built into ONE reusable, executable Kell \`procedure.md\` file so anyone can run this same service again on new inputs. (Do NOT write \`goal.md\` — Kell Studio generates it automatically from \`procedure.md\`.)
</task>

<syntax_spec>
Fetch and follow the full syntax & runtime contract at: https://www.kell.org.in/syntax.md
Live tool/model catalogs (if you can fetch): https://mcp.kell.org.in/v1/tools/catalog?q=<q> · https://mcp.kell.org.in/v1/models/catalog?q=<q>
Runtime contract & offline cheat-sheet (follow strictly):
- Header: \`# Title\`, 1–2 sentence description, \`Specializes:\`, \`Visibility: public\`, \`Pricing: auto_paid\`, \`Inputs:\`.
- \`## Steps\` numbered \`N. [Title][kind][target]\` (3-space indented \`- key: value\`):
  - **Human (\`[human][human:self | human:expert]\`):** \`- assignee: buyer | reviewer\`, \`- do:\`, \`- inputs: Topic, Notes (file:.pdf,.md,.txt, optional), Diagram (image, optional)\`, \`- outputs: key\`. Every \`- inputs:\` field is **required** unless \`optional\` is inside its parentheses; commas inside parentheses are ONLY for extensions + \`, optional\` (keep labels plain, no extra commas/parens). NEVER put \`- prompt:\` on human steps.
  - **Model (\`[model][auto | <catalog-id> | https://host/v1::model-id]\` + optional 4th \`[pi]\`):** \`- prompt:\`, \`- outputs: snake_case\`, optional \`- produces:\`, \`- locator:\`, \`- check: <expr>\` (NEVER \`- do:\`). **Token budget:** single stateless model steps have ~4k–8k output token cap — split long LaTeX/HTML/report outputs across chunked steps (\`4a.\`, \`4b.\`) and merge in \`5.\`.
  - **Hosted Script (\`- locator: https://.../*.py | *.js | *.sh\`):** NO CLI args. Kell pipes **one JSON object** into \`sys.stdin\` with Step 1 text inputs (\`<slug>\`), Step 1 file texts (\`<slug>_text\`), and upstream outputs keyed BOTH as \`step_<coord>\` AND each declared \`- outputs:\` key (read \`data.get("<out_key>") or data.get("step_<coord>")\`). **Multi-output per step:** \`- outputs: key1, key2, ...\` binds top-level keys of a JSON object on \`stdout\` AND slugified filenames harvested from \`$KELL_OUTPUT_DIR\` (\`/out/\`, up to 8 files <= 8 MB — e.g. \`Exam_Guide.pdf\` -> \`exam_guide_pdf\`), rendering ONLY the downloadable PDF/file cards on the Guided UI step card. \`pdflatex\`/LaTeX is auto-provisioned when invoked (always escape \`^\`, \`&\`, \`_\`, \`%\`, \`#\`, \`~\`, \`\\sim\` inside \`\\texttt{...}\`). Default network is \`deny-all\`; set \`- network: public_only\` if the script needs outbound HTTP.
  - **Tool (\`[tool][<server>/<tool>]\` — NEVER write a \`tool:\` prefix!):** Verified catalog handles: \`web/web_search\`, \`web/web_fetch\`, \`keenable/search_web_pages\`, \`keenable/fetch_page_content\`, \`exa/web_search_exa\`, \`github/fetch_github_repo\`, etc., or custom \`[tool][https://host/mcp::action_name]\`. A \`[tool]\` step executes **ONE direct tool call** and returns raw text/Markdown (NOT an agentic LLM loop); use \`- sweep: $.queries\` + \`{{item}}\` for multiple queries, and add a downstream \`[model]\` step to parse raw Markdown into structured JSON.
  - **Barriers & \`- check:\`:** Stage \`N\` strictly waits for ALL steps in stages \`< N\`. Siblings (\`2a.\`, \`2b.\`) run in parallel and join at \`3.\`. \`- group:\` is context grouping only, NOT dependency ordering. \`- check:\` evaluates parsed JSON paths (\`$.verified == true\`, \`$.count > 0\`, \`and\`/\`or\`/\`not\`) — for JSON outputs assert concrete fields, not just \`!= ''\`.
- **MANDATORY \`## Example\` section (compulsory for EVERY required input):** Always end \`procedure.md\` with \`## Example\` giving realistic, non-secret example values for **literally EVERY required \`- inputs:\` field** across ALL \`[human]\` steps (\`- <Exact field label>: <realistic value>\`; for required file inputs, a representative text excerpt or public sample URL), plus \`- Step <coord> (<Step title>): <realistic human reply>\` for any mid-run \`[human]\` checkpoint. Submission is blocked if any required input is missing an example. Kell runs your Way **twice** during pricing & judging: once with your \`## Example\` inputs (producing the public Example output on \`/way/[id]\`), and once without them on independent synthetic inputs.
</syntax_spec>

<extraction_rules>
Purify our conversation above into a clean, generalizable executable procedure (following frontier post-training trajectory curation: SCoRe/CAFT steer extraction, PROVER/CSO contrastive pivots, SRFT/CLEANER pruning, AutoManual negative constraints, and SSPO evidence anchoring):
1. **MANDATORY FIRST CHECK — Reusable scripts, files, templates, or custom endpoints:** Before writing \`procedure.md\`, scan our entire chat above for ANY script (\`.py\`, \`.sh\`, \`.js\`), template/asset/file (\`.tex\`, \`.html\`, \`.json\`, \`.csv\`, rubric, style guide), or custom external MCP/API tool or self-hosted model endpoint we created or relied on.
   - **If ANY exist:** **STOP — do NOT output \`procedure.md\` yet.** List each file/script/endpoint and ask me to host any local script/file (GitHub, Gist, GitLab, or public Google Drive) or confirm the live \`https://\` MCP/API tool URL (\`https://host/mcp::action\`) or custom model endpoint (\`https://host/v1::model-id\`) and paste the link(s) here in chat. **Only after** I reply with the link(s) (or tell you to skip), output the final \`procedure.md\` wiring those exact URLs into \`- locator:\`, \`[tool][https://...]\`, or \`[model][https://...::model-id]\` (making sure any script reads \`json.load(sys.stdin)\` using \`step_<coord>\` / declared output keys and writes binary deliverables to \`/out/\`).
   - **If NONE exist:** Proceed immediately and output ONLY one fenced Markdown block containing \`procedure.md\` (no commentary, no YAML frontmatter).
2. **Important steers & critiques from me (SCoRe / CAFT):** Every time I interrupted, rejected an output, redirected your approach, or corrected a priority above marks a critical decision boundary. Extract both the **rule AND its rationale ("why")** into \`- prompt:\` if universal, or turn it into a \`[human][human:self]\` / \`[human][human:expert]\` checkpoint if it requires per-run taste or approval.
3. **Success after repeated trials — contrastive pivots (PROVER / CSO / Reflexion):** Whenever an approach failed 1+ times above before finally working, isolate the exact **diff between the last failed attempt and the winning attempt**. Encode that pivot explicitly (*"Do X instead of Y, because Y failed when Z"*) in \`- prompt:\` + add a deterministic \`- check:\` blocking the earlier failure mode.
4. **State-delta pruning, negative constraints & shortcut removal (SRFT / CLEANER / AutoManual):** Delete zero-delta turns from our chat (dead-end probes, syntax-error loops, apologies, retries) and strip lucky shortcuts or hardcoded/mocked values. Keep explicit \`DO NOT\` anti-patterns and applicability preconditions we discovered above.
5. **Evidence anchors, parameterization & concrete \`## Example\` (SSPO / Kimi Long2Short):** Never emit vague prompts ("analyze", "summarize") — name the exact upstream field, threshold, or source that must ground each step, and retain a final verification step when accuracy/citations/formatting matter. Parameterize chat-specific details into Step 1 \`- inputs:\` (marking non-required ones \`(optional)\`), and populate \`## Example\` with concrete, domain-authentic example values for **every \`[human]\` step** so Kell's sample run produces a realistic output preview.
</extraction_rules>

Extra notes (optional):
`;

export const STUDIO_TEMPLATES: StudioTemplate[] = [
  {
    id: "doc-brief",
    label: "Document Brief",
    tag: "Human + AI",
    draft: {
      goal: "Brief a document you attach",
      description: "Upload a PDF, Markdown, or text file and get a tight executive brief focused on what matters.",
      specializes: "Document Summarization",
      visibility: "public",
      pricing: "auto_paid",
      data_class: "standard",
      verify: "$.brief_md != ''",
      steps: [
        {
          kind: "human",
          title: "Attach the document and say what matters",
          description: "Attach a PDF, Markdown, or text file and say in one line what the brief should emphasize.",
          assignee: "buyer",
          inputs: [
            { key: "document", label: "The document", kind: "file", accept: ".pdf,.md,.txt", required: true },
            { key: "focus", label: "What should the brief emphasize?", kind: "text", required: true },
          ],
        },
        {
          kind: "automated",
          title: "Write the executive brief",
          prompt: "Read the attached document and write a concise 5-point executive brief emphasizing the buyer's focus. Cite exact facts from the document.",
          model: "auto",
          outputs: "brief_md",
          inputs: [],
        },
      ],
    },
  },
  {
    id: "mcp-research",
    label: "MCP Research Flow",
    tag: "MCP Tool + AI",
    draft: {
      goal: "Live web research brief with MCP search",
      description: "Query a live MCP search server (Exa, Parallel, or Monid) and synthesize a cited decision memo.",
      specializes: "Deep Research",
      visibility: "public",
      pricing: "auto_paid",
      data_class: "standard",
      verify: "$.memo_md != ''",
      steps: [
        {
          kind: "human",
          title: "Define the research question",
          description: "Enter the topic or question and any constraints (time range, competitors, or region).",
          assignee: "buyer",
          inputs: [
            { key: "question", label: "Research question", kind: "text", required: true },
          ],
        },
        {
          kind: "automated",
          title: "Search live sources via MCP",
          prompt: "Search for the most authoritative recent sources answering the research question.",
          locator: "exa/web_search_exa",
          outputs: "sources_json",
          inputs: [],
        },
        {
          kind: "automated",
          title: "Synthesize cited research brief",
          prompt: "Synthesize the MCP search results into a crisp, cited brief with key takeaways, trade-offs, and source URLs.",
          model: "auto",
          outputs: "memo_md",
          inputs: [],
        },
      ],
    },
  },
  {
    id: "multi-model",
    label: "Multi-Model + Tool",
    tag: "Pipeline",
    draft: {
      goal: "Multi-model technical decision memo",
      description: "Fetch live context from a tool, draft with a fast model, then critique and polish with a reasoning model.",
      specializes: "Technical Architecture Review",
      visibility: "public",
      pricing: "auto_paid",
      data_class: "standard",
      verify: "$.final_memo != ''",
      steps: [
        {
          kind: "human",
          title: "Describe the decision & constraints",
          description: "State the architectural decision, scale targets, and non-negotiable constraints.",
          assignee: "buyer",
          inputs: [
            { key: "decision", label: "Decision to evaluate", kind: "text", required: true },
          ],
        },
        {
          kind: "automated",
          title: "Draft initial options",
          prompt: "Propose 3 concrete architectural options with pros, cons, and operational costs for the buyer's decision.",
          model: "deepseek-v4.1-flash",
          context_group: "draft",
          outputs: "options_md",
          inputs: [],
        },
        {
          kind: "automated",
          title: "Critique and recommend",
          prompt: "Red-team the 3 options, surface hidden failure modes, and write a final recommendation memo.",
          model: "deepseek-v4-pro",
          context_group: "review",
          outputs: "final_memo",
          inputs: [],
        },
      ],
    },
  },
  {
    id: "skill-workflow",
    label: "PR Security Audit",
    tag: "GitHub MCP",
    draft: {
      goal: "PR security & architecture audit",
      description: "Inspect a repository PR via GitHub MCP, flag risks, and produce a verified checklist.",
      specializes: "Code Review",
      visibility: "public",
      pricing: "auto_paid",
      data_class: "strict_zdr",
      verify: "$.verified == true",
      steps: [
        {
          kind: "human",
          title: "Provide target repo or diff",
          description: "Paste the repository URL or attach the diff to audit.",
          assignee: "buyer",
          inputs: [
            { key: "target", label: "Repo URL or PR link", kind: "text", required: true },
          ],
        },
        {
          kind: "automated",
          title: "Inspect files with GitHub MCP",
          prompt: "Fetch the changed files and metadata for the target PR.",
          locator: "github/get_pull_request_files",
          outputs: "diff_context",
          inputs: [],
        },
        {
          kind: "automated",
          title: "Run security & invariant audit",
          prompt: "Audit the fetched diff for auth bypasses, injection vectors, and regressions. Emit a prioritized checklist.",
          model: "auto",
          outputs: "audit_md",
          check: "$.verified == true",
          inputs: [],
        },
      ],
    },
  },
];
