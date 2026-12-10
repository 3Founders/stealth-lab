import type { StepIn, StepInput } from "@/lib/submissions-api";

export interface WayDraft {
  goal: string;
  description: string;
  steps: StepIn[];
}

export const INITIAL_STUDIO_DRAFT: WayDraft = {
  goal: "",
  description: "",
  steps: [
    { kind: "human", title: "", description: "", inputs: [] },
    { kind: "automated", title: "", prompt: "", locator: "", inputs: [] },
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
  return inp.kind === "file" ? `${label} (file)` : label;
}

function parseInputList(raw: string): StepInput[] {
  const out: StepInput[] = [];
  for (const part of raw.split(",")) {
    const trimmed = part.trim();
    if (!trimmed) continue;
    const isFile = /\(file\)\s*$/i.test(trimmed);
    const label = trimmed.replace(/\s*\((file|text|answer)\)\s*$/i, "").trim();
    if (!label) continue;
    out.push({
      key: slugify(label) || `input_${out.length + 1}`,
      label,
      kind: isFile ? "file" : "text",
      required: true,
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
      lines.push(`${n}. [${heading}][human][human:self]`);
      const desc = (step.description || "").trim();
      if (desc) {
        for (const [li, ln] of desc.split(/\r?\n/).entries()) {
          lines.push(li === 0 ? `   - do: ${ln}` : `     ${ln}`);
        }
      }
    } else {
      lines.push(`${n}. [${heading}][model][auto]`);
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
  if (draft.description.trim()) {
    lines.push("", draft.description.trim());
  }
  lines.push("", "## Verify", "1. [Verify final outcome][model][auto]", "   - check: $.verified == true");
  return lines.join("\n") + "\n";
}

/**
 * Parse `procedure.md` back into a `WayDraft` so edits in the Markdown pane
 * immediately reflect in the Guided Form (StackEdit-style live sync).
 */
export function parseProcedureMd(md: string): WayDraft {
  const lines = md.replace(/\r\n/g, "\n").split("\n");
  let goal = "";
  const descLines: string[] = [];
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

    if (/^goal:\s*/i.test(trimmed) && !inSteps) {
      goal = trimmed.replace(/^goal:\s*/i, "").trim();
      continue;
    }

    if (/^needs:\s*/i.test(trimmed) && !inSteps) {
      topNeeds = parseInputList(trimmed.replace(/^needs:\s*/i, ""));
      continue;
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
        const title = /^Step\s+\d+$/i.test(rawTitle) ? "" : rawTitle;
        current = isHuman
          ? { kind: "human", title, description: "", inputs: [] }
          : { kind: "automated", title, prompt: "", locator: "", inputs: [] };
      } else {
        const title = /^Step\s+\d+$/i.test(rest) ? "" : rest;
        current = { kind: "automated", title, prompt: "", locator: "", inputs: [] };
      }
      continue;
    }

    if (current) {
      const propMatch = rawLine.match(/^\s+-\s*([a-zA-Z_]+)\s*:\s*(.*)$/);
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
        } else if (key === "needs" || key === "inputs") {
          current.inputs = parseInputList(val);
          activeField = null;
        } else {
          activeField = null;
        }
        continue;
      }

      // Multi-line continuation of prompt / do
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

  // Attach top-level `Needs:` to step 1 if no step declared its own `needs:`
  if (topNeeds.length > 0 && steps.length > 0 && !steps.some((s) => (s.inputs || []).length > 0)) {
    steps[0] = { ...steps[0], inputs: topNeeds };
  }

  return {
    goal,
    description: descLines.join("\n"),
    steps: steps.length > 0 ? steps : [{ kind: "automated", title: "", prompt: "", locator: "", inputs: [] }],
  };
}

/**
 * Parse `goal.md` into the existing `WayDraft` (updating goal title and description
 * while preserving the procedure's steps).
 */
export function parseGoalMd(md: string, current: WayDraft): WayDraft {
  const lines = md.replace(/\r\n/g, "\n").split("\n");
  let goal = current.goal;
  const descLines: string[] = [];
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
    if (/^##\s+/.test(trimmed)) {
      inVerify = true;
      continue;
    }
    if (!inVerify && trimmed) {
      descLines.push(trimmed);
    }
  }

  return {
    ...current,
    goal,
    description: descLines.join("\n"),
  };
}
