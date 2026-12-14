"use client";

import { useState } from "react";
import Link from "next/link";
import type { PublicWay } from "@/lib/public-ways";
import { MCP_ORIGIN } from "@/lib/connector";
import { priceLabel } from "@/lib/way-rate";
import PersonAvatar from "@/components/chat/PersonAvatar";
import {
  formatRelativeTime,
  goalHrefForWay,
  initialsOf,
  outputSnippetOf,
  postWayComment,
  useWayFeedDetails,
} from "@/lib/feed-enrichment";
import "./feed.css";

/**
 * Reusable Twitter/X-style Procedure + Outcome post card.
 * Used in both the Main Feed (Twitter view) and the Canonical Goal Page (`/goal/[id]`).
 */
export function ProcedurePostCard({
  way,
  hideGoalPill = false,
}: {
  way: PublicWay;
  hideGoalPill?: boolean;
}) {
  const { details, refresh } = useWayFeedDetails(way.id);
  const [liked, setLiked] = useState(false);
  const [threadOpen, setThreadOpen] = useState(false);
  const [rating, setRating] = useState(5);
  const [draft, setDraft] = useState("");
  const [posting, setPosting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const creatorName = way.creator?.display_name || way.creator?.username || "kell creator";
  const creatorHandle = way.creator?.username ? `@${way.creator.username}` : "";
  const creatorSub = way.creator?.sub || undefined;
  const price = way.price_paise && way.price_paise > 0 ? priceLabel(way.price_paise, way.price_currency) : "Free";
  const goalHref = goalHrefForWay(way, details.goalId);
  const snippet = outputSnippetOf(details.sample_run);
  // Show an image only when the author explicitly attached/uploaded one (never auto-generated thumbnails).
  const authorVisualUrl =
    details.output?.thumb_url ||
    (details.thumbSource === "custom" ? details.thumbUrl || way.thumb_url || null : null);
  const topComment = details.reviews[0] || null;
  const when = formatRelativeTime(way.created_at);

  async function submitComment(e: React.FormEvent) {
    e.preventDefault();
    if (draft.trim().length < 3) {
      setError("Write a short note before posting.");
      return;
    }
    setPosting(true);
    setError(null);
    const res = await postWayComment(way.id, rating, draft);
    setPosting(false);
    if (!res.ok) {
      if (res.needsSignIn) {
        window.location.assign(`/sign-in?redirect=${encodeURIComponent(window.location.pathname + window.location.search)}`);
        return;
      }
      setError(res.error);
      return;
    }
    setDraft("");
    await refresh();
  }

  return (
    <article className="kf-tweet-card">
      <PersonAvatar
        sub={creatorSub}
        selfSub=""
        initials={initialsOf(creatorName)}
        photoUrl={creatorSub ? `${MCP_ORIGIN}/v1/people/${encodeURIComponent(creatorSub)}/photo` : null}
        className="way-card-avatar"
      />

      <div style={{ minWidth: 0 }}>
        <header className="kf-tweet-head">
          <div className="kf-tweet-author">
            <strong>{creatorName}</strong>
            {creatorHandle && <span>{creatorHandle}</span>}
            {when && <span>· {when}</span>}
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
            {!hideGoalPill && (
              <Link href={goalHref} className="kf-pill-goal" title="Open canonical Goal feed">
                Goal: {way.goal_name.length > 34 ? `${way.goal_name.slice(0, 34)}…` : way.goal_name}
              </Link>
            )}
            <span className="kf-pill-price">{price}</span>
          </div>
        </header>

        <h3 className="kf-tweet-title">
          <Link href={`/way/${encodeURIComponent(way.id)}`}>{way.goal_name}</Link>
        </h3>

        {way.description && <p className="kf-tweet-text">{way.description}</p>}

        {(authorVisualUrl || details.output || snippet) && (
          <div className="kf-attach-grid">
            {authorVisualUrl && (
              <Link href={`/way/${encodeURIComponent(way.id)}`} className="kf-attach-media" aria-label={`Author-attached visual for ${way.goal_name}`}>
                <img src={authorVisualUrl} alt={`${way.goal_name} attached visual`} loading="lazy" />
              </Link>
            )}
            {(details.output || snippet) && (
              <Link
                href={details.output?.url || snippet?.pdfUrl || `/way/${encodeURIComponent(way.id)}`}
                target={details.output?.url || snippet?.pdfUrl ? "_blank" : undefined}
                rel={details.output?.url || snippet?.pdfUrl ? "noopener noreferrer" : undefined}
                className="kf-attach-output"
              >
                <div className="kf-attach-badge-row">
                  <span className="kf-kind-badge">
                    {details.output?.kind === "pdf" || snippet?.pdfUrl
                      ? "PDF Output"
                      : `${(snippet?.kind || details.output?.kind || "Output").toUpperCase()} Output`}
                  </span>
                  <span className="caption">
                    {snippet && snippet.count > 1
                      ? `${snippet.count} deliverables`
                      : `${way.step_count} step${way.step_count === 1 ? "" : "s"}`}
                  </span>
                </div>
                <p className="kf-attach-snippet">
                  {snippet?.text || details.output?.title || "Verified procedure deliverable attached."}
                </p>
                <span className="caption" style={{ color: "var(--ink)", fontWeight: 500 }}>
                  {details.output?.kind === "pdf" || snippet?.pdfUrl ? "Open PDF →" : "Inspect example output →"}
                </span>
              </Link>
            )}
          </div>
        )}

        {topComment && (
          <div className="kf-top-comment">
            <div className="kf-top-comment-label">
              <span>Top comment · {topComment.author_name || "Community member"}</span>
              <span aria-label={`${topComment.rating} out of 5`}>
                {"★".repeat(Math.max(1, Math.min(5, Math.round(topComment.rating || 5))))}
              </span>
            </div>
            <p>“{topComment.body}”</p>
          </div>
        )}

        <div className="kf-action-bar">
          <div className="kf-action-left">
            <button
              type="button"
              className="kf-btn-glass"
              data-active={liked ? "true" : "false"}
              aria-pressed={liked}
              onClick={() => setLiked((v) => !v)}
            >
              <span aria-hidden="true">{liked ? "♥" : "♡"}</span>
              <span>{liked ? "Saved" : "Helpful"}</span>
            </button>
            <button
              type="button"
              className="kf-btn-glass"
              data-active={threadOpen ? "true" : "false"}
              aria-expanded={threadOpen}
              onClick={() => setThreadOpen((v) => !v)}
            >
              <span>{details.reviewCount > 0 ? `${details.reviewCount} Comment${details.reviewCount === 1 ? "" : "s"}` : "Comment"}</span>
            </button>
          </div>

          <Link href={`/way/${encodeURIComponent(way.id)}`} className="kf-btn-primary">
            View procedure
          </Link>
        </div>

        {threadOpen && (
          <div className="kf-thread">
            {details.reviews.length > 0 ? (
              <ul className="kf-thread-list">
                {details.reviews.map((rev) => (
                  <li key={rev.id} className="kf-comment">
                    <div className="kf-comment-head">
                      <strong>{rev.author_name || "Member"}</strong>
                      <span>
                        {"★".repeat(Math.max(1, Math.min(5, Math.round(rev.rating || 5))))}
                        {rev.created_at ? ` · ${formatRelativeTime(rev.created_at)}` : ""}
                      </span>
                    </div>
                    <p className="kf-comment-body">{rev.body}</p>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="caption" style={{ margin: "0 0 12px" }}>
                No comments yet. Share how this procedure worked for you.
              </p>
            )}

            <form className="kf-thread-form" onSubmit={submitComment}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <span className="caption">Add to discussion</span>
                <div className="kf-star-row" role="radiogroup" aria-label="Rating">
                  {[1, 2, 3, 4, 5].map((n) => (
                    <button
                      key={n}
                      type="button"
                      className="kf-star-btn"
                      data-on={n <= rating ? "true" : "false"}
                      onClick={() => setRating(n)}
                      aria-label={`${n} stars`}
                    >
                      ★
                    </button>
                  ))}
                </div>
              </div>
              <textarea
                className="kf-textarea"
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                placeholder="Write a comment or outcome note…"
                rows={2}
              />
              {error && <p className="caption" style={{ color: "var(--critical, #b91c1c)", margin: 0 }}>{error}</p>}
              <div style={{ display: "flex", justifyContent: "flex-end" }}>
                <button type="submit" className="kf-btn-primary" disabled={posting}>
                  {posting ? "Posting…" : "Post reply"}
                </button>
              </div>
            </form>
          </div>
        )}
      </div>
    </article>
  );
}

export type FeedGoalCardItem = {
  key: string;
  name: string;
  description: string;
  href: string;
  procedureCount: number;
  topProcedure?: PublicWay | null;
};

function GoalFeedCard({ goal }: { goal: FeedGoalCardItem }) {
  const top = goal.topProcedure || null;
  const topCreator = top ? top.creator?.display_name || top.creator?.username || "kell creator" : "";
  const topPrice =
    top && top.price_paise && top.price_paise > 0 ? priceLabel(top.price_paise, top.price_currency) : "Free";

  return (
    <article className="kf-tweet-card kf-tweet-goal-card">
      <div className="kf-goal-mark" aria-hidden="true">G</div>
      <div style={{ minWidth: 0 }}>
        <header className="kf-tweet-head">
          <div className="kf-tweet-author">
            <strong>Canonical Goal</strong>
            <span>· {goal.procedureCount} procedure{goal.procedureCount === 1 ? "" : "s"}</span>
          </div>
          <span className="kf-kind-badge">Goal</span>
        </header>

        <h3 className="kf-tweet-title">
          <Link href={goal.href}>{goal.name}</Link>
        </h3>

        {goal.description && <p className="kf-tweet-text">{goal.description}</p>}

        {top && (
          <Link href={`/way/${encodeURIComponent(top.id)}`} className="kf-attach-output" style={{ marginTop: 12 }}>
            <div className="kf-attach-badge-row">
              <span className="kf-kind-badge">Top procedure</span>
              <span className="kf-pill-price">{topPrice}</span>
            </div>
            <p style={{ margin: 0, fontSize: 14, fontWeight: 600, color: "var(--ink)" }}>{top.goal_name}</p>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <span className="caption">
                By {topCreator} · {top.step_count} step{top.step_count === 1 ? "" : "s"}
              </span>
              <span className="caption" style={{ color: "var(--ink)", fontWeight: 600 }}>View procedure →</span>
            </div>
          </Link>
        )}

        <div className="kf-action-bar">
          <Link href={`/submit?goal=${encodeURIComponent(goal.name)}`} className="kf-btn-glass">
            Submit a procedure
          </Link>
          <Link href={goal.href} className="kf-btn-primary">
            Open Goal feed →
          </Link>
        </div>
      </div>
    </article>
  );
}

export default function TwitterFeed({
  ways,
  goals = [],
  hideGoalPill = false,
  showGoalsInFeed = true,
}: {
  ways: PublicWay[];
  goals?: { id: string; canonical_name: string; aliases?: string[]; procedure_count: number }[];
  hideGoalPill?: boolean;
  showGoalsInFeed?: boolean;
}) {
  const [filter, setFilter] = useState<"all" | "goals" | "procedures">("all");

  // Build deduplicated Goal cards from both matched canonical Goals and published Ways
  const goalCards: FeedGoalCardItem[] = [];
  if (showGoalsInFeed) {
    const seen = new Set<string>();
    for (const g of goals) {
      const k = g.canonical_name.trim().toLowerCase();
      if (seen.has(k)) continue;
      seen.add(k);
      const topMatch =
        ways.find((w) => w.goal_name.trim().toLowerCase() === k) ||
        ways.find((w) => w.goal_name.toLowerCase().includes(k) || k.includes(w.goal_name.toLowerCase())) ||
        null;
      goalCards.push({
        key: `g-${g.id}`,
        name: g.canonical_name,
        description: g.aliases?.length
          ? `Explore procedures & outcomes for this Goal (${g.aliases.slice(0, 2).join(", ")}).`
          : "Explore procedures, verified outcomes, and discussions for this Goal.",
        href: `/goal/${encodeURIComponent(g.id)}?name=${encodeURIComponent(g.canonical_name)}&gid=${encodeURIComponent(g.id)}`,
        procedureCount: g.procedure_count,
        topProcedure: topMatch,
      });
    }
    for (const w of ways) {
      const k = w.goal_name.trim().toLowerCase();
      if (seen.has(k)) continue;
      seen.add(k);
      const matching = ways.filter((x) => x.goal_name.trim().toLowerCase() === k);
      const topProcedure = matching.find((x) => x.status === "approved") || matching[0] || w;
      goalCards.push({
        key: `gw-${w.id}`,
        name: w.goal_name,
        description: w.description || "Explore procedures and verified outcomes for this Goal.",
        href: goalHrefForWay(w),
        procedureCount: matching.length,
        topProcedure,
      });
    }
  }

  // Interleave Goals and Procedures so both appear naturally in the Twitter stream when filter === "all"
  const mixedItems: Array<{ kind: "goal"; goal: FeedGoalCardItem } | { kind: "way"; way: PublicWay }> = [];
  if (filter === "goals") {
    for (const g of goalCards) mixedItems.push({ kind: "goal", goal: g });
  } else if (filter === "procedures") {
    for (const w of ways) mixedItems.push({ kind: "way", way: w });
  } else {
    let gi = 0;
    for (let wi = 0; wi < ways.length; wi++) {
      if (showGoalsInFeed && wi % 2 === 0 && gi < goalCards.length) {
        mixedItems.push({ kind: "goal", goal: goalCards[gi++] });
      }
      mixedItems.push({ kind: "way", way: ways[wi] });
    }
    while (showGoalsInFeed && gi < goalCards.length) {
      mixedItems.push({ kind: "goal", goal: goalCards[gi++] });
    }
  }

  return (
    <div className="kf-twitter-list kf-feed-stage">
      {showGoalsInFeed && (
        <div className="kf-subfilter-row" role="group" aria-label="Filter Twitter feed">
          {(
            [
              { id: "all", label: `All (${goalCards.length + ways.length})` },
              { id: "goals", label: `Goals (${goalCards.length})` },
              { id: "procedures", label: `Procedures (${ways.length})` },
            ] as const
          ).map((f) => (
            <button
              key={f.id}
              type="button"
              className="kf-btn-glass"
              data-active={filter === f.id ? "true" : "false"}
              onClick={() => setFilter(f.id)}
            >
              {f.label}
            </button>
          ))}
        </div>
      )}

      {mixedItems.map((item) =>
        item.kind === "goal" ? (
          <GoalFeedCard key={item.goal.key} goal={item.goal} />
        ) : (
          <ProcedurePostCard key={item.way.id} way={item.way} hideGoalPill={hideGoalPill} />
        ),
      )}
    </div>
  );
}
