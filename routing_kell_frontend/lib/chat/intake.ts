/**
 * The typed intake behind a Way's form (slice02spec §3.8 #1).
 *
 * A Way declares what it needs (`goal_submission_steps.inputs`, normalised by
 * `backend/app/services/room_runs.py::normalize_declared_input`). This module turns that declaration into
 * one of a closed set of controls, says whether what the person typed is acceptable, counts its size
 * against the tier they bought, keeps a paused draft across a reload, and diffs a proposed change.
 *
 * Pure on purpose: `WayRunPanel` should be about drawing, and every rule here is testable without a DOM.
 */

export type IntakeKind = "text" | "file" | "choice" | "multi" | "url" | "repo" | "number" | "json"

export interface IntakeDef {
  key: string
  label?: string
  /** From the server; anything unrecognised draws a text box rather than nothing. */
  kind?: string
  choices?: string[]
  multiple?: boolean
  min?: number
  max?: number
  step?: number
  accept?: string
  required?: boolean
  help?: string
}

const KINDS: readonly IntakeKind[] = ["text", "file", "choice", "multi", "url", "repo", "number", "json"]

export function intakeKind(def: IntakeDef): IntakeKind {
  const kind = String(def.kind ?? "").toLowerCase() as IntakeKind
  if (KINDS.includes(kind)) return kind
  // A declaration that carries options but forgot the kind is still a choice; guessing text would hide them.
  if (Array.isArray(def.choices) && def.choices.length > 0) return def.multiple ? "multi" : "choice"
  return "text"
}

export function choicesOf(def: IntakeDef): string[] {
  return (def.choices ?? []).map((c) => String(c)).filter(Boolean)
}

/** Whether a control needs the person to type before the run can start. */
export function isRequired(def: IntakeDef): boolean {
  return def.required !== false
}

// ------------------------------------------------------------------ validation

const URL_OK = /^https?:\/\/[^\s/$.?#].[^\s]*$/i
const REPO_OK = /^https?:\/\/(?:www\.)?github\.com\/[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+\/?(?:\.git)?$/

/**
 * The sentence to show under a control, or null when the value is acceptable.
 *
 * `value` is the string the form holds. A choice is validated against the options the Way declared, so a
 * stale draft from an older version of the Way cannot submit a value that no longer exists.
 */
export function validateIntake(kind: IntakeKind, value: string, def: IntakeDef = { key: "" }): string | null {
  const text = (value ?? "").trim()
  if (!text) return isRequired(def) ? "This is needed." : null
  if (kind === "url" && !URL_OK.test(text)) return "Use a full address, starting with https://"
  if (kind === "repo" && !REPO_OK.test(text)) return "Use a GitHub address: https://github.com/owner/repo"
  if (kind === "number") {
    const n = Number(text)
    if (!Number.isFinite(n)) return "Use a number."
    if (typeof def.min === "number" && n < def.min) return `At least ${def.min}.`
    if (typeof def.max === "number" && n > def.max) return `At most ${def.max}.`
  }
  if (kind === "json") {
    try {
      JSON.parse(text)
    } catch {
      return "This is not valid JSON."
    }
  }
  if (kind === "choice") {
    const options = choicesOf(def)
    if (options.length && !options.includes(text)) return "Pick one of the options."
  }
  if (kind === "multi") {
    const options = choicesOf(def)
    const picked = text.split(",").map((s) => s.trim()).filter(Boolean)
    if (options.length && picked.some((p) => !options.includes(p))) return "Pick from the options."
  }
  return null
}

/** Whether every required value is present and valid.
 *
 * Inputs are stored keyed `"${step}.${key}"` (`values[def.key]` alone read as empty and left Start permanently
 * disabled). The bare key is still accepted first, for a caller that keys by the definition.
 */
export function intakeComplete(defs: IntakeDef[], values: Record<string, string>): boolean {
  return defs.every((def) => {
    const kind = intakeKind(def)
    if (kind === "file") return true            // a file is checked by the upload, not here
    const value = values[def.key]
      ?? Object.entries(values).find(([key]) => key.endsWith(`.${def.key}`))?.[1]
      ?? ""
    return validateIntake(kind, value, def) === null
  })
}

// ------------------------------------------------------------------ the size meter

export type Measure = "pages" | "words" | "rows" | "lines" | string

/** Words per page for the "pages" meter. One number, stated, because the alternative is a made-up one. */
export const WORDS_PER_PAGE = 500

export interface Size {
  n: number
  unit: string
}

/**
 * How big what the person has typed is, in the Way's own unit.
 *
 * `pages` is estimated from words at `WORDS_PER_PAGE`, because that is the only honest conversion available
 * without parsing the document. Anything the server does not name falls back to words.
 */
export function countSize(values: Record<string, string>, measure: Measure | null | undefined): Size {
  const texts = Object.values(values).filter((v) => typeof v === "string" && v.trim())
  const words = texts.reduce((n, v) => n + v.trim().split(/\s+/).filter(Boolean).length, 0)
  const unit = (measure ?? "words").toLowerCase()
  if (unit === "pages") return { n: words === 0 ? 0 : Math.max(1, Math.ceil(words / WORDS_PER_PAGE)), unit: "pages" }
  if (unit === "rows" || unit === "lines") {
    const rows = texts.reduce((n, v) => n + v.split("\n").length, 0)
    return { n: rows, unit: unit === "rows" ? "rows" : "lines" }
  }
  return { n: words, unit: "words" }
}

/** `"14 / 25 pages"` when a tier was bought, `"14 pages"` when it was not — never a fake denominator. */
export function meterLabel(size: Size, limit?: number | null): string {
  const bounded = typeof limit === "number" && Number.isFinite(limit) && limit > 0
  // Singular only when the count stands alone: "1 page", but "1 / 25 pages" (the unit is the denominator's).
  const unit = !bounded && size.n === 1 ? size.unit.replace(/s$/, "") : size.unit
  return bounded ? `${size.n} / ${limit} ${unit}` : `${size.n} ${unit}`
}

export function overLimit(size: Size, limit?: number | null): boolean {
  return typeof limit === "number" && Number.isFinite(limit) && limit > 0 && size.n > limit
}

// ------------------------------------------------------------------ a paused draft

const DRAFT_PREFIX = "kell:way-draft:"

export function draftKey(roomId: string): string {
  return `${DRAFT_PREFIX}${roomId}`
}

type StorageLike = Pick<Storage, "getItem" | "setItem" | "removeItem">

function store(): StorageLike | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage
  } catch {
    return null                      // storage blocked (private mode, a policy): a draft is optional
  }
}

export function readDraft(roomId: string, storage: StorageLike | null = store()): Record<string, string> {
  if (!storage || !roomId) return {}
  try {
    const raw = storage.getItem(draftKey(roomId))
    if (!raw) return {}
    const parsed = JSON.parse(raw) as unknown
    if (!parsed || typeof parsed !== "object") return {}
    const out: Record<string, string> = {}
    for (const [k, v] of Object.entries(parsed as Record<string, unknown>)) {
      if (typeof v === "string") out[k] = v
    }
    return out
  } catch {
    return {}
  }
}

export function writeDraft(roomId: string, values: Record<string, string>, storage: StorageLike | null = store()): void {
  if (!storage || !roomId) return
  try {
    const kept = Object.fromEntries(Object.entries(values).filter(([, v]) => typeof v === "string" && v !== ""))
    if (Object.keys(kept).length === 0) storage.removeItem(draftKey(roomId))
    else storage.setItem(draftKey(roomId), JSON.stringify(kept))
  } catch {
    /* a full or blocked store: the draft is a convenience, and losing it must not break the form */
  }
}

export function clearDraft(roomId: string, storage: StorageLike | null = store()): void {
  if (!storage || !roomId) return
  try {
    storage.removeItem(draftKey(roomId))
  } catch {
    /* nothing to do */
  }
}

// ------------------------------------------------------------------ a red/green diff

export type DiffLine = { kind: "same" | "add" | "del"; text: string }

/** Above this many lines the LCS is skipped and the change is shown as a block replacement. */
const DIFF_CAP = 400

/**
 * A line diff for the "AI Proposed" view: lines only in `before` are deletions (red), lines only in `after`
 * are additions (green), and the rest are unchanged. LCS, so a moved paragraph reads as a move rather than
 * a rewrite. Both sides are capped so a 10 MB document cannot hang the pane.
 */
export function diffLines(before: string, after: string): DiffLine[] {
  const a = before.split("\n")
  const b = after.split("\n")
  if (a.length > DIFF_CAP || b.length > DIFF_CAP) {
    return [...a.map((text) => ({ kind: "del" as const, text })), ...b.map((text) => ({ kind: "add" as const, text }))]
  }
  const n = a.length
  const m = b.length
  const lcs: number[][] = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0))
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      lcs[i][j] = a[i] === b[j] ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1])
    }
  }
  const out: DiffLine[] = []
  let i = 0
  let j = 0
  while (i < n && j < m) {
    if (a[i] === b[j]) {
      out.push({ kind: "same", text: a[i] })
      i += 1
      j += 1
    } else if (lcs[i + 1][j] >= lcs[i][j + 1]) {
      out.push({ kind: "del", text: a[i] })
      i += 1
    } else {
      out.push({ kind: "add", text: b[j] })
      j += 1
    }
  }
  while (i < n) out.push({ kind: "del", text: a[i++] })
  while (j < m) out.push({ kind: "add", text: b[j++] })
  return out
}

/** How much a diff changed, for the badge: `{added, removed}`. */
export function diffCount(lines: DiffLine[]): { added: number; removed: number } {
  return lines.reduce(
    (n, l) => (l.kind === "add" ? { ...n, added: n.added + 1 } : l.kind === "del" ? { ...n, removed: n.removed + 1 } : n),
    { added: 0, removed: 0 },
  )
}
