"use client";

import { MCP_ORIGIN } from "@/lib/connector";
import { getAccessToken } from "@/lib/session";

export type DiscussionSubjectType = "post" | "procedure" | "goal";
export type DiscussionSortMode = "best" | "newest";

export type DiscriminatedComment = {
  id: string;
  thread_id: string;
  subject_type: DiscussionSubjectType;
  subject_id: string;
  parent_id: string | null;
  root_id: string;
  depth: number;
  procedure_version_id?: string | null;
  verified_run?: boolean;
  author_user_id: string;
  author_name?: string | null;
  body: string | null;
  moderation_state: "active" | "tombstoned" | "hidden" | "removed";
  helpful_votes: number;
  voted?: boolean;
  score?: number;
  reason_codes?: string[];
  created_at: string;
};

export type ThreadRootsResponse = {
  request_id: string;
  policy_version: string;
  subject_type: DiscussionSubjectType;
  subject_id: string;
  visible_count: number;
  items: DiscriminatedComment[];
  next_cursor: string | null;
};

async function authHeaders(): Promise<Record<string, string>> {
  const token = await getAccessToken().catch(() => null);
  const headers: Record<string, string> = { Accept: "application/json" };
  if (token) headers.Authorization = `Bearer ${token}`;
  return headers;
}

export async function fetchDiscriminatedRoots(
  subjectType: DiscussionSubjectType,
  subjectId: string,
  opts: { sort?: DiscussionSortMode; limit?: number; cursor?: string | null } = {},
): Promise<ThreadRootsResponse | null> {
  const params = new URLSearchParams();
  if (opts.sort) params.set("sort", opts.sort);
  if (opts.limit) params.set("limit", String(opts.limit));
  if (opts.cursor) params.set("cursor", opts.cursor);
  const res = await fetch(
    `${MCP_ORIGIN}/v1/discussions/${encodeURIComponent(subjectType)}/${encodeURIComponent(subjectId)}/roots?${params.toString()}`,
    { headers: await authHeaders(), cache: "no-store" },
  ).catch(() => null);
  if (!res?.ok) return null;
  return (await res.json().catch(() => null)) as ThreadRootsResponse | null;
}

export async function postDiscriminatedComment(
  subjectType: DiscussionSubjectType,
  subjectId: string,
  payload: { body: string; parent_id?: string | null; procedure_version_id?: string | null; idempotency_key?: string },
): Promise<DiscriminatedComment | null> {
  const headers = await authHeaders();
  headers["Content-Type"] = "application/json";
  const res = await fetch(
    `${MCP_ORIGIN}/v1/discussions/${encodeURIComponent(subjectType)}/${encodeURIComponent(subjectId)}/comments`,
    { method: "POST", headers, body: JSON.stringify(payload) },
  ).catch(() => null);
  if (!res?.ok) return null;
  return (await res.json().catch(() => null)) as DiscriminatedComment | null;
}

export async function voteDiscriminatedComment(commentId: string): Promise<{ voted: boolean; helpful_votes: number } | null> {
  const res = await fetch(
    `${MCP_ORIGIN}/v1/discussions/comments/${encodeURIComponent(commentId)}/vote`,
    { method: "POST", headers: await authHeaders() },
  ).catch(() => null);
  if (!res?.ok) return null;
  return (await res.json().catch(() => null)) as { voted: boolean; helpful_votes: number } | null;
}

export async function reportDiscriminatedComment(commentId: string, reason: string): Promise<boolean> {
  const headers = await authHeaders();
  headers["Content-Type"] = "application/json";
  const res = await fetch(
    `${MCP_ORIGIN}/v1/discussions/comments/${encodeURIComponent(commentId)}/report`,
    { method: "POST", headers, body: JSON.stringify({ reason }) },
  ).catch(() => null);
  return Boolean(res?.ok);
}

export type RankingEventPayload = {
  event_id: string;
  request_id: string;
  surface: string;
  subject_type: string;
  subject_id: string;
  event_kind: string;
  viewer_pseudo_id: string;
  policy_version?: string;
  position?: number;
  cohort?: "customer" | "test" | "benchmark";
};

export async function emitRankingEvent(ev: RankingEventPayload): Promise<boolean> {
  const headers = await authHeaders();
  headers["Content-Type"] = "application/json";
  const res = await fetch(`${MCP_ORIGIN}/v1/ranking/events`, {
    method: "POST",
    headers,
    body: JSON.stringify(ev),
  }).catch(() => null);
  return Boolean(res?.ok);
}

export type StudioChildSuggestion = {
  procedure_id: string;
  version_id?: string | null;
  title: string;
  locator: string;
  score: number;
  auto_insert_allowed: boolean;
  missing_mappings: string[];
  conditional_warnings: string[];
  expanded_price_paise: number;
  incremental_price_paise: number;
  incremental_latency_ms: number;
  has_side_effect_commit: boolean;
  has_human_checkpoint: boolean;
  expanded_fanout: number;
  preview_markdown_step: string;
  reason_codes: string[];
};

export type StudioSuggestResponse = {
  request_id: string;
  surface: string;
  policy_version: string;
  draft_revision: number;
  items: StudioChildSuggestion[];
};

export async function fetchStudioChildSuggestions(payload: {
  parent_procedure_id: string;
  draft_revision: number;
  step_intent: string;
  upstream_guaranteed_inputs: Record<string, string>;
  downstream_needed_outputs?: string[];
  parent_price_paise?: number;
  sweep_fanout?: number;
  locator_scheme?: "proc" | "way";
  limit?: number;
}): Promise<StudioSuggestResponse | null> {
  const headers = await authHeaders();
  headers["Content-Type"] = "application/json";
  const res = await fetch(`${MCP_ORIGIN}/v1/ranking/studio/suggest-children`, {
    method: "POST",
    headers,
    body: JSON.stringify(payload),
  }).catch(() => null);
  if (!res?.ok) return null;
  return (await res.json().catch(() => null)) as StudioSuggestResponse | null;
}
