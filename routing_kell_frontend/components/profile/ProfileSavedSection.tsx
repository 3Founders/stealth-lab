"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { springVars } from "@/lib/chat/spring";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import {
  fetchProfileCollections,
  formatRelativeTime,
  toggleWayReaction,
  type ProfileCollectionItem,
  type ProfileCollections,
} from "@/lib/feed-enrichment";
import { BookmarkIcon, HeartIcon, PlayProcedureIcon, RepostIcon } from "@/components/feed/FeedIcons";
import "@/components/feed/feed.css";

type BucketKey = "saved" | "liked" | "reposted";

const TABS: { id: BucketKey; label: string }[] = [
  { id: "saved", label: "Saved" },
  { id: "liked", label: "Liked" },
  { id: "reposted", label: "Reposted" },
];

export default function ProfileSavedSection() {
  const vars = useMemo(() => springVars(), []);
  const slide = useSlideHighlight();
  const [active, setActive] = useState<BucketKey>("saved");
  const [data, setData] = useState<ProfileCollections>({ saved: [], liked: [], reposted: [] });
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let live = true;
    setLoading(true);
    void fetchProfileCollections(50).then((res) => {
      if (!live) return;
      setData(res);
      setLoading(false);
    });
    return () => { live = false; };
  }, []);

  const list: ProfileCollectionItem[] = data[active];

  async function removeFromBucket(item: ProfileCollectionItem) {
    const kind = active === "saved" ? "save" : active === "liked" ? "like" : "repost";
    setData((prev) => ({
      ...prev,
      [active]: prev[active].filter((x) => x.id !== item.id),
    }));
    const res = await toggleWayReaction(item.id, kind, false);
    if (!res.ok) {
      // Restore on error
      setData((prev) => ({
        ...prev,
        [active]: [item, ...prev[active]],
      }));
    }
  }

  return (
    <section className="profile-card kp-saved-section" style={vars} aria-label="Saved, liked, and reposted procedures">
      <div className="kp-saved-head">
        <h2 className="h3" style={{ margin: 0 }}>Library</h2>
        <div
          className="kn-tabs kell-slide"
          role="tablist"
          aria-label="Profile library"
          ref={slide('button[role="tab"]', '[aria-selected="true"]')}
        >
          {TABS.map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              className="kn-tab"
              aria-selected={active === t.id}
              onClick={() => setActive(t.id)}
            >
              <span>{t.label}</span>
              {data[t.id].length > 0 && (
                <span className="kp-tab-count mono">{data[t.id].length}</span>
              )}
            </button>
          ))}
        </div>
      </div>

      {loading ? (
        <p className="small dim" role="status">Loading your {active} procedures…</p>
      ) : list.length === 0 ? (
        <p className="small dim" style={{ margin: "6px 0 0" }}>
          {active === "saved"
            ? "No saved procedures yet. Tap the bookmark icon on any post in the feed to save it here."
            : active === "liked"
              ? "No liked procedures yet."
              : "No reposted procedures yet."}
        </p>
      ) : (
        <ul className="kp-saved-list">
          {list.map((item) => {
            const creator = item.creator?.display_name || item.creator?.username || "kell creator";
            return (
              <li key={`${active}-${item.id}`} className="kp-saved-row">
                <div className="kp-saved-main">
                  <Link href={`/solution/${encodeURIComponent(item.id)}`} className="kp-saved-title">
                    {item.goal_name}
                  </Link>
                  {item.description && (
                    <p className="kp-saved-desc">{item.description}</p>
                  )}
                  <div className="kp-saved-meta">
                    <span>{creator}</span>
                    {item.step_count > 0 && <span>· {item.step_count} steps</span>}
                    {item.reacted_at && <span>· {formatRelativeTime(item.reacted_at)}</span>}
                  </div>
                </div>
                <div className="kp-saved-actions">
                  <Link
                    href={`/way/${encodeURIComponent(item.id)}`}
                    className="kf-nav-pill"
                    title="Open Procedure"
                  >
                    <PlayProcedureIcon size={13} />
                    <span>Open</span>
                  </Link>
                  <button
                    type="button"
                    className="kf-ic-btn"
                    data-tone={active === "saved" ? "save" : active === "liked" ? "like" : "repost"}
                    data-active="true"
                    aria-label={active === "saved" ? "Remove bookmark" : active === "liked" ? "Unlike" : "Undo repost"}
                    title={active === "saved" ? "Remove bookmark" : active === "liked" ? "Unlike" : "Undo repost"}
                    onClick={() => void removeFromBucket(item)}
                  >
                    {active === "saved" ? (
                      <BookmarkIcon size={15} filled />
                    ) : active === "liked" ? (
                      <HeartIcon size={15} filled />
                    ) : (
                      <RepostIcon size={15} />
                    )}
                  </button>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
