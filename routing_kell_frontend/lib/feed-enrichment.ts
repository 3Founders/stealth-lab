"use client";

import { useCallback, useEffect, useState } from "react";
import { MCP_ORIGIN } from "@/lib/connector";
import { getAccessToken } from "@/lib/session";
import type { PublicWay } from "@/lib/public-ways";
import type { ExampleRunData } from "@/components/way/ExampleOutputCanvas";

export type FeedReview = {
  id: string;
  author_name?: string | null;
  rating: number;
  body: string;
  created_at?: string;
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
};

async function fetchWayDetailsOnce(wayId: string): Promise<WayFeedDetails> {
  const cached = DETAILS_CACHE.get(wayId);
  if (cached?.loaded) return cached;
  const existing = INFLIGHT.get(wayId);
  if (existing) return existing;

  const task = (async (): Promise<WayFeedDetails> => {
    const [subRes, revRes] = await Promise.all([
      fetch(`${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(wayId)}`, {
        headers: { Accept: "application/json" },
        cache: "no-store",
      }).catch(() => null),
      fetch(`${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(wayId)}/reviews`, {
        headers: { Accept: "application/json" },
        cache: "no-store",
      }).catch(() => null),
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

    let reviews: FeedReview[] = [];
    let reviewCount = 0;
    let averageRating: number | null = null;
    if (revRes?.ok) {
      const body = await revRes.json().catch(() => null);
      if (body && typeof body === "object") {
        reviews = Array.isArray(body.reviews) ? (body.reviews as FeedReview[]) : [];
        reviewCount = Number(body.count || reviews.length || 0);
        averageRating = typeof body.average === "number" ? body.average : null;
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
    };
    DETAILS_CACHE.set(wayId, result);
    INFLIGHT.delete(wayId);
    return result;
  })();

  INFLIGHT.set(wayId, task);
  return task;
}

export function useWayFeedDetails(wayId: string) {
  const [details, setDetails] = useState<WayFeedDetails>(
    () => DETAILS_CACHE.get(wayId) ?? EMPTY_DETAILS,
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
    void fetchWayDetailsOnce(wayId).then((next) => {
      if (live) setDetails(next);
    });
    return () => {
      live = false;
    };
  }, [wayId]);

  return { details, refresh };
}

export async function postWayComment(
  wayId: string,
  rating: number,
  body: string,
): Promise<{ ok: true } | { ok: false; error: string; needsSignIn?: boolean }> {
  const token = await getAccessToken();
  if (!token) {
    return { ok: false, error: "Sign in to join the discussion.", needsSignIn: true };
  }
  try {
    const res = await fetch(
      `${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(wayId)}/reviews`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({ rating, body: body.trim() }),
      },
    );
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const msg = data?.error?.message || data?.error || data?.detail || `Server answered ${res.status}.`;
      return { ok: false, error: String(msg) };
    }
    return { ok: true };
  } catch {
    return { ok: false, error: "Could not post comment. Check your connection." };
  }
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
