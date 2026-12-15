"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import LoadMore from "@/components/LoadMore";
import { usePublicWays } from "@/lib/use-public-ways";
import { goalHrefForWay } from "@/lib/feed-enrichment";
import { springVars } from "@/lib/chat/spring";
import { ArrowLeftIcon, ArrowRightIcon } from "@/components/feed/FeedIcons";
import "@/components/feed/feed.css";
import "../task/route.css";

type DirectoryGoal = {
  key: string;
  name: string;
  description: string;
  href: string;
  wayCount: number;
};

/**
 * Part 5 — Goal Directory (`/goals`):
 * Continuous ranked list of Goals (no boxy cards, hairline dividers):
 * - Left/Main: Rank, Goal title, truncated description (2 lines), procedure count
 * - Right side: Sleek `Specializes` and `Generalises` icon buttons.
 */
export default function GoalsIndexPage() {
  const [query, setQuery] = useState("");
  const publicWays = usePublicWays(20);
  const motionVars = useMemo(() => springVars(), []);

  useEffect(() => {
    void publicWays.load("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function run(e: React.FormEvent) {
    e.preventDefault();
    void publicWays.load(query);
  }

  const goals = useMemo<DirectoryGoal[]>(() => {
    const map = new Map<string, DirectoryGoal>();
    for (const g of publicWays.goals) {
      const k = g.canonical_name.trim().toLowerCase();
      map.set(k, {
        key: g.id,
        name: g.canonical_name,
        description: g.aliases?.length
          ? `Also known as ${g.aliases.slice(0, 3).join(", ")}.`
          : "Canonical Goal with ranked procedures and verified outcomes.",
        href: `/goal/${encodeURIComponent(g.id)}?name=${encodeURIComponent(g.canonical_name)}&gid=${encodeURIComponent(g.id)}`,
        wayCount: g.procedure_count,
      });
    }
    for (const w of publicWays.ways) {
      const k = w.goal_name.trim().toLowerCase();
      const existing = map.get(k);
      if (existing) {
        existing.wayCount += 1;
        if (!existing.description || existing.description.startsWith("Canonical Goal")) {
          existing.description = w.description || existing.description;
        }
      } else {
        map.set(k, {
          key: w.id,
          name: w.goal_name,
          description: w.description || "Ranked procedures and verified outcomes for this Goal.",
          href: goalHrefForWay(w),
          wayCount: 1,
        });
      }
    }
    return Array.from(map.values()).sort((a, b) => b.wayCount - a.wayCount);
  }, [publicWays.goals, publicWays.ways]);

  return (
    <section className="frame grid task-top" style={{ ...motionVars, paddingBottom: 120 }}>
      <h1 className="visually-hidden">Goal Directory</h1>

      <form className="task-search" onSubmit={run} role="search">
        <label htmlFor="goals-search" className="visually-hidden">Search Goals</label>
        <svg className="task-search-ic" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
          strokeWidth="1.8" strokeLinecap="round" aria-hidden="true"><circle cx="11" cy="11" r="7" /><path d="M20 20l-3.5-3.5" /></svg>
        <input
          id="goals-search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search Goal directory…"
          autoComplete="off"
        />
        <button className="btn-ink" type="submit">Search</button>
      </form>

      <div style={{ gridColumn: "1 / -1", maxWidth: 820, width: "100%", margin: "24px auto 0" }}>
        {publicWays.state === "loading" && <p className="route-note" role="status" style={{ textAlign: "center" }}>Loading Goal directory…</p>}
        {publicWays.state === "ok" && goals.length === 0 && (
          <p className="route-note" style={{ textAlign: "center" }}>No Goals match that query yet.</p>
        )}

        {goals.length > 0 && (
          <ol className="kf-ranked-list kf-feed-stage" aria-label="Ranked Goals">
            {goals.map((g, idx) => (
              <li key={g.key} className="kf-dir-row">
                <span className="kf-rank-num">#{idx + 1}</span>
                <div style={{ minWidth: 0 }}>
                  <h2 className="kf-dir-title">
                    <Link href={g.href}>{g.name}</Link>
                  </h2>
                  <p className="kf-dir-desc">{g.description}</p>
                  <span className="caption">
                    {g.wayCount} procedure{g.wayCount === 1 ? "" : "s"}
                  </span>
                </div>
                <div className="kf-dir-rels">
                  <Link
                    href={g.href}
                    className="kf-nav-pill"
                    title={`Specializes of ${g.name}`}
                    aria-label={`Specializes of ${g.name}`}
                  >
                    <ArrowLeftIcon size={13} />
                    <span>Specializes</span>
                  </Link>
                  <Link
                    href={g.href}
                    className="kf-nav-pill"
                    title={`Generalises of ${g.name}`}
                    aria-label={`Generalises of ${g.name}`}
                  >
                    <span>Generalises</span>
                    <ArrowRightIcon size={13} />
                  </Link>
                </div>
              </li>
            ))}
          </ol>
        )}

        {publicWays.state === "ok" && (
          <LoadMore
            hasMore={publicWays.hasMore}
            busy={publicWays.loadingMore}
            onMore={publicWays.more}
            label="more Goals"
          />
        )}
      </div>
    </section>
  );
}
