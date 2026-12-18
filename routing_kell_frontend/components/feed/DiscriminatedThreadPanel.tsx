"use client";

import { useCallback, useEffect, useState } from "react";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import {
  fetchDiscriminatedRoots,
  postDiscriminatedComment,
  reportDiscriminatedComment,
  voteDiscriminatedComment,
  type DiscriminatedComment,
  type DiscussionSortMode,
  type DiscussionSubjectType,
} from "@/lib/slice28-client";

/**
 * Discriminated discussion panel for Slice 28 (styled per docs/design.md §§1, 2, 4 & docs/ios_animation.md):
 * - `post` threads belong strictly to `post_id`
 * - `procedure` threads belong strictly to stable `procedure_id` (shared by Goal row & Solution page)
 * - `goal` threads belong strictly to canonical `goal_id` (never silently attached to first procedure)
 */
export default function DiscriminatedThreadPanel({
  subjectType,
  subjectId,
  heading,
  placeholder,
}: {
  subjectType: DiscussionSubjectType;
  subjectId: string;
  heading: string;
  placeholder?: string;
}) {
  const slide = useSlideHighlight();
  const [sort, setSort] = useState<DiscussionSortMode>("best");
  const [items, setItems] = useState<DiscriminatedComment[]>([]);
  const [visibleCount, setVisibleCount] = useState(0);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [reportedIds, setReportedIds] = useState<Record<string, boolean>>({});

  const load = useCallback(
    async (cursor?: string | null) => {
      if (!subjectId) return;
      setLoading(true);
      const data = await fetchDiscriminatedRoots(subjectType, subjectId, { sort, limit: 20, cursor });
      setLoading(false);
      if (!data) return;
      setVisibleCount(data.visible_count);
      setNextCursor(data.next_cursor);
      setItems((prev) => (cursor ? [...prev, ...data.items] : data.items));
    },
    [subjectType, subjectId, sort],
  );

  useEffect(() => {
    void load(null);
  }, [load]);

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!draft.trim() || submitting) return;
    setSubmitting(true);
    const created = await postDiscriminatedComment(subjectType, subjectId, {
      body: draft.trim(),
      idempotency_key: `${subjectType}:${subjectId}:${Date.now()}`,
    });
    setSubmitting(false);
    if (created) {
      setDraft("");
      void load(null);
    }
  }

  async function onVote(commentId: string) {
    const res = await voteDiscriminatedComment(commentId);
    if (!res) return;
    setItems((prev) =>
      prev.map((c) => (c.id === commentId ? { ...c, voted: res.voted, helpful_votes: res.helpful_votes } : c)),
    );
  }

  async function onReport(commentId: string) {
    setReportedIds((prev) => ({ ...prev, [commentId]: true }));
    await reportDiscriminatedComment(commentId, "user_flagged");
  }

  return (
    <section
      className="kf-thread-panel"
      aria-label={heading}
      data-subject-type={subjectType}
      data-subject-id={subjectId}
    >
      <div className="kf-thread-head">
        <h2 className="kf-thread-title">
          {heading} {visibleCount > 0 ? `(${visibleCount})` : ""}
        </h2>
        <div
          ref={slide("button")}
          className="kn-tabs kell-slide"
          role="tablist"
          aria-label="Sort comments"
        >
          <button
            type="button"
            role="tab"
            className="kn-tab"
            aria-selected={sort === "best"}
            data-active={sort === "best" ? "true" : undefined}
            onClick={() => setSort("best")}
          >
            Best
          </button>
          <button
            type="button"
            role="tab"
            className="kn-tab"
            aria-selected={sort === "newest"}
            data-active={sort === "newest" ? "true" : undefined}
            onClick={() => setSort("newest")}
          >
            Newest
          </button>
        </div>
      </div>

      <form className="kf-thread-form" onSubmit={onSubmit}>
        <input
          type="text"
          className="kf-thread-input"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder={placeholder || `Add to ${heading.toLowerCase()}…`}
          aria-label={placeholder || `Add to ${heading.toLowerCase()}`}
        />
        <button type="submit" className="kf-btn-primary" disabled={submitting || !draft.trim()}>
          {submitting ? "Posting…" : "Post"}
        </button>
      </form>

      {loading && items.length === 0 && <p className="caption" role="status">Loading discussion…</p>}
      {!loading && items.length === 0 && (
        <p className="caption">No comments yet for this {subjectType}.</p>
      )}

      <ul className="kf-thread-list">
        {items.map((c) => (
          <li key={c.id} className="kf-thread-card">
            <div className="kf-thread-meta">
              <span>
                <strong className="kf-thread-author">
                  {c.moderation_state === "tombstoned" ? "[deleted]" : c.author_name || "kell member"}
                </strong>
                {c.verified_run && <span className="kf-thread-badge">· Verified run</span>}
                {c.procedure_version_id && (
                  <span className="kf-thread-badge">· v:{c.procedure_version_id.slice(0, 8)}</span>
                )}
              </span>
              <div className="kf-thread-actions">
                {c.moderation_state === "active" && (
                  <>
                    <button
                      type="button"
                      className="kf-nav-pill"
                      data-active={c.voted ? "true" : undefined}
                      aria-pressed={Boolean(c.voted)}
                      onClick={() => onVote(c.id)}
                    >
                      Helpful ({c.helpful_votes})
                    </button>
                    <button
                      type="button"
                      className="kf-nav-pill"
                      disabled={Boolean(reportedIds[c.id])}
                      onClick={() => void onReport(c.id)}
                    >
                      {reportedIds[c.id] ? "Reported" : "Report"}
                    </button>
                  </>
                )}
              </div>
            </div>
            <p className="kf-thread-body">
              {c.moderation_state === "tombstoned" ? "[This comment was deleted]" : c.body}
            </p>
          </li>
        ))}
      </ul>

      {nextCursor && (
        <div>
          <button type="button" className="kf-nav-pill" onClick={() => void load(nextCursor)} disabled={loading}>
            Load more comments
          </button>
        </div>
      )}
    </section>
  );
}
