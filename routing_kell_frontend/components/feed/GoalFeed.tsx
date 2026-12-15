"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import type { PublicWay } from "@/lib/public-ways";
import { MCP_ORIGIN } from "@/lib/connector";
import { priceLabel } from "@/lib/way-rate";
import PersonAvatar from "@/components/chat/PersonAvatar";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import {
  fetchHiddenWayIds,
  formatRelativeTime,
  goalHrefForWay,
  initialsOf,
  outputSnippetOf,
  postWayDiscussionComment,
  toggleWayReaction,
  useWayFeedDetails,
  type SocialReactionKind,
} from "@/lib/feed-enrichment";
import {
  BookmarkIcon,
  CheckIcon,
  CommentIcon,
  FileDocIcon,
  GoalTargetIcon,
  HeartIcon,
  MoreDotsIcon,
  PlayProcedureIcon,
  RepostIcon,
  ShareIcon,
} from "@/components/feed/FeedIcons";
import "./feed.css";

function GoalFeedItem({
  way,
  onHide,
}: {
  way: PublicWay;
  onHide: (id: string) => void;
}) {
  const { details, refresh } = useWayFeedDetails(way.id);
  const [expandedText, setExpandedText] = useState(false);
  const [liked, setLiked] = useState(details.social.viewer.liked);
  const [reposted, setReposted] = useState(details.social.viewer.reposted);
  const [saved, setSaved] = useState(details.social.viewer.saved);
  const [likeCount, setLikeCount] = useState(details.social.counts.likes);
  const [repostCount, setRepostCount] = useState(details.social.counts.reposts);
  const [copied, setCopied] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [menuClosing, setMenuClosing] = useState(false);
  const [repliesOpen, setRepliesOpen] = useState(false);
  const [replyDraft, setReplyDraft] = useState("");
  const [posting, setPosting] = useState(false);
  const [replyErr, setReplyErr] = useState<string | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const closeTimerRef = useRef<number | null>(null);
  const menuSlide = useSlideHighlight();

  useEffect(() => {
    if (!details.loaded) return;
    setLiked(details.social.viewer.liked);
    setReposted(details.social.viewer.reposted);
    setSaved(details.social.viewer.saved);
    setLikeCount(details.social.counts.likes);
    setRepostCount(details.social.counts.reposts);
  }, [details]);

  async function handleReaction(kind: Exclude<SocialReactionKind, "hide">) {
    const prevLiked = liked;
    const prevReposted = reposted;
    const prevSaved = saved;
    const prevLikes = likeCount;
    const prevReposts = repostCount;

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

    const res = await toggleWayReaction(way.id, kind, nextActive);
    if (!res.ok) {
      setLiked(prevLiked);
      setReposted(prevReposted);
      setSaved(prevSaved);
      setLikeCount(prevLikes);
      setRepostCount(prevReposts);
      if (res.needsSignIn) {
        window.location.assign(`/sign-in?redirect=${encodeURIComponent(window.location.pathname + window.location.search)}`);
      }
      return;
    }
    setLiked(res.viewer.liked);
    setReposted(res.viewer.reposted);
    setSaved(res.viewer.saved);
    setLikeCount(res.counts.likes);
    setRepostCount(res.counts.reposts);
  }

  function openMenu() {
    if (closeTimerRef.current) {
      window.clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
    setMenuClosing(false);
    setMenuOpen(true);
  }

  function closeMenu() {
    if (!menuOpen || menuClosing) return;
    setMenuClosing(true);
    closeTimerRef.current = window.setTimeout(() => {
      setMenuOpen(false);
      setMenuClosing(false);
      closeTimerRef.current = null;
    }, 165);
  }

  useEffect(() => {
    return () => {
      if (closeTimerRef.current) window.clearTimeout(closeTimerRef.current);
    };
  }, []);

  useEffect(() => {
    if (!menuOpen) return;
    const onDown = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) closeMenu();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") closeMenu();
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [menuOpen, menuClosing]);

  const creatorName = way.creator?.display_name || way.creator?.username || "kell creator";
  const creatorHandle = way.creator?.username ? `@${way.creator.username}` : "";
  const creatorSub = way.creator?.sub || undefined;
  const when = formatRelativeTime(way.created_at);
  const price = way.price_paise && way.price_paise > 0 ? priceLabel(way.price_paise, way.price_currency) : "Free";
  const goalHref = goalHrefForWay(way, details.goalId);
  const solutionHref = `/solution/${encodeURIComponent(way.id)}`;
  const procedureHref = `/way/${encodeURIComponent(way.id)}`;

  const snippet = outputSnippetOf(details.sample_run);
  const authorImage =
    details.output?.thumb_url ||
    (details.thumbSource === "custom" ? details.thumbUrl || way.thumb_url || null : null);
  const isAudioOutput = Boolean(
    details.output?.kind && ["mp3", "wav", "ogg", "m4a", "audio"].includes(details.output.kind.toLowerCase()),
  );

  const bodyText = (way.description || "").trim();
  const isLong = bodyText.length > 190;
  const visibleReplies = repliesOpen ? details.reviews : details.reviews.slice(0, 1);

  function sharePost() {
    try {
      const url = `${window.location.origin}${solutionHref}`;
      void navigator.clipboard.writeText(url);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      /* ignore */
    }
  }

  async function submitReply(e: React.FormEvent) {
    e.preventDefault();
    if (replyDraft.trim().length < 1) return;
    setPosting(true);
    setReplyErr(null);
    const res = await postWayDiscussionComment(way.id, replyDraft);
    setPosting(false);
    if (!res.ok) {
      if (res.needsSignIn) {
        window.location.assign(`/sign-in?redirect=${encodeURIComponent(window.location.pathname + window.location.search)}`);
        return;
      }
      setReplyErr(res.error);
      return;
    }
    setReplyDraft("");
    setRepliesOpen(true);
    await refresh();
  }

  return (
    <article className="kf-post">
      <PersonAvatar
        sub={creatorSub}
        selfSub=""
        initials={initialsOf(creatorName)}
        photoUrl={creatorSub ? `${MCP_ORIGIN}/v1/people/${encodeURIComponent(creatorSub)}/photo` : null}
        className="kf-avatar"
      />

      <div style={{ minWidth: 0 }}>
        {/* Poster profile + handle + time + three-dots Liquid Glass menu */}
        <header className="kf-post-head">
          <div className="kf-author-line">
            <strong>{creatorName}</strong>
            {creatorHandle && <span>{creatorHandle}</span>}
            {when && <span>· {when}</span>}
            <span>· {price}</span>
          </div>

          <div className="kf-more-wrap" ref={menuRef}>
            <button
              type="button"
              className="kf-ic-btn kf-more-trigger"
              data-open={menuOpen && !menuClosing ? "true" : "false"}
              aria-label="More options"
              aria-expanded={menuOpen && !menuClosing}
              aria-haspopup="menu"
              onClick={() => (menuOpen && !menuClosing ? closeMenu() : openMenu())}
            >
              <span className="kf-more-glyph">
                <MoreDotsIcon />
              </span>
            </button>
            {menuOpen && (
              <div
                className="kf-more-menu kell-slide"
                data-closing={menuClosing ? "true" : undefined}
                role="menu"
                ref={menuSlide("button, a")}
              >
                <button
                  type="button"
                  role="menuitem"
                  className="kf-more-item"
                  onClick={() => {
                    closeMenu();
                    onHide(way.id);
                  }}
                >
                  Remove from my feed
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="kf-more-item"
                  onClick={() => {
                    closeMenu();
                    sharePost();
                  }}
                >
                  Copy solution link
                </button>
                <Link
                  href={procedureHref}
                  role="menuitem"
                  className="kf-more-item"
                  style={{ textDecoration: "none" }}
                  onClick={() => closeMenu()}
                >
                  Report a problem
                </Link>
              </div>
            )}
          </div>
        </header>

        {/* Main thing: Goal Title -> opens Solution Page */}
        <h3 className="kf-post-title">
          <Link href={solutionHref}>{way.goal_name}</Link>
        </h3>

        {/* X-style truncated poster note / blurb */}
        {bodyText && (
          <>
            <p className={expandedText ? "kf-post-body" : "kf-post-body kf-post-body-clamped"}>
              {bodyText}
            </p>
            {isLong && (
              <button
                type="button"
                className="kf-show-more"
                onClick={() => setExpandedText((v) => !v)}
              >
                {expandedText ? "Show less" : "Show more"}
              </button>
            )}
          </>
        )}

        {/* Optional attachments: author image, audio, or deliverable output preview */}
        {(authorImage || isAudioOutput || details.output || snippet) && (
          <div className="kf-attachments">
            {authorImage && (
              <Link href={solutionHref} className="kf-attach-media" aria-label={`Attachment for ${way.goal_name}`}>
                <img src={authorImage} alt={`${way.goal_name} output attachment`} loading="lazy" />
              </Link>
            )}
            {isAudioOutput && details.output?.url && (
              <audio className="kf-attach-audio" controls src={details.output.url} preload="metadata" />
            )}
            {(details.output || snippet) && !isAudioOutput && (
              <Link href={solutionHref} className="kf-attach-strip">
                <div className="kf-attach-meta">
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
                    <FileDocIcon size={13} />
                    {details.output?.kind === "pdf" || snippet?.pdfUrl
                      ? "PDF Output"
                      : `${(snippet?.kind || details.output?.kind || "Output").toUpperCase()} Output`}
                  </span>
                  <span>
                    {snippet && snippet.count > 1 ? `${snippet.count} deliverables` : `${way.step_count} steps`}
                  </span>
                </div>
                <p className="kf-attach-snippet">
                  {snippet?.text || details.output?.title || "Verified procedure deliverable attached."}
                </p>
              </Link>
            )}
          </div>
        )}

        {/* Sleek icon action bar + Goal / Procedure navigation pills */}
        <div className="kf-icon-bar">
          <div className="kf-icon-group">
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
              data-active={repliesOpen ? "true" : "false"}
              aria-label="Replies"
              aria-expanded={repliesOpen}
              title="Replies"
              onClick={() => setRepliesOpen((v) => !v)}
            >
              <CommentIcon />
              {details.reviewCount > 0 && <span>{details.reviewCount}</span>}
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

            <button
              type="button"
              className="kf-ic-btn"
              aria-label="Share"
              title={copied ? "Link copied" : "Share"}
              onClick={sharePost}
            >
              {copied ? <CheckIcon /> : <ShareIcon />}
            </button>
          </div>

          <div className="kf-icon-group">
            <Link href={goalHref} className="kf-nav-pill" title="Open Goal page">
              <GoalTargetIcon />
              <span>Goal</span>
            </Link>
            <Link href={procedureHref} className="kf-nav-pill" title="Open Procedure page to buy or run">
              <PlayProcedureIcon />
              <span>Procedure</span>
            </Link>
          </div>
        </div>

        {/* Instagram-style inline reply thread */}
        {(visibleReplies.length > 0 || repliesOpen) && (
          <div className="kf-ig-replies">
            {visibleReplies.map((rev) => (
              <div key={rev.id} className="kf-ig-reply">
                <strong>{rev.author_name || "member"}</strong>
                <span>{rev.body}</span>
              </div>
            ))}
            {!repliesOpen && details.reviewCount > 1 && (
              <button
                type="button"
                className="kf-show-more"
                style={{ alignSelf: "flex-start" }}
                onClick={() => setRepliesOpen(true)}
              >
                View all {details.reviewCount} replies
              </button>
            )}
            {repliesOpen && (
              <form className="kf-ig-form" onSubmit={submitReply}>
                <input
                  className="kf-ig-input"
                  value={replyDraft}
                  onChange={(e) => setReplyDraft(e.target.value)}
                  placeholder="Add a reply…"
                  aria-label="Add a reply"
                />
                <button type="submit" className="kf-nav-pill" disabled={posting || replyDraft.trim().length < 1}>
                  {posting ? "…" : "Post"}
                </button>
              </form>
            )}
            {replyErr && <span className="caption" style={{ color: "var(--critical, #b91c1c)" }}>{replyErr}</span>}
          </div>
        )}
      </div>
    </article>
  );
}

export default function GoalFeed({ ways }: { ways: PublicWay[] }) {
  const [hiddenIds, setHiddenIds] = useState<Set<string>>(() => new Set());

  useEffect(() => {
    let live = true;
    void fetchHiddenWayIds().then((ids) => {
      if (live && ids.length > 0) {
        setHiddenIds((prev) => {
          const next = new Set(prev);
          for (const id of ids) next.add(id);
          return next;
        });
      }
    });
    return () => {
      live = false;
    };
  }, []);

  const visible = ways.filter((w) => !hiddenIds.has(w.id));

  return (
    <div className="kf-stream kf-feed-stage">
      {visible.map((way) => (
        <GoalFeedItem
          key={way.id}
          way={way}
          onHide={(id) => {
            setHiddenIds((prev) => new Set(prev).add(id));
            void toggleWayReaction(id, "hide", true);
          }}
        />
      ))}
    </div>
  );
}
