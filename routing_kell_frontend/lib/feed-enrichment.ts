"use client";

import { useCallback, useEffect, useState } from "react";
import { MCP_ORIGIN } from "@/lib/connector";
import { getAccessToken } from "@/lib/session";
import type { PublicWay } from "@/lib/public-ways";
import type { ExampleRunData } from "@/components/way/ExampleOutputCanvas";

export type FeedReview = {
  id: string;
  parent_id?: string | null;
  author_id?: string | null;
  author_name?: string | null;
  author_handle?: string | null;
  rating?: number | null;
  body: string;
  upvotes?: number;
  upvoted?: boolean;
  is_mine?: boolean;
  created_at?: string;
};

export type SocialReactionKind = "like" | "repost" | "save" | "hide";

export type SocialCounts = {
  likes: number;
  reposts: number;
  saves: number;
  comments: number;
};

export type SocialViewer = {
  liked: boolean;
  reposted: boolean;
  saved: boolean;
  hidden: boolean;
};

export type WaySocialState = {
  counts: SocialCounts;
  viewer: SocialViewer;
  comments: FeedReview[];
};

export type FeedOutput = {
  title?: string;
  kind?: string;
  url: string;
  thumb_url?: string | null;
  page_count?: number | null;
  size_bytes?: number | null;
};

export type WayFeedDetails = {
  loaded: boolean;
  sample_run: ExampleRunData | null;
  output: FeedOutput | null;
  reviews: FeedReview[];
  reviewCount: number;
  averageRating: number | null;
  goalId: string | null;
  thumbSource: "custom" | "generated" | null;
  thumbUrl: string | null;
  social: WaySocialState;
};

const EMPTY_SOCIAL: WaySocialState = {
  counts: { likes: 0, reposts: 0, saves: 0, comments: 0 },
  viewer: { liked: false, reposted: false, saved: false, hidden: false },
  comments: [],
};

const DETAILS_CACHE = new Map<string, WayFeedDetails>();
const INFLIGHT = new Map<string, Promise<WayFeedDetails>>();

const EMPTY_DETAILS: WayFeedDetails = {
  loaded: false,
  sample_run: null,
  output: null,
  reviews: [],
  reviewCount: 0,
  averageRating: null,
  goalId: null,
  thumbSource: null,
  thumbUrl: null,
  social: EMPTY_SOCIAL,
};

export async function fetchWaySocial(wayId: string): Promise<WaySocialState | null> {
  const token = await getAccessToken().catch(() => null);
  const headers: Record<string, string> = { Accept: "application/json" };
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(`${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(wayId)}/social`, {
    headers,
    cache: "no-store",
  }).catch(() => null);
  if (!res?.ok) return null;
  const body = await res.json().catch(() => null);
  if (!body || typeof body !== "object") return null;
  const comments = Array.isArray(body.comments) ? (body.comments as FeedReview[]) : [];
  const counts: SocialCounts = {
    likes: Number(body.counts?.likes || 0),
    reposts: Number(body.counts?.reposts || 0),
    saves: Number(body.counts?.saves || 0),
    comments: Number(body.counts?.comments ?? comments.length),
  };
  const viewer: SocialViewer = {
    liked: Boolean(body.viewer?.liked),
    reposted: Boolean(body.viewer?.reposted),
    saved: Boolean(body.viewer?.saved),
    hidden: Boolean(body.viewer?.hidden),
  };
  return { counts, viewer, comments };
}

async function fetchWayDetailsOnce(wayId: string): Promise<WayFeedDetails> {
  const cached = DETAILS_CACHE.get(wayId);
  if (cached?.loaded) return cached;
  const existing = INFLIGHT.get(wayId);
  if (existing) return existing;

  const task = (async (): Promise<WayFeedDetails> => {
    const [subRes, socialRes] = await Promise.all([
      fetch(`${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(wayId)}`, {
        headers: { Accept: "application/json" },
        cache: "no-store",
      }).catch(() => null),
      fetchWaySocial(wayId),
    ]);

    let sample_run: ExampleRunData | null = null;
    let output: FeedOutput | null = null;
    let goalId: string | null = null;
    let thumbSource: "custom" | "generated" | null = null;
    let thumbUrl: string | null = null;
    if (subRes?.ok) {
      const body = await subRes.json().catch(() => null);
      if (body && typeof body === "object") {
        sample_run = (body.sample_run as ExampleRunData | null) ?? null;
        output = (body.output as FeedOutput | null) ?? null;
        goalId = typeof body.goal_id === "string" && body.goal_id ? body.goal_id : null;
        if (body.thumb_source === "custom" || body.thumb_source === "generated") {
          thumbSource = body.thumb_source;
        }
        thumbUrl = typeof body.thumb_url === "string" && body.thumb_url ? body.thumb_url : null;
      }
    }

    let social: WaySocialState = socialRes ?? EMPTY_SOCIAL;
    let reviews: FeedReview[] = social.comments;
    let reviewCount = social.counts.comments;
    let averageRating: number | null = null;

    // Fallback to legacy /reviews if /social is unavailable on an older backend
    if (!socialRes) {
      const revRes = await fetch(`${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(wayId)}/reviews`, {
        headers: { Accept: "application/json" },
        cache: "no-store",
      }).catch(() => null);
      if (revRes?.ok) {
        const body = await revRes.json().catch(() => null);
        if (body && typeof body === "object") {
          reviews = Array.isArray(body.reviews) ? (body.reviews as FeedReview[]) : [];
          reviewCount = Number(body.count || reviews.length || 0);
          averageRating = typeof body.average === "number" ? body.average : null;
          social = {
            ...EMPTY_SOCIAL,
            counts: { ...EMPTY_SOCIAL.counts, comments: reviewCount },
            comments: reviews,
          };
        }
      }
    }

    const result: WayFeedDetails = {
      loaded: true,
      sample_run,
      output,
      reviews,
      reviewCount,
      averageRating,
      goalId,
      thumbSource,
      thumbUrl,
      social,
    };
    DETAILS_CACHE.set(wayId, result);
    INFLIGHT.delete(wayId);
    return result;
  })();

  INFLIGHT.set(wayId, task);
  return task;
}

export async function fetchSocialBatch(wayIds: string[]): Promise<Record<string, SocialViewer>> {
  if (!wayIds.length) return {};
  const token = await getAccessToken().catch(() => null);
  if (!token) return {};
  const res = await fetch(`${MCP_ORIGIN}/v1/goals/submissions/social-batch`, {
    method: "POST",
    headers: {
      Accept: "application/json",
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({ way_ids: wayIds.slice(0, 50) }),
    cache: "no-store",
  }).catch(() => null);
  if (!res?.ok) return {};
  const body = await res.json().catch(() => null);
  return body && typeof body.viewer_by_id === "object" && body.viewer_by_id
    ? (body.viewer_by_id as Record<string, SocialViewer>)
    : {};
}

function detailsFromHydratedWay(way?: PublicWay): WayFeedDetails {
  if (!way) return EMPTY_DETAILS;
  const counts = way.counts ?? EMPTY_SOCIAL.counts;
  const preview = way.output_preview;
  const output: FeedOutput | null =
    preview && preview.url
      ? {
          title: preview.title,
          kind: preview.kind,
          url: preview.url,
          page_count: preview.page_count ?? null,
        }
      : null;
  return {
    loaded: Boolean(way.counts || way.goal_id || way.thumb_url),
    sample_run: null,
    output,
    reviews: [],
    reviewCount: counts.comments ?? 0,
    averageRating: null,
    goalId: way.goal_id ?? null,
    thumbSource: way.thumb_source ?? null,
    thumbUrl: way.thumb_url ?? null,
    social: {
      counts: {
        likes: Number(counts.likes || 0),
        reposts: Number(counts.reposts || 0),
        saves: Number(counts.saves || 0),
        comments: Number(counts.comments || 0),
      },
      viewer: EMPTY_SOCIAL.viewer,
      comments: [],
    },
  };
}

export function useWayFeedDetails(wayId: string, opts?: { lazy?: boolean; initialWay?: PublicWay }) {
  const lazy = Boolean(opts?.lazy);
  const [details, setDetails] = useState<WayFeedDetails>(
    () => DETAILS_CACHE.get(wayId) ?? detailsFromHydratedWay(opts?.initialWay),
  );

  const refresh = useCallback(async () => {
    DETAILS_CACHE.delete(wayId);
    const next = await fetchWayDetailsOnce(wayId);
    setDetails(next);
  }, [wayId]);

  useEffect(() => {
    let live = true;
    const cached = DETAILS_CACHE.get(wayId);
    if (cached?.loaded) {
      setDetails(cached);
      return;
    }
    if (lazy) {
      // Slice 30: Zero per-card network requests on homepage mount; seed from hydrated payload.
      if (opts?.initialWay) {
        setDetails(detailsFromHydratedWay(opts.initialWay));
      }
      return;
    }
    void fetchWayDetailsOnce(wayId).then((next) => {
      if (live) setDetails(next);
    });
    return () => {
      live = false;
    };
  }, [wayId, lazy, opts?.initialWay]);

  return { details, refresh };
}

export async function postWayDiscussionComment(
  wayId: string,
  body: string,
  opts?: { parentId?: string; rating?: number | null },
): Promise<{ ok: true; comment?: FeedReview } | { ok: false; error: string; needsSignIn?: boolean }> {
  const token = await getAccessToken();
  if (!token) {
    return { ok: false, error: "Sign in to join the discussion.", needsSignIn: true };
  }
  try {
    const payload: Record<string, unknown> = { body: body.trim() };
    if (opts?.parentId) payload.parent_id = opts.parentId;
    if (typeof opts?.rating === "number") payload.rating = opts.rating;
    const res = await fetch(
      `${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(wayId)}/comments`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify(payload),
      },
    );
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const msg = data?.error?.message || data?.error || data?.detail || `Server answered ${res.status}.`;
      return { ok: false, error: String(msg) };
    }
    DETAILS_CACHE.delete(wayId);
    return { ok: true, comment: data?.comment as FeedReview | undefined };
  } catch {
    return { ok: false, error: "Could not post comment. Check your connection." };
  }
}

export async function toggleWayReaction(
  wayId: string,
  kind: SocialReactionKind,
  active?: boolean,
): Promise<
  | { ok: true; active: boolean; counts: { likes: number; reposts: number; saves: number }; viewer: SocialViewer }
  | { ok: false; error: string; needsSignIn?: boolean }
> {
  const token = await getAccessToken();
  if (!token) {
    return { ok: false, error: "Sign in to interact with posts.", needsSignIn: true };
  }
  try {
    const payload: Record<string, unknown> = { kind };
    if (typeof active === "boolean") payload.active = active;
    const res = await fetch(
      `${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(wayId)}/reactions`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify(payload),
      },
    );
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const msg = data?.error?.message || data?.error || data?.detail || `Server answered ${res.status}.`;
      return { ok: false, error: String(msg) };
    }
    const cached = DETAILS_CACHE.get(wayId);
    if (cached) {
      DETAILS_CACHE.set(wayId, {
        ...cached,
        social: {
          ...cached.social,
          counts: {
            ...cached.social.counts,
            likes: Number(data?.counts?.likes ?? cached.social.counts.likes),
            reposts: Number(data?.counts?.reposts ?? cached.social.counts.reposts),
            saves: Number(data?.counts?.saves ?? cached.social.counts.saves),
          },
          viewer: {
            liked: Boolean(data?.viewer?.liked),
            reposted: Boolean(data?.viewer?.reposted),
            saved: Boolean(data?.viewer?.saved),
            hidden: Boolean(data?.viewer?.hidden),
          },
        },
      });
    }
    return {
      ok: true,
      active: Boolean(data?.active),
      counts: {
        likes: Number(data?.counts?.likes || 0),
        reposts: Number(data?.counts?.reposts || 0),
        saves: Number(data?.counts?.saves || 0),
      },
      viewer: {
        liked: Boolean(data?.viewer?.liked),
        reposted: Boolean(data?.viewer?.reposted),
        saved: Boolean(data?.viewer?.saved),
        hidden: Boolean(data?.viewer?.hidden),
      },
    };
  } catch {
    return { ok: false, error: "Could not save reaction. Check your connection." };
  }
}

export async function deleteWayComment(
  wayId: string,
  commentId: string,
): Promise<{ ok: true } | { ok: false; error: string }> {
  const token = await getAccessToken();
  if (!token) return { ok: false, error: "Sign in to delete your comment." };
  try {
    const res = await fetch(
      `${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(wayId)}/comments/${encodeURIComponent(commentId)}`,
      {
        method: "DELETE",
        headers: { Accept: "application/json", Authorization: `Bearer ${token}` },
      },
    );
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      return { ok: false, error: String(data?.error?.message || data?.error || `Server answered ${res.status}.`) };
    }
    DETAILS_CACHE.delete(wayId);
    return { ok: true };
  } catch {
    return { ok: false, error: "Could not delete comment." };
  }
}

export async function toggleCommentUpvote(
  commentId: string,
  active?: boolean,
): Promise<{ ok: true; upvoted: boolean; upvotes: number } | { ok: false; error: string; needsSignIn?: boolean }> {
  const token = await getAccessToken();
  if (!token) {
    return { ok: false, error: "Sign in to upvote comments.", needsSignIn: true };
  }
  try {
    const payload: Record<string, unknown> = {};
    if (typeof active === "boolean") payload.active = active;
    const res = await fetch(
      `${MCP_ORIGIN}/v1/goals/comments/${encodeURIComponent(commentId)}/vote`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify(payload),
      },
    );
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const msg = data?.error?.message || data?.error || data?.detail || `Server answered ${res.status}.`;
      return { ok: false, error: String(msg) };
    }
    return { ok: true, upvoted: Boolean(data?.upvoted), upvotes: Number(data?.upvotes || 0) };
  } catch {
    return { ok: false, error: "Could not upvote comment. Check your connection." };
  }
}

export async function fetchHiddenWayIds(): Promise<string[]> {
  const token = await getAccessToken().catch(() => null);
  if (!token) return [];
  const res = await fetch(`${MCP_ORIGIN}/v1/goals/feed/hidden`, {
    headers: { Accept: "application/json", Authorization: `Bearer ${token}` },
    cache: "no-store",
  }).catch(() => null);
  if (!res?.ok) return [];
  const data = await res.json().catch(() => null);
  return Array.isArray(data?.hidden_ids) ? (data.hidden_ids as string[]) : [];
}

export type SocialNotification = {
  id: string;
  actor_id: string;
  actor_name: string;
  actor_handle?: string | null;
  kind: "like" | "repost" | "comment" | "comment_upvote";
  submission_id: string;
  comment_id?: string | null;
  goal_name: string;
  excerpt?: string | null;
  read: boolean;
  created_at?: string;
};

export async function fetchNotifications(
  limit = 50,
): Promise<{ unread_count: number; notifications: SocialNotification[] }> {
  const token = await getAccessToken().catch(() => null);
  if (!token) return { unread_count: 0, notifications: [] };
  const res = await fetch(`${MCP_ORIGIN}/v1/goals/notifications?limit=${limit}`, {
    headers: { Accept: "application/json", Authorization: `Bearer ${token}` },
    cache: "no-store",
  }).catch(() => null);
  if (!res?.ok) return { unread_count: 0, notifications: [] };
  const data = await res.json().catch(() => null);
  return {
    unread_count: Number(data?.unread_count || 0),
    notifications: Array.isArray(data?.notifications) ? (data.notifications as SocialNotification[]) : [],
  };
}

/**
 * Subscribe to the authenticated SSE stream `/v1/goals/notifications/stream`.
 * Uses fetch() ReadableStream so the Bearer token stays in the Authorization header (never in a URL).
 * Automatically reconnects with exponential backoff on disconnect.
 */
export function subscribeLiveNotifications(handlers: {
  onUnread?: (count: number) => void;
  onNotification?: (notif: SocialNotification) => void;
}): () => void {
  let stopped = false;
  let ac: AbortController | null = null;
  let retryTimer: ReturnType<typeof setTimeout> | null = null;
  let attempt = 0;

  const scheduleReconnect = () => {
    if (stopped) return;
    const delay = Math.min(30_000, 1500 * Math.pow(2, Math.min(attempt, 4)));
    attempt += 1;
    retryTimer = setTimeout(() => {
      void connect();
    }, delay);
  };

  const connect = async () => {
    if (stopped) return;
    const token = await getAccessToken().catch(() => null);
    if (!token || stopped) return;

    ac = new AbortController();
    try {
      const res = await fetch(`${MCP_ORIGIN}/v1/goals/notifications/stream`, {
        headers: {
          Accept: "text/event-stream",
          Authorization: `Bearer ${token}`,
        },
        cache: "no-store",
        signal: ac.signal,
      });
      if (!res.ok || !res.body) {
        if (res.status === 401 || res.status === 403) return;
        scheduleReconnect();
        return;
      }
      attempt = 0;
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";

      while (!stopped) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        let idx = buf.indexOf("\n\n");
        while (idx !== -1) {
          const block = buf.slice(0, idx);
          buf = buf.slice(idx + 2);
          idx = buf.indexOf("\n\n");
          if (!block.trim() || block.startsWith(":")) continue;

          let eventName = "message";
          const dataLines: string[] = [];
          for (const line of block.split("\n")) {
            if (line.startsWith("event:")) eventName = line.slice(6).trim();
            else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
          }
          const raw = dataLines.join("\n");
          if (!raw) continue;
          try {
            const parsed = JSON.parse(raw);
            if (eventName === "unread" && typeof parsed?.unread_count === "number") {
              handlers.onUnread?.(parsed.unread_count);
            } else if (eventName === "notification" && parsed?.id) {
              const notif = parsed as SocialNotification;
              handlers.onNotification?.(notif);
              if (typeof window !== "undefined") {
                window.dispatchEvent(new CustomEvent("kell:notification-new", { detail: notif }));
              }
            }
          } catch {
            /* ignore malformed frame */
          }
        }
      }
    } catch {
      /* aborted or network drop */
    }
    if (!stopped) scheduleReconnect();
  };

  void connect();

  return () => {
    stopped = true;
    if (retryTimer) clearTimeout(retryTimer);
    if (ac) ac.abort();
  };
}

export async function markNotificationsRead(id?: string): Promise<number> {
  const token = await getAccessToken().catch(() => null);
  if (!token) return 0;
  const res = await fetch(`${MCP_ORIGIN}/v1/goals/notifications/read`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify(id ? { id } : {}),
  }).catch(() => null);
  const data = await res?.json().catch(() => null);
  const unread = Number(data?.unread_count ?? 0);
  if (typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent("kell:notifications-read", { detail: unread }));
  }
  return unread;
}

export type ProfileCollectionItem = {
  id: string;
  goal_id?: string | null;
  goal_name: string;
  description: string;
  step_count: number;
  creator: {
    sub?: string | null;
    display_name?: string | null;
    username?: string | null;
  };
  reacted_at?: string;
  created_at?: string;
};

export type ProfileCollections = {
  saved: ProfileCollectionItem[];
  liked: ProfileCollectionItem[];
  reposted: ProfileCollectionItem[];
};

export async function fetchProfileCollections(limit = 50): Promise<ProfileCollections> {
  const token = await getAccessToken().catch(() => null);
  if (!token) return { saved: [], liked: [], reposted: [] };
  const res = await fetch(`${MCP_ORIGIN}/v1/goals/profile/saved?limit=${limit}`, {
    headers: { Accept: "application/json", Authorization: `Bearer ${token}` },
    cache: "no-store",
  }).catch(() => null);
  if (!res?.ok) return { saved: [], liked: [], reposted: [] };
  const data = await res.json().catch(() => null);
  return {
    saved: Array.isArray(data?.saved) ? (data.saved as ProfileCollectionItem[]) : [],
    liked: Array.isArray(data?.liked) ? (data.liked as ProfileCollectionItem[]) : [],
    reposted: Array.isArray(data?.reposted) ? (data.reposted as ProfileCollectionItem[]) : [],
  };
}

export async function postWayComment(
  wayId: string,
  rating: number,
  body: string,
): Promise<{ ok: true } | { ok: false; error: string; needsSignIn?: boolean }> {
  const res = await postWayDiscussionComment(wayId, body, { rating });
  return res.ok ? { ok: true } : res;
}

export function goalHrefForWay(way: PublicWay, resolvedGoalId?: string | null): string {
  const idOrSlug = resolvedGoalId || way.id;
  const params = new URLSearchParams();
  if (way.goal_name) params.set("name", way.goal_name);
  if (way.description) params.set("desc", way.description.slice(0, 240));
  if (resolvedGoalId) params.set("gid", resolvedGoalId);
  return `/goal/${encodeURIComponent(idOrSlug)}?${params.toString()}`;
}

export function formatRelativeTime(iso?: string | null): string {
  if (!iso) return "";
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return "";
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (diffSec < 60) return "just now";
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `${mins}m`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h`;
  const days = Math.floor(hrs / 24);
  if (days < 30) return `${days}d`;
  return new Date(ts).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export function initialsOf(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return "?";
  return (parts.length > 1 ? `${parts[0][0]}${parts[parts.length - 1][0]}` : parts[0].slice(0, 2)).toUpperCase();
}

export function outputSnippetOf(sample: ExampleRunData | null): {
  kind: string;
  text: string;
  count: number;
  pdfUrl: string | null;
} | null {
  if (!sample) return null;
  const outputs = Array.isArray(sample.outputs) ? sample.outputs : [];
  const primary =
    typeof sample.primary_index === "number" && outputs[sample.primary_index]
      ? outputs[sample.primary_index]
      : outputs[outputs.length - 1];
  const raw = (primary?.content || sample.content || sample.preview || "").trim();
  const pdfUrl = primary?.pdf_url || outputs.find((o) => o.pdf_url)?.pdf_url || null;
  if (!raw && !pdfUrl && !sample.html) return null;
  const clean = raw
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/[#*_>`]/g, "")
    .replace(/\s+/g, " ")
    .trim();
  return {
    kind: (primary?.output_kind || sample.output_kind || "markdown").toLowerCase(),
    text: clean.slice(0, 320),
    count: outputs.length || 1,
    pdfUrl,
  };
}
