/**
 * Goal submission on the hosted server (backend/app/mcp_server/submission_routes.py, docs/goal_submission.md): a person gives a goal and
 * the steps to reach it, each done by a person or automated (a prompt, a link to a website / file / script, a tool). Every step is
 * reviewed by kell's AI reviewer; a rejected step comes back with the reason and is fixed on its own; an approved Way can be run here.
 * Calls carry the website-session token as a Bearer, to the hosted MCP origin only, no cookies.
 */
import { MCP_ORIGIN } from "@/lib/connector";
import { formatInrPaise } from "@/lib/money";

export type StepKind = "human" | "automated";
export type LocatorType = "url" | "file" | "script" | "tool" | "procedure" | "goal" | "agent";
/**
 * A value the person running this step must supply before the run can start (db/226, `goal_submission_steps.inputs`).
 * The step's own words stay frozen; these are what the run fills in. `key` is what a run is keyed by ("2.topic"), so it
 * is letters, digits, dot, dash or underscore only — the same rule the server enforces.
 */
export interface StepInput { key: string; label?: string; required?: boolean; help?: string; kind?: "text" | "file"; accept?: string; example?: string }
export interface StepIn {
  kind: StepKind;
  title?: string;
  description?: string;
  prompt?: string;
  locator?: string | { type: LocatorType; value: string };
  inputs?: StepInput[];
  /** Example buyer/reviewer reply for this human step, used to drive accurate sample runs. */
  example_response?: string;
  /** Optional parallel/hierarchical step coordinate (e.g. "2a", "2b", "2a.1") for concurrent branches. */
  coord?: string;
  /** Optional declarative fan-out sweep expression (e.g. "$.queries" or "$.step_2") that decomposes this step into parallel child calls. */
  sweep?: string;
  /** Optional exhaustive Studio/kernel authoring fields (serialized to procedure.md; stripped by cleanStep for legacy /submissions). */
  model?: string;
  /** Optional headless agent harness (`none` | `auto` | `pi` | `opencode` | `dsh` | `kell-loop` | `claude-code` | `codex` | `openhands`). */
  harness?: string;
  context_group?: string;
  check?: string;
  outputs?: string;
  /** Explicit `{ child_key: "$.parent_path" | "\"literal\"" }` bindings on `[procedure]` / `[goal]` steps. */
  input_bindings?: Record<string, string>;
  assignee?: "buyer" | "reviewer";
  ttl?: string;
  sub_goal?: string;
  budget_pct?: number;
  /** Egress for a script step (procedure.md `- network:`); omitted means deny-all. */
  network?: "deny-all" | "github" | "public_only";
  /** Which sandbox runs a script step (procedure.md `- sandbox:`); omitted means the deployment's default. */
  sandbox?: "agent37" | "modal" | "e2b" | "daytona";
  /** Reviewer feedback carried into Guided Edit/Fork view (stripped by cleanStep before submit). */
  review_status?: "reviewing" | "ai_approved" | "approved" | "rejected";
  review_reason?: string;
}
export interface SubmissionIn { goal: string; description?: string; steps: StepIn[]; specializes?: string; forked_from_id?: string; raw_markdown?: string }

export interface StepMatch {
  submission_id: string;
  procedure_row_id: string;
  creator_user_id?: string;
  title: string;
  confidence: "exact" | "strong" | "possible";
  score: number;
  rerank_score?: number;
  match_reason: string;
  pass_rate: number;
  verified_runs: number;
  wilson_score: number;
  price_paise: number | null;
  p50_latency_ms?: number | null;
  position?: number;
  exploration_slot?: boolean;
  input_types: string[];
  output_types: string[];
  input_keys: string[];
  output_keys: string[];
  input_bindings: Record<string, string>;
  output_bindings: Record<string, string>;
  way_url: string;
  pinned_way_url: string;
}

export interface MatchStepsResponse {
  whole_way_match: StepMatch | null;
  step_matches: Record<string, StepMatch[]>;
}

export interface Preview { goal: string; mode: string; mode_label: string; message: string; steps: StepIn[] }

/** The three rewrites a Way can be asked for before it is submitted (app/submissions/refine.py). */
export type RefineMode = "improve" | "specialize" | "abstract";

/** A rewrite of the WHOLE draft: the goal, its description and every step. Nothing is stored until it is submitted. */
export interface RefineResult {
  goal: string; description: string; mode: RefineMode; mode_label: string; mode_note: string; steps: StepIn[]; model?: string;
}
export interface Step {
  order: number; coord?: string | null; sweep?: string | null; model?: string | null; harness?: string | null; check?: string | null;
  input_bindings?: Record<string, string> | null;
  kind: StepKind; title: string; description: string; prompt: string;
  locator: { type: LocatorType; value: string } | null; status: "reviewing" | "ai_approved" | "approved" | "rejected";
  reason: string; reviewer: string | null; revision: number;
  goal_match?: { decision?: string; goal?: string | null } | null;
}
/** A Way kell found for a rejected step. Searched when the panel asks, never stored (review.suggest_for_submission). */
export interface Suggestion { name: string; goal: string; way_id?: string; why?: string; steps?: string[] }
export interface Submission { 
  id: string; goal_name: string; description: string; mode: string; mode_label: string;
  status: "reviewing" | "needs_changes" | "ai_approved" | "approved" | "withdrawn"; parent_procedure_id: string | null;
  steps: Step[]; created_at?: string; message?: string; pricing?: Pricing;
}
/** What the author sees about the price: derived from measured cost, never typed (marketplace_pricing_and_quality D3). */
export interface Pricing { state: "not_approved" | "pricing" | "priced" | "free"; price_paise: number | null; measured_runs: number }
export interface SubmissionRow {
  id: string;
  goal_name: string;
  description?: string;
  mode: string;
  status: Submission["status"];
  created_at: string;
  steps: number;
  rejected: number;
  pricing?: Pricing;
  thumb_url?: string | null;
  thumb_source?: string | null;
  hidden_at?: string | null;
}
export interface Run {
  id: string; status: "running" | "waiting_human" | "waiting_session" | "done" | "failed" | "cancelled"; next_step: number;
  steps?: number; error: string | null; mode?: "session" | "headless";
  waiting_on: { kind: "step" | "signin"; order: number; title: string; description?: string; link?: string } | null;
  outputs: { order: number; title: string; actor: "human" | "ai"; output: string }[];
}

/** kell's rewrite of a submission's steps from one sentence (POST /v1/goals/submissions/{id}/rewrite). A proposal: nothing is
 *  stored until the person sends the changed steps with fixSteps. `changed` names the steps that differ from what is stored. */
export interface Rewrite { steps: (StepIn & { order: number })[]; changed: number[]; note: string; model?: string }

/** One of the person's runs, wherever it was started (the website, the desktop, a chat): GET /v1/goals/runs. */
export interface RunRow {
  run_id: string; status: Run["status"]; mode: "session" | "headless"; way_id: string; way_name: string; input: string;
  step: number; of: number; step_title: string; started_at: string | null; updated_at: string | null;
}

export const STATUS_LABEL: Record<Submission["status"] | Step["status"], string> = {
  reviewing: "Being reviewed", needs_changes: "Needs changes", ai_approved: "AI approved", approved: "Approved", withdrawn: "Withdrawn",
  rejected: "Rejected",
};
export const runnable = (s: Pick<Submission, "status">) => s.status === "ai_approved" || s.status === "approved";

/** The author-facing price line. Empty until the Way is approved; "Pricing..." while it is being measured. */
export const pricingLabel = (p?: Pricing): string => {
  if (!p || p.state === "not_approved") return "";
  if (p.state === "pricing") {
    return p.measured_runs > 0 ? `Pricing... (${p.measured_runs} run${p.measured_runs === 1 ? "" : "s"} measured)` : "Pricing...";
  }
  if (p.state === "free") return "Free";
  return formatInrPaise(p.price_paise ?? 0, { zeroLabel: "Free" }) ?? "Free";
};

export class SubmissionsApiError extends Error {
  constructor(message: string, readonly status?: number) { super(message); this.name = "SubmissionsApiError"; }
}

export interface SubmissionsDeps { token(): Promise<string | null>; origin?: string; fetchImpl?: typeof fetch }

/** A step as the form holds it, cleaned for the server: empty fields are left out, a locator is sent as typed (the server classifies it). */
const INPUT_KEY = /^[a-zA-Z0-9_.-]{1,64}$/;
/** A key from a label: the server's own rule for a key is letters, digits, dot, dash, underscore. */
function slug(text: string): string {
  return text.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 64);
}

export function cleanInputs(list: StepInput[] | undefined): StepInput[] | undefined {
  const out: StepInput[] = [];
  const seen = new Set<string>();
  for (const raw of list || []) {
    const key = (raw.key || "").trim();
    const label = (raw.label || "").trim();
    if (!key && !label) continue;                                  // a row the person added and left blank
    // The key is what a run is looked up by, so it is generated from the label when the author leaves it out: asking
    // someone to name the same thing twice is friction, and an empty key would be refused by the server anyway.
    const id = key || slug(label);
    if (!id || !INPUT_KEY.test(id) || seen.has(id)) continue;
    seen.add(id);
    const one: StepInput = { key: id };
    if (label) one.label = label;
    // Files as well as answers (owner, 2026-12-01): a file input is answered with an upload, and its bytes reach the
    // workspace under the name the person uploaded it as.
    if (raw.kind === "file") {
      one.kind = "file";
      const accept = (raw.accept || "").trim();
      if (accept) one.accept = accept;
    }
    if (raw.required === false) one.required = false;
    const help = (raw.help || "").trim();
    if (help) one.help = help;
    const example = (raw.example || "").trim();
    if (example) one.example = example;
    out.push(one);
  }
  return out.length ? out : undefined;
}

export function cleanStep(s: StepIn): StepIn {
  const out: StepIn = { kind: s.kind };
  for (const k of ["title", "description", "prompt", "coord", "sweep", "model", "harness", "check", "outputs"] as const) { const v = (s[k] || "").trim(); if (v) out[k] = v; }
  if (s.kind === "automated") {
    const loc = typeof s.locator === "string" ? s.locator.trim() : s.locator?.value.trim() ? s.locator : undefined;
    if (loc) out.locator = typeof loc === "string" ? loc : { type: loc.type, value: loc.value.trim() };
    if (s.input_bindings && Object.keys(s.input_bindings).length) {
      const cleanBindings: Record<string, string> = {};
      for (const [bk, bv] of Object.entries(s.input_bindings)) {
        const k = bk.trim();
        const v = String(bv ?? "").trim();
        if (k && v) cleanBindings[k] = v;
      }
      if (Object.keys(cleanBindings).length) out.input_bindings = cleanBindings;
    }
  } else {
    delete out.prompt;
  }
  // Inputs are declared for either kind: a person can be asked for a value the same way a step is. They are NOT part of
  // the reviewed step (the reviewer judges what the step does), so the server stores them separately, after the
  // submission exists -- see saveInputs below.
  const inputs = cleanInputs(s.inputs);
  if (inputs) out.inputs = inputs;
  return out;
}

export function submissionsApi(deps: SubmissionsDeps) {
  const base = (deps.origin ?? MCP_ORIGIN).replace(/\/+$/, "");
  const doFetch = deps.fetchImpl ?? fetch;
  async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
    const token = await deps.token();
    if (!token) throw new SubmissionsApiError("Sign in to submit a Way.", 401);
    let res: Response;
    try {
      res = await doFetch(`${base}/v1/goals${path}`, {
        method, cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer",
        headers: { authorization: `Bearer ${token}`, ...(body !== undefined ? { "content-type": "application/json" } : {}) },
        ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
      });
    } catch { throw new SubmissionsApiError("Couldn't reach the keळ server."); }
    let json: unknown = null;
    try { json = await res.json(); } catch { /* no body */ }
    if (!res.ok) {
      const msg = (json as { error?: unknown } | null)?.error;
      throw new SubmissionsApiError(typeof msg === "string" && msg ? msg : `The server answered ${res.status}.`, res.status);
    }
    return json as T;
  }
  const body = (s: SubmissionIn) => ({
    goal: s.goal.trim(), description: (s.description || "").trim(), steps: s.steps.map(cleanStep),
    ...(s.specializes?.trim() ? { specializes: s.specializes.trim() } : {}),
    ...(s.forked_from_id?.trim() ? { forked_from_id: s.forked_from_id.trim() } : {}),
    ...(s.raw_markdown?.trim() ? { raw_markdown: s.raw_markdown } : {}),
  });
  return {
    preview: (s: SubmissionIn) => call<Preview>("POST", "/submissions/preview", body(s)),
    // Improve / specialize / abstract: one model call that stores nothing; the person submits the result themselves.
    refine: (s: SubmissionIn, mode: RefineMode, instruction?: string) =>
      call<RefineResult>("POST", "/submissions/refine", { ...body(s), mode, instruction: (instruction || "").trim() }),
    matchSteps: (s: { title: string; description?: string; steps: StepIn[]; exclude_submission_id?: string }) =>
      call<MatchStepsResponse>("POST", "/submissions/match-steps", {
        title: s.title,
        description: s.description || "",
        steps: s.steps.map((st, idx) => ({
          coord: st.coord || String(idx + 1),
          kind: st.kind,
          title: st.title,
          prompt: st.prompt || "",
          description: st.description || "",
          locator: typeof st.locator === "string" ? st.locator : st.locator?.value || "",
          inputs: st.inputs || [],
          outputs: st.outputs || [],
        })),
        ...(s.exclude_submission_id ? { exclude_submission_id: s.exclude_submission_id } : {}),
      }),
    recordReuseEvent: (ev: {
      event_kind: "shown" | "reused" | "dismissed";
      recommended_id: string;
      creator_user_id?: string;
      reason_tag?: string;
      position?: number;
      exploration_slot?: boolean;
    }) => call<{ ok: boolean }>("POST", "/submissions/reuse-events", ev),
    submit: (s: SubmissionIn) => call<Submission>("POST", "/submissions", body(s)),
    list: () => call<{ submissions: SubmissionRow[] }>("GET", "/submissions").then((r) => r.submissions),
    get: (id: string) => call<Submission>("GET", `/submissions/${encodeURIComponent(id)}`),
    fix: (id: string, order: number, step: StepIn) => call<Submission>("POST", `/submissions/${encodeURIComponent(id)}/steps/${order}`, cleanStep(step)),
    // "Ask kell to fix it", the canvas's Change it for a submission: a proposal first, then the changed steps, reviewed together.
    rewrite: (id: string, instruction: string) =>
      call<Rewrite>("POST", `/submissions/${encodeURIComponent(id)}/rewrite`, { instruction }),
    fixSteps: (id: string, steps: (StepIn & { order: number })[]) =>
      call<Submission>("POST", `/submissions/${encodeURIComponent(id)}/steps`, { steps: steps.map((s) => ({ order: s.order, ...cleanStep(s) })) }),
    removeStep: (id: string, order: number) => call<Submission>("DELETE", `/submissions/${encodeURIComponent(id)}/steps/${order}`),
    // The inputs a step asks the person running it for (db/226). Kept out of the reviewed step shape, so they are
    // written after the submission exists -- never through submit/fix, which would re-review the step for a change the
    // reviewer does not judge. `null` clears them.
    saveInputs: (id: string, order: number, inputs: StepInput[] | null) =>
      call<{ order: number; inputs: StepInput[] }>("PUT", `/submissions/${encodeURIComponent(id)}/steps/${order}/inputs`, { inputs }),
    // Searched when asked, never stored: a remembered suggestion goes stale when a Way is renamed or deleted.
    suggestions: (id: string) =>
      call<{ suggestions: Record<string, Suggestion[]> }>("GET", `/submissions/${encodeURIComponent(id)}/suggestions`).then((r) => r.suggestions),
    run: (id: string, input: string) => call<Run>("POST", `/submissions/${encodeURIComponent(id)}/runs`, { input }),
    getRun: (runId: string) => call<Run>("GET", `/runs/${encodeURIComponent(runId)}`),
    done: (runId: string, note: string) => call<Run>("POST", `/runs/${encodeURIComponent(runId)}/done`, { note }),
    runs: () => call<{ runs: RunRow[] }>("GET", "/runs").then((r) => r.runs),
    cancel: (runId: string) => call<Run>("POST", `/runs/${encodeURIComponent(runId)}/cancel`),
    updateListing: (id: string, patch: { description?: string; hidden?: boolean }) =>
      call<{ id: string; goal_name: string; description: string; hidden_at: string | null }>(
        "PATCH",
        `/submissions/${encodeURIComponent(id)}`,
        patch,
      ),
    uploadThumbnail: (id: string, image_b64: string) =>
      call<{ status: string; thumb_url?: string | null; reason?: string }>(
        "POST",
        `/submissions/${encodeURIComponent(id)}/thumbnail`,
        { image_b64 },
      ),
    regenerateThumbnail: (id: string) =>
      call<{ status: string; thumb_url?: string | null; reason?: string }>(
        "POST",
        `/submissions/${encodeURIComponent(id)}/thumbnail/regenerate`,
      ),
    resetThumbnail: (id: string) =>
      call<{ status?: string; thumb_url?: string | null }>(
        "DELETE",
        `/submissions/${encodeURIComponent(id)}/thumbnail`,
      ),
    remove: (id: string) =>
      call<{ id: string; status: string }>("DELETE", `/submissions/${encodeURIComponent(id)}`),
  };
}
export type SubmissionsApi = ReturnType<typeof submissionsApi>;
