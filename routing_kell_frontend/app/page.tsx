import type { Metadata } from "next";
import TaskFeedClient from "@/components/feed/TaskFeedClient";
import { MCP_ORIGIN } from "@/lib/connector";
import type { PublicWay } from "@/lib/public-ways";

export const metadata: Metadata = {
  title: "keळ — Services as Code",
  description:
    "Browse and run expert-built Ways to get real work done — research reports, slide decks, audits, and deliverables verified end-to-end.",
};

// Slice 30: Next.js App Router ISR — let Next.js coordinate RSC/HTML/Edge caching automatically.
export const revalidate = 30;

async function loadInitialFeed(): Promise<{
  ways: PublicWay[];
  hasMore: boolean;
  nextCursor: string | null;
}> {
  try {
    const res = await fetch(`${MCP_ORIGIN}/v1/goals/submissions/public?limit=12&offset=0`, {
      headers: { Accept: "application/json" },
      next: { revalidate: 30, tags: ["public-feed"] },
    });
    if (!res.ok) return { ways: [], hasMore: false, nextCursor: null };
    const body = (await res.json().catch(() => null)) as {
      ways?: PublicWay[];
      has_more?: boolean;
      next_cursor?: string | null;
    } | null;
    const raw = Array.isArray(body?.ways) ? body.ways : [];
    const ways = raw.map((w) => {
      const c = w.creator as (NonNullable<PublicWay["creator"]> & { name?: string | null }) | null | undefined;
      return c && !c.display_name && c.name ? { ...w, creator: { ...c, display_name: c.name } } : w;
    });
    return {
      ways,
      hasMore: body?.has_more === true,
      nextCursor: typeof body?.next_cursor === "string" ? body.next_cursor : null,
    };
  } catch {
    return { ways: [], hasMore: false, nextCursor: null };
  }
}

/** The front door is the Ways catalogue (owner, 2026-12-05: "users must come to tasks page when they open the website").
 *  What kell is, and its other products, moved to /about. */
export default async function Home() {
  const initial = await loadInitialFeed();
  return (
    <TaskFeedClient
      initialWays={initial.ways}
      initialHasMore={initial.hasMore}
      initialNextCursor={initial.nextCursor}
    />
  );
}
