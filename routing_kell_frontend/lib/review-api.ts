/**
 * The review queue's client (S06 §3.7).
 *
 * Everything here is the product's, on `MCP_ORIGIN`: the kernel writes the job, the product owns the claim, the
 * answer and the audit log. The console never talks to the kernel directly — a reviewer is a person with a session,
 * not a service with a token.
 */
import { MCP_ORIGIN } from "@/lib/connector";
import { getAccessToken } from "@/lib/session";

export type Tier = "low" | "normal" | "high";

export type ReviewJob = {
  id: string;
  room_id: string;
  run_id: string;
  coord: string;
  callback_id?: string;
  title: string;
  brief: string;
  /** JSON Schema the published Way carries (`procedures.human_forms`), or `{}` for a free-text step. */
  form_schema?: Record<string, unknown> | null;
  /** Brief, inputs and signed read-only attachment URLs, colocated so the console opens in one request. */
  evidence?: Record<string, unknown> | null;
  tier: Tier;
  reward_paise: number;
  status: "open" | "claimed" | "answered" | "expired" | "cancelled" | string;
  claimed_by?: string | null;
  claimed_at?: string | null;
  claim_expires_at?: string | null;
  due_at?: string | null;
  answered_at?: string | null;
  created_at?: string | null;
  /** The append-only decision log, when the server includes it. */
  decisions?: Decision[] | null;
  /** Server-computed risk rank on a queue row. */
  rank?: number;
};

export type Decision = {
  kind: "claim" | "release" | "answer" | "escalate" | "expire" | string;
  decided_by?: string | null;
  note?: string | null;
  payload?: unknown;
  at?: string | null;
};

export type VerificationWay = {
  procedure_row_id: string;
  name: string;
  price_paise?: number | null;
  measured_cost_paise?: number | null;
  verifiers?: number | null;
};

export class ReviewError extends Error {
  constructor(message: string, readonly status?: number, readonly code?: string) {
    super(message);
    this.name = "ReviewError";
  }
}

const base = MCP_ORIGIN.replace(/\/+$/, "");

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = await getAccessToken();
  let response: Response;
  try {
    response = await fetch(`${base}${path}`, {
      ...init,
      cache: "no-store",
      credentials: "omit",
      referrerPolicy: "no-referrer",
      headers: {
        accept: "application/json",
        ...(init.body ? { "content-type": "application/json" } : {}),
        ...(token ? { authorization: `Bearer ${token}` } : {}),
        ...(init.headers || {}),
      },
    });
  } catch {
    throw new ReviewError(`Could not reach the review server at ${base}`);
  }
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    // FastAPI puts a sentence in `detail`; this API's own refusals are plain strings.
    const detail = (body as { detail?: unknown } | null)?.detail;
    const message =
      typeof detail === "string" ? detail
        : detail && typeof detail === "object" && "message" in detail ? String((detail as { message: unknown }).message)
          : `The server answered ${response.status}.`;
    throw new ReviewError(message, response.status, response.status === 403 ? "FORBIDDEN" : undefined);
  }
  return body as T;
}

export const reviewApi = {
  /** Open jobs this reviewer's tier may take, risk first (the server orders them). */
  jobs: (limit = 25) => call<{ jobs: ReviewJob[]; tier: Tier }>(`/v1/review/jobs?limit=${limit}`),
  mine: (limit = 25) => call<{ jobs: ReviewJob[] }>(`/v1/review/mine?limit=${limit}`),
  job: (id: string) => call<ReviewJob>(`/v1/review/jobs/${encodeURIComponent(id)}`),
  /** Atomic: two reviewers polling the same millisecond get different jobs, or a `409`. */
  claim: (id: string) => call<ReviewJob>(`/v1/review/jobs/${encodeURIComponent(id)}/claim`, { method: "POST" }),
  release: (id: string) =>
    call<{ job_id: string; status: string }>(`/v1/review/jobs/${encodeURIComponent(id)}/release`, { method: "POST" }),
  /** Validated against `form_schema`, delivered to the kernel, recorded in the audit log. */
  answer: (id: string, payload: Record<string, unknown>, note = "") =>
    call<{ job?: ReviewJob; status?: string }>(`/v1/review/jobs/${encodeURIComponent(id)}/answer`, {
      method: "POST",
      body: JSON.stringify({ payload, note }),
    }),
  verifications: (limit = 25) => call<{ ways: VerificationWay[] }>(`/v1/review/verifications?limit=${limit}`),
  claimVerification: (procedureRowId: string) =>
    call<Record<string, unknown>>(`/v1/review/verifications/${encodeURIComponent(procedureRowId)}/claim`, {
      method: "POST",
    }),
};

/** `₹0.00` / `₹120`, the same shape the rest of the site uses for paise. */
export function rupees(paise?: number | null): string {
  if (!paise || paise <= 0) return "No reward";
  const value = paise / 100;
  return `₹${Number.isInteger(value) ? value.toLocaleString("en-IN") : value.toFixed(2)}`;
}

/** How long a claim has left, in words. `null` when there is no claim. */
export function claimLeft(expires?: string | null, now = Date.now()): string | null {
  if (!expires) return null;
  const ms = new Date(expires).getTime() - now;
  if (!Number.isFinite(ms)) return null;
  if (ms <= 0) return "expired";
  const minutes = Math.round(ms / 60_000);
  return minutes >= 60 ? `${Math.round(minutes / 60)}h left` : `${Math.max(1, minutes)}m left`;
}
