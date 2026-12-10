import type { StepIn, StepInput } from "@/lib/submissions-api";

export type WayVisibility = "public" | "unlisted" | "private";
export type WayPricingMode = "free" | "auto_paid";
export type WayDataClass = "standard" | "strict_zdr";

export interface WayDraft {
  goal: string;
  description: string;
  specializes?: string;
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
    const fileMatch = meta.match(/file(?::([^,]+))?/);
    const isFile = Boolean(fileMatch);
    const optional = meta.includes("optional");
    out.push({
      key: slugify(label) || `input_${out.length + 1}`,
      label,
      kind: isFile ? "file" : "text",
      ...(fileMatch?.[1] ? { accept: fileMatch[1].trim() } : {}),
      required: !optional,
    });
  }
  return out;
}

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
    const heading = (step.title || "").trim() || `Step ${n}`;
    if (step.kind === "human") {
      const target = step.assignee === "reviewer" ? "human:expert" : "human:self";
      lines.push(`${n}. [${heading}][human][${target}]`);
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
      const subTarget = step.sub_goal.trim().startsWith("goal:") || step.sub_goal.trim().startsWith("procedure:")
        ? step.sub_goal.trim()
        : `goal:${step.sub_goal.trim()}`;
      lines.push(`${n}. [${heading}][goal][${subTarget}]`);
      if (typeof step.budget_pct === "number" && step.budget_pct > 0) {
        lines.push(`   - budget_pct: ${step.budget_pct}`);
      }
      if (step.prompt?.trim()) {
        lines.push(`   - prompt: ${step.prompt.trim()}`);
      }
    } else {
      const modelTarget = (step.model || "").trim() || "auto";
      lines.push(`${n}. [${heading}][model][${modelTarget}]`);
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

    // Numbered step: `1. [Title][kind][target]` or `1. Plain title`
    const stepMatch = rawLine.match(/^\s*\d+\.\s+(.*)$/);
    if (stepMatch) {
      inSteps = true;
      pushCurrent();
      const rest = stepMatch[1].trim();
      const bracketMatch = rest.match(/^\[([^\]]*)\](?:\[([^\]]*)\])?(?:\[([^\]]*)\])?(.*)$/);
      if (bracketMatch) {
        const rawTitle = bracketMatch[1].trim();
        const kindTok = (bracketMatch[2] || "").trim().toLowerCase();
        const targetTok = (bracketMatch[3] || "").trim();
        const isHuman = kindTok === "human" || /^human:/i.test(targetTok);
        const isSubGoal = kindTok === "goal" || /^goal:|^procedure:/i.test(targetTok);
        const title = /^Step\s+\d+$/i.test(rawTitle) ? "" : rawTitle;
        if (isHuman) {
          current = {
            kind: "human",
            title,
            description: "",
            assignee: /expert|reviewer/i.test(targetTok) ? "reviewer" : "buyer",
            inputs: [],
          };
        } else if (isSubGoal) {
          current = {
            kind: "automated",
            title,
            prompt: "",
            sub_goal: targetTok,
            inputs: [],
          };
        } else {
          current = {
            kind: "automated",
            title,
            prompt: "",
            locator: "",
            model: targetTok || "auto",
            inputs: [],
          };
        }
      } else {
        const title = /^Step\s+\d+$/i.test(rest) ? "" : rest;
        current = { kind: "automated", title, prompt: "", locator: "", model: "auto", inputs: [] };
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
        } else if (key === "group" || key === "context_group") {
          current.context_group = val;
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
          current.inputs = parseInputList(val);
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
