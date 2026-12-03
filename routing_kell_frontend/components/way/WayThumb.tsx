"use client";
/**
 * A Way's thumbnail: the picture on its catalogue card and at the top of its page (backend:
 * app/services/way_thumbnails.py). Every published Way gets one drawn from its own title and description, so
 * the catalogue varies Way to Way; an author may upload their own, which is screened before it is shown.
 *
 * While a Way has no picture yet (it is being drawn, or drawing failed), or the image fails to load, this draws a
 * text tile instead: the Way's name on a colour taken from that name, so even the fallback differs card to card
 * and never shows a broken image.
 */
import { useState } from "react";
import { MCP_ORIGIN } from "@/lib/connector";
import "@/app/way/thumb.css";

/** The URL to load: the API answers an absolute URL, or a path on itself when it has no public host configured. */
export function thumbSrc(url?: string | null): string | null {
  if (!url) return null;
  return url.startsWith("/") ? `${MCP_ORIGIN}${url}` : url;
}

// Pairs that hold together and keep dark text readable on the light ones and light text on the dark ones.
const TILES: [string, string, "light" | "dark"][] = [
  ["#FFE9A8", "#FFD21F", "light"],
  ["#D7ECF5", "#7FB8D6", "light"],
  ["#E4EFD9", "#9CC48A", "light"],
  ["#F8DCCF", "#E39A7A", "light"],
  ["#E9E1F7", "#A993D8", "light"],
  ["#F6D9E4", "#D98AA8", "light"],
  ["#1E2A44", "#33507A", "dark"],
  ["#2B1F33", "#5B3F73", "dark"],
  ["#14332A", "#2F6B57", "dark"],
  ["#3A2418", "#7A4A30", "dark"],
];

function hash(text: string): number {
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

export function tileFor(title: string) {
  const h = hash(title.trim().toLowerCase());
  const [a, b, tone] = TILES[h % TILES.length];
  return { a, b, tone, angle: 110 + (h % 140) };
}

export default function WayThumb({
  url,
  title,
  className = "",
  eager = false,
  sizes = "(max-width: 700px) 100vw, 360px",
}: {
  url?: string | null;
  title: string;
  className?: string;
  /** The page's main picture loads at once; catalogue cards load as they scroll in. */
  eager?: boolean;
  sizes?: string;
}) {
  const [broken, setBroken] = useState(false);
  const src = thumbSrc(url);
  if (!src || broken) {
    const t = tileFor(title || "Way");
    return (
      <span
        className={`way-thumb way-thumb-text ${className}`}
        data-tone={t.tone}
        style={{ backgroundImage: `linear-gradient(${t.angle}deg, ${t.a}, ${t.b})` }}
        aria-hidden="true"
      >
        <span className="way-thumb-name">{title || "Way"}</span>
      </span>
    );
  }
  return (
    <span className={`way-thumb ${className}`}>
      <img
        src={src}
        alt=""
        width={1280}
        height={720}
        sizes={sizes}
        loading={eager ? "eager" : "lazy"}
        decoding="async"
        onError={() => setBroken(true)}
      />
    </span>
  );
}
