"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import LoadMore from "@/components/LoadMore";
import { usePublicWays } from "@/lib/use-public-ways";
import { fetchRankedDirectory, type RankedDirectoryResponse } from "@/lib/slice28-client";
import { useVisibleImpression } from "@/lib/useVisibleImpression";
import { goalHrefForWay } from "@/lib/feed-enrichment";
import { springVars } from "@/lib/chat/spring";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import { ArrowLeftIcon, ArrowRightIcon } from "@/components/feed/FeedIcons";
import "@/components/feed/feed.css";
import "../task/route.css";

type DirectoryGoal = {
  key: string;
  name: string;
  description: string;
  href: string;
  wayCount: number;
  unresolved?: boolean;
};

function DirectoryGoalRow({
  goal,
  rankIndex,
  requestId,
}: {
  goal: DirectoryGoal;
  rankIndex: number;
  requestId?: string;
}) {
  const impressionRef = useVisibleImpression<HTMLLIElement>({
    requestId: requestId || "",
    surface: "directory",
    subjectType: "goal",
    subjectId: goal.key,
    position: rankIndex,
    enabled: Boolean(requestId),
  });
  return (
    <li className="kf-dir-row" ref={impressionRef}>
      <span className="kf-rank-num">#{rankIndex + 1}</span>
      <div style={{ minWidth: 0 }}>
        <h2 className="kf-dir-title">
          <Link href={goal.href}>{goal.name}</Link>
        </h2>
        <p className="kf-dir-desc">{goal.description}</p>
        <span className="caption">
          {goal.unresolved
            ? "Unresolved goal · no qualified procedure yet"
            : `${goal.wayCount} procedure${goal.wayCount === 1 ? "" : "s"}`}
        </span>
      </div>
      <div className="kf-dir-rels">
        <Link
          href={goal.href}
          className="kf-nav-pill"
          title={`Specializes of ${goal.name}`}
          aria-label={`Specializes of ${goal.name}`}
        >
          <ArrowLeftIcon size={13} />
          <span>Specializes</span>
        </Link>
        <Link
          href={goal.href}
          className="kf-nav-pill"
          title={`Generalises of ${goal.name}`}
          aria-label={`Generalises of ${goal.name}`}
        >
          <span>Generalises</span>
          <ArrowRightIcon size={13} />
        </Link>
      </div>
    </li>
  );
}

/**
 * Part 5 — Goal Directory (`/goals`):
 * Continuous ranked list of Goals (no boxy cards, hairline dividers):
 * - Left/Main: Rank, Goal title, truncated description (2 lines), procedure count
 * - Right side: Sleek `Specializes` and `Generalises` icon buttons.
 */
export default function GoalsIndexPage() {
  const [query, setQuery] = useState("");
  const [unresolvedOnly, setUnresolvedOnly] = useState(false);
  const [rankedDir, setRankedDir] = useState<RankedDirectoryResponse | null>(null);
  const publicWays = usePublicWays(20);
  const motionVars = useMemo(() => springVars(), []);
  const slide = useSlideHighlight();

  function loadDirectory(q: string, unresolved: boolean) {
    void publicWays.load(q);
    void fetchRankedDirectory({ q, unresolvedOnly: unresolved, limit: 20 }).then((res) => {
      setRankedDir(res && res.items.length > 0 ? res : null);
    });
  }

  useEffect(() => {
    loadDirectory("", false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function run(e: React.FormEvent) {
    e.preventDefault();
    loadDirectory(query, unresolvedOnly);
  }

  function toggleUnresolved() {
    const next = !unresolvedOnly;
    setUnresolvedOnly(next);
    loadDirectory(query, next);
  }

  const goals = useMemo<DirectoryGoal[]>(() => {
    if (rankedDir && rankedDir.items.length > 0) {
      return rankedDir.items.map((item) => ({
        key: item.goal_id,
        name: item.canonical_name,
        description:
          item.short_description ||
          (item.unresolved
            ? "Open canonical Goal awaiting a qualified procedure."
            : "Canonical Goal with ranked procedures and verified outcomes."),
        href: `/goal/${encodeURIComponent(item.goal_id)}?name=${encodeURIComponent(item.canonical_name)}&gid=${encodeURIComponent(item.goal_id)}`,
        wayCount: item.qualified_supply,
        unresolved: item.unresolved,
      }));
    }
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
    const list = Array.from(map.values()).sort((a, b) => b.wayCount - a.wayCount);
    return unresolvedOnly ? list.filter((g) => g.wayCount === 0) : list;
  }, [publicWays.goals, publicWays.ways, rankedDir, unresolvedOnly]);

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
        <button
          type="button"
          className={unresolvedOnly ? "btn-ink" : "btn-line"}
          aria-pressed={unresolvedOnly}
          onClick={toggleUnresolved}
          title="Filter to canonical Goals without a qualified procedure yet"
        >
          Unresolved
        </button>
      </form>

      <div style={{ gridColumn: "1 / -1", maxWidth: 820, width: "100%", margin: "24px auto 0" }}>
        {publicWays.state === "loading" && !rankedDir && <p className="route-note" role="status" style={{ textAlign: "center" }}>Loading Goal directory…</p>}
        {publicWays.state === "ok" && goals.length === 0 && (
          <p className="route-note" style={{ textAlign: "center" }}>No Goals match that query yet.</p>
        )}

        {goals.length > 0 && (
          <ol
            ref={slide(".kf-dir-row")}
            className="kf-ranked-list kf-feed-stage kell-slide"
            aria-label="Ranked Goals"
          >
            {goals.map((g, idx) => (
              <DirectoryGoalRow
                key={g.key}
                goal={g}
                rankIndex={idx}
                requestId={rankedDir?.request_id}
              />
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
