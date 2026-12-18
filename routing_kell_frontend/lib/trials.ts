/**
 * The Trial room's client: the documents a trial is editing, the blackboard it renders, and the
 * three writes a person makes against a live run.
 *
 * Everything here goes through the product's `/v1` routes, never to the kernel. The kernel has no
 * user authentication of its own; `backend/app/api/room_canvas.py` is the only place that holds its
 * address, and that is deliberate.
 *
 * A stale edit is a `409`, not an error to swallow. The caller gets the revision the run has moved
 * to, so the editor can show a conflict banner and let the person merge instead of silently
 * discarding what they typed.
 */
import { API_URL } from "@/lib/api";
import { MCP_ORIGIN } from "@/lib/connector";
import { getAccessToken } from "@/lib/session";

const base = (API_URL || MCP_ORIGIN).replace(/\/$/, "");

/**
 * The trial's own result type. `ApiState` has no `conflict`, and a stale edit is not an error: it is
 * an answer with a revision attached, so the editor can merge rather than discard what was typed.
 */
export type TrialState<T> =
  | { kind: "ok"; data: T }
  | { kind: "unauthenticated" }
  | { kind: "conflict"; revision: number | null; message: string }
  /** `code` and `roomUrl` are the server's structured refusal, when it sent one (S05 §3.10). */
  | { kind: "error"; message: string; status: number; code?: string; roomUrl?: string };

async function call<T>(
  path: string,
  init: RequestInit = {},
): Promise<TrialState<T>> {
  const token = await getAccessToken();
  let response: Response;
  try {
    response = await fetch(`${base}${path}`, {
      ...init,
      headers: {
        ...(init.body ? { "content-type": "application/json" } : {}),
        ...(token ? { authorization: `Bearer ${token}` } : {}),
        ...(init.headers || {}),
      },
      cache: "no-store",
    });
  } catch (error) {
    return { kind: "error", message: `the request did not go out: ${String(error)}`, status: 0 };
  }
  if (response.status === 401) return { kind: "unauthenticated" };
  const body = await response.json().catch(() => null);
  if (response.status === 409 && body && typeof body === "object") {
    return { kind: "conflict", revision: body.revision ?? null, message: body.error ?? "stale edit" };
  }
  if (!response.ok) {
    const detail = body && typeof body === "object" ? body.detail ?? body : body;
    const message =
      typeof detail === "string"
        ? detail
        : detail && typeof detail === "object" && "message" in detail
          ? String((detail as { message: unknown }).message)
          : `the request answered ${response.status}`;
    return {
      kind: "error",
      message,
      status: response.status,
      code: detail && typeof detail === "object" && "code" in detail ? String((detail as { code: unknown }).code) : undefined,
      roomUrl: body && typeof body === "object" && typeof (body as { room_url?: unknown }).room_url === "string"
        ? (body as { room_url: string }).room_url
        : undefined,
    };
  }
  return { kind: "ok", data: body as T };
}

// ------------------------------------------------------------------ shapes

export type TrialField = {
  value: unknown;
  label: string;
  section: string;
  sensitivity: "PUBLIC" | "INTERNAL" | "PRIVATE";
  integrity?: "trusted" | "untrusted" | string;
  author: string;
  pinned: boolean;
};

export type TrialStep = {
  coord: string;
  label: string;
  status: string;
  depends_on: string[];
  reads?: string[];
  writes?: string[];
};

export type WorkspaceBlobRef = {
  uri: string;
  size_bytes: number;
  mime: string;
  sensitivity: "PUBLIC" | "INTERNAL" | "PRIVATE";
  author_step: string;
  updated_at_ms: number;
};

export type WorkspaceCommitDiff = {
  step_coord: string;
  base_tree_hash?: string;
  new_tree_hash?: string;
  added?: string[];
  modified?: string[];
  deleted?: string[];
  stats?: string[];
};

export type TrialRevision = {
  revision: number;
  at_ms: number;
  reason: string;
  workspace_diff?: WorkspaceCommitDiff | null;
  workspace_tree?: Record<string, WorkspaceBlobRef>;
  fields?: Record<string, TrialField>;
  steps?: { coord: string; label: string; status: string }[];
};

export type TrialDocument = {
  run_id: string;
  status: string;
  revision: number;
  title: string;
  fields: Record<string, TrialField>;
  steps: TrialStep[];
  workspace_tree?: Record<string, WorkspaceBlobRef>;
  revisions?: TrialRevision[];
  workspace_oplog?: Record<string, unknown>[];
  suspended: { coord: string; callback_id: string; label: string }[];
  escrow: { available_inr: number; locked_inr: number; settled_inr: number; refunded_inr: number };
  outputs_json: Record<string, unknown> | null;
};

export type Trial = {
  room_id: string;
  room_type: string;
  way_run_id: string | null;
  source_github_url: string | null;
  commit_sha: string | null;
  spdx: string | null;
  procedure_md: string | null;
  goal_md: string | null;
  ref_script_bb: string | null;
  sandbox: string | null;
  documents_updated_at: string | null;
};

export type Imported = {
  room_id: string;
  room_url: string;
  title: string;
  commit_sha: string;
  spdx: string;
  ref_script_bb: string | null;
  procedure_md: string;
  goal_md: string;
  royalty_bps: number;
  publish_allowed: boolean;
  reason: string;
};

// ------------------------------------------------------------------ reads

export const getTrial = (roomId: string) => call<Trial>(`/v1/trials/${encodeURIComponent(roomId)}`);

export const getDocument = (roomId: string) =>
  call<TrialDocument>(`/v1/rooms/${encodeURIComponent(roomId)}/canvas/document`);

export const getCanvasHtml = async (roomId: string): Promise<string | null> => {
  const token = await getAccessToken();
  const response = await fetch(`${base}/v1/rooms/${encodeURIComponent(roomId)}/canvas`, {
    headers: token ? { authorization: `Bearer ${token}` } : {},
    cache: "no-store",
  });
  return response.ok ? response.text() : null;
};

// ------------------------------------------------------------------ writes

export const editField = (
  roomId: string,
  key: string,
  value: unknown,
  baseRevision: number,
  editor = "human:you",
  /** `undefined` pins (an ordinary edit), `false` unpins without changing the value, `true` pins an unchanged value. */
  pinned?: boolean,
  /** One id for ONE UI action, minted by the caller so a retry of that press reuses it. */
  editKey?: string,
) =>
  call<TrialDocument>(`/v1/rooms/${encodeURIComponent(roomId)}/canvas/fields`, {
    method: "PATCH",
    body: JSON.stringify({
      base_revision: baseRevision,
      // The caller mints this once per press (S09 3A.3): a request that applied and whose answer was lost is
      // replayed rather than applied twice, while a genuinely new edit gets a new key.
      edit_key: editKey || newEditKey(),
      edits: [{ key, value, base_revision: baseRevision, editor, ...(pinned === undefined ? {} : { pinned }) }],
    }),
  });

/** A client id for one edit. `crypto.randomUUID` exists in every browser this site targets; the fallback keeps a test
 *  or an old runtime working rather than throwing on a button press. */
export function newEditKey(): string {
  const c = (globalThis as { crypto?: Crypto }).crypto;
  if (c?.randomUUID) return c.randomUUID();
  return `edit-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

export const answerStep = (
  roomId: string,
  coord: string,
  callbackId: string,
  payload: Record<string, unknown>,
) =>
  call<{ resumed: string }>(
    `/v1/rooms/${encodeURIComponent(roomId)}/canvas/steps/${encodeURIComponent(coord)}/human-callback`,
    { method: "POST", body: JSON.stringify({ callback_id: callbackId, payload }) },
  );

export const runTrial = (roomId: string, inputs: Record<string, unknown> = {}) =>
  call<{ room_id: string; way_run_id: string; status: string }>(
    `/v1/trials/${encodeURIComponent(roomId)}/run`,
    { method: "POST", body: JSON.stringify({ inputs }) },
  );

/** One input the kernel says the document declares. `required` is derived, not declared. */
export type PreflightInput = {
  key: string;
  type_name: string;
  sensitivity: string;
  required: boolean;
  first_read_by: string | null;
};

export type PreflightStep = {
  coord: string;
  label: string;
  executor: string;
  reads: string[];
  produces: string[];
};

export type Preflight = {
  inputs: PreflightInput[];
  steps: PreflightStep[];
  implements: string | null;
};

/**
 * What the document needs before it can run. The kernel answers — the UI must not parse
 * `.procedure.md` itself, or the two parsers disagree the first time the format moves. A document
 * the kernel refuses comes back as `error` with the kernel's own message.
 */
export const preflight = (roomId: string) =>
  call<Preflight>(`/v1/trials/${encodeURIComponent(roomId)}/preflight`);

/** Open a trial from documents, without a repository. */
export const createTrial = (procedure_md: string, goal_md?: string, title?: string) =>
  call<{ room_id: string; room_url: string; title: string }>(`/v1/trials`, {
    method: "POST",
    body: JSON.stringify({ procedure_md, goal_md, title }),
  });

/** The declared type a form should render as a file picker. The kernel does not police types. */
export const isFileInput = (input: PreflightInput): boolean =>
  ["file", "pdf", "latex", "document", "binary", "image"].includes(input.type_name.trim().toLowerCase()) ||
  /(_file|_pdf|_document)$/.test(input.key);

async function toBase64(file: File): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

/**
 * Freeze one input file and answer the `bb:sha256/<hex>` name that goes into the run's inputs.
 * Uploaded before the run, so an input cannot change under a running room.
 */
export const uploadInputFile = async (roomId: string, file: File): Promise<TrialState<{ bb: string; name: string; sha256: string; size: number }>> =>
  call<{ bb: string; name: string; sha256: string; size: number }>(
    `/v1/trials/${encodeURIComponent(roomId)}/files`,
    { method: "POST", body: JSON.stringify({ name: file.name, content_base64: await toBase64(file) }) },
  );

export const saveDocuments = (roomId: string, procedure_md?: string, goal_md?: string) =>
  call<{ ok: boolean }>(`/v1/trials/${encodeURIComponent(roomId)}/documents`, {
    method: "PUT",
    body: JSON.stringify({ procedure_md, goal_md }),
  });

export const importGithub = (
  url: string,
  mode: "trial" | "publish_way" = "trial",
  preferred_sandbox: "agent37" | "daytona" | "docker" = "agent37",
) =>
  call<Imported>(`/v1/import/github`, {
    method: "POST",
    body: JSON.stringify({ url, mode, preferred_sandbox }),
  });

export const uploadBlob = async (roomId: string, file: File): Promise<TrialState<{ bb_uri: string; sha256: string; size: number }>> => {
  const token = await getAccessToken();
  const response = await fetch(
    `${base}/v1/rooms/${encodeURIComponent(roomId)}/blobs?name=${encodeURIComponent(file.name)}`,
    {
      method: "POST",
      headers: {
        "content-type": file.type || "application/octet-stream",
        ...(token ? { authorization: `Bearer ${token}` } : {}),
      },
      body: file,
    },
  );
  const body = await response.json().catch(() => null);
  if (response.status === 401) return { kind: "unauthenticated" };
  if (!response.ok) return { kind: "error", message: (body && body.detail) || `upload answered ${response.status}`, status: response.status };
  return { kind: "ok", data: body };
};

// ------------------------------------------------------------------ Slice 27: Observability Trace

export type SpanLink = {
  trace_id: string;
  span_id: string;
  kind?: string;
};

export type SpanStatus =
  | { kind: "ok" }
  | { kind: "parked" }
  | { kind: "error"; code?: string; message: string };

export type SpanUsage = {
  input_tokens?: number;
  output_tokens?: number;
  cached_tokens?: number;
  fuel_consumed?: number;
  fuel_limit?: number;
  cost_inr?: number;
  cost_usd?: number;
};

export type SpanSecurity = {
  data_class: string;
  network_zone?: string;
  taint_in?: string;
  taint_out?: string;
  redacted?: boolean;
};

export type RunSpan = {
  trace_id: string;
  span_id: string;
  parent_span_id?: string | null;
  links?: SpanLink[];
  room_id: string;
  step_coord?: string | null;
  attempt: number;
  executor: string;
  harness?: string | null;
  operation: string;
  name: string;
  start_ms: number;
  end_ms: number;
  status: SpanStatus;
  usage: SpanUsage;
  security: SpanSecurity;
  attrs: Record<string, unknown>;
};

export type IdleGap = {
  start_ms: number;
  end_ms: number;
  duration_ms: number;
};

export type ExecutorRollup = {
  count: number;
  errors: number;
  total_duration_ms: number;
  cost_inr: number;
  input_tokens: number;
  output_tokens: number;
  fuel_consumed: number;
};

export type TraceRollup = {
  span_count: number;
  error_count: number;
  total_cost_inr: number;
  total_cost_usd: number;
  total_input_tokens: number;
  total_output_tokens: number;
  total_cached_tokens: number;
  total_fuel_consumed: number;
  trace_start_ms: number;
  trace_end_ms: number;
  wall_duration_ms: number;
  active_compute_ms: number;
  critical_path_ms: number;
  critical_span_ids: string[];
  idle_gaps: IdleGap[];
  by_executor: Record<string, ExecutorRollup>;
};

export type TraceResponse = {
  trace_id: string;
  room_id: string;
  spans: RunSpan[];
  rollup: TraceRollup;
};

export const fetchRoomTrace = (
  roomId: string,
  includeChildren = true,
): Promise<TrialState<TraceResponse>> =>
  call<TraceResponse>(
    `/v1/rooms/${encodeURIComponent(roomId)}/trace?include_children=${includeChildren ? "true" : "false"}`,
  );

export type ReplayStepResponse = {
  revision: number;
  status: string;
  replayed_from: string;
  invalidated_steps: string[];
};

/** Slice 31 #7: Step-Level Replay DevTools — invalidate `coord` + downstream subgraph and re-run. */
export const replayRoomStep = (
  roomId: string,
  coord: string,
  fieldOverrides?: Record<string, unknown>,
): Promise<TrialState<ReplayStepResponse>> =>
  call<ReplayStepResponse>(
    `/v1/rooms/${encodeURIComponent(roomId)}/steps/${encodeURIComponent(coord)}/replay`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ field_overrides: fieldOverrides ?? {} }),
    },
  );
