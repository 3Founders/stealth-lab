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
  const visualUrl = details.output?.thumb_url || way.thumb_url || null;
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

        {(visualUrl || details.output || snippet) && (
          <div className="kf-attach-grid">
            {visualUrl && (
              <Link href={`/way/${encodeURIComponent(way.id)}`} className="kf-attach-media" aria-label={`Visual preview of ${way.goal_name}`}>
                <img src={visualUrl} alt={`${way.goal_name} visual preview`} loading="lazy" />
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

export default function TwitterFeed({
  ways,
  hideGoalPill = false,
}: {
  ways: PublicWay[];
  hideGoalPill?: boolean;
}) {
  return (
    <div className="kf-twitter-list kf-feed-stage">
      {ways.map((way) => (
        <ProcedurePostCard key={way.id} way={way} hideGoalPill={hideGoalPill} />
      ))}
    </div>
  );
}
