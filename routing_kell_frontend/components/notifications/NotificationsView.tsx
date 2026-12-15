"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { MCP_ORIGIN } from "@/lib/connector";
import { getSession, onSessionChange, type Session } from "@/lib/session";
import { springVars } from "@/lib/chat/spring";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import PersonAvatar from "@/components/chat/PersonAvatar";
import {
  fetchNotifications,
  formatRelativeTime,
  initialsOf,
  markNotificationsRead,
  type SocialNotification,
} from "@/lib/feed-enrichment";
import { CommentIcon, HeartIcon, RepostIcon, UpvoteIcon } from "@/components/feed/FeedIcons";
import "@/components/feed/feed.css";

type NotifFilter = "all" | "like" | "repost" | "comment";

const FILTERS: { id: NotifFilter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "like", label: "Likes" },
  { id: "repost", label: "Reposts" },
  { id: "comment", label: "Comments" },
];

function KindIcon({ kind }: { kind: SocialNotification["kind"] }) {
  if (kind === "like") {
    return (
      <span className="kn-kind-badge" data-tone="like" aria-hidden="true">
        <HeartIcon size={13} filled />
      </span>
    );
  }
  if (kind === "repost") {
    return (
      <span className="kn-kind-badge" data-tone="repost" aria-hidden="true">
        <RepostIcon size={13} />
      </span>
    );
  }
  if (kind === "comment_upvote") {
    return (
      <span className="kn-kind-badge" data-tone="upvote" aria-hidden="true">
        <UpvoteIcon size={13} />
      </span>
    );
  }
  return (
    <span className="kn-kind-badge" data-tone="comment" aria-hidden="true">
      <CommentIcon size={13} />
    </span>
  );
}

function actionCopy(kind: SocialNotification["kind"]): string {
  switch (kind) {
    case "like":
      return "liked your procedure";
    case "repost":
      return "reposted your procedure";
    case "comment":
      return "commented on";
    case "comment_upvote":
      return "upvoted your comment on";
  }
}

export default function NotificationsView() {
  const vars = useMemo(() => springVars(), []);
  const slide = useSlideHighlight();
  const [session, setSession] = useState<Session | null | undefined>(undefined);
  const [items, setItems] = useState<SocialNotification[]>([]);
  const [unread, setUnread] = useState(0);
  const [loading, setLoading] = useState(true);
  const [filter, setFilter] = useState<NotifFilter>("all");
  const [marking, setMarking] = useState(false);

  useEffect(() => {
    let live = true;
    getSession().then((s) => { if (live) setSession(s); });
    const off = onSessionChange((s) => { if (live) setSession(s); });
    return () => { live = false; off(); };
  }, []);

  useEffect(() => {
    if (!session) {
      setLoading(false);
      return;
    }
    let live = true;
    setLoading(true);
    void fetchNotifications(60).then((res) => {
      if (!live) return;
      setItems(res.notifications);
      setUnread(res.unread_count);
      setLoading(false);
    });
    const onNewNotif = (e: Event) => {
      const notif = (e as CustomEvent<SocialNotification>).detail;
      if (!notif?.id) return;
      setItems((prev) => (prev.some((x) => x.id === notif.id) ? prev : [notif, ...prev]));
      setUnread((u) => u + 1);
    };
    window.addEventListener("kell:notification-new", onNewNotif);
    return () => {
      live = false;
      window.removeEventListener("kell:notification-new", onNewNotif);
    };
  }, [session]);

  const visible = useMemo(() => {
    if (filter === "all") return items;
    if (filter === "comment") {
      return items.filter((n) => n.kind === "comment" || n.kind === "comment_upvote");
    }
    return items.filter((n) => n.kind === filter);
  }, [items, filter]);

  async function handleMarkAllRead() {
    if (marking || unread === 0) return;
    setMarking(true);
    await markNotificationsRead();
    setItems((prev) => prev.map((n) => ({ ...n, read: true })));
    setUnread(0);
    setMarking(false);
  }

  function handleOpenItem(n: SocialNotification) {
    if (!n.read) {
      setItems((prev) => prev.map((x) => (x.id === n.id ? { ...x, read: true } : x)));
      setUnread((u) => Math.max(0, u - 1));
      void markNotificationsRead(n.id);
    }
  }

  return (
    <section className="frame kn-page" style={vars}>
      <header className="kn-head">
        <div>
          <h1 className="kn-title">Notifications</h1>
        </div>
        {session && unread > 0 && (
          <button
            type="button"
            className="kf-nav-pill"
            disabled={marking}
            onClick={() => void handleMarkAllRead()}
          >
            {marking ? "Marking…" : `Mark all read (${unread})`}
          </button>
        )}
      </header>

      {session === undefined && (
        <p className="caption" role="status">Checking your session…</p>
      )}

      {session === null && (
        <div className="empty" role="status" style={{ marginTop: 18 }}>
          <b>Sign in to view notifications.</b>
          <p>
            <Link href="/sign-in?redirect=/notifications" style={{ textDecoration: "underline" }}>
              Sign in
            </Link>{" "}
            to see likes, reposts, and comments on your procedures.
          </p>
        </div>
      )}

      {session && (
        <>
          <div
            className="kn-tabs kell-slide"
            role="tablist"
            aria-label="Filter notifications"
            ref={slide('button[role="tab"]', '[aria-selected="true"]')}
          >
            {FILTERS.map((f) => (
              <button
                key={f.id}
                type="button"
                role="tab"
                className="kn-tab"
                aria-selected={filter === f.id}
                onClick={() => setFilter(f.id)}
              >
                {f.label}
              </button>
            ))}
          </div>

          {loading ? (
            <p className="caption" role="status" style={{ marginTop: 20 }}>Loading notifications…</p>
          ) : visible.length === 0 ? (
            <div className="kn-empty">
              <p className="caption">
                {filter === "all"
                  ? "No notifications yet. When people like, repost, or comment on your procedures, they will appear here."
                  : `No ${filter} notifications yet.`}
              </p>
            </div>
          ) : (
            <ul className="kn-list kf-feed-stage">
              {visible.map((n, idx) => (
                <li
                  key={n.id}
                  className="kn-row"
                  data-unread={!n.read ? "true" : undefined}
                  style={{ ["--st-i" as string]: idx }}
                >
                  <Link
                    href={`/solution/${encodeURIComponent(n.submission_id)}`}
                    className="kn-row-link"
                    onClick={() => handleOpenItem(n)}
                  >
                    <div className="kn-avatar-wrap">
                      <PersonAvatar
                        sub={n.actor_id}
                        selfSub=""
                        initials={initialsOf(n.actor_name)}
                        photoUrl={n.actor_id ? `${MCP_ORIGIN}/v1/people/${encodeURIComponent(n.actor_id)}/photo` : null}
                        className="kf-avatar"
                      />
                      <KindIcon kind={n.kind} />
                    </div>
                    <div className="kn-row-body">
                      <p className="kn-row-line">
                        <strong>{n.actor_name}</strong>
                        {n.actor_handle && <span className="kn-handle">@{n.actor_handle}</span>}{" "}
                        <span className="kn-verb">{actionCopy(n.kind)}</span>{" "}
                        {n.goal_name && <strong>{n.goal_name}</strong>}
                      </p>
                      {(n.kind === "comment" || n.kind === "comment_upvote") && n.excerpt && (
                        <p className="kn-excerpt">“{n.excerpt}”</p>
                      )}
                      <span className="kn-time">{formatRelativeTime(n.created_at)}</span>
                    </div>
                    {!n.read && <span className="kn-unread-dot" aria-label="Unread" />}
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  );
}
