"use client"
/**
 * The room's right rail: "Up Next" discovery for this room and, only where it is honest, a sponsored card.
 *
 * The cards come from `GET /v1/rooms/{id}/recommendations` (backend/app/services/recommendations.py), which
 * ranks by quality-per-impression with one reserved exploration slot and at most one card per creator. The
 * endpoint already refuses a sponsored card in a paid or PRIVATE room; the rail repeats no ad of its own.
 *
 * Clicking a card opens it **here**, in the rail, rather than navigating away: a person comparing Ways mid-run
 * should not lose the run to a page change. The full page is still one deliberate click away, because buying
 * and starting a Way live there and nowhere else.
 */
import Link from "next/link"
import { useCallback, useEffect, useState } from "react"

import PersonAvatar from "@/components/chat/PersonAvatar"
import WayThumb from "@/components/way/WayThumb"
import { MCP_ORIGIN } from "@/lib/connector"
import { listPublicWaysPage, type PublicWay } from "@/lib/public-ways"
import { getAccessToken } from "@/lib/session"

/** Who built the Way this room runs, as `_room_json` sends it (backend/app/services/rooms.py). */
export interface Creator {
  sub: string
  name?: string | null
  username?: string | null
  /** How the Way was checked: a person approved it, or a model did. Anything else has no badge. */
  badge?: "reviewed" | "ai_reviewed" | null
}

/** One "Up Next" card, as the recommendations service returns it. */
export interface Recommendation {
  id: string
  way_id?: string
  title: string
  reason_tag?: string
  chain_reason?: string | null
  price_paise?: number | null
  price_currency?: string | null
  thumb_url?: string | null
  verification_state?: string | null
  exploration_slot?: boolean
  creator?: { sub?: string | null; name?: string | null; username?: string | null; avatar_url?: string | null } | null
}

export interface SponsoredCard {
  id?: string
  campaign_id?: string
  badge?: string
  title: string
  body?: string
  cta_label?: string
  href?: string
}

function initialsOf(creator: { name?: string | null; username?: string | null }): string {
  const source = (creator.name || creator.username || "k").trim()
  const parts = source.split(/\s+/).filter(Boolean)
  const letters = parts.length > 1 ? `${parts[0][0]}${parts[parts.length - 1][0]}` : source.slice(0, 2)
  return letters.toUpperCase()
}

function rupees(paise?: number | null): string {
  if (paise == null || !Number.isFinite(paise) || paise <= 0) return "Free"
  const r = paise / 100
  return `₹${Number.isInteger(r) ? r.toLocaleString("en-IN") : r.toFixed(2)}`
}

async function authedGet(path: string): Promise<Response | null> {
  const token = await getAccessToken()
  if (!token) return null
  try {
    return await fetch(`${MCP_ORIGIN}${path}`, {
      headers: { Accept: "application/json", Authorization: `Bearer ${token}` },
      cache: "no-store",
    })
  } catch {
    return null
  }
}

async function logEvent(body: Record<string, unknown>): Promise<void> {
  const token = await getAccessToken()
  if (!token) return
  try {
    await fetch(`${MCP_ORIGIN}/v1/recommendations/events`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body: JSON.stringify(body),
      keepalive: true,
    })
  } catch {
    // Telemetry is best effort: losing one impression must never break the rail.
  }
}

/**
 * The same published Ways the Tasks page shows, minus the Way this room runs. Every room gets them, not only a Way's.
 */
export default function RoomRail({ wayId, roomId, creator, hidden = false }: { wayId?: string; roomId?: string; creator?: Creator | null; hidden?: boolean }) {
  const [items, setItems] = useState<Recommendation[]>([])
  const [sponsored, setSponsored] = useState<SponsoredCard | null>(null)
  const [loaded, setLoaded] = useState(false)
  const [open, setOpen] = useState<Recommendation | null>(null)

  const load = useCallback(async () => {
    let live = true
    setLoaded(false)
    if (roomId) {
      const res = await authedGet(`/v1/rooms/${encodeURIComponent(roomId)}/recommendations`)
      if (!live) return
      if (res?.ok) {
        const body = await res.json().catch(() => null)
        const got: Recommendation[] = Array.isArray(body?.items) ? body.items : []
        setItems(got)
        setSponsored(body?.sponsored ?? null)
        setLoaded(true)
        // One `shown` per card, at the position it was drawn: this is the public impression record.
        got.forEach((item, i) => {
          void logEvent({ event_kind: "shown", recommended_id: item.id, source_room_id: roomId,
                          reason_tag: item.reason_tag || "", position: i,
                          exploration_slot: Boolean(item.exploration_slot), creator_user_id: item.creator?.sub || undefined })
        })
        return
      }
    }
    // A room without a run (or before S09) still gets the honest catalogue, exactly as /task shows it.
    const got = await listPublicWaysPage("", 13, 0)
    if (!live) return
    if (got.kind === "ok") {
      setItems(got.data.ways.map((w: PublicWay) => ({
        id: w.id, title: w.goal_name, price_paise: w.price_paise, thumb_url: w.thumb_url,
        verification_state: w.status, creator: { sub: w.creator?.sub, name: w.creator?.display_name,
                                                   username: w.creator?.username },
      })))
    }
    setSponsored(null)
    setLoaded(true)
  }, [roomId])

  useEffect(() => { void load() }, [load])

  const shown = items.filter((w) => w.id !== wayId).slice(0, 12)
  return (
    <aside className="dg-rail" aria-label="More Ways" data-hidden={hidden ? "true" : undefined} aria-hidden={hidden || undefined}>
      {/* Who built the Way this room runs (slice02spec 3.8 #4). Above the Ways because it answers "whose
          procedure am I trusting?", which is the question a room that runs someone else's steps raises. */}
      {creator && (
        <section className="dg-rail-card dg-creator" aria-label="Built by">
          <div className="dg-rail-head"><h2>Built by</h2></div>
          <div className="dg-creator-row">
            <PersonAvatar sub={creator.sub} selfSub={creator.sub} initials={initialsOf(creator)}
                          className="dg-avatar dg-avatar-sm" />
            <span className="dg-creator-who">
              <span className="dg-creator-name">{creator.name || creator.username || "the creator"}</span>
              {creator.username && <span className="dg-creator-handle">@{creator.username}</span>}
            </span>
            {creator.badge && (
              <span className="dg-creator-badge" data-badge={creator.badge}>
                {creator.badge === "reviewed" ? "Reviewed" : "AI reviewed"}
              </span>
            )}
          </div>
        </section>
      )}
      {/* The run is NOT here. It is the room's main pane when the room belongs to a Way (WayRunPanel in
          RoomView); the rail keeps discovery only. */}
      <section className="dg-rail-card">
        <div className="dg-rail-head">
          <h2>{open ? "Way" : "Up Next"}</h2>
          {open ? (
            <button type="button" className="dg-rail-link" onClick={() => setOpen(null)}>Back</button>
          ) : (
            <Link className="dg-rail-ad-link" href="/task">See all</Link>
          )}
        </div>
        {open ? (
          <div className="dg-rail-way-detail">
            <WayThumb url={open.thumb_url ?? null} title={open.title} className="dg-rail-detail-thumb" />
            <h3 className="dg-rail-detail-name">{open.title}</h3>
            {open.creator && (
              <div className="dg-creator-row" style={{ margin: "6px 0" }}>
                <PersonAvatar sub={open.creator.sub || "creator"} selfSub={open.creator.sub || "creator"}
                              initials={initialsOf(open.creator)} className="dg-avatar dg-avatar-sm" />
                <span className="dg-creator-name">{open.creator.name || open.creator.username || "Creator"}</span>
              </div>
            )}
            {open.chain_reason && (
              <p className="dg-rail-muted" style={{ margin: "4px 0 8px", color: "var(--accent, #0f766e)", fontWeight: 500 }}>
                {open.chain_reason}
              </p>
            )}
            <dl className="dg-rail-meta">
              <div><dt>Price</dt><dd>{rupees(open.price_paise)}</dd></div>
              {open.verification_state === "verified" && <div><dt>Check</dt><dd>Verified</dd></div>}
            </dl>
            <Link className="dg-rail-cta" href={`/proc/${encodeURIComponent(open.way_id || open.id)}`}
                  onClick={() => void logEvent({ event_kind: "started", recommended_id: open.id,
                                                 source_room_id: roomId, reason_tag: open.reason_tag || "" })}>
              Open the Way page
            </Link>
          </div>
        ) : !loaded ? (
          <p className="dg-rail-muted" role="status">Loading…</p>
        ) : shown.length ? (
          <ul className="dg-rail-ways">
            {shown.map((w, i) => (
              <li key={w.id}>
                <button type="button" className="dg-rail-way dg-rail-way-card"
                        onClick={() => { setOpen(w); void logEvent({ event_kind: "clicked", recommended_id: w.id,
                          source_room_id: roomId, reason_tag: w.reason_tag || "", position: i,
                          exploration_slot: Boolean(w.exploration_slot), creator_user_id: w.creator?.sub || undefined }) }}
                        aria-label={`Show ${w.title} here`}>
                  <WayThumb url={w.thumb_url ?? null} title={w.title} className="dg-rail-thumb" />
                  <span className="dg-rail-name">{w.title}</span>
                  {w.chain_reason && <span className="dg-rail-muted" style={{ color: "var(--accent, #0f766e)" }}>{w.chain_reason}</span>}
                  {(w.creator?.name || w.creator?.username) && <span className="dg-rail-muted">{w.creator.name || w.creator.username}</span>}
                  <span className="dg-rail-price">{rupees(w.price_paise)}</span>
                  {(w.verification_state === "verified" || w.exploration_slot) && (
                    <span className="dg-rail-pill" data-kind={w.exploration_slot ? "explore" : "verified"}>
                      {w.exploration_slot ? "New" : "Verified"}
                    </span>
                  )}
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="dg-rail-muted">No published Ways yet.</p>
        )}
      </section>

      {sponsored ? (
        <section className="dg-rail-card dg-rail-ad" aria-label="Sponsored">
          <p className="dg-rail-ad-h">{sponsored.badge || "Sponsored"}</p>
          <p className="dg-rail-name">{sponsored.title}</p>
          {sponsored.body && <p className="dg-rail-muted">{sponsored.body}</p>}
          {sponsored.href && (
            <a className="dg-rail-ad-link" href={sponsored.href} rel="sponsored noopener noreferrer" target="_blank">
              {sponsored.cta_label || "Learn more"}
            </a>
          )}
        </section>
      ) : (
        <section className="dg-rail-card dg-rail-ad">
          <p className="dg-rail-ad-h">Sponsor a Goal</p>
          <p className="dg-rail-muted">This space is only for a paid, reviewed placement. Nothing is shown here today.</p>
          <Link className="dg-rail-ad-link" href="/account/sponsorships">Advertise</Link>
        </section>
      )}
    </aside>
  )
}
