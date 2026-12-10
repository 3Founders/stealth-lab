// Canonical Goals, as `/task` shows them above the Ways (S05 §3.6).
//
// A Goal is a searchable object in its own right, not a tag on a Way: "market research report" is a thing a person
// means, and the Ways that achieve it are one answer to it. `GET /v1/search?object_types=goal` returns
// `results.goal` as `[{id, canonical_name, aliases, procedure_count, score}]` (app/services/domain_search.py).
//
// It is read from the MCP origin, beside the Ways catalogue, because both are public: the task page has no session
// and must not need one to show what exists.
import { MCP_ORIGIN } from "./connector";
import type { ApiState } from "./api";

export type PublicGoal = {
  id: string;
  canonical_name: string;
  aliases: string[];
  /** Published, visible Ways that name this Goal. The same number the catalogue would show. */
  procedure_count: number;
  score: number;
};

/**
 * Goals matching `q`. An empty query returns nothing rather than every Goal: the section is an answer to a search,
 * and a list of all of them is not one.
 */
export async function searchGoals(q: string, limit = 6): Promise<ApiState<PublicGoal[]>> {
  const term = q.trim();
  if (!term) return { kind: "ok", data: [] };
  const params = new URLSearchParams({ q: term, object_types: "goal", limit: String(Math.max(1, Math.min(limit, 20))) });
  try {
    const res = await fetch(`${MCP_ORIGIN}/v1/search?${params.toString()}`, {
      headers: { Accept: "application/json" },
      cache: "no-store",
      credentials: "omit",
      referrerPolicy: "no-referrer",
    });
    if (!res.ok) return { kind: "error", message: `Goal search answered ${res.status}.`, status: res.status };
    const body = await res.json().catch(() => null);
    const rows = Array.isArray(body?.results?.goal) ? (body.results.goal as PublicGoal[]) : [];
    return { kind: "ok", data: rows };
  } catch {
    return { kind: "error", message: "Could not reach Goal search." };
  }
}
