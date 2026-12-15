"use client";
import { useEffect, useRef } from "react";

/**
 * The foot of a scrolling catalogue. It watches a sentinel near the bottom and asks for the next page
 * before the reader reaches it; the button is the same action for keyboard users and for browsers
 * without IntersectionObserver. The parent's busy flag makes a burst of scroll events one request.
 */
export default function LoadMore({
  hasMore,
  busy,
  onMore,
  label = "more",
}: {
  hasMore: boolean;
  busy: boolean;
  onMore: () => void;
  label?: string;
}) {
  const sentinel = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = sentinel.current;
    if (!el || !hasMore || busy || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) onMore();
      },
      { rootMargin: "480px 0px" },
    );
    io.observe(el);
    return () => io.disconnect();
  }, [hasMore, busy, onMore]);

  if (!hasMore) return null;
  return (
    <div ref={sentinel} className="load-more">
      <button type="button" onClick={onMore} disabled={busy}>
        {busy ? `Loading ${label}…` : `Load ${label}`}
      </button>
    </div>
  );
}
