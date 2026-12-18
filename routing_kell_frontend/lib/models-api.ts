/**
 * The Models page's client (docs/blinkit/slice03spec.md §3.6): backend/app/api/account_models.py.
 *
 * Three reads in one call — kell's models, the person's keys, the person's own model listings — because the page is one
 * screen and three round trips to the same origin is three chances to half-load it.
 *
 * A key is written once and never read back: the reply carries its `key_hint` (the last four characters) and nothing
 * else. That is the server's contract, not this file's caution.
 */
import { MCP_ORIGIN } from "@/lib/connector";
import { getAccessToken } from "@/lib/session";

export type PlatformProvider = { provider: string; name: string; base_url: string };

export type StoredKey = {
  id: string;
  provider: string;
  base_url: string;
  label: string;
  scope: "chat" | "runs" | "way";
  way_row_id: string | null;
  per_run_cap_paise: number | null;
  daily_spend_cap_paise?: number | null;
  /** The page a person opens to get this key; null for a provider kell already knows. */
  auth_url?: string | null;
  /** The host this key may be sent to, derived from base_url. A key is reused only for this exact host. */
  destination_host?: string | null;
  key_hint: string;
  created_at: string | null;
  revoked_at: string | null;
  /** What this key has cost, from `model_attempts`: calls that answered, calls refused, total USD. */
  spend: { calls: number; refused: number; cost_usd: number; last_at: string | null };
};

export type ModelListing = {
  id: string;
  model: string;
  display_name: string;
  context_tokens: number | null;
  input_per_mtok: number | null;
  output_per_mtok: number | null;
  /** No price given: usable, and a Way may not be priced from it. */
  unpriced: boolean;
  provider_key: string | null;
  visibility?: "private" | "public";
  trust_tier?: "unreviewed" | "creator_attested" | "verified" | "drift_pending" | "quarantined";
  retention_policy?: "zero_data_retention" | "ephemeral_30d" | "retains_for_training" | "unknown";
  base_url?: string | null;
  domain_verified?: boolean;
  created_at: string | null;
};

export type ModelsPage = {
  platform: { default: { provider: string; base_url: string | null }; providers: PlatformProvider[]; rule: string };
  keys: StoredKey[];
  models: ModelListing[];
  /** One sentence about the honest cost of a stored key, written by the server so the page cannot soften it. */
  notice: string;
};

export type KeyInput = {
  provider: string;
  base_url: string;
  api_key: string;
  label?: string;
  scope?: "chat" | "runs" | "way";
  way_row_id?: string | null;
  per_run_cap_paise?: number | null;
  daily_spend_cap_paise?: number | null;
  auth_url?: string | null;
};

/** S10 3.6 `POST /v1/models/probe`: what an endpoint declares before a key is stored. */
export type ModelProbe = {
  base_url: string;
  destination_host: string;
  models: string[];
  auth_required: boolean;
};

export type ListingInput = {
  model: string;
  display_name?: string;
  context_tokens?: number | null;
  input_per_mtok?: number | null;
  output_per_mtok?: number | null;
  provider_key?: string | null;
  base_url?: string | null;
  visibility?: "private" | "public";
  use_platform_keys?: boolean;
};

export class ModelsApiError extends Error {
  constructor(message: string, readonly status?: number) {
    super(message);
    this.name = "ModelsApiError";
  }
}

async function request<T>(url: string, init?: { method?: string; body?: unknown }): Promise<T> {
  const token = await getAccessToken();
  if (!token) throw new ModelsApiError("Sign in again to change your models.", 401);
  let res: Response;
  try {
    res = await fetch(url, {
      method: init?.method ?? "GET",
      headers: {
        authorization: `Bearer ${token}`,
        accept: "application/json",
        ...(init?.body !== undefined ? { "content-type": "application/json" } : {}),
      },
      body: init?.body !== undefined ? JSON.stringify(init.body) : undefined,
      cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer",
    });
  } catch {
    throw new ModelsApiError(`Could not reach the keळ server at ${MCP_ORIGIN}.`);
  }
  let body: unknown = null;
  try { body = await res.json(); } catch { /* no body */ }
  if (!res.ok) {
    const detail = (body as { detail?: unknown } | null)?.detail;
    throw new ModelsApiError(typeof detail === "string" && detail ? detail : `The server answered ${res.status}.`, res.status);
  }
  return body as T;
}

async function call<T>(path: string, init?: { method?: string; body?: unknown }): Promise<T> {
  return request<T>(`${MCP_ORIGIN}/v1/account/models${path}`, init);
}

export const modelsApi = {
  load: () => call<ModelsPage>(""),
  addKey: (input: KeyInput) => call<StoredKey>("/keys", { method: "POST", body: input }),
  revokeKey: (id: string) => call<{ revoked: string }>(`/keys/${encodeURIComponent(id)}`, { method: "DELETE" }),
  addListing: (input: ListingInput) => call<ModelListing>("/listings", { method: "POST", body: input }),
  revokeListing: (id: string) => call<{ revoked: string }>(`/listings/${encodeURIComponent(id)}`, { method: "DELETE" }),
  /** S10 3.6 + Slice 17: `GET {base_url}/models` through the server (optional transient `apiKey` for auth-gated providers like Hinoki). */
  probe: (baseUrl: string, apiKey?: string) =>
    request<ModelProbe>(`${MCP_ORIGIN}/v1/models/probe`, {
      method: "POST",
      body: apiKey?.trim() ? { base_url: baseUrl, api_key: apiKey.trim() } : { base_url: baseUrl },
    }),
};

/** What a stored key has cost, as a sentence a person reads: "12 calls · $0.041 · last used 3 days ago". */
export function spendLine(spend: StoredKey["spend"]): string {
  if (!spend || (spend.calls === 0 && spend.refused === 0)) return "not used yet";
  const bits = [`${spend.calls} call${spend.calls === 1 ? "" : "s"}`];
  if (spend.refused) bits.push(`${spend.refused} refused`);
  bits.push(`$${spend.cost_usd.toFixed(4)}`);
  if (spend.last_at) {
    const t = Date.parse(spend.last_at);
    if (Number.isFinite(t)) {
      const days = Math.floor((Date.now() - t) / 86_400_000);
      bits.push(days <= 0 ? "used today" : `last used ${days} day${days === 1 ? "" : "s"} ago`);
    }
  }
  return bits.join(" · ");
}

/** What a listing's price is, for the table: "$0.50 / $1.50 per Mtok", or "unpriced". */
export function priceLine(m: Pick<ModelListing, "unpriced" | "input_per_mtok" | "output_per_mtok">): string {
  if (m.unpriced || m.input_per_mtok == null || m.output_per_mtok == null) return "unpriced";
  return `$${m.input_per_mtok.toFixed(2)} in / $${m.output_per_mtok.toFixed(2)} out per Mtok`;
}

/** The base URL to suggest for a provider: the one kell knows, so a person does not type it from memory. */
export function suggestedBaseUrl(provider: string, platform: PlatformProvider[]): string {
  const p = provider.trim().toLowerCase();
  return platform.find((x) => x.provider === p)?.base_url ?? "";
}
