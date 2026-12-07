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
  | { kind: "error"; message: string; status: number };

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
    return { kind: "error", message, status: response.status };
  }
  return { kind: "ok", data: body as T };
}

// ------------------------------------------------------------------ shapes

export type TrialField = {
  value: unknown;
  label: string;
  section: string;
  sensitivity: "PUBLIC" | "INTERNAL" | "PRIVATE";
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

export type TrialDocument = {
  run_id: string;
  status: string;
  revision: number;
  title: string;
  fields: Record<string, TrialField>;
  steps: TrialStep[];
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
) =>
  call<TrialDocument>(`/v1/rooms/${encodeURIComponent(roomId)}/canvas/fields`, {
    method: "PATCH",
    body: JSON.stringify({ base_revision: baseRevision, edits: [{ key, value, base_revision: baseRevision, editor }] }),
  });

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

export const runTrial = (roomId: string) =>
  call<{ room_id: string; way_run_id: string; status: string }>(
    `/v1/trials/${encodeURIComponent(roomId)}/run`,
    { method: "POST" },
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
