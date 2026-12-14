"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { usePublicWays } from "@/lib/use-public-ways";
import type { PublicWay } from "@/lib/public-ways";
import { priceLabel } from "@/lib/way-rate";
import { goalHrefForWay } from "@/lib/feed-enrichment";
import { springVars } from "@/lib/chat/spring";
import "@/components/feed/feed.css";
import "../task/route.css";

type GoalSummary = {
  key: string;
  name: string;
  description: string;
  href: string;
  wayCount: number;
  creators: string[];
  topProcedure: PublicWay | null;
};

export default function GoalsIndexPage() {
  const [query, setQuery] = useState("");
  const publicWays = usePublicWays(36);
  const motionVars = useMemo(() => springVars(), []);

  useEffect(() => {
    void publicWays.load("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function run(e: React.FormEvent) {
    e.preventDefault();
    void publicWays.load(query);
  }

  const goals = useMemo<GoalSummary[]>(() => {
    const map = new Map<string, GoalSummary>();
    for (const g of publicWays.goals) {
      const k = g.canonical_name.trim().toLowerCase();
      map.set(k, {
        key: g.id,
        name: g.canonical_name,
        description: g.aliases?.length ? `Also known as: ${g.aliases.slice(0, 3).join(", ")}` : "Canonical Goal feed with community procedures and verified outcomes.",
        href: `/goal/${encodeURIComponent(g.id)}?name=${encodeURIComponent(g.canonical_name)}&gid=${encodeURIComponent(g.id)}`,
        wayCount: g.procedure_count,
        creators: [],
        topProcedure: null,
      });
    }
    for (const w of publicWays.ways) {
      const k = w.goal_name.trim().toLowerCase();
      const creator = w.creator?.display_name || w.creator?.username || "kell creator";
      const existing = map.get(k);
      if (existing) {
        existing.wayCount = Math.max(existing.wayCount, 1);
        if (!existing.description || existing.description.startsWith("Canonical Goal feed")) {
          existing.description = w.description || existing.description;
        }
        if (!existing.topProcedure || (existing.topProcedure.status !== "approved" && w.status === "approved")) {
          existing.topProcedure = w;
        }
        if (!existing.creators.includes(creator)) existing.creators.push(creator);
      } else {
        map.set(k, {
          key: w.id,
          name: w.goal_name,
          description: w.description || "Procedures and verified outcomes for this Goal.",
          href: goalHrefForWay(w),
          wayCount: 1,
          creators: [creator],
          topProcedure: w,
        });
      }
    }
    return Array.from(map.values());
  }, [publicWays.goals, publicWays.ways]);

  return (
    <section className="frame grid task-top" style={{ ...motionVars, paddingBottom: 120 }}>
      <div style={{ gridColumn: "1 / -1", display: "flex", justifyContent: "space-between", alignItems: "flex-end", gap: 16, flexWrap: "wrap", marginBottom: 12 }}>
        <div>
          <span className="kf-goal-kicker">Canonical Objects</span>
          <h1 className="h2" style={{ margin: "4px 0 0" }}>Goals</h1>
        </div>
        <Link href="/task?view=twitter" className="kf-btn-glass">
          ← Back to feed
        </Link>
      </div>

      <form className="task-search" onSubmit={run} role="search">
        <label htmlFor="goals-search" className="visually-hidden">Search Goals</label>
        <svg className="task-search-ic" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
          strokeWidth="1.8" strokeLinecap="round" aria-hidden="true"><circle cx="11" cy="11" r="7" /><path d="M20 20l-3.5-3.5" /></svg>
        <input
          id="goals-search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search canonical Goals…"
          autoComplete="off"
        />
        <button className="btn-ink" type="submit">Search</button>
      </form>

      <div style={{ gridColumn: "1 / -1", marginTop: 24 }}>
        {publicWays.state === "loading" && <p className="route-note" role="status">Loading Goals…</p>}
        {publicWays.state === "ok" && goals.length === 0 && (
          <p className="route-note">No Goals match that query yet.</p>
        )}
        {goals.length > 0 && (
          <div className="kf-goals-grid kf-feed-stage">
            {goals.map((g) => {
              const top = g.topProcedure;
              const topPrice =
                top && top.price_paise && top.price_paise > 0
                  ? priceLabel(top.price_paise, top.price_currency)
                  : "Free";
              const topCreator = top ? top.creator?.display_name || top.creator?.username || "kell creator" : "";
              return (
                <article key={g.key} className="kf-goal-index-card">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                    <span className="kf-kind-badge">Goal</span>
                    <span className="caption">{g.wayCount} procedure{g.wayCount === 1 ? "" : "s"}</span>
                  </div>
                  <h2 className="kf-goal-index-title">
                    <Link href={g.href} style={{ color: "inherit", textDecoration: "none" }}>{g.name}</Link>
                  </h2>
                  <p className="kf-attach-snippet">{g.description}</p>
                  {top && (
                    <Link href={`/way/${encodeURIComponent(top.id)}`} className="kf-attach-output" style={{ marginTop: 4 }}>
                      <div className="kf-attach-badge-row">
                        <span className="kf-kind-badge">Top procedure</span>
                        <span className="kf-pill-price">{topPrice}</span>
                      </div>
                      <p style={{ margin: 0, fontSize: 13.5, fontWeight: 600, color: "var(--ink)" }}>{top.goal_name}</p>
                      <span className="caption">By {topCreator} · {top.step_count} steps</span>
                    </Link>
                  )}
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: "auto", paddingTop: 8 }}>
                    <span className="caption">
                      {g.creators.length > 0 ? `By ${g.creators.slice(0, 2).join(", ")}` : "Community Goal"}
                    </span>
                    <Link href={g.href} className="caption" style={{ color: "var(--ink)", fontWeight: 600, textDecoration: "none" }}>
                      Open Goal feed →
                    </Link>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}
