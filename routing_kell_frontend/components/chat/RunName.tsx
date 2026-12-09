"use client"
/**
 * A run's name, editable in place (slice02spec §3.8 #4).
 *
 * `rooms.title` is a unique `#slug` and stays what the sync engine and URLs use. This edits
 * `rooms.display_name`, the line a person reads — "Biotech Series A Check — Q3" instead of
 * "#create-a-research-report-in-neurips-format-2". Any member may rename the run; the server decides
 * that, and this control only asks.
 *
 * Kept out of `RoomView` so it can be tested without mounting the whole room (a broker, a sync engine,
 * the composer). The room header renders it where its `<h1>` was.
 */
import { useEffect, useRef, useState } from "react"

export default function RunName({ name, fallback, onSave }: {
  /** `rooms.display_name`, or null when the run has never been named. */
  name?: string | null
  /** What to show when there is no name: the prettified room label. */
  fallback: string
  /** Save the new name; `null` clears it. May be async; the field closes either way. */
  onSave: (next: string | null) => void | Promise<void>
}) {
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState("")
  const saving = useRef(false)
  const cancelled = useRef(false)
  const field = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (editing) field.current?.select()
  }, [editing])

  async function save() {
    if (saving.current || cancelled.current) return
    const next = draft.trim() || null
    setEditing(false)
    if (next === (name ?? null)) return        // nothing changed: do not spend a PATCH on a click-away
    saving.current = true
    try {
      await onSave(next)
    } finally {
      saving.current = false
    }
  }

  if (!editing) {
    return (
      <div className="dg-runname">
        <h1>{name || fallback}</h1>
        <button
          type="button"
          className="dg-runname-edit"
          aria-label="Name this run"
          title={name ? "Rename this run" : "Name this run"}
          onClick={() => { setDraft(name ?? ""); cancelled.current = false; setEditing(true) }}
        >
          <span aria-hidden="true">✎</span>
        </button>
      </div>
    )
  }

  return (
    <form className="dg-runname-form" onSubmit={(e) => { e.preventDefault(); void save() }}>
      <input
        ref={field}
        className="dg-runname-input"
        value={draft}
        maxLength={80}
        aria-label="Run name"
        placeholder="Name this run"
        onChange={(e) => setDraft(e.target.value)}
        onBlur={() => void save()}
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            cancelled.current = true
            setEditing(false)
          }
        }}
      />
    </form>
  )
}
