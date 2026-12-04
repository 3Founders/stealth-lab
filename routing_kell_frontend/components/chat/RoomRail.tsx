"use client"
/**
 * The room's right rail: the run's output, other Ways for this goal, and an honest advertising slot.
 *
 * Lifted from the deleted `/chat/present` page (owner, 2026-11-23: "this feels like a totally new page; add the
 * right-panel components in the right sidebar in chats, not another endpoint"). The room is the one place a Way
 * runs, so its rail lives with it.
 *
 * The list is discovery only: the published catalogue, as on the Tasks page. The ad slot is a labelled placeholder, not a fake sponsor: a page whose claim is evidence cannot afford
 * an invented picture.
 */
import Link from "next/link"
import { useEffect, useState } from "react"

import WayThumb from "@/components/way/WayThumb"
import { listPublicWaysPage, type PublicWay } from "@/lib/public-ways"

function rupees(paise?: number | null): string {
  if (paise == null || !Number.isFinite(paise) || paise <= 0) return "Free"
  const r = paise / 100
  return `₹${Number.isInteger(r) ? r.toLocaleString("en-IN") : r.toFixed(2)}`
}

/**
 * The same published Ways the Tasks page shows (owner, 2026-12-04: "in rooms, on the right side bar, show these same
 * ways which are recommended on tasks page"), minus the Way this room runs. Every room gets them, not only a Way's.
 */
export default function RoomRail({ wayId }: { wayId?: string; roomId?: string }) {
  const [ways, setWays] = useState<PublicWay[]>([])
  const [loaded, setLoaded] = useState(false)

  useEffect(() => {
    let live = true
    void (async () => {
      const got = await listPublicWaysPage("", 13, 0)
      if (!live) return
      if (got.kind === "ok") setWays(got.data.ways)
      setLoaded(true)
    })()
    return () => { live = false }
  }, [])

  const shown = ways.filter((w) => w.id !== wayId).slice(0, 12)
  return (
    <aside className="dg-rail" aria-label="More Ways">
      {/* The run is NOT here. It is the room's main pane when the room belongs to a Way (WayRunPanel in RoomView);
          the rail keeps discovery only. */}
      <section className="dg-rail-card">
        <div className="dg-rail-head">
          <h2>Ways</h2>
          <Link className="dg-rail-ad-link" href="/task">See all</Link>
        </div>
        {!loaded ? (
          <p className="dg-rail-muted" role="status">Loading…</p>
        ) : shown.length ? (
          <ul className="dg-rail-ways">
            {shown.map((w) => (
              <li key={w.id}>
                <Link className="dg-rail-way dg-rail-way-card" href={`/way/${encodeURIComponent(w.id)}`}>
                  <WayThumb url={w.thumb_url ?? null} title={w.goal_name} className="dg-rail-thumb" />
                  <span className="dg-rail-name">{w.goal_name}</span>
                  <span className="dg-rail-price">{rupees(w.price_paise)}</span>
                </Link>
              </li>
            ))}
          </ul>
        ) : (
          <p className="dg-rail-muted">No published Ways yet.</p>
        )}
      </section>

      <section className="dg-rail-card dg-rail-ad">
        <p className="dg-rail-ad-h">Advertise your product or procedure</p>
        <p className="dg-rail-muted">
          This space is for a sponsored slot. It is not for sale yet, so it says so instead of showing something.
        </p>
        <Link className="dg-rail-ad-link" href="/submit">Submit a Way</Link>
      </section>
    </aside>
  )
}
