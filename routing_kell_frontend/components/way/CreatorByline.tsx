"use client";
import PersonAvatar from "@/components/chat/PersonAvatar";

/** Who made this Way, as the catalogue's public projection carries them. */
export type Creator = { sub?: string | null; display_name?: string | null; username?: string | null };

function initialsOf(name: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean).slice(0, 2);
  const letters = words.map((word) => word[0]?.toUpperCase() ?? "").join("");
  return letters || "?";
}

/**
 * A Way's creator, under its title (S05 §3.7).
 *
 * The catalogue names a person by `display_name` and `username`, never by an internal id or an email, so this shows
 * the name and — where the person chose one — the `@username` that a buyer can recognise. The avatar is the same
 * `PersonAvatar` a room uses, so a creator looks the same wherever a person meets them.
 */
export default function CreatorByline({ creator, className = "way-byline" }: {
  creator?: Creator | null;
  className?: string;
}) {
  const name = (creator?.display_name || "").trim();
  const handle = (creator?.username || "").trim();
  if (!name && !handle) return null;
  const label = name || `@${handle}`;
  return (
    <p className={className}>
      <PersonAvatar sub={creator?.sub ?? undefined} selfSub="" initials={initialsOf(name || handle)} />
      <span className="way-byline-name">{label}</span>
      {name && handle && <span className="way-byline-handle">@{handle}</span>}
    </p>
  );
}
