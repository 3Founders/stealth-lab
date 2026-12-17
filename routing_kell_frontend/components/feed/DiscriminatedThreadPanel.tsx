"use client";

import { useCallback, useEffect, useState } from "react";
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
 * Discriminated discussion panel for Slice 28:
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
  const [sort, setSort] = useState<DiscussionSortMode>("best");
  const [items, setItems] = useState<DiscriminatedComment[]>([]);
  const [visibleCount, setVisibleCount] = useState(0);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);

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

  return (
    <section
      aria-label={heading}
      data-subject-type={subjectType}
      data-subject-id={subjectId}
      style={{ marginTop: 24, paddingTop: 16, borderTop: "1px solid var(--border, #e5e7eb)" }}
    >
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, marginBottom: 12 }}>
        <h2 style={{ margin: 0, fontSize: 15, fontWeight: 600 }}>
          {heading} {visibleCount > 0 ? `(${visibleCount})` : ""}
        </h2>
        <div role="group" aria-label="Sort comments" style={{ display: "flex", gap: 6 }}>
          <button
            type="button"
            className="kf-nav-pill"
            aria-pressed={sort === "best"}
            onClick={() => setSort("best")}
          >
            Best
          </button>
          <button
            type="button"
            className="kf-nav-pill"
            aria-pressed={sort === "newest"}
            onClick={() => setSort("newest")}
          >
            Newest
          </button>
        </div>
      </div>

      <form onSubmit={onSubmit} style={{ display: "flex", gap: 8, marginBottom: 14 }}>
        <input
          type="text"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder={placeholder || `Add to ${heading.toLowerCase()}…`}
          aria-label={placeholder || `Add to ${heading.toLowerCase()}`}
          style={{ flex: 1, padding: "8px 12px", borderRadius: 8, border: "1px solid var(--border, #d1d5db)" }}
        />
        <button type="submit" className="kf-btn-primary" disabled={submitting || !draft.trim()}>
          {submitting ? "Posting…" : "Post"}
        </button>
      </form>

      {loading && items.length === 0 && <p className="caption">Loading discussion…</p>}
      {!loading && items.length === 0 && (
        <p className="caption">No comments yet for this {subjectType}.</p>
      )}

      <ul style={{ listStyle: "none", padding: 0, margin: 0, display: "flex", flexDirection: "column", gap: 10 }}>
        {items.map((c) => (
          <li
            key={c.id}
            style={{ padding: "10px 12px", borderRadius: 8, border: "1px solid var(--border, #e5e7eb)" }}
          >
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", fontSize: 12, opacity: 0.75, marginBottom: 4 }}>
              <span>
                <strong>{c.moderation_state === "tombstoned" ? "[deleted]" : c.author_name || "kell member"}</strong>
                {c.verified_run && <span style={{ marginLeft: 6 }}>· Verified run</span>}
                {c.procedure_version_id && <span style={{ marginLeft: 6 }}>· v:{c.procedure_version_id.slice(0, 8)}</span>}
              </span>
              <div style={{ display: "flex", gap: 8 }}>
                {c.moderation_state === "active" && (
                  <>
                    <button type="button" className="kf-nav-pill" onClick={() => onVote(c.id)}>
                      Helpful ({c.helpful_votes})
                    </button>
                    <button
                      type="button"
                      className="kf-nav-pill"
                      onClick={() => void reportDiscriminatedComment(c.id, "user_flagged")}
                    >
                      Report
                    </button>
                  </>
                )}
              </div>
            </div>
            <p style={{ margin: 0, fontSize: 14 }}>
              {c.moderation_state === "tombstoned" ? "[This comment was deleted]" : c.body}
            </p>
          </li>
        ))}
      </ul>

      {nextCursor && (
        <div style={{ marginTop: 12 }}>
          <button type="button" className="kf-nav-pill" onClick={() => void load(nextCursor)} disabled={loading}>
            Load more comments
          </button>
        </div>
      )}
    </section>
  );
}
