"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { MCP_ORIGIN } from "@/lib/connector";
import { listPublicWaysPage, type PublicWay } from "@/lib/public-ways";
import { priceLabel } from "@/lib/way-rate";
import { springVars } from "@/lib/chat/spring";
import PersonAvatar from "@/components/chat/PersonAvatar";
import ExampleOutputCanvas, { type ExampleRunData } from "@/components/way/ExampleOutputCanvas";
import {
  fetchWaySocial,
  formatRelativeTime,
  initialsOf,
  postWayDiscussionComment,
  toggleCommentUpvote,
  toggleWayReaction,
  type FeedOutput,
  type FeedReview,
  type SocialReactionKind,
} from "@/lib/feed-enrichment";
import {
  ArrowLeftIcon,
  ArrowRightIcon,
  BookmarkIcon,
  GoalTargetIcon,
  HeartIcon,
  PlayProcedureIcon,
  RepostIcon,
  UpvoteIcon,
} from "@/components/feed/FeedIcons";
import "@/components/feed/feed.css";

type GoalRelNode = {
  id: string;
  canonical_name: string;
  procedure_count: number;
};

type SolutionDetail = {
  id: string;
  goal_id?: string | null;
  goal_name: string;
  description: string;
  created_at?: string;
  price_paise?: number | null;
  price_currency?: string | null;
  step_count?: number;
  creator?: { sub?: string | null; display_name?: string | null; username?: string | null } | null;
  sample_run?: ExampleRunData | null;
  output?: FeedOutput | null;
};

/**
 * Part 2 — The Solution Page (`/solution/[id]`):
 * - Top left/right horizontal arrows: `← Specializes` and `Generalises →` (open Goal pages)
 * - Reddit-style post: poster details, Goal title, actual procedure description,
 *   button to open the procedure (`/way/[id]`), full rendered output, and Reddit-style discussion below.
 * - Right side panel: ranked list of all other procedures for the same Goal.
 */
export default function SolutionPage({ id }: { id: string }) {
  const motionVars = useMemo(() => springVars(), []);
  const [sol, setSol] = useState<SolutionDetail | null>(null);
  const [reviews, setReviews] = useState<FeedReview[]>([]);
  const [otherWays, setOtherWays] = useState<PublicWay[]>([]);
  const [specializes, setSpecializes] = useState<GoalRelNode[]>([]);
  const [abstracts, setAbstracts] = useState<GoalRelNode[]>([]);
  const [canonicalGoalId, setCanonicalGoalId] = useState<string>("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [liked, setLiked] = useState(false);
  const [reposted, setReposted] = useState(false);
  const [saved, setSaved] = useState(false);
  const [likeCount, setLikeCount] = useState(0);
  const [repostCount, setRepostCount] = useState(0);
  const [draft, setDraft] = useState("");
  const [rating, setRating] = useState(5);
  const [posting, setPosting] = useState(false);
  const [postErr, setPostErr] = useState<string | null>(null);

  async function loadSocial(subId: string) {
    const social = await fetchWaySocial(subId);
    if (social) {
      setReviews(social.comments);
      setLiked(social.viewer.liked);
      setReposted(social.viewer.reposted);
      setSaved(social.viewer.saved);
      setLikeCount(social.counts.likes);
      setRepostCount(social.counts.reposts);
      return;
    }
    try {
      const res = await fetch(
        `${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(subId)}/reviews`,
        { headers: { Accept: "application/json" }, cache: "no-store" },
      );
      if (res.ok) {
        const body = await res.json().catch(() => null);
        setReviews(Array.isArray(body?.reviews) ? (body.reviews as FeedReview[]) : []);
      }
    } catch {
      /* ignore */
    }
  }

  async function handleReaction(kind: Exclude<SocialReactionKind, "hide">) {
    if (!sol) return;
    const prev = { liked, reposted, saved, likeCount, repostCount };
    const nextActive = kind === "like" ? !liked : kind === "repost" ? !reposted : !saved;
    if (kind === "like") {
      setLiked(nextActive);
      setLikeCount((c) => Math.max(0, c + (nextActive ? 1 : -1)));
    } else if (kind === "repost") {
      setReposted(nextActive);
      setRepostCount((c) => Math.max(0, c + (nextActive ? 1 : -1)));
    } else {
      setSaved(nextActive);
    }
    const res = await toggleWayReaction(sol.id, kind, nextActive);
    if (!res.ok) {
      setLiked(prev.liked);
      setReposted(prev.reposted);
      setSaved(prev.saved);
      setLikeCount(prev.likeCount);
      setRepostCount(prev.repostCount);
      if (res.needsSignIn) {
        window.location.assign(`/sign-in?redirect=${encodeURIComponent(window.location.pathname)}`);
      }
      return;
    }
    setLiked(res.viewer.liked);
    setReposted(res.viewer.reposted);
    setSaved(res.viewer.saved);
    setLikeCount(res.counts.likes);
    setRepostCount(res.counts.reposts);
  }

  async function handleUpvote(commentId: string) {
    const prevReviews = reviews;
    const target = reviews.find((r) => r.id === commentId);
    if (!target) return;
    const nextUp = !target.upvoted;
    setReviews((list) =>
      list.map((r) =>
        r.id === commentId
          ? { ...r, upvoted: nextUp, upvotes: Math.max(0, (r.upvotes || 0) + (nextUp ? 1 : -1)) }
          : r,
      ),
    );
    const res = await toggleCommentUpvote(commentId, nextUp);
    if (!res.ok) {
      setReviews(prevReviews);
      if (res.needsSignIn) {
        window.location.assign(`/sign-in?redirect=${encodeURIComponent(window.location.pathname)}`);
      }
      return;
    }
    setReviews((list) =>
      list.map((r) => (r.id === commentId ? { ...r, upvoted: res.upvoted, upvotes: res.upvotes } : r)),
    );
  }

  useEffect(() => {
    let live = true;
    async function loadAll() {
      setLoading(true);
      setError(null);
      const decoded = decodeURIComponent(id);

      const [subRes, relRes] = await Promise.all([
        fetch(`${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(decoded)}`, {
          headers: { Accept: "application/json" },
          cache: "no-store",
        }).catch(() => null),
        fetch(`${MCP_ORIGIN}/v1/goals/public/${encodeURIComponent(decoded)}`, {
          headers: { Accept: "application/json" },
          cache: "no-store",
        }).catch(() => null),
      ]);

      if (!live) return;

      if (!subRes || !subRes.ok) {
        setError("Solution could not be found.");
        setLoading(false);
        return;
      }

      const detail = (await subRes.json().catch(() => null)) as SolutionDetail | null;
      if (!detail || !live) {
        setError("Solution could not be loaded.");
        setLoading(false);
        return;
      }
      setSol(detail);

      let gid = detail.goal_id || "";
      if (relRes?.ok) {
        const relBody = await relRes.json().catch(() => null);
        if (relBody?.goal?.id) gid = String(relBody.goal.id);
        if (live) {
          setSpecializes(Array.isArray(relBody?.specializes) ? relBody.specializes : []);
          setAbstracts(Array.isArray(relBody?.abstracts) ? relBody.abstracts : []);
        }
      }
      setCanonicalGoalId(gid);

      void loadSocial(detail.id || decoded);

      // Load ranked sibling procedures for the same Goal
      const siblings = await listPublicWaysPage(gid ? "" : detail.goal_name, 20, 0, gid);
      if (live && siblings.kind === "ok") {
        const ranked = siblings.data.ways
          .filter((w) => w.id !== detail.id)
          .sort((a, b) => {
            const aApp = a.status === "approved" ? 1 : 0;
            const bApp = b.status === "approved" ? 1 : 0;
            if (bApp !== aApp) return bApp - aApp;
            return (b.step_count || 0) - (a.step_count || 0);
          });
        setOtherWays(ranked);
      }
      setLoading(false);
    }
    void loadAll();
    return () => {
      live = false;
    };
  }, [id]);

  async function submitDiscussion(e: React.FormEvent) {
    e.preventDefault();
    if (!sol || draft.trim().length < 1) {
      setPostErr("Write a comment before posting.");
      return;
    }
    setPosting(true);
    setPostErr(null);
    const res = await postWayDiscussionComment(sol.id, draft, { rating });
    setPosting(false);
    if (!res.ok) {
      if (res.needsSignIn) {
        window.location.assign(`/sign-in?redirect=${encodeURIComponent(window.location.pathname)}`);
        return;
      }
      setPostErr(res.error);
      return;
    }
    setDraft("");
    await loadSocial(sol.id);
  }

  if (loading) {
    return (
      <section className="frame kf-split-shell" style={motionVars}>
        <p className="caption" role="status">Loading solution…</p>
      </section>
    );
  }

  if (error || !sol) {
    return (
      <section className="frame kf-split-shell" style={motionVars}>
        <div>
          <p className="kf-sol-desc">{error || "Solution not found."}</p>
          <Link href="/task" className="kf-nav-pill" style={{ marginTop: 12 }}>← Back to feed</Link>
        </div>
      </section>
    );
  }

  const creatorName = sol.creator?.display_name || sol.creator?.username || "kell creator";
  const creatorHandle = sol.creator?.username ? `@${sol.creator.username}` : "";
  const creatorSub = sol.creator?.sub || undefined;
  const price = sol.price_paise && sol.price_paise > 0 ? priceLabel(sol.price_paise, sol.price_currency || "INR") : "Free";
  const when = formatRelativeTime(sol.created_at);

  const currentGoalHref = `/goal/${encodeURIComponent(canonicalGoalId || sol.id)}?name=${encodeURIComponent(sol.goal_name)}${canonicalGoalId ? `&gid=${encodeURIComponent(canonicalGoalId)}` : ""}`;
  const firstSpec = specializes[0] || null;
  const firstAbs = abstracts[0] || null;
  const specHref = firstSpec
    ? `/goal/${encodeURIComponent(firstSpec.id)}?name=${encodeURIComponent(firstSpec.canonical_name)}&gid=${encodeURIComponent(firstSpec.id)}`
    : currentGoalHref;
  const absHref = firstAbs
    ? `/goal/${encodeURIComponent(firstAbs.id)}?name=${encodeURIComponent(firstAbs.canonical_name)}&gid=${encodeURIComponent(firstAbs.id)}`
    : currentGoalHref;

  const hasSampleOutput = Boolean(
    sol.sample_run &&
      (sol.sample_run.content ||
        sol.sample_run.html ||
        sol.sample_run.preview ||
        (sol.sample_run.outputs && sol.sample_run.outputs.length > 0)),
  );

  return (
    <section className="frame kf-split-shell kf-feed-stage" style={motionVars}>
      {/* Main Reddit-style Solution Column */}
      <article className="kf-sol-main">
        {/* Top horizontal arrows: Left = Specializes, Right = Generalises -> open Goal pages */}
        <nav className="kf-rel-bar" aria-label="Goal hierarchy">
          <Link
            href={specHref}
            className="kf-rel-arrow"
            title={firstSpec ? `Specializes: ${firstSpec.canonical_name}` : "Open Goal page"}
          >
            <ArrowLeftIcon />
            <span>{firstSpec ? `Specializes · ${firstSpec.canonical_name}` : "Specializes"}</span>
          </Link>

          <Link
            href={absHref}
            className="kf-rel-arrow"
            title={firstAbs ? `Generalises: ${firstAbs.canonical_name}` : "Open Goal page"}
          >
            <span>{firstAbs ? `${firstAbs.canonical_name} · Generalises` : "Generalises"}</span>
            <ArrowRightIcon />
          </Link>
        </nav>

        {/* Poster details */}
        <header style={{ display: "flex", alignItems: "center", gap: 12 }}>
          <PersonAvatar
            sub={creatorSub}
            selfSub=""
            initials={initialsOf(creatorName)}
            photoUrl={creatorSub ? `${MCP_ORIGIN}/v1/people/${encodeURIComponent(creatorSub)}/photo` : null}
            className="kf-avatar"
          />
          <div className="kf-author-line">
            <strong>{creatorName}</strong>
            {creatorHandle && <span>{creatorHandle}</span>}
            {when && <span>· {when}</span>}
            {typeof sol.step_count === "number" && sol.step_count > 0 && (
              <span>· {sol.step_count} steps</span>
            )}
            <span>· {price}</span>
          </div>
        </header>

        {/* Goal Title */}
        <h1 className="kf-sol-title">{sol.goal_name}</h1>

        {/* Actual Procedure Description */}
        {sol.description && <p className="kf-sol-desc">{sol.description}</p>}

        {/* Open Procedure CTA (buy & run) + Goal page button + Like/Repost/Save */}
        <div className="kf-sol-actions">
          <Link href={`/way/${encodeURIComponent(sol.id)}`} className="kf-btn-primary">
            <PlayProcedureIcon />
            <span>Open procedure · {price}</span>
          </Link>
          <Link href={currentGoalHref} className="kf-nav-pill">
            <GoalTargetIcon />
            <span>All solutions for this Goal</span>
          </Link>
          <div className="kf-icon-group" style={{ marginLeft: "auto" }}>
            <button
              type="button"
              className="kf-ic-btn"
              data-tone="like"
              data-active={liked ? "true" : "false"}
              aria-label="Like"
              aria-pressed={liked}
              title="Like"
              onClick={() => void handleReaction("like")}
            >
              <HeartIcon filled={liked} />
              {likeCount > 0 && <span>{likeCount}</span>}
            </button>
            <button
              type="button"
              className="kf-ic-btn"
              data-tone="repost"
              data-active={reposted ? "true" : "false"}
              aria-label="Repost"
              aria-pressed={reposted}
              title="Repost"
              onClick={() => void handleReaction("repost")}
            >
              <RepostIcon />
              {repostCount > 0 && <span>{repostCount}</span>}
            </button>
            <button
              type="button"
              className="kf-ic-btn"
              data-tone="save"
              data-active={saved ? "true" : "false"}
              aria-label="Save"
              aria-pressed={saved}
              title="Save"
              onClick={() => void handleReaction("save")}
            >
              <BookmarkIcon filled={saved} />
            </button>
          </div>
        </div>

        {/* Actual Output of the Procedure */}
        <section className="kf-sol-output" aria-label="Procedure output">
          <span className="kf-rail-kicker">Verified Output</span>
          <div style={{ marginTop: 12 }}>
            {hasSampleOutput && sol.sample_run ? (
              <ExampleOutputCanvas title={sol.goal_name} example={sol.sample_run} />
            ) : sol.output ? (
              <a
                href={sol.output.url}
                target="_blank"
                rel="noopener noreferrer"
                className="kf-attach-strip"
              >
                <div className="kf-attach-meta">
                  <span>{(sol.output.kind || "FILE").toUpperCase()} Output</span>
                  <span>Open →</span>
                </div>
                <p className="kf-attach-snippet">{sol.output.title || sol.goal_name}</p>
              </a>
            ) : (
              <p className="caption">No verified output captured for this version yet.</p>
            )}
          </div>
        </section>

        {/* Reddit-style Discussion Thread */}
        <section className="kf-reddit-thread" aria-label="Discussion">
          <span className="kf-rail-kicker">Discussion ({reviews.length})</span>

          <form onSubmit={submitDiscussion} style={{ marginTop: 12, display: "flex", flexDirection: "column", gap: 10 }}>
            <textarea
              className="kf-textarea"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              placeholder="Discuss this procedure, edge cases, or your run results…"
              rows={3}
            />
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
              <div style={{ display: "inline-flex", alignItems: "center", gap: 4 }} role="radiogroup" aria-label="Rating">
                {[1, 2, 3, 4, 5].map((n) => (
                  <button
                    key={n}
                    type="button"
                    className="kf-ic-btn"
                    style={{ padding: "0 4px", height: 28, color: n <= rating ? "var(--yellow, #d97706)" : "var(--grey)" }}
                    onClick={() => setRating(n)}
                    aria-label={`${n} stars`}
                  >
                    ★
                  </button>
                ))}
              </div>
              <button type="submit" className="kf-btn-primary" disabled={posting}>
                {posting ? "Posting…" : "Comment"}
              </button>
            </div>
            {postErr && <p className="caption" style={{ color: "var(--critical, #b91c1c)", margin: 0 }}>{postErr}</p>}
          </form>

          <div style={{ marginTop: 16 }}>
            {reviews.length === 0 ? (
              <p className="caption">No comments yet. Start the discussion above.</p>
            ) : (
              reviews.map((rev) => {
                const up = Boolean(rev.upvoted);
                const votes = Number(rev.upvotes || 0);
                return (
                  <div key={rev.id} className="kf-reddit-comment">
                    <button
                      type="button"
                      className="kf-ic-btn"
                      data-active={up ? "true" : "false"}
                      aria-label="Upvote comment"
                      aria-pressed={up}
                      onClick={() => void handleUpvote(rev.id)}
                      style={{ height: 28, padding: "0 6px", alignSelf: "start" }}
                    >
                      <UpvoteIcon size={14} />
                      {votes > 0 && <span>{votes}</span>}
                    </button>
                    <div>
                      <div className="kf-author-line">
                        <strong>{rev.author_name || "Member"}</strong>
                        {typeof rev.rating === "number" && (
                          <span>{"★".repeat(Math.max(1, Math.min(5, Math.round(rev.rating))))}</span>
                        )}
                        {rev.created_at && <span>· {formatRelativeTime(rev.created_at)}</span>}
                      </div>
                      <p className="kf-post-body" style={{ marginTop: 4 }}>{rev.body}</p>
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </section>
      </article>

      {/* Right Side Panel: Ranked List of Other Procedures for the Same Goal */}
      <aside className="kf-rail-sticky" aria-label="Other procedures for this Goal">
        <span className="kf-rail-kicker">Other procedures for this Goal</span>
        {otherWays.length === 0 ? (
          <p className="caption">No other published procedures for this Goal yet.</p>
        ) : (
          <ol className="kf-ranked-list">
            {otherWays.map((w, idx) => {
              const p = w.price_paise && w.price_paise > 0 ? priceLabel(w.price_paise, w.price_currency) : "Free";
              const author = w.creator?.display_name || w.creator?.username || "creator";
              return (
                <li key={w.id}>
                  <Link href={`/solution/${encodeURIComponent(w.id)}`} className="kf-ranked-row">
                    <span className="kf-rank-num">#{idx + 1}</span>
                    <div style={{ minWidth: 0 }}>
                      <p className="kf-ranked-title">{w.goal_name}</p>
                      <div className="kf-ranked-sub">
                        {author} · {w.step_count} steps
                      </div>
                    </div>
                    <span className="caption" style={{ fontWeight: 600, color: "var(--ink)" }}>{p}</span>
                  </Link>
                </li>
              );
            })}
          </ol>
        )}
        <Link href={`/submit?goal=${encodeURIComponent(sol.goal_name)}`} className="kf-nav-pill" style={{ alignSelf: "flex-start" }}>
          + Submit your procedure
        </Link>
      </aside>
    </section>
  );
}
