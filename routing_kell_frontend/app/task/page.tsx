"use client";
import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import LoadMore from "@/components/LoadMore";
import { usePublicWays } from "@/lib/use-public-ways";
import { priceLabel } from "@/lib/way-rate";
import { MCP_ORIGIN } from "@/lib/connector";
import WayThumb from "@/components/way/WayThumb";
import PersonAvatar from "@/components/chat/PersonAvatar";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import { springVars } from "@/lib/chat/spring";
import RedditFeed from "@/components/feed/RedditFeed";
import TwitterFeed from "@/components/feed/TwitterFeed";
import "@/components/feed/feed.css";
import "./route.css";

type FeedView = "reddit" | "twitter" | "current";

const VIEW_STORAGE_KEY = "kell:feed-view";

function parseView(raw: string | null): FeedView | null {
  if (raw === "reddit" || raw === "twitter" || raw === "current") return raw;
  return null;
}

function initialsOf(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return "?";
  return (parts.length > 1 ? `${parts[0][0]}${parts[parts.length - 1][0]}` : parts[0].slice(0, 2)).toUpperCase();
}

/** What people come here for, as a one-click search. */
const EXAMPLES = [
  "market research report",
  "research talk with slides",
  "NeurIPS paper report",
  "research manuscript",
];

/**
 * The Goal-first main feed & Ways catalogue (`/`, `/task`):
 * Supports 3 switchable views above the feed via a Liquid Glass segmented toggle:
 *   1) Reddit  — Goal as post title, outputs inline, procedure description as body, inline discussion thread + View procedure CTA
 *   2) Twitter — Procedures + outcomes, visual + PDF/text output attachments, top comment + author
 *   3) Current — Compact card grid with descriptions removed
 */
export default function TaskPage() {
  const [query, setQuery] = useState("");
  const [asked, setAsked] = useState("");
  const [activeGoal, setActiveGoal] = useState<{ id: string; name: string } | null>(null);
  const [view, setView] = useState<FeedView>("reddit");
  const publicWays = usePublicWays();
  const slide = useSlideHighlight();
  const motionVars = useMemo(() => springVars(), []);

  /** Keep ?goal=<id>&q=<name>&view=<mode> in step with what is on screen (shareable, survives reload). */
  function syncUrl(term: string, goalId: string, nextView: FeedView) {
    const params = new URLSearchParams();
    if (goalId) params.set("goal", goalId);
    if (term) params.set("q", term);
    if (nextView) params.set("view", nextView);
    const qs = params.toString();
    const base = window.location.pathname === "/" ? "/" : "/task";
    window.history.replaceState(null, "", qs ? `${base}?${qs}` : base);
  }

  function load(term: string, goal: { id: string; name: string } | null = null, nextView: FeedView = view) {
    const normalized = term.trim();
    setAsked(normalized);
    setActiveGoal(goal);
    syncUrl(normalized, goal?.id || "", nextView);
    void publicWays.load(normalized, goal?.id || "");
  }

  function switchView(nextView: FeedView) {
    setView(nextView);
    try {
      window.localStorage.setItem(VIEW_STORAGE_KEY, nextView);
    } catch {
      /* ignore storage errors */
    }
    syncUrl(asked, activeGoal?.id || "", nextView);
  }

  function run(event: React.FormEvent) {
    event.preventDefault();
    load(query, activeGoal, view);
  }

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const q = params.get("q") || "";
    const goalId = (params.get("goal") || "").trim();
    const urlView = parseView(params.get("view"));
    let storedView: FeedView | null = null;
    try {
      storedView = parseView(window.localStorage.getItem(VIEW_STORAGE_KEY));
    } catch {
      /* ignore */
    }
    const initialView: FeedView = urlView || storedView || "reddit";
    setView(initialView);
    setQuery(q);
    load(q, goalId ? { id: goalId, name: q } : null, initialView);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <>
      <section className="frame grid task-top" style={{ ...motionVars, paddingBottom: 120 }}>
        <h1 className="visually-hidden">Explore Goals and Ways</h1>
        <form className="task-search" onSubmit={run} role="search">
          <label htmlFor="route-goal" className="visually-hidden">Search Goals and Ways</label>
          <svg className="task-search-ic" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
            strokeWidth="1.8" strokeLinecap="round" aria-hidden="true"><circle cx="11" cy="11" r="7" /><path d="M20 20l-3.5-3.5" /></svg>
          <input
            id="route-goal"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search Goals or Ways, e.g. a market research report"
            autoComplete="off"
          />
          <button className="btn-ink" type="submit">Search</button>
        </form>

        {!asked && !activeGoal && (
          <div className="task-chips" aria-label="Try">
            {EXAMPLES.map((example) => (
              <button key={example} type="button" onClick={() => { setQuery(example); load(example); }}>
                {example}
              </button>
            ))}
          </div>
        )}

        {/* After a search, default suggestions go away and are replaced by the active search chip + live matching Goals. */}
        {(asked || activeGoal || publicWays.goals.length > 0) && (
          <div className="task-goals" aria-label="Search filters and matching Goals">
            {(activeGoal || asked) && (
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
            )}
            {publicWays.goals.filter((goal) => goal.id !== activeGoal?.id).map((goal) => (
              <Link
                key={goal.id}
                className="task-goal"
                href={`/goal/${encodeURIComponent(goal.id)}?name=${encodeURIComponent(goal.canonical_name)}&gid=${encodeURIComponent(goal.id)}`}
              >
                <span>{goal.canonical_name}</span>
                <small>{goal.procedure_count} {goal.procedure_count === 1 ? "Way" : "Ways"}</small>
              </Link>
            ))}
          </div>
        )}

        <section aria-labelledby="h-ways" style={{ marginTop: 28, gridColumn: "1 / -1" }}>
          <div className="kf-toolbar">
            <div style={{ display: "flex", alignItems: "baseline", gap: 12, flexWrap: "wrap" }}>
              <h2 id="h-ways" className="h2" style={{ margin: 0 }}>
                {view === "current" ? "Ways" : "Goals"}
              </h2>
              <span className="caption">
                {publicWays.state === "loading" ? "searching…" : publicWays.ways.length ? `${publicWays.ways.length} shown` : ""}
              </span>
            </div>

            {/* 3-View Liquid Glass Segmented Toggle (docs/design.md §2.1 & docs/ios_animation.md §4.2) */}
            <div
              className="kf-seg dg-slide"
              role="tablist"
              aria-label="Feed layout view"
              ref={slide('[role="tab"]')}
            >
              {(
                [
                  { id: "reddit", label: "Reddit" },
                  { id: "twitter", label: "Twitter" },
                  { id: "current", label: "Current" },
                ] as const
              ).map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  className="kf-seg-btn"
                  aria-selected={view === tab.id}
                  data-active={view === tab.id ? "true" : "false"}
                  onClick={() => switchView(tab.id)}
                >
                  {tab.label}
                </button>
              ))}
            </div>
          </div>

          {publicWays.state === "loading" && <p className="route-note" role="status">Searching published Goals and Ways…</p>}
          {publicWays.state === "error" && <p className="route-note">The catalogue could not be reached.</p>}
          {publicWays.state === "ok" && publicWays.ways.length === 0 && (
            <div className="route-note" style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
              <span>No published Way matches {asked ? `“${asked}”` : "that"} yet.</span>
              {asked && (
                <button type="button" className="btn-line" onClick={() => { setQuery(""); load(""); }}>
                  Show all Ways
                </button>
              )}
            </div>
          )}

          {publicWays.ways.length > 0 && view === "reddit" && (
            <RedditFeed key="feed-reddit" ways={publicWays.ways} />
          )}

          {publicWays.ways.length > 0 && view === "twitter" && (
            <TwitterFeed key="feed-twitter" ways={publicWays.ways} goals={publicWays.goals} />
          )}

          {publicWays.ways.length > 0 && view === "current" && (
            <div
              key="feed-current"
              className="kf-feed-stage"
              style={{
                gridColumn: "1 / -1",
                display: "grid",
                gridTemplateColumns: "repeat(auto-fill, minmax(280px, 1fr))",
                gap: "28px 24px",
                marginTop: 16,
                alignItems: "stretch",
              }}
            >
              {publicWays.ways.map((way) => {
                const price = way.price_paise && way.price_paise > 0 ? priceLabel(way.price_paise, way.price_currency) : null;
                const creatorName = way.creator?.display_name || way.creator?.username || "kell creator";
                const creatorSub = way.creator?.sub || undefined;
                return (
                  <Link
                    key={way.id}
                    href={`/way/${encodeURIComponent(way.id)}`}
                    className="route-goal way-card"
                  >
                    <WayThumb url={way.thumb_url} title={way.goal_name} className="way-card-thumb" />
                    <header className="way-card-head">
                      <span className="way-card-price-box" title={price ? `${price} per run` : "Free"}>
                        {price ?? "Free"}
                      </span>
                      <h2 className="way-card-title">{way.goal_name}</h2>
                      <PersonAvatar
                        sub={creatorSub}
                        selfSub=""
                        initials={initialsOf(creatorName)}
                        photoUrl={creatorSub ? `${MCP_ORIGIN}/v1/people/${encodeURIComponent(creatorSub)}/photo` : null}
                        className="way-card-avatar"
                      />
                      <div className="way-card-copy">
                        <p className="way-card-byline">
                          <span>{creatorName}</span>
                        </p>
                        <span className="caption">{way.mode_label || way.mode}</span>
                      </div>
                    </header>
                    <div className="route-tool-meta">
                      <span>{way.step_count} step{way.step_count === 1 ? "" : "s"}</span>
                      <span>{way.status === "approved" ? "Approved" : "AI approved"}</span>
                    </div>
                  </Link>
                );
              })}
            </div>
          )}

          {publicWays.state === "ok" && (
            <LoadMore hasMore={publicWays.hasMore} busy={publicWays.loadingMore} onMore={publicWays.more} />
          )}
        </section>
      </section>
    </>
  );
}
