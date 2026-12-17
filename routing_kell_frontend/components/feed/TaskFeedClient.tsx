"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import LoadMore from "@/components/LoadMore";
import type { PublicWay } from "@/lib/public-ways";
import { usePublicWays } from "@/lib/use-public-ways";
import { fetchRankedFeed, type RankedFeedResponse } from "@/lib/slice28-client";
import { springVars } from "@/lib/chat/spring";
import GoalFeed, { type FeedRankMeta } from "@/components/feed/GoalFeed";
import { GoalTargetIcon } from "@/components/feed/FeedIcons";
import "@/components/feed/feed.css";
import "@/app/task/route.css";

/**
 * Part 1 — The Goal Feed (`/`, `/task`):
 * Accepts SSR-seeded `initialWays` from `app/page.tsx` (ISR `revalidate: 30`) so the homepage
 * paints immediately with zero client loading waterfall and stays up during origin restarts.
 */
export default function TaskFeedClient({
  initialWays,
  initialHasMore = false,
  initialNextCursor = null,
}: {
  initialWays?: PublicWay[];
  initialHasMore?: boolean;
  initialNextCursor?: string | null;
}) {
  const [query, setQuery] = useState("");
  const [asked, setAsked] = useState("");
  const [activeGoal, setActiveGoal] = useState<{ id: string; name: string } | null>(null);
  const [rankedFeed, setRankedFeed] = useState<RankedFeedResponse | null>(null);
  const publicWays = usePublicWays(12, {
    ways: initialWays,
    hasMore: initialHasMore,
    nextCursor: initialNextCursor,
  });
  const motionVars = useMemo(() => springVars(), []);

  function syncUrl(term: string, goalId: string) {
    const params = new URLSearchParams();
    if (goalId) params.set("goal", goalId);
    if (term) params.set("q", term);
    const qs = params.toString();
    const base = window.location.pathname === "/" ? "/" : "/task";
    window.history.replaceState(null, "", qs ? `${base}?${qs}` : base);
  }

  function load(term: string, goal: { id: string; name: string } | null = null) {
    const normalized = term.trim();
    setAsked(normalized);
    setActiveGoal(goal);
    syncUrl(normalized, goal?.id || "");
    void publicWays.load(normalized, goal?.id || "");
    if (!goal?.id) {
      void fetchRankedFeed({ q: normalized, limit: 20 }).then((res) => {
        setRankedFeed(res && res.items.length > 0 ? res : null);
      });
    } else {
      setRankedFeed(null);
    }
  }

  const { orderedWays, rankMetaByWayId } = useMemo(() => {
    if (!rankedFeed || rankedFeed.items.length === 0) {
      return { orderedWays: publicWays.ways, rankMetaByWayId: undefined };
    }
    const byId = new Map(publicWays.ways.map((w) => [w.id, w]));
    const ordered: typeof publicWays.ways = [];
    const seen = new Set<string>();
    const meta: Record<string, FeedRankMeta> = {};

    rankedFeed.items.forEach((item, idx) => {
      const targetId = item.linked_procedure_id || item.procedure_id || item.id;
      const matched = byId.get(targetId) || byId.get(item.id);
      if (matched && !seen.has(matched.id)) {
        seen.add(matched.id);
        ordered.push(matched);
        meta[matched.id] = {
          postId: item.id,
          position: idx,
          reasonCodes: item.reason_codes,
        };
      }
    });
    for (const w of publicWays.ways) {
      if (!seen.has(w.id)) ordered.push(w);
    }
    return { orderedWays: ordered, rankMetaByWayId: meta };
  }, [publicWays.ways, rankedFeed]);

  function run(event: React.FormEvent) {
    event.preventDefault();
    load(query, activeGoal);
  }

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const q = params.get("q") || "";
    const goalId = (params.get("goal") || "").trim();
    if (q || goalId) {
      setQuery(q);
      load(q, goalId ? { id: goalId, name: q } : null);
      return;
    }
    // If SSR already provided the default page, skip redundant client fetch and only layer ranking metadata.
    if (initialWays && initialWays.length > 0) {
      void fetchRankedFeed({ q: "", limit: 20 }).then((res) => {
        if (res && res.items.length > 0) setRankedFeed(res);
      });
      return;
    }
    load("", null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <section className="frame grid task-top" style={{ ...motionVars, paddingBottom: 120 }}>
      <h1 className="visually-hidden">Goal Feed</h1>
      <form className="task-search" onSubmit={run} role="search">
        <label htmlFor="route-goal" className="visually-hidden">Search Goals and Procedures</label>
        <svg className="task-search-ic" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
          strokeWidth="1.8" strokeLinecap="round" aria-hidden="true"><circle cx="11" cy="11" r="7" /><path d="M20 20l-3.5-3.5" /></svg>
        <input
          id="route-goal"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Search Goals or procedures…"
          autoComplete="off"
        />
        <button className="btn-ink" type="submit">Search</button>
      </form>

      {(asked || activeGoal) && (
        <div className="task-goals" aria-label="Active search filter">
          <span className="task-goal task-goal-active" role="status">
            <span>{activeGoal ? activeGoal.name || "Goal" : `“${asked}”`}</span>
            <button
              type="button"
              className="task-goal-clear"
              aria-label="Clear search"
              onClick={() => { setQuery(""); load(""); }}
            >
              ×
            </button>
          </span>
        </div>
      )}

      <section aria-label="Goal and Procedure results" style={{ marginTop: 18, gridColumn: "1 / -1" }}>
        {publicWays.state === "loading" && <p className="route-note" role="status" style={{ textAlign: "center" }}>Loading feed…</p>}
        {publicWays.state === "error" && <p className="route-note" style={{ textAlign: "center" }}>The feed could not be reached.</p>}

        {/* Render matching Goals as full feed cards (identical visual weight to Procedure cards) */}
        {asked && publicWays.goals.filter((g) => g.id !== activeGoal?.id).length > 0 && (
          <div className="kf-stream kf-feed-stage" aria-label="Matching Goals">
            {publicWays.goals
              .filter((g) => g.id !== activeGoal?.id)
              .map((goal) => {
                const goalHref = `/goal/${encodeURIComponent(goal.id)}?name=${encodeURIComponent(goal.canonical_name)}&gid=${encodeURIComponent(goal.id)}`;
                return (
                  <article key={goal.id} className="kf-post">
                    <div className="kf-avatar" aria-hidden="true">
                      <GoalTargetIcon />
                    </div>
                    <div style={{ minWidth: 0 }}>
                      <header className="kf-post-head">
                        <div className="kf-author-line">
                          <strong>Goal</strong>
                          <span>· {goal.procedure_count} procedure{goal.procedure_count === 1 ? "" : "s"}</span>
                        </div>
                      </header>
                      <Link href={goalHref} style={{ textDecoration: "none", color: "inherit", display: "block", marginTop: 4 }}>
                        <h2 style={{ margin: "0 0 6px", fontSize: "var(--kf-text-title-sm)", lineHeight: 1.28, fontWeight: 500 }}>
                          {goal.canonical_name}
                        </h2>
                        <p style={{ margin: 0, fontSize: "var(--kf-text-body)", color: "var(--grey)", lineHeight: 1.5 }}>
                          {goal.aliases && goal.aliases.length > 0
                            ? `Also known as ${goal.aliases.slice(0, 3).join(", ")}.`
                            : "Canonical Goal with ranked procedures and verified outcomes."}
                        </p>
                      </Link>
                      <div className="kf-icon-bar" style={{ marginTop: 12 }}>
                        <div className="kf-icon-group">
                          <Link href={goalHref} className="kf-nav-pill" title="Open Goal page">
                            <GoalTargetIcon />
                            <span>Open Goal</span>
                          </Link>
                        </div>
                      </div>
                    </div>
                  </article>
                );
              })}
          </div>
        )}

        {publicWays.state === "ok" &&
          orderedWays.length === 0 &&
          (!asked || publicWays.goals.filter((g) => g.id !== activeGoal?.id).length === 0) && (
            <div className="route-note" style={{ display: "flex", justifyContent: "center", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
              <span>No matching Goals or procedures for {asked ? `“${asked}”` : "that"} yet.</span>
              {asked && (
                <button type="button" className="btn-line" onClick={() => { setQuery(""); load(""); }}>
                  Show all
                </button>
              )}
            </div>
          )}

        {orderedWays.length > 0 && (
          <GoalFeed
            ways={orderedWays}
            rankingRequestId={rankedFeed?.request_id}
            rankMetaByWayId={rankMetaByWayId}
          />
        )}

        {publicWays.state === "ok" && (
          <LoadMore hasMore={publicWays.hasMore} busy={publicWays.loadingMore} onMore={publicWays.more} />
        )}
      </section>
    </section>
  );
}
