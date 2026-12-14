"use client";

import { useState } from "react";
import Link from "next/link";
import type { PublicWay } from "@/lib/public-ways";
import { priceLabel } from "@/lib/way-rate";
import {
  formatRelativeTime,
  goalHrefForWay,
  outputSnippetOf,
  postWayComment,
  useWayFeedDetails,
} from "@/lib/feed-enrichment";
import "./feed.css";

function RedditPostCard({ way }: { way: PublicWay }) {
  const { details, refresh } = useWayFeedDetails(way.id);
  const [upvoted, setUpvoted] = useState(false);
  const [threadOpen, setThreadOpen] = useState(false);
  const [rating, setRating] = useState(5);
  const [draft, setDraft] = useState("");
  const [posting, setPosting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const creatorName = way.creator?.display_name || way.creator?.username || "kell creator";
  const price = way.price_paise && way.price_paise > 0 ? priceLabel(way.price_paise, way.price_currency) : "Free";
  const goalHref = goalHrefForWay(way, details.goalId);
  const snippet = outputSnippetOf(details.sample_run);
  // Show an image only when the author explicitly attached/uploaded one (never auto-generated thumbnails).
  const authorVisualUrl =
    details.output?.thumb_url ||
    (details.thumbSource === "custom" ? details.thumbUrl || way.thumb_url || null : null);
  const baseVotes = Math.max(1, details.reviewCount * 3 + (way.status === "approved" ? 4 : 2));
  const voteCount = baseVotes + (upvoted ? 1 : 0);
  const when = formatRelativeTime(way.created_at);

  async function submitComment(e: React.FormEvent) {
    e.preventDefault();
    if (draft.trim().length < 3) {
      setError("Write a short comment before posting.");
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
    <article className="kf-reddit-card">
      <div className="kf-vote-rail" aria-label="Post votes">
        <button
          type="button"
          className="kf-vote-btn"
          data-active={upvoted ? "true" : "false"}
          aria-pressed={upvoted}
          aria-label="Upvote goal procedure"
          onClick={() => setUpvoted((v) => !v)}
        >
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M12 5l7 8H5l7-8z" />
          </svg>
        </button>
        <span className="kf-vote-count">{voteCount}</span>
      </div>

      <div style={{ minWidth: 0 }}>
        <div className="kf-reddit-meta">
          <span>Posted by <strong style={{ color: "var(--ink)", fontWeight: 500 }}>{creatorName}</strong></span>
          {when && <span>· {when}</span>}
          <span>· {way.step_count} step{way.step_count === 1 ? "" : "s"}</span>
          <span className="kf-pill-price">{price}</span>
        </div>

        {/* Goal is the post title; clicking opens the canonical Goal page */}
        <h3 className="kf-reddit-title">
          <Link href={goalHref}>{way.goal_name}</Link>
        </h3>

        {/* Outputs displayed right alongside the title on the main feed */}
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
                      ? "PDF Deliverable"
                      : `${(snippet?.kind || details.output?.kind || "Output").toUpperCase()} Output`}
                  </span>
                  {snippet && snippet.count > 1 && (
                    <span className="caption">{snippet.count} deliverables</span>
                  )}
                </div>
                <p className="kf-attach-snippet">
                  {snippet?.text || details.output?.title || "Example deliverable attached."}
                </p>
                <span className="caption" style={{ color: "var(--ink)", fontWeight: 500 }}>
                  {details.output?.kind === "pdf" || snippet?.pdfUrl ? "Open PDF →" : "Read output →"}
                </span>
              </Link>
            )}
          </div>
        )}

        {/* Description of the procedure as the post body */}
        {way.description && <p className="kf-reddit-body">{way.description}</p>}

        <div className="kf-action-bar">
          <div className="kf-action-left">
            <button
              type="button"
              className="kf-btn-glass"
              data-active={threadOpen ? "true" : "false"}
              aria-expanded={threadOpen}
              onClick={() => setThreadOpen((v) => !v)}
            >
              <span>
                {threadOpen ? "Hide discussion" : `Discussion (${details.reviewCount})`}
              </span>
            </button>
            <Link href={goalHref} className="kf-btn-glass">
              Goal feed
            </Link>
          </div>

          <Link href={`/way/${encodeURIComponent(way.id)}`} className="kf-btn-primary">
            View procedure
          </Link>
        </div>

        {/* Inline discussion thread inside the post */}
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
                Start the thread — ask about this procedure or share your run results.
              </p>
            )}

            <form className="kf-thread-form" onSubmit={submitComment}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <span className="caption">Reply in thread</span>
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
                placeholder="Write a comment…"
                rows={2}
              />
              {error && <p className="caption" style={{ color: "var(--critical, #b91c1c)", margin: 0 }}>{error}</p>}
              <div style={{ display: "flex", justifyContent: "flex-end" }}>
                <button type="submit" className="kf-btn-primary" disabled={posting}>
                  {posting ? "Posting…" : "Post comment"}
                </button>
              </div>
            </form>
          </div>
        )}
      </div>
    </article>
  );
}

export default function RedditFeed({ ways }: { ways: PublicWay[] }) {
  return (
    <div className="kf-reddit-list kf-feed-stage">
      {ways.map((way) => (
        <RedditPostCard key={way.id} way={way} />
      ))}
    </div>
  );
}
