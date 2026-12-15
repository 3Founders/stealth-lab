"use client";

import { useMemo, useRef, useState } from "react";
import { MCP_ORIGIN } from "@/lib/connector";
import { springVars } from "@/lib/chat/spring";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import PersonAvatar from "@/components/chat/PersonAvatar";
import {
  deleteWayComment,
  formatRelativeTime,
  initialsOf,
  postWayDiscussionComment,
  toggleCommentUpvote,
  type FeedReview,
} from "@/lib/feed-enrichment";
import { CommentIcon, HeartIcon, UpvoteIcon } from "@/components/feed/FeedIcons";

type CommentNode = FeedReview & {
  children: CommentNode[];
};

type SortMode = "top" | "newest";

function buildTree(flat: FeedReview[], sort: SortMode): CommentNode[] {
  const map = new Map<string, CommentNode>();
  for (const c of flat) {
    map.set(c.id, { ...c, children: [] });
  }
  const roots: CommentNode[] = [];
  for (const node of map.values()) {
    if (node.parent_id && map.has(node.parent_id) && node.parent_id !== node.id) {
      map.get(node.parent_id)!.children.push(node);
    } else {
      roots.push(node);
    }
  }
  const sorter = (a: CommentNode, b: CommentNode) => {
    if (sort === "top") {
      const diff = Number(b.upvotes || 0) - Number(a.upvotes || 0);
      if (diff !== 0) return diff;
    }
    return String(b.created_at || "").localeCompare(String(a.created_at || ""));
  };
  const sortTree = (list: CommentNode[]) => {
    list.sort(sorter);
    for (const item of list) {
      if (item.children.length > 0) {
        // Replies read chronologically (oldest first) inside a branch
        item.children.sort((a, b) => String(a.created_at || "").localeCompare(String(b.created_at || "")));
        for (const child of item.children) {
          if (child.children.length > 0) sortTree(child.children);
        }
      }
    }
  };
  sortTree(roots);
  return roots;
}

function countDescendants(node: CommentNode): number {
  let n = node.children.length;
  for (const ch of node.children) n += countDescendants(ch);
  return n;
}

function CommentRow({
  node,
  wayId,
  variant,
  depth,
  onUpvote,
  onReplySubmit,
  onDelete,
}: {
  node: CommentNode;
  wayId: string;
  variant: "instagram" | "reddit";
  depth: number;
  onUpvote: (id: string) => void;
  onReplySubmit: (parentId: string, body: string) => Promise<boolean>;
  onDelete: (id: string) => void;
}) {
  const [collapsed, setCollapsed] = useState(false);
  const [showChildren, setShowChildren] = useState(variant === "reddit" || depth > 0);
  const [replyOpen, setReplyOpen] = useState(false);
  const [replyText, setReplyText] = useState("");
  const [sending, setSending] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const author = node.author_name || "kell member";
  const upvoted = Boolean(node.upvoted);
  const votes = Number(node.upvotes || 0);
  const childCount = countDescendants(node);

  async function submitInlineReply(e: React.FormEvent) {
    e.preventDefault();
    if (!replyText.trim() || sending) return;
    setSending(true);
    const ok = await onReplySubmit(node.id, replyText.trim());
    setSending(false);
    if (ok) {
      setReplyText("");
      setReplyOpen(false);
      setShowChildren(true);
      setCollapsed(false);
    }
  }

  return (
    <div
      className={`kct-node${variant === "reddit" ? " kct-node-reddit" : " kct-node-ig"}`}
      data-depth={Math.min(depth, 4)}
      data-collapsed={collapsed ? "true" : undefined}
    >
      <div className="kct-gutter">
        <PersonAvatar
          sub={node.author_id || undefined}
          selfSub=""
          initials={initialsOf(author)}
          photoUrl={node.author_id ? `${MCP_ORIGIN}/v1/people/${encodeURIComponent(node.author_id)}/photo` : null}
          className={variant === "reddit" ? "kct-avatar" : "kct-avatar kct-avatar-sm"}
        />
        {variant === "reddit" && (childCount > 0 || !collapsed) && (
          <button
            type="button"
            className="kct-rail-btn"
            aria-label={collapsed ? "Expand thread" : "Collapse thread"}
            title={collapsed ? "Expand thread" : "Collapse thread"}
            onClick={() => setCollapsed((v) => !v)}
          >
            <span className="kct-rail-line" />
          </button>
        )}
      </div>

      <div className="kct-main">
        <div className="kct-meta">
          <strong className="kct-author">{author}</strong>
          {node.author_handle && <span className="kct-handle">@{node.author_handle}</span>}
          {variant === "reddit" && typeof node.rating === "number" && (
            <span className="kct-stars" aria-label={`${node.rating} out of 5 stars`}>
              {"★".repeat(Math.max(1, Math.min(5, Math.round(node.rating))))}
            </span>
          )}
          {node.created_at && <span className="kct-time">· {formatRelativeTime(node.created_at)}</span>}
          {collapsed && (
            <button type="button" className="kct-action-link" onClick={() => setCollapsed(false)}>
              + {childCount + 1} hidden
            </button>
          )}
        </div>

        {!collapsed && (
          <>
            <p className="kct-body">{node.body}</p>

            <div className="kct-actions">
              <button
                type="button"
                className="kct-act-btn"
                data-tone={variant === "instagram" ? "like" : "upvote"}
                data-active={upvoted ? "true" : "false"}
                aria-label={variant === "instagram" ? "Like reply" : "Upvote comment"}
                aria-pressed={upvoted}
                onClick={() => onUpvote(node.id)}
              >
                {variant === "instagram" ? <HeartIcon size={13} filled={upvoted} /> : <UpvoteIcon size={13} />}
                {votes > 0 && <span>{votes}</span>}
              </button>

              {depth < 4 && (
                <button
                  type="button"
                  className="kct-act-btn"
                  data-active={replyOpen ? "true" : "false"}
                  onClick={() => {
                    setReplyOpen((v) => !v);
                    window.setTimeout(() => inputRef.current?.focus(), 40);
                  }}
                >
                  <CommentIcon size={13} />
                  <span>Reply</span>
                </button>
              )}

              {node.is_mine && (
                <button
                  type="button"
                  className="kct-act-btn kct-act-danger"
                  onClick={() => onDelete(node.id)}
                >
                  Delete
                </button>
              )}
            </div>

            {replyOpen && (
              <form className="kct-inline-form" onSubmit={submitInlineReply}>
                <input
                  ref={inputRef}
                  className="kct-pill-input"
                  value={replyText}
                  onChange={(e) => setReplyText(e.target.value)}
                  placeholder={`Reply to ${author}…`}
                  aria-label={`Reply to ${author}`}
                />
                <button type="submit" className="kct-send-btn" disabled={sending || !replyText.trim()}>
                  {sending ? "…" : "Reply"}
                </button>
                <button type="button" className="kct-cancel-btn" onClick={() => setReplyOpen(false)} aria-label="Cancel reply">
                  ×
                </button>
              </form>
            )}

            {node.children.length > 0 && (
              <div className="kct-children-wrap">
                {variant === "instagram" && !showChildren ? (
                  <button
                    type="button"
                    className="kct-view-replies"
                    onClick={() => setShowChildren(true)}
                  >
                    <span className="kct-view-dash" aria-hidden="true" />
                    <span>View {childCount} {childCount === 1 ? "reply" : "replies"}</span>
                  </button>
                ) : (
                  <>
                    {variant === "instagram" && (
                      <button
                        type="button"
                        className="kct-view-replies"
                        onClick={() => setShowChildren(false)}
                      >
                        <span className="kct-view-dash" aria-hidden="true" />
                        <span>Hide replies</span>
                      </button>
                    )}
                    <div className="kct-children">
                      {node.children.map((child) => (
                        <CommentRow
                          key={child.id}
                          node={child}
                          wayId={wayId}
                          variant={variant}
                          depth={depth + 1}
                          onUpvote={onUpvote}
                          onReplySubmit={onReplySubmit}
                          onDelete={onDelete}
                        />
                      ))}
                    </div>
                  </>
                )}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}

export default function CommentThread({
  wayId,
  variant,
  comments,
  onCommentsChange,
  onRefresh,
  expanded = true,
  onRequestExpand,
}: {
  wayId: string;
  variant: "instagram" | "reddit";
  comments: FeedReview[];
  onCommentsChange: (next: FeedReview[]) => void;
  onRefresh?: () => Promise<void>;
  expanded?: boolean;
  onRequestExpand?: () => void;
}) {
  const vars = useMemo(() => springVars(), []);
  const sortSlide = useSlideHighlight();
  const [sort, setSort] = useState<SortMode>(variant === "reddit" ? "top" : "newest");
  const [draft, setDraft] = useState("");
  const [rating, setRating] = useState<number | null>(null);
  const [posting, setPosting] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const tree = useMemo(() => buildTree(comments, sort), [comments, sort]);
  const visibleRoots = variant === "instagram" && !expanded ? tree.slice(0, 1) : tree;

  function redirectSignIn() {
    window.location.assign(`/sign-in?redirect=${encodeURIComponent(window.location.pathname + window.location.search)}`);
  }

  async function handlePost(body: string, parentId?: string): Promise<boolean> {
    if (!body.trim()) return false;
    setErr(null);
    const res = await postWayDiscussionComment(wayId, body.trim(), {
      parentId,
      rating: !parentId && variant === "reddit" ? rating : undefined,
    });
    if (!res.ok) {
      if (res.needsSignIn) {
        redirectSignIn();
        return false;
      }
      setErr(res.error);
      return false;
    }
    if (res.comment) {
      onCommentsChange([res.comment, ...comments]);
    }
    if (onRefresh) void onRefresh();
    return true;
  }

  async function submitRoot(e: React.FormEvent) {
    e.preventDefault();
    if (!draft.trim() || posting) return;
    setPosting(true);
    const ok = await handlePost(draft);
    setPosting(false);
    if (ok) {
      setDraft("");
      setRating(null);
      onRequestExpand?.();
    }
  }

  async function handleUpvote(commentId: string) {
    const target = comments.find((c) => c.id === commentId);
    if (!target) return;
    const prev = comments;
    const nextUp = !target.upvoted;
    onCommentsChange(
      comments.map((c) =>
        c.id === commentId
          ? { ...c, upvoted: nextUp, upvotes: Math.max(0, (c.upvotes || 0) + (nextUp ? 1 : -1)) }
          : c,
      ),
    );
    const res = await toggleCommentUpvote(commentId, nextUp);
    if (!res.ok) {
      onCommentsChange(prev);
      if (res.needsSignIn) redirectSignIn();
      return;
    }
    onCommentsChange(
      comments.map((c) => (c.id === commentId ? { ...c, upvoted: res.upvoted, upvotes: res.upvotes } : c)),
    );
  }

  async function handleDelete(commentId: string) {
    const prev = comments;
    onCommentsChange(comments.filter((c) => c.id !== commentId));
    const res = await deleteWayComment(wayId, commentId);
    if (!res.ok) {
      onCommentsChange(prev);
      setErr(res.error);
    } else if (onRefresh) {
      void onRefresh();
    }
  }

  if (variant === "instagram") {
    return (
      <div className="kct-ig-wrap" style={vars}>
        {visibleRoots.map((node) => (
          <CommentRow
            key={node.id}
            node={node}
            wayId={wayId}
            variant="instagram"
            depth={0}
            onUpvote={(id) => void handleUpvote(id)}
            onReplySubmit={(parentId, text) => handlePost(text, parentId)}
            onDelete={(id) => void handleDelete(id)}
          />
        ))}

        {!expanded && comments.length > 1 && onRequestExpand && (
          <button type="button" className="kct-view-replies" onClick={onRequestExpand}>
            <span className="kct-view-dash" aria-hidden="true" />
            <span>View all {comments.length} comments</span>
          </button>
        )}

        {expanded && (
          <form className="kct-ig-composer" onSubmit={submitRoot}>
            <input
              className="kct-pill-input"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              placeholder="Add a comment…"
              aria-label="Add a comment"
            />
            <button type="submit" className="kct-send-btn" disabled={posting || !draft.trim()}>
              {posting ? "…" : "Post"}
            </button>
          </form>
        )}

        {err && <p className="kct-err" role="alert">{err}</p>}
      </div>
    );
  }

  return (
    <section className="kf-reddit-thread" style={vars} aria-label="Discussion">
      <div className="kct-reddit-head">
        <span className="kf-rail-kicker">Discussion ({comments.length})</span>
        {comments.length > 1 && (
          <div
            className="kn-tabs kell-slide"
            role="tablist"
            aria-label="Sort comments"
            ref={sortSlide('button[role="tab"]', '[aria-selected="true"]')}
          >
            <button
              type="button"
              role="tab"
              className="kn-tab"
              aria-selected={sort === "top"}
              onClick={() => setSort("top")}
            >
              Top
            </button>
            <button
              type="button"
              role="tab"
              className="kn-tab"
              aria-selected={sort === "newest"}
              onClick={() => setSort("newest")}
            >
              Newest
            </button>
          </div>
        )}
      </div>

      <form className="kct-reddit-composer" onSubmit={submitRoot}>
        <textarea
          className="kf-textarea"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="Discuss this procedure, share edge cases, or post your run results…"
          rows={3}
        />
        <div className="kct-composer-foot">
          <div className="kct-rating-row" role="radiogroup" aria-label="Optional rating">
            <span className="kct-rating-label">Rate (optional)</span>
            {[1, 2, 3, 4, 5].map((n) => (
              <button
                key={n}
                type="button"
                className="kct-star-btn"
                data-active={rating !== null && n <= rating ? "true" : "false"}
                onClick={() => setRating((curr) => (curr === n ? null : n))}
                aria-label={`${n} stars`}
              >
                ★
              </button>
            ))}
          </div>
          <button type="submit" className="kf-btn-primary" disabled={posting || !draft.trim()}>
            {posting ? "Posting…" : "Comment"}
          </button>
        </div>
        {err && <p className="kct-err" role="alert">{err}</p>}
      </form>

      <div className="kct-tree">
        {tree.length === 0 ? (
          <p className="caption" style={{ paddingTop: 12 }}>
            No comments yet. Start the discussion above.
          </p>
        ) : (
          tree.map((node) => (
            <CommentRow
              key={node.id}
              node={node}
              wayId={wayId}
              variant="reddit"
              depth={0}
              onUpvote={(id) => void handleUpvote(id)}
              onReplySubmit={(parentId, text) => handlePost(text, parentId)}
              onDelete={(id) => void handleDelete(id)}
            />
          ))
        )}
      </div>
    </section>
  );
}
