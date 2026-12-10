/**
 * The tool registry's client (S04). Everything here is the person's own session; the one call the kernel makes
 * (`/v1/internal/tools/...`) is not on this surface and never will be.
 */
import { MCP_ORIGIN } from "@/lib/connector";
import { getAccessToken } from "@/lib/session";

const base = (process.env.NEXT_PUBLIC_KEL_API_URL || MCP_ORIGIN).replace(/\/+$/, "");

export type ToolPin = { name: string; definition_sha256: string };

export interface ToolRegistration {
  id: string;
  label: string;
  kind: "remote_mcp" | "https";
  url: string;
  /** The page a person opens to get this tool's credential (S10 3.6); null when the server derives one. */
  auth_url?: string | null;
  visibility: "private" | "public";
  pricing_model: "free" | "per_call" | "byo_only";
  unit_price_paise: number;
  manifest_sha256?: string;
  approved_at: string | null;
  mine?: boolean;
  tools: ToolPin[];
}

export interface ToolCheck {
  id: string;
  changed: boolean;
  approved_manifest_sha256: string;
  live_manifest_sha256: string;
  tools: ToolPin[];
}

export interface ToolProbe {
  kind: "remote_mcp" | "https";
  name: string;
  description: string;
  auth_mode: "auto_oauth" | "bearer" | "api_key_header" | "none";
  oauth_issuer: string;
  scopes: string[];
  tools_count: number;
  openapi_url: string;
}

export class ToolsApiError extends Error {
  constructor(message: string, readonly status?: number, readonly code?: string) {
    super(message);
    this.name = "ToolsApiError";
  }
}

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
    throw new ToolsApiError(`Could not reach the kell server at ${base}`);
  }
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    // FastAPI puts a typed refusal in `detail`; an older route may put a sentence there.
    const detail = (body as { detail?: unknown } | null)?.detail;
    const typed = detail && typeof detail === "object" ? (detail as { code?: string; message?: string }) : null;
    throw new ToolsApiError(
      typed?.message || (typeof detail === "string" ? detail : `The server answered ${response.status}.`),
      response.status,
      typed?.code,
    );
  }
  return body as T;
}

export const toolsApi = {
  list: () => call<{ registrations: ToolRegistration[] }>("/v1/tools/registrations"),
  discover: (q = "") =>
    call<{ tools: ToolRegistration[] }>(`/v1/tools/discover?q=${encodeURIComponent(q)}`),
  probe: (url: string) =>
    call<ToolProbe>("/v1/tools/probe", { method: "POST", body: JSON.stringify({ url }) }),
  register: (body: {
    label: string; kind: "remote_mcp" | "https"; url: string;
    visibility?: "private" | "public"; pricing_model?: "free" | "per_call" | "byo_only";
    unit_price_paise?: number; execution_mode?: "sync" | "async_poll" | "async_webhook";
    async_timeout_sec?: number; webhook_secret?: string; auth_url?: string | null;
  }) => call<ToolRegistration>("/v1/tools/registrations", { method: "POST", body: JSON.stringify(body) }),
  approve: (id: string) =>
    call<{ id: string; manifest_sha256: string; approved_at: string | null; tools: ToolPin[] }>(
      `/v1/tools/registrations/${encodeURIComponent(id)}/approve`, { method: "POST" }),
  check: (id: string) =>
    call<ToolCheck>(`/v1/tools/registrations/${encodeURIComponent(id)}/check`, { method: "POST" }),
  putCredential: (id: string, body: {
    secret: string; kind?: "header" | "oauth"; header_name?: string; header_prefix?: string;
    scope?: string; resource?: string;
  }) => call<{ id: string; destination_host: string; key_hint: string; resumed_runs: number }>(
    `/v1/tools/${encodeURIComponent(id)}/credentials`, { method: "POST", body: JSON.stringify(body) }),
  oauthStart: (id: string, redirectUri: string, scopes?: string[]) =>
    call<{ authorization_url: string; state: string; resource: string }>(
      `/v1/tools/${encodeURIComponent(id)}/oauth/start`,
      {
        method: "POST",
        // Only the scopes the tool named are re-requested; an empty list lets the server ask for its own set.
        body: JSON.stringify(scopes && scopes.length ? { redirect_uri: redirectUri, scopes } : { redirect_uri: redirectUri }),
      }),
  oauthFinish: (state: string, code: string) =>
    call<{ id: string; destination_host: string; key_hint: string; scope: string; resumed_runs: number }>(
      `/v1/tools/oauth/callback?state=${encodeURIComponent(state)}&code=${encodeURIComponent(code)}`),
};

/** `₹0.00` / `₹1.20`, the same shape the rest of the site uses for paise. */
export function rupees(paise?: number | null): string {
  if (!paise || paise <= 0) return "Free";
  const value = paise / 100;
  return `₹${Number.isInteger(value) ? value.toLocaleString("en-IN") : value.toFixed(2)}`;
}

/** The first 12 hex characters of a hash: enough to compare two by eye, short enough for a table cell. */
export function shortHash(sha?: string | null): string {
  return sha ? `${sha.slice(0, 12)}…` : "—";
}
