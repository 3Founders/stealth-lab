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

const KELL_WAY_LOCATOR_RE = /^(?:https?:\/\/(?:www\.)?kell\.org\.in)?\/way\/([0-9a-fA-F-]{36}|[A-Za-z0-9_-]+)\/?(?:[?#].*)?$|^db:\/\/procedures?\/([^/\s?#]+)/i;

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
    lines.push(`Needs: ${allNeeds.join(", ")}`);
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
    } else if (/^tool:(?:\/\/)?/i.test(locatorValue(step.locator).trim())) {
      const toolUri = locatorValue(step.locator).trim();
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
        for (const [li, ln] of prompt.split(/\r?\n/).entries()) {
          lines.push(li === 0 ? `   - prompt: ${ln}` : `     ${ln}`);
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
    const stepNeeds = (step.inputs || []).map(formatInputToken).filter(Boolean);
    if (stepNeeds.length > 0) {
      lines.push(`   - needs: ${stepNeeds.join(", ")}`);
    }
  });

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
  let current: StepIn | null = null;
  let activeField: "prompt" | "description" | null = null;

  const pushCurrent = () => {
    if (current) {
      steps.push(current);
      current = null;
      activeField = null;
    }
  };

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();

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
      if (/^needs:\s*/i.test(trimmed)) {
        topNeeds = parseInputList(trimmed.replace(/^needs:\s*/i, ""));
        continue;
      }
    }

    if (/^##\s+steps\b/i.test(trimmed)) {
      inSteps = true;
      continue;
    }

    if (/^##\s+/.test(trimmed)) {
      pushCurrent();
      inSteps = false;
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
            locator: targetTok,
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
          current.prompt = val;
          activeField = "prompt";
        } else if (key === "do" || key === "description") {
          current.description = val;
          activeField = "description";
        } else if (key === "locator") {
          current.locator = val;
          activeField = null;
        } else if (key === "network") {
          const net = parseNetwork(val);
          if (net) current.network = net;
          activeField = null;
        } else if (key === "sandbox") {
          const sb = parseSandbox(val);
          if (sb) current.sandbox = sb;
          activeField = null;
        } else if (key === "harness") {
          const h = val.trim().toLowerCase();
          if (h && h !== "none") current.harness = h;
          activeField = null;
        } else if (key === "group" || key === "context_group") {
          current.context_group = val;
          activeField = null;
        } else if (key === "sweep" || key === "each" || key === "for_each") {
          current.sweep = val;
          activeField = null;
        } else if (key === "check" || key === "assert") {
          current.check = val;
          activeField = null;
        } else if (key === "outputs") {
          current.outputs = val;
          activeField = null;
        } else if (key === "assignee") {
          current.assignee = val.toLowerCase() === "reviewer" ? "reviewer" : "buyer";
          activeField = null;
        } else if (key === "ttl") {
          current.ttl = val;
          activeField = null;
        } else if (key === "budget_pct") {
          const n = Number(val);
          if (!Number.isNaN(n) && n > 0) current.budget_pct = Math.min(100, Math.max(1, Math.round(n)));
          activeField = null;
        } else if (key === "needs" || key === "inputs") {
          // Ignore kernel JSONPath binding maps (`{ query: $.topic }`) so they are not turned into
          // bogus buyer intake form fields like `query_topic`.
          if (!(val.startsWith("{") && val.includes("$."))) {
            current.inputs = parseInputList(val);
          }
          activeField = null;
        } else {
          activeField = null;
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
    if (stepNeeds.length > 0) lines.push(`   - needs: ${stepNeeds.join(", ")}`);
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
 * Self-contained copy-paste prompt for any LLM (Gemini, Claude, ChatGPT, Cursor) that has
 * zero prior knowledge of Kell, `procedure.md`, or `goal.md`.
 */
export const KELL_WAY_AUTHOR_PROMPT = `You are a **Kell Procedure Author** writing a reusable, executable procedure ("Way") for **Kell**, a platform that runs multi-step human + AI + tool procedures from two plain Markdown files:
1. \`procedure.md\` — the step-by-step execution plan (human inputs, AI model steps, MCP/HTTPS tools, hosted scripts, and sub-procedures).
2. \`goal.md\` — the outcome definition and final verification checks.

=== 0. CONVERSION & HOSTING CHECKLIST (READ FIRST) ===
Assume this conversation (or the notes below) is a messy, multi-turn chat with backtracking, retries, scripts, and concrete examples. Convert it into the cleanest, most concise, yet exhaustive reusable procedure:
1. **Check for scripts & external tools FIRST:** Before writing \`procedure.md\`, verify whether this conversation produced or relies on any **reusable scripts** (\`.py\`, \`.sh\`, \`.js\`, etc.) that should be hosted publicly (GitHub, GitHub Gist, GitLab, or Google Drive) and linked via \`- locator:\`, OR any **external tools / MCP servers / APIs / custom model endpoints** that should be registered in Kell. If yes, ask the user first (see \`=== YOUR TASK ===\` below) before outputting the final files.
2. **Prune noise, keep every lesson:** Discard false starts, dead ends, apologies, and repetition — but convert *every* user correction, edge case, or mistake encountered in the chat into an explicit guardrail, negative rule, or \`- check:\` inside the step where it matters so it never recurs.
3. **Parameterize concrete values:** Strip instance-specific values from this chat (specific company names, URLs, uploaded filenames, dates, numbers) and turn them into clean reusable buyer inputs in Step 1's \`- needs:\` line. Mark non-required fields \`(optional)\`.
4. **Exhaustive yet maximally concise:** Capture every essential decision rule, schema, calculation, citation rule, and formatting constraint that made the final output succeed — compressed into crisp, imperative steps (typically 3–7 steps) with zero filler prose.
5. **Honest execution boundaries:** Put user inputs & sign-offs in \`[human]\`, live web/API/SaaS lookups in \`[tool]\`, deterministic code in hosted scripts (\`- locator:\`), reusable sub-Ways in \`[procedure]\`, and synthesis/formatting in \`[model]\`.

Follow this EXACT syntax so Kell's parser loads both files cleanly with zero errors.

=== 1. \`procedure.md\` SYNTAX ===
Top header (before \`## Steps\`):
- Line 1: \`# <Clear, specific goal title>\`
- Line 2: 1-2 sentence plain-English description of what this Way produces and who it is for.
- Optional metadata lines (one per line, exact keys):
  - \`Specializes: <Broader parent goal name, e.g. Deep Research>\`
  - \`Visibility: public\` (or \`unlisted\` | \`private\`)
  - \`Pricing: auto_paid\` (or \`free\`)
  - \`Data-Class: standard\` (or \`strict_zdr\` for sensitive/private data)
  - \`Needs: <comma-separated summary of inputs the user must provide>\`

Then add \`## Steps\` followed by a numbered list (\`1.\`, \`2.\`, \`3.\`, ...). Every step heading uses 3 square-bracket tags:
\`N. [Step Title][kind][target]\`

Allowed step kinds & their exact indented \`- key: value\` properties (indent by 3 spaces):

A) Human intake or checkpoint step:
   \`1. [Attach document and focus][human][human:self]\`
   (Use \`human:self\` when the person running the Way answers it, or \`human:expert\` when a specialist reviewer checks it.)
   - \`- assignee: buyer\` (for \`human:self\`) or \`- assignee: reviewer\` (for \`human:expert\`)
   - \`- do: <exact instruction for the person>\`
   - \`- needs: <Label>, <File label> (file:.pdf,.md,.txt,.csv), <Screenshot> (image, optional), <Optional note> (optional)\`
     * Wrap file inputs in \`(file:.ext1,.ext2)\` (supported document/code formats: \`.pdf,.md,.txt,.csv,.json,.py,.ts,.js\` — do NOT ask for \`.zip\` or \`.tar.gz\` archives, and NEVER combine a file input and a URL in the same \`needs:\` item; make them two separate items).
     * Wrap image inputs in \`(image)\` (accepts \`.png,.jpg,.jpeg,.webp,.gif\`) or \`(file:.png,.jpg,.jpeg,.webp,.gif)\` — Kell automatically sends uploaded images to vision-capable \`[model]\` steps as multimodal inputs.
     * Add \`optional\` inside the same parentheses if not required.
   - Optional: \`- ttl: 24h\`, \`- outputs: <snake_case_name>\`, \`- check: <boolean expression>\`
   - STRICT RULE: NEVER put \`- prompt:\` on a \`human\` step.

B) AI model step:
   \`2. [Synthesize executive brief][model][auto]\`
   (Use \`auto\` for automatic model routing, or a specific model id if requested.)
   - \`- prompt: <detailed instruction referencing prior inputs/outputs>\`
   - IMPORTANT RUNTIME RULE: \`[model]\` steps have NO direct internet, shell, or git-clone access. If the workflow needs to fetch a GitHub repository, web page, or external API, you MUST add a \`[tool]\` step (e.g. GitHub MCP / Exa MCP / Parallel MCP) BEFORE the \`[model]\` step to fetch that data first.
   - RICH OUTPUTS: Kell renders Markdown (\`*_md\`), self-contained interactive HTML reports/decks (\`*_html\`), JSON (\`*_json\`), and CSV (\`*_csv\`) natively in its Canvas. Prefer **one clear output field per step** so \`- check:\` matches reliably. For long multi-chapter LaTeX or HTML deliverables (e.g. 6+ topics), split synthesis into parallel chunked steps (\`8a.\` / \`8b.\`, \`9a.\` / \`9b.\`) and stitch/compile them in a final step so no single turn truncates mid-document.
   - Optional: \`- locator: <public URL or public .py/.sh/.js script URL>\`
   - Optional, script steps only: \`- network: github | public_only\` (default is no network at all; \`github\` reaches only github.com / api.github.com / raw.githubusercontent.com / codeload.github.com; \`public_only\` is the public internet and is refused for strict zero-retention data) and \`- sandbox: agent37 | modal | e2b | daytona\`. To read a GitHub repo you usually need neither: add a \`[tool]\` step with Kell's built-in GitHub Fetch tool (\`fetch_github_repo\`) or the GitHub MCP tool BEFORE the \`[model]\` step.
   - Optional: \`- group: <context group name, e.g. draft or review>\`
   - Optional: \`- outputs: <single snake_case field name, e.g. report_html or brief_md>\`
   - Optional: \`- check: <assertion on outputs using $.field_name, e.g. $.brief_md != ''>\`
   - STRICT RULE: NEVER put \`- do:\` on a \`model\` step.

C) MCP or HTTPS tool step:
   \`3. [Search live web sources][tool][tool:ai.exa/exa/web_search_exa]\`
   - STRICT TOOL HANDLE RULE: **NEVER invent unverified placeholder handles** like \`tool:youtube/get_video_details\` — Kell's reviewer immediately rejects any tool name not present in Kell's live catalog or Tool Registry!
   - Use ONLY:
     * Zero-key built-in Kell tools: \`tool:web/web_search\` (public web search), \`tool:web/web_fetch\` (public page fetch to clean Markdown), \`tool:github/fetch_github_repo\`, OR
     * Verified catalog tools (e.g. \`tool:ai.exa/exa/web_search_exa\`, \`tool:ai.exa/exa/web_fetch_exa\`), OR
     * A \`tool:<registration>/<tool_name>\` handle the user gives you after registering their MCP/OpenAPI/REST server in Studio (**Probe & Register**) or \`/account/tools\`.
   - If the workflow needs a third-party service that is NOT registered yet (e.g., YouTube, Notion, Jira, Explee), ask the user to register it first (see \`=== YOUR TASK ===\`) or make it a \`[human]\` step instead of inventing a fake \`tool:\` handle.
   - REQUIRED: \`- prompt: <1–2 concrete sentences saying exactly what to query/pass to the tool and what fields/citations to return>\` (NEVER leave a tool step with only a URL/locator and no \`- prompt:\`, or the reviewer will reject it.)
   - Optional: \`- outputs: <snake_case field name>\`
   - Optional: \`- check: <assertion>\`
   - CUSTOM / THIRD-PARTY TOOL RULES:
     * NEVER put raw API keys, Bearer tokens, cookies, or raw HTTP headers inside \`procedure.md\`. Credentials are stored encrypted in Kell's Tool Registry (\`/account/tools\` or inline **Probe & Register** in \`/studio\`), bound strictly to the tool's \`destination_host\`.
     * Choose the right tool pattern based on what the third-party service offers:
       1. **Remote MCP or OpenAPI JSON/YAML (e.g. Exa, Hugging Face, Parallel, GitHub MCP, Composio, Zapier/n8n MCP):** Use a \`[tool]\` step with \`tool:<service>/<action>\`. In \`/studio\`, the author registers the \`https://...\` URL inline via **Probe & Register** (and can optionally attach a same-domain \`auth_url\` for \`byo_only\` buyer keys or seal their own key + \`per_call\` pricing + daily caps).
       2. **Slow / Async Render Tools (e.g. Explee video renders, long PDF/media jobs):** Still write a normal \`[tool]\` step — the tool registration's \`execution_mode: async_poll | async_webhook\` handles \`202 Accepted\` parking and ingests the finished \`.mp4\`/\`.pdf\` artifact automatically.
       3. **Web-UI-Only SaaS (no public API, MCP, or webhook):** Do NOT invent a fake \`tool:\` handle. Make it a \`[human][human:self]\` (or \`[human][human:expert]\`) step with \`- do:\` explaining what to do in the external app and attaching the resulting file, unless the author wraps it via n8n/Zapier/Composio.
     * NEVER write \`- needs: { query: $.topic }\` on a \`[tool]\` step — \`- needs:\` is strictly for buyer form inputs on \`[human]\` steps.

D) Reusable sub-Way (child workflow) step:
   \`4. [Run sub-workflow][goal][goal:<slug>]\`
   - Optional: \`- budget_pct: 30\`, \`- outputs: <field>\`
   To run another **published Way** as a nested room, use its Kell URL:
   \`5. [Run the approved Way][procedure][https://kell.org.in/way/<way_id>]\`
   - The child room gets the inputs this step forwards and returns its outputs to this run.
   - Never point a Way at itself; the reviewer refuses a self-cycle.

E) Parallel branches, Sweeps (fan-out), & Structural Checks:
   - **Parallel branches:** Number concurrent sibling steps with the same integer + letter suffix (\`2a.\`, \`2b.\`, \`2c.\`). They run in parallel once \`1.\` finishes, and \`3.\` automatically waits for ALL of \`2a\`, \`2b\`, \`2c\` to complete before starting.
   - **Sweeps (dynamic fan-out over a list):** Attach \`- sweep: $.step_2\` (or any JSON array / newline-list field) to a \`[tool]\` or \`[model]\` step. Kell automatically decomposes it into up to 25 bounded-parallel child calls (substituting \`{{item}}\` in prompts/arguments) and aggregates all results into \`$.items\` / \`$.body\` / \`$.text\`.
   - **Structural checks:** Outputs ending in \`_json\` or \`_csv\` are automatically verified as valid JSON/CSV (plain-text model refusals fail immediately). You can also write \`- check: is_json($.out_json) and not_refusal($.out_json)\` or \`- check: is_csv($.table_csv)\`.
   - **Images & scanned PDFs:** Declare \`(image)\` or \`(file:.pdf,.png,.jpg)\` in \`- needs:\`. Scanned / image-only PDFs are automatically rasterized to PNG pages and attached to downstream vision \`[model]\` steps.

   - Optional: \`## Example\` section at the bottom of \`procedure.md\` with 1 concrete, anonymized \`- <Input label>: <realistic sample value>\` per Step 1 input so Kell's sample runner can produce a sharp preview output for buyers.

=== 2. \`goal.md\` SYNTAX ===
- \`# <Exact same goal title as procedure.md>\`
- Optional: \`Specializes: <Same parent goal>\`
- Blank line + 1-2 sentence description of the finished deliverable.
- \`## Verify\` followed by numbered checks:
  \`1. [Verify final deliverable][model][auto]\`
  \`   - check: $.verified == true\`

=== COMPLETE MINI-EXAMPLE ===
\`\`\`markdown
# Live Competitive Research Brief
Gather recent web sources on a product space and write a cited 1-page competitive memo.
Specializes: Deep Research
Visibility: public
Pricing: auto_paid
Needs: Topic, Competitor list (optional)

## Steps
1. [Define the topic][human][human:self]
   - assignee: buyer
   - do: Enter the market or product space to research and any must-include competitors.
   - needs: Topic, Competitor list (optional)
2. [Search recent sources][tool][tool:ai.exa/exa/web_search_exa]
   - prompt: Find recent product launches, pricing pages, and user reviews for the topic.
   - outputs: sources_json
3. [Write cited competitive brief][model][auto]
   - prompt: Using the buyer's topic and sources_json, write a concise 5-section competitive brief with citations and a comparison table.
   - group: synthesis
   - outputs: brief_md
   - check: $.brief_md != ''
\`\`\`

\`\`\`markdown
# Live Competitive Research Brief
Specializes: Deep Research

A cited 1-page competitive memo covering positioning, pricing, and key differentiators.

## Verify
1. [Verify brief is non-empty and cited][model][auto]
   - check: $.brief_md != ''
\`\`\`

=== LIVE CATALOGS (IF YOU HAVE WEB/FETCH ACCESS) ===
- Tool catalog (20,000+ live MCP tools): https://mcp.kell.org.in/v1/tools/catalog?q=<query>
- Model catalog (Kell \`auto\` + curated models): https://mcp.kell.org.in/v1/models/catalog?q=<query>
- Syntax index: https://kell.org.in/llms.txt

=== YOUR TASK ===
FIRST, audit our conversation above (and any notes below) to verify whether it uses or produced ANY:
1. **Reusable scripts** (\`.py\`, \`.sh\`, or \`.js\`) that should be hosted (GitHub, GitHub Gist, GitLab, or public Google Drive) and linked via \`- locator:\`, OR
2. **External tools / MCP servers / custom APIs / custom model endpoints** that need to be registered in Kell (\`/account/tools\`, \`/account/models\`, or inline **Probe & Register** in \`/studio\`).

- **If YES (scripts and/or external tools need hosting or registration):** DO NOT output \`procedure.md\` yet. List each script and/or external tool you found and ask me ONE short question:
  *"I found these script(s) / tool(s) in our chat: <list them>. Would you like to host the script(s) (GitHub, Gist, GitLab, or public Google Drive) and/or provide registered Kell \`tool:<id>/<name>\` or endpoint URLs so Kell runs them deterministically?"*
  - If I reply **YES**, give concise 2-line instructions:
    1. **Scripts:** upload publicly to GitHub / Gist / GitLab or Google Drive ("Anyone with the link") and paste the link(s) — Kell automatically resolves GitHub blob, Gist, GitLab blob, and Google Drive share links to raw code.
    2. **Tools / Custom Endpoints:** register the MCP/OpenAPI/REST URL in Kell (\`/studio\` **Probe & Register** or \`/account/tools\`) and paste the \`tool:<registration_id>/<tool_name>\` handle (or HTTPS URL).
    Once I reply with the links/handles, output ONLY the two fenced Markdown code blocks (\`procedure.md\` with those exact \`- locator:\` / \`tool:\` entries, then \`goal.md\`).
  - If I reply **NO**, immediately output ONLY the two fenced Markdown code blocks (\`procedure.md\` using \`[model]\` / \`[human]\` steps and only verified catalog tools like \`tool:ai.exa/exa/web_search_exa\` — NEVER invent unregistered \`tool:\` handles — then \`goal.md\`).
- **If NO scripts or external tools need hosting/registration:** Immediately convert our conversation above (and any extra notes below) into ONLY two fenced Markdown code blocks: first \`procedure.md\`, then \`goal.md\`. Do not invent extra top-level sections, commentary, or YAML frontmatter. Ask no other follow-up questions — make sensible defaults where details are omitted.

Extra context / procedure notes (optional if converting the conversation above):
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
