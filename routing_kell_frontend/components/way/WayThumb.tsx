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
  // FNV's low bits are weak and the colour is picked by `% TILES.length`; a final avalanche (murmur3's fmix32)
  // spreads every input bit across them, so similar names stop landing on the same colour.
  h ^= h >>> 16;
  h = Math.imul(h, 0x85ebca6b);
  h ^= h >>> 13;
  h = Math.imul(h, 0xc2b2ae35);
  h ^= h >>> 16;
  return h >>> 0;
}

export function tileFor(title: string) {
  const h = hash(title.trim().toLowerCase());
  const [a, b, tone] = TILES[h % TILES.length];
  // Two or three soft shapes, placed from further bits of the same hash: the same Way always gets the same tile,
  // and two Ways that share a colour pair still differ in composition.
  let s = h;
  const next = (n: number) => { s = Math.imul(s ^ (s >>> 15), 2246822507) >>> 0; return s % n; };
  const shapes = Array.from({ length: 2 + next(2) }, () => ({
    kind: next(2) ? ("circle" as const) : ("rect" as const),
    x: 20 + next(120),
    y: 15 + next(60),
    size: 10 + next(22),
  }));
  return { a, b, tone, angle: 110 + (h % 140), shapes };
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
    // No text: the card prints the Way's name right below, so the tile is a picture-in-waiting, not a second title.
    const t = tileFor(title || "Way");
    return (
      <span
        className={`way-thumb way-thumb-text ${className}`}
        data-tone={t.tone}
        style={{ backgroundImage: `linear-gradient(${t.angle}deg, ${t.a}, ${t.b})` }}
        aria-hidden="true"
      >
        <svg className="way-thumb-shapes" viewBox="0 0 160 90" preserveAspectRatio="xMidYMid slice">
          {t.shapes.map((s, i) =>
            s.kind === "circle"
              ? <circle key={i} cx={s.x} cy={s.y} r={s.size} />
              : <rect key={i} x={s.x - s.size} y={s.y - s.size * 0.6} width={s.size * 2} height={s.size * 1.2} rx={s.size * 0.25} />,
          )}
        </svg>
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
