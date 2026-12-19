"use client"
/**
 * A Way's run, as the room's MAIN pane.
 *
 * The room renders this instead of the conversation when the room belongs to a Way. It follows the site's own pages
 * rather than inventing a look: the same font, the same tokens (--ink, --grey, --rule-strong, --surface), the same
 * measured left-aligned column as /way (app/way/way.css). An earlier version centred everything and set its own
 * sizes, which read as a different product (owner, 2026-11-23: "this is bad UI, take a look at other pages we've
 * built ... use the same font").
 *
 * What it shows, in order: what the Way is, where it has got to, the steps (bold titles, state per step), what it
 * needs from a person when it pauses, and the files it produced -- each of which opens in the room's right-hand canvas
 * or downloads. There is no second, inline viewer: one place to read a file is the whole point of the canvas (owner,
 * 2026-12-05: "there are 2 options view and open, remove view altogether").
 */
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react"
import { canvasDocHeading, extractCanvasDoc } from "@/lib/chat/canvas-extract"

import { MCP_ORIGIN } from "@/lib/connector"
import { openRoomStream } from "@/lib/sse"
import { getAccessToken } from "@/lib/session"
import { downloadArtifact } from "@/lib/api"
import { PanelToggleIcon } from "@/components/chat/icons"
import TierLimitBanner, { tierLimitFrom, type TierLimit } from "@/components/way/TierLimitBanner"
import HumanForm, { hasFields, summarize, type FormSchema } from "@/components/review/HumanForm"
import { editField, getCanvasHtml, getDocument, newEditKey, replayRoomStep, type TrialDocument } from "@/lib/trials"
import {
  choicesOf, clearDraft, countSize, diffLines, intakeComplete, intakeKind, meterLabel, overLimit,
  readDraft, validateIntake, writeDraft,
} from "@/lib/chat/intake"
import Markdown from "@/components/chat/Markdown"
import FilePick from "@/components/chat/FilePick"
import { useSlideHighlight } from "@/components/chat/useSlideHighlight"
import { useSmoothScroll } from "@/components/chat/useSmoothScroll"
import StepTraceInspector from "@/components/chat/StepTraceInspector"

type InputDef = {
  step: number; step_title: string; key: string; label: string; required: boolean; help: string
  /** What the person gives (slice02spec §3.8 #1): text, an uploaded file, one of a fixed set of choices, a
   *  validated URL or GitHub repository, a bounded number, or a JSON block. Anything unknown draws a text box. */
  kind?: string; accept?: string
  /** A choice's options, and whether more than one may be picked. */
  choices?: string[]; multiple?: boolean
  /** A number's bounds, and the slider's increment (`step_by` on the wire; `step` is the step's order). */
  min?: number; max?: number; step_by?: number
}
type StepDef = {
  order: number
  title: string
  price_low_paise: number
  price_high_paise: number
  is_human?: boolean
  /** What the step runs: the prompt a model is given, the script it fetches, the tool it calls. */
  prompt?: string
  model?: string
  locator?: { type?: string; value?: string }
}
type RunState = {
  state:
    | "needs_inputs"
    | "ready"
    | "running"
    | "waiting_human"   // a step needs a person: the run is paused on it, not finished
    | "waiting_session"
    | "done"
    | "failed"
    | "no_way"
    | "cancelled"
  execution?: "kernel" | "python"
  /** S10: why a kernel-backed run is parked (`waiting_tool_job`, `waiting_child`, ...). */
  status_note?: string | null
  run: { run_id: string; status: string; error?: string | null } | null
  inputs: InputDef[]
  submission_id?: string
  waiting?: {
    kind?: string; order?: number; title?: string; description?: string
    /** The published form for this step (S06 §3.2), when the Way carries one. */
    form_schema?: Record<string, unknown> | null
    /** Author-declared inputs for this paused step (needed for mid-run HITL steps omitted from pre-start `inputs`). */
    inputs?: InputDef[] | null
  } | null
  /** This buyer's standing on this version: none | paid | used | refunded | nobody (priced, not signed in). */
  purchase?: "none" | "paid" | "used" | "refunded" | "nobody"
  /** Whether a Start would be accepted now. False on a paid Way whose one output was already produced. */
  can_run?: boolean
  /** A finished run is on screen AND another run is available (the re-buyer's case). */
  can_start_again?: boolean
  /** The version's price in paise, or null for a free Way. */
  price_paise?: number | null
  /** What the buyer paid for, in the Way's own unit (`pages`), so the intake can show "14 / 25 pages".
   *  Null for a free Way: the meter then shows the count alone, never a made-up denominator. */
  tier?: { measure: string; limit: number | null } | null
  /** What each step of the run actually did, and what may be done next (backend room_runs._resume_plan). */
  step_records?: StepRecord[]
  retries?: Record<string, number>
  /** A failed run can be carried on from the step that did not produce, a capped number of times. */
  resume?: ResumePlan
  /** A run parked on a tool credential (S04 §3.5): the tool, the resource, and the scopes it needs. */
  needs_credential?: {
    registration?: string | null
    tool: string
    resource?: string | null
    scopes?: string[]
    /** True when the server signs in with OAuth, so the room offers a consent instead of a key box. */
    oauth?: boolean
    /** `TOOL_INSUFFICIENT_SCOPE` is a re-consent for exactly the named scopes; the others are a first connect. */
    code?: string
    reason?: string
    /** Direct link to the provider's free-tier / API-key signup page (Exa, Parallel, Monid, ...). */
    provider_name?: string | null
    signup_url?: string | null
    free_tier_note?: string | null
  } | null
}
/** One step attempt as the server recorded it: an output was produced, nothing came out, it failed, or it started. */
type StepRecord = {
  order: number; title?: string; kind?: string; via?: string
  state: "started" | "produced" | "empty" | "failed" | string
  attempt?: number; started_at?: string; finished_at?: string
  output_chars?: number; files?: string[]; error?: string
}
type ResumePlan = {
  from_step: number; can_continue: boolean; why?: string
  continues: number; continues_left: number; step_retries_left: number
  retryable: number[]
  /** A step that did not run (or ran and nothing came out) because the ENVIRONMENT stopped it: run it again, same inputs. */
  keeps?: number[]
  steps: { order: number; title?: string; state: string; retries: number; keeps?: boolean
    /** Where the step is right now (§3.9.1): inputs_recorded | queued | running | retrying | produced | empty |
     *  failed | interrupted. `state` above is the strength of its OUTPUT; this is its own lifecycle. */
    stage?: string
    /** The attempt in flight or last settled, how many it has had, and what opened it (inputs|worker|retry|keep). */
    attempt?: number; attempts?: number; source?: string
    /** For a re-run: the attempt this one redoes. */
    rerun_of?: number
    /** The run's stored answers for the step, keyed by the label the form used. */
    given?: Record<string, string | { name?: string; sha256?: string }>
    /** The `{step}.{key}` pointers among `given` that the Way declared, so a page does not draw them twice. */
    givenKeys?: string[] }[]
}
type Output = { order: number; title: string; output: string; actor?: string; files?: FileOut[]
  files_refused?: Refused[] }
/** What the run says about a step beyond its output: what it read, what it asked of the person, what they gave it. */
type RunStep = {
  n: number; title?: string; kind?: string; by?: string
  imports?: string[]; produces?: string | string[]
  inputs?: { key: string; label?: string; file?: string }[]
  supplied?: Record<string, string>
  description?: string
}
type Sandbox = { provider: string; state: "starting" | "ready" | "ended" | "unavailable"; why?: string }
/** A page of the deck: one step, or the results. The steps are the procedure; there is no page between them. */
type Page = { key: string; kind: "step" | "results"; step?: StepDef }
type FileOut = { name: string; size_bytes?: number; media_type?: string; text?: boolean; url: string;
  /** The artifact's content digest: the key `file_authors` uses (GET /v1/rooms/{id}/open). */
  sha256?: string; author?: FileAuthor; inlineText?: string }

/** Cache `/steps/cost` per submission id across room switches so steps appear immediately with zero waterfall. */
const STEPS_CACHE = new Map<string, StepDef[]>()
type FileAuthor = { sub?: string; name?: string; username?: string; display_name?: string }
export type ChildStep = {
  coord: string
  label: string
  status: string
  kind?: string | null
  is_human?: boolean
  description?: string | null
  assignee?: string | null
  callback_id?: string | null
  error?: string | null
}
export type ChildRoom = {
  run_id: string
  room_key: string
  status: string
  coord?: string | null
  depth?: number
  lineage?: string[]
  last_error?: string | null
  title?: string | null
  steps?: ChildStep[]
}
export type Refutation = { id: number | string; run_id: string; coord: string; code: string; outcome: string;
  violated: string; read_set?: string[]; values?: Record<string, unknown>; minimal?: boolean;
  module_digest?: string | null; detail?: string; at?: string | null }
type Refused = { name: string; why: string }
/** A file the person picked, held until it is uploaded to the room with the action that sends it. */
type Picked = { file: File; name: string }
/** What the person gave the run besides declared inputs (backend: app/execution/run_additions.py). */
type Addition = {
  kind: "attachment" | "note" | "answer" | "given"; at?: string; text?: string; order?: number; question?: string
  files?: { name: string; size: number }[]
}

/** The same entry twice (a double Continue recorded the same file twice) reads as one. Display only; storage is untouched. */
function uniqueAdditions(list: Addition[]): Addition[] {
  const seen = new Set<string>()
  return list.filter((a) => {
    const key = `${a.kind}|${a.order ?? ""}|${a.text || ""}|${(a.files || []).map((f) => f.name).join(",")}`
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
}

/** Pick files to send with an action: a multi-file picker and the list of what is picked, each removable. */
function Attach({ id, files, onChange, label = "Attach files" }: {
  id: string; files: Picked[]; onChange: (next: Picked[]) => void; label?: string
}) {
  return (
    <div className="dg-way-attach">
      <FilePick
        id={id}
        multiple
        read={false}
        compact
        label={label}
        onChange={(_event, results) => {
          const picked = results.map((r) => ({ file: r.file, name: r.file.name }))
          if (picked.length) onChange([...files, ...picked])
        }}
      />
      {files.length > 0 && (
        <ul className="dg-way-attached">
          {files.map((f, i) => (
            <li key={`${f.name}-${i}`}>
              <span>{f.name}</span>
              <button type="button" aria-label={`Remove ${f.name}`} onClick={() => onChange(files.filter((_, j) => j !== i))}>×</button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

type BlobClaim = {
  sha: string
  uri: string
  bytes?: number
  mime?: string
  preview?: string
}

function extractBlobSha(uri: unknown): string | null {
  if (typeof uri !== "string") return null
  const m = /^bb:(?:\/\/)?sha256\/([0-9a-f]{64})$/i.exec(uri.trim())
  return m ? m[1].toLowerCase() : null
}

function parseBlobClaim(value: unknown): BlobClaim | null {
  let obj: Record<string, unknown> | null = null
  if (value && typeof value === "object" && !Array.isArray(value)) {
    obj = value as Record<string, unknown>
  } else if (typeof value === "string" && value.trim().startsWith("{") && value.includes("$bb_claim")) {
    try {
      const parsed = JSON.parse(value)
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        obj = parsed as Record<string, unknown>
      }
    } catch {
      return null
    }
  }
  if (!obj || typeof obj.$bb_claim !== "string") return null
  const sha = extractBlobSha(obj.$bb_claim)
  if (!sha) return null
  return {
    sha,
    uri: obj.$bb_claim,
    bytes: typeof obj.bytes === "number" ? obj.bytes : undefined,
    mime: typeof obj.mime === "string" ? obj.mime : undefined,
    preview: typeof obj.preview === "string" ? obj.preview : undefined,
  }
}

function blobClaimToFileOut(key: string, claim: BlobClaim, roomId?: string, label?: string): FileOut {
  const mime = (claim.mime || "text/plain").toLowerCase()
  const prev = (claim.preview || "").trim()
  const base = (label || key).trim().replace(/[^a-zA-Z0-9._-]+/g, "_").replace(/^_+|_+$/g, "") || key
  let ext = ""
  if (!/\.[a-z0-9]{2,5}$/i.test(base)) {
    if (mime.includes("html") || /^<!doctype html|<html\b/i.test(prev)) ext = ".html"
    else if (mime.includes("openui") || /^root\s*=\s*[A-Z][A-Za-z0-9_]*\(/m.test(prev)) ext = ".openui"
    else if (mime.includes("latex") || mime.includes("tex") || /^\\documentclass\b/.test(prev)) ext = ".tex"
    else if (mime.includes("json") || prev.startsWith("{") || prev.startsWith("[")) ext = ".json"
    else if (mime.includes("markdown")) ext = ".md"
    else ext = ".txt"
  }
  return {
    name: `${base}${ext}`,
    size_bytes: claim.bytes,
    media_type: claim.mime || "text/plain",
    text: true,
    url: roomId ? `/v1/rooms/${encodeURIComponent(roomId)}/blobs/${claim.sha}` : "",
  }
}

/** One value as a cell shows it: a scalar as itself, a structure as compact JSON. */
function renderValue(value: unknown): string {
  if (value === null || value === undefined) return "—"
  const claim = parseBlobClaim(value)
  if (claim) {
    const size = claim.bytes ? ` (${formatBytes(claim.bytes)})` : ""
    return claim.preview ? `${claim.preview.slice(0, 240)}…${size}` : `Artifact ${claim.sha.slice(0, 12)}${size}`
  }
  if (typeof value === "string") return value
  try { return JSON.stringify(value) } catch { return String(value) }
}


/** S07 3.2-3.4 + S10 §3.10: the child rooms a nested Way step spawned, with their live nested steps. */
export function SubWaysStrip({ children }: { children: ChildRoom[] }) {
  return (
    <div className="dg-subways">
      <h2>Sub-Ways</h2>
      <ul>
        {children.map((c) => (
          <li key={c.run_id} className="dg-subway-item">
            <a className="dg-subway" href={`/chat?room=${encodeURIComponent(c.run_id)}`}>
              <span className="dg-subway-name">
                {c.title ? `${c.title} (Step ${c.coord || ""})`.replace(" (Step )", "") : `Sub-Way ${c.coord || c.run_id.slice(0, 8)}`}
              </span>
              <span className="dg-subway-status" data-status={c.status}>{c.status.replace(/_/g, " ")}</span>
            </a>
            {c.steps && c.steps.length > 0 && (
              <ol className="dg-subway-steps" aria-label={`Nested steps for ${c.title || c.run_id}`}>
                {c.steps.map((st) => {
                  const s = (st.status || "pending").toLowerCase()
                  return (
                    <li key={`${c.run_id}-${st.coord}`} className="dg-subway-step" data-status={s}>
                      <span className="dg-subway-step-mark" aria-hidden="true">
                        {s === "done" || s === "verified" ? "✓" : s === "failed" ? "!" : s === "running" ? <i /> : "○"}
                      </span>
                      <span className="dg-subway-step-label">{st.label}</span>
                      {s === "running" && <span className="dg-subway-step-tag">running</span>}
                      {s === "suspended" && <span className="dg-subway-step-tag">waiting</span>}
                      {s === "failed" && <span className="dg-subway-step-tag">failed</span>}
                    </li>
                  )
                })}
              </ol>
            )}
          </li>
        ))}
      </ul>
    </div>
  )
}

/** One typed refutation: red for a false assertion, amber for one that could not be evaluated. */
export function RefutationCard({ refutation, onJump }: { refutation: Refutation; onJump: (field: string) => void }) {
  const failed = refutation.outcome === "failed" || refutation.code === "ASSERT_FAILED"
  const keys = (refutation.read_set && refutation.read_set.length
    ? refutation.read_set : Object.keys(refutation.values || {})).slice(0, 12)
  return (
    <article className="dg-refute" data-outcome={failed ? "failed" : "unknown"}>
      <header>
        <span className="dg-refute-code">{refutation.code}</span>
        <span className="dg-refute-outcome">{failed ? "Failed" : "Could not evaluate"}</span>
        {refutation.module_digest && (
          <code className="dg-refute-digest" title={refutation.module_digest}>wasm {refutation.module_digest.slice(0, 12)}</code>
        )}
      </header>
      <p className="dg-refute-expr"><code>{refutation.violated}</code></p>
      {keys.length > 0 && (
        <table className="dg-refute-table">
          <thead><tr><th>field</th><th>value</th><th /></tr></thead>
          <tbody>
            {keys.map((k) => (
              <tr key={k}>
                <td><code>{k}</code></td>
                <td>{renderValue((refutation.values || {})[k])}</td>
                <td><button type="button" className="dg-refute-jump" onClick={() => onJump(k)}>Jump</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {refutation.detail && <p className="dg-refute-detail">{refutation.detail}</p>}
    </article>
  )
}

function formatBytes(n?: number | null): string {
  if (!n || n <= 0) return "—"
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / (1024 * 1024)).toFixed(1)} MB`
}

function humanLabel(key: string, label?: string): string {
  if (label && label.trim()) return label.trim()
  return key.replace(/^\d+\./, "").replace(/_required$/i, "").replace(/[_-]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase()).trim()
}

function humanStatusLabel(status?: string | null): string {
  const s = String(status || "").toLowerCase()
  if (s === "done" || s === "verified") return "Completed"
  if (s === "running") return "Running"
  if (s === "waiting_human" || s === "suspended") return "Needs your input"
  if (s === "failed" || s === "rolled_back") return "Failed"
  if (s === "cancelled") return "Cancelled"
  return "Ready"
}

/**
 * The Workspace view (Slice 22): human-first layout using the Guided rail+page rhythm (`wr-body` /
 * `wr-rail` / `wr-page`). Leads with what matters to a person — deliverables/files, inputs given,
 * and step progress — with technical blackboard fields & blob hashes neatly tucked below.
 */
function WorkspaceInspector({
  board, boardLoaded, hasRun, runStatus, files, downloadAllUrl,
  fallbackInputs, fallbackSteps, fallbackOutputs, revision, busy,
  editing, onEditing, onField, onReload, onOpenFile, roomId,
}: {
  board: TrialDocument | null
  boardLoaded: boolean
  hasRun: boolean
  runStatus?: string
  files?: FileOut[]
  downloadAllUrl?: string
  fallbackInputs: Record<string, string | { name?: string }>
  fallbackSteps: RunStep[]
  fallbackOutputs: Output[]
  revision?: number
  busy: boolean
  editing: { key: string; text: string } | null
  onEditing: (next: { key: string; text: string } | null) => void
  onField: (key: string, value: unknown, pinned?: boolean) => Promise<void>
  onReload: () => void
  onOpenFile?: (file: FileOut) => void
  roomId?: string
}) {
  const [selectedRev, setSelectedRev] = useState<number | null>(null)
  const [showInternal, setShowInternal] = useState(false)
  const [showAllRevs, setShowAllRevs] = useState(false)
  const [wsRailOpen, setWsRailOpen] = useState(false)
  const [replayingCoord, setReplayingCoord] = useState<string | null>(null)
  const [replayNote, setReplayNote] = useState<string | null>(null)
  const wsRailScroll = useSmoothScroll()
  const wsPageScroll = useSmoothScroll()
  const wsRailSlide = useSlideHighlight()

  // Map step coordinates (e.g. "1", "2a") to their human titles so the commit rail
  // shows meaningful step names instead of raw kernel transition logs ("step 4 done").
  const stepLabelByCoord = useMemo(() => {
    const map = new Map<string, string>()
    for (const s of fallbackSteps || []) {
      if (s.n != null && s.title) map.set(String(s.n), String(s.title))
    }
    for (const s of board?.steps || []) {
      if (s.coord && s.label) map.set(String(s.coord), String(s.label))
    }
    for (const rev of board?.revisions || []) {
      for (const s of rev.steps || []) {
        if (s.coord && s.label && !map.has(String(s.coord))) {
          map.set(String(s.coord), String(s.label))
        }
      }
    }
    return map
  }, [board, fallbackSteps])

  // Track which step numbers actually have parallel siblings (e.g. 9a + 9b).
  // Non-parallel steps always render as clean plain numbers (1, 2, 3...).
  const parallelBases = useMemo(() => {
    const byBase = new Map<string, Set<string>>()
    const coords = new Set<string>(stepLabelByCoord.keys())
    for (const s of board?.steps || []) {
      if (s.coord) coords.add(String(s.coord))
    }
    for (const c of coords) {
      const m = /^(\d+)([a-z]+)$/i.exec(c.trim())
      if (m) {
        const set = byBase.get(m[1]) || new Set<string>()
        set.add(c.trim().toLowerCase())
        byBase.set(m[1], set)
      }
    }
    const multi = new Set<string>()
    for (const [base, set] of byBase) {
      if (set.size > 1) multi.add(base)
    }
    return multi
  }, [board, stepLabelByCoord])

  const displayCoord = (coord: string): string => {
    const trimmed = coord.trim()
    const m = /^(\d+)([a-z]+)$/i.exec(trimmed)
    if (m && !parallelBases.has(m[1])) return m[1]
    return trimmed
  }

  // Build commit list from `board.revisions`, always ensuring HEAD is present as the last tab.
  const headRev = revision ?? board?.revision ?? 1
  const allCommits = useMemo(() => {
    if (!board) return []
    const list = [...(board.revisions || [])]
    const hasHead = list.some((c) => c.revision === board.revision)
    if (!hasHead) {
      list.push({
        revision: board.revision,
        at_ms: Date.now(),
        reason: list.length === 0 ? "Initial state" : `Latest (rev ${board.revision})`,
        workspace_diff: null,
        workspace_tree: board.workspace_tree || {},
        fields: board.fields || {},
        steps: (board.steps || []).map((s) => ({ coord: s.coord, label: s.label, status: s.status })),
      })
    }
    return list.sort((a, b) => a.revision - b.revision)
  }, [board])

  const isPlumbingCommit = (reason: string, isLast: boolean): boolean => {
    if (isLast) return false
    const r = (reason || "").trim().toLowerCase()
    return (
      /^step\s+[a-z0-9._-]+\s+waits for a person\b/.test(r) ||
      /^run ready for commit\b/.test(r) ||
      r === "initial state"
    )
  }

  const commits = useMemo(() => {
    if (showAllRevs) return allCommits
    const filtered = allCommits.filter((c, idx) => !isPlumbingCommit(c.reason, idx === allCommits.length - 1))
    return filtered.length > 0 ? filtered : allCommits
  }, [allCommits, showAllRevs])

  const hiddenRevCount = allCommits.length - commits.length

  const describeCommit = (c: (typeof commits)[number], idx: number) => {
    const raw = (c.reason || "").trim()
    const lower = raw.toLowerCase()
    const addN = c.workspace_diff?.added?.length || 0
    const modN = c.workspace_diff?.modified?.length || 0
    const delN = c.workspace_diff?.deleted?.length || 0
    const totalFilesChanged = addN + modN + delN
    const fileDiffText =
      totalFilesChanged > 0
        ? `+${addN}${modN ? ` ~${modN}` : ""}${delN ? ` -${delN}` : ""} file${totalFilesChanged === 1 ? "" : "s"}`
        : ""

    const doneMatch = /^step\s+([a-z0-9._-]+)\s+done\b/i.exec(raw)
    if (doneMatch) {
      const coord = doneMatch[1]
      const shownCoord = displayCoord(coord)
      const label = stepLabelByCoord.get(coord)
      return {
        coord,
        badge: shownCoord,
        title: label || `Step ${shownCoord}`,
        sub: fileDiffText,
        state: "done" as const,
      }
    }

    const waitMatch = /^step\s+([a-z0-9._-]+)\s+waits for a person\b/i.exec(raw)
    if (waitMatch) {
      const coord = waitMatch[1]
      const shownCoord = displayCoord(coord)
      const label = stepLabelByCoord.get(coord)
      return {
        coord,
        badge: shownCoord,
        title: label ? `Waiting on you · ${label}` : `Waiting on you (${shownCoord})`,
        sub: "Needs input",
        state: "waiting" as const,
      }
    }

    const failMatch = /^step\s+([a-z0-9._-]+)\s+(?:failed|error)\b/i.exec(raw)
    if (failMatch) {
      const coord = failMatch[1]
      const shownCoord = displayCoord(coord)
      const label = stepLabelByCoord.get(coord)
      return {
        coord,
        badge: "!",
        title: label ? `${label} (failed)` : `Step ${shownCoord} failed`,
        sub: shownCoord,
        state: "failed" as const,
      }
    }

    if (lower.startsWith("run verified")) {
      const treeCount = Object.keys(c.workspace_tree || {}).length
      return {
        coord: null as string | null,
        badge: "✓",
        title: "Final verified output",
        sub: fileDiffText || (treeCount > 0 ? `${treeCount} workspace file${treeCount === 1 ? "" : "s"}` : "All steps verified"),
        state: "done" as const,
      }
    }

    if (lower.startsWith("run ready for commit")) {
      return {
        coord: null as string | null,
        badge: "…",
        title: "Finalizing outputs",
        sub: fileDiffText || `Rev ${c.revision}`,
        state: "waiting" as const,
      }
    }

    if (lower.includes("human") && lower.includes("edit")) {
      return {
        coord: null as string | null,
        badge: "✎",
        title: "Manual edit",
        sub: fileDiffText || `Rev ${c.revision}`,
        state: "done" as const,
      }
    }

    const diffCoord = c.workspace_diff?.step_coord
    if (diffCoord) {
      const shownCoord = displayCoord(diffCoord)
      const label = stepLabelByCoord.get(diffCoord)
      return {
        coord: diffCoord,
        badge: shownCoord,
        title: label || raw || `Step ${shownCoord}`,
        sub: fileDiffText,
        state: "done" as const,
      }
    }

    return {
      coord: null as string | null,
      badge: String(idx + 1),
      title: raw || `Revision ${c.revision}`,
      sub: fileDiffText || `Rev ${c.revision}`,
      state: "done" as const,
    }
  }

  const activeIdx = useMemo(() => {
    if (commits.length === 0) return 0
    if (selectedRev === null) return commits.length - 1
    const idx = commits.findIndex((c) => c.revision === selectedRev)
    return idx >= 0 ? idx : commits.length - 1
  }, [commits, selectedRev])

  const deliverableFiles = files || []

  if (!board && !boardLoaded) {
    return (
      <section className="dg-way-workspace" aria-label="Workspace">
        <p className="dg-way-note" aria-busy="true">Loading workspace…</p>
      </section>
    )
  }
  if (!board) {
    const inputEntries = Object.entries(fallbackInputs || {}).filter(([k]) => !k.startsWith("_"))
    return (
      <section className="dg-way-workspace" aria-label="Workspace">
        <header className="dg-way-ws-head">
          <div className="dg-way-ws-summary">
            <span className="dg-way-ws-pill" data-state={String(runStatus || "ready").toLowerCase()}>
              {humanStatusLabel(runStatus)}
            </span>
            <p className="wr-meta">
              {hasRun
                ? `${deliverableFiles.length} file${deliverableFiles.length === 1 ? "" : "s"} · ${inputEntries.length} input${inputEntries.length === 1 ? "" : "s"} · ${fallbackSteps.length || fallbackOutputs.length} step${(fallbackSteps.length || fallbackOutputs.length) === 1 ? "" : "s"}`
                : "Not started yet"}
            </p>
          </div>
          <div className="dg-way-ws-actions">
            {downloadAllUrl && (
              <button type="button" className="dg-way-swap" onClick={() => void downloadArtifact(downloadAllUrl, "outputs.zip")}>
                Download all (.zip)
              </button>
            )}
            <button type="button" className="dg-way-swap" onClick={onReload}>Reload</button>
          </div>
        </header>
        {deliverableFiles.length > 0 && (
          <section className="dg-way-ws-block" aria-label="Deliverables">
            <h3>Deliverables ({deliverableFiles.length})</h3>
            <ul className="dg-way-ws-files">
              {deliverableFiles.map((f) => (
                <li key={f.name} className="dg-way-ws-file">
                  <div className="dg-way-ws-file-info">
                    <span className="dg-way-fname">{f.name}</span>
                    <span className="wr-meta">{formatBytes(f.size_bytes)}</span>
                  </div>
                  <div className="dg-way-ws-file-acts">
                    {onOpenFile && <button type="button" className="dg-way-swap" onClick={() => onOpenFile(f)}>Open</button>}
                    {f.url && <button type="button" className="dg-way-swap" onClick={() => void downloadArtifact(f.url, f.name)}>Download</button>}
                  </div>
                </li>
              ))}
            </ul>
          </section>
        )}
        {inputEntries.length > 0 && (
          <section className="dg-way-ws-block" aria-label="Your inputs">
            <h3>Your inputs</h3>
            <dl className="dg-way-ws-inputs">
              {inputEntries.map(([k, v]) => (
                <div key={k} className="dg-way-ws-input-row">
                  <dt>{humanLabel(k)}</dt>
                  <dd>{typeof v === "object" && v !== null ? (v.name || "Attached file") : String(v)}</dd>
                </div>
              ))}
            </dl>
          </section>
        )}
        {deliverableFiles.length === 0 && inputEntries.length === 0 && (
          <p className="dg-way-note">
            {hasRun
              ? "Outputs and files will appear here as steps finish."
              : "Start this Way to see its deliverables, inputs, and revision history here."}
          </p>
        )}
      </section>
    )
  }

  const activeCommit = commits[activeIdx] || commits[commits.length - 1]
  const isHead = activeCommit ? activeCommit.revision === board.revision : true
  const rawFields = (isHead ? board.fields : activeCommit?.fields) || {}
  const isPresentField = ([, entry]: [string, { value?: unknown }]) => {
    const value = entry?.value
    return value !== null && value !== undefined && !(typeof value === "string" && value.trim() === "")
  }
  const allFields = Object.entries(rawFields).filter(isPresentField)
  const isBlobRef = (val: unknown) =>
    (typeof val === "string" && (val.startsWith("bb:sha256/") || val.startsWith("bb://sha256/"))) ||
    parseBlobClaim(val) !== null
  const isInternalField = (key: string): boolean => {
    const stepPrefixed = /^\d+\.(.+)$/.exec(key)
    if (stepPrefixed && stepPrefixed[1] in rawFields) return true
    const helper = /^(.+)_(name|text)$/.exec(key)
    if (helper && helper[1] in rawFields && isBlobRef(rawFields[helper[1]]?.value)) return true
    return false
  }
  const primaryFields = allFields.filter(([key]) => !isInternalField(key))
  const hiddenCount = allFields.length - primaryFields.length
  const fields = showInternal ? allFields : primaryFields
  const wsTree = (isHead ? board.workspace_tree : activeCommit?.workspace_tree) || {}
  const wsEntries = Object.entries(wsTree)
  const diff = activeCommit?.workspace_diff
  const commitSteps = activeCommit?.steps || (board.steps || []).map((s) => ({ coord: s.coord, label: s.label, status: s.status }))
  const doneStepsCount = commitSteps.filter((s) => String(s.status).toLowerCase() === "done").length

  const displayFieldValue = (key: string, val: unknown): string => {
    if (isBlobRef(val)) {
      const fname = rawFields[`${key}_name`]?.value
      if (typeof fname === "string" && fname.trim()) return fname.trim()
    }
    return renderValue(val)
  }
  const sameFieldName = (key: string, label?: string): boolean => {
    if (!label || !label.trim()) return true
    const norm = (s: string) => s.toLowerCase().replace(/[_\-.]+/g, " ").replace(/\s+/g, " ").trim()
    return norm(key) === norm(label)
  }

  // Separate buyer-supplied inputs from step outputs for human-first clarity.
  const buyerInputFields = primaryFields.filter(([key, f]) =>
    f.author === "buyer" ||
    f.author === "human" ||
    key in (fallbackInputs || {}) ||
    Object.keys(fallbackInputs || {}).some((ik) => ik.endsWith(`.${key}`)),
  )
  const canvasDeliverables = primaryFields
    .filter(([key, f]) => !buyerInputFields.some(([bk]) => bk === key))
    .map(([key, f], fi) => {
      const claim = parseBlobClaim(f.value)
      if (claim) return blobClaimToFileOut(key, claim, roomId, f.label || key)
      const rawText = typeof f.value === "string" ? f.value : renderValue(f.value)
      return extractCanvasDoc(rawText, f.label || key, fi + 1)
    })
    .filter((doc): doc is FileOut => Boolean(doc))

  const allDeliverables: FileOut[] = [
    ...deliverableFiles,
    ...canvasDeliverables.filter((cd) => !deliverableFiles.some((df) => df.name === cd.name)),
  ]

  const activeMeta = activeCommit ? describeCommit(activeCommit, activeIdx) : null
  const activeStepCoord = activeMeta?.coord ?? null
  const isFinalOverview = !activeStepCoord

  async function handleReplayStep(coord: string) {
    if (!roomId || replayingCoord) return
    setReplayingCoord(coord)
    setReplayNote(null)
    const res = await replayRoomStep(roomId, coord)
    setReplayingCoord(null)
    if (res.kind === "ok") {
      setReplayNote(`Replaying from step ${coord} (${res.data.invalidated_steps.length} step${res.data.invalidated_steps.length === 1 ? "" : "s"} queued)`)
      onReload()
    } else {
      const msg = "message" in res ? res.message : "Sign in to replay this step."
      setReplayNote(msg || "Could not replay this step right now.")
    }
  }

  // Scope files to THIS step commit when inspecting an individual step, so Step 1..7 don't
  // duplicate the entire run's final deliverables list on every tab.
  const stepAuthoredFiles = activeStepCoord
    ? wsEntries.filter(
        ([path, ref]) =>
          ref.author_step === `step:${activeStepCoord}` ||
          ref.author_step === activeStepCoord ||
          (diff?.added || []).includes(path) ||
          (diff?.modified || []).includes(path),
      )
    : wsEntries

  const jumpToStepCommit = (coord: string) => {
    const match = commits.find((c, i) => describeCommit(c, i).coord === coord)
    if (match) setSelectedRev(match.revision)
  }

  return (
    <section className="dg-way-workspace" aria-label="Workspace">
      <div className="wr-body" style={wsRailOpen ? undefined : { gridTemplateColumns: "1fr" }}>
        {wsRailOpen && (
          <nav
            ref={(el) => {
              wsRailScroll.attach(el)
              wsRailSlide("button.wr-rail-item")(el)
            }}
            className="wr-rail dg-slide"
            aria-label="Revisions"
          >
            {commits.map((c, idx) => {
              const selected = idx === activeIdx
              const meta = describeCommit(c, idx)
              return (
                <button
                  key={c.revision}
                  type="button"
                  className="wr-rail-item"
                  data-active={selected || undefined}
                  data-state={meta.state}
                  aria-current={selected ? "step" : undefined}
                  onClick={() => setSelectedRev(c.revision)}
                >
                  <span className="wr-rail-num">{meta.badge}</span>
                  <span className="wr-rail-text">
                    <span className="wr-rail-title">{meta.title}</span>
                    {meta.sub && <span className="wr-rail-sub">{meta.sub}</span>}
                  </span>
                </button>
              )
            })}
            {(hiddenRevCount > 0 || showAllRevs) && (
              <button
                type="button"
                className="dg-way-swap dg-ws-internal-toggle"
                onClick={() => setShowAllRevs((v) => !v)}
              >
                {showAllRevs
                  ? "Hide internal events"
                  : `Show ${hiddenRevCount} internal event${hiddenRevCount === 1 ? "" : "s"}`}
              </button>
            )}
          </nav>
        )}

        <div ref={wsPageScroll.attach} className="wr-page">
          {activeCommit && (
            <div className="wr-card" data-state={activeMeta?.state || "done"}>
              <header className="wr-card-head">
                <div>
                  <div className="dg-way-ws-summary">
                    <button
                      type="button"
                      className="dg-rail-icon-btn"
                      aria-expanded={wsRailOpen}
                      aria-label={wsRailOpen ? "Hide steps sidebar" : `Show steps sidebar (${commits.length})`}
                      title={wsRailOpen ? "Hide steps" : `Show steps (${commits.length})`}
                      onClick={() => setWsRailOpen((v) => !v)}
                    >
                      <PanelToggleIcon size={16} />
                    </button>
                    <span className="dg-way-ws-pill" data-state={String(runStatus || board.status || "done").toLowerCase()}>
                      {humanStatusLabel(runStatus || board.status)}
                    </span>
                    <p className="wr-meta">
                      {commitSteps.length > 0 ? `${doneStepsCount} of ${commitSteps.length} steps done · ` : ""}
                      {isHead ? `Latest (rev ${activeCommit.revision})` : `Snapshot rev ${activeCommit.revision}`}
                    </p>
                  </div>
                  <h3 className="wr-card-title">{activeMeta?.title || activeCommit.reason || `Revision ${activeCommit.revision}`}</h3>
                </div>
                <div className="dg-way-ws-actions">
                  {activeStepCoord && (
                    <button
                      type="button"
                      className="dg-way-swap"
                      disabled={replayingCoord !== null}
                      onClick={() => void handleReplayStep(activeStepCoord)}
                      title={`Invalidate step ${activeStepCoord} and downstream steps and replay`}
                    >
                      {replayingCoord === activeStepCoord ? "Replaying…" : `Replay from step ${activeStepCoord}`}
                    </button>
                  )}
                  {downloadAllUrl && (
                    <button type="button" className="dg-way-swap" onClick={() => void downloadArtifact(downloadAllUrl, "outputs.zip")}>
                      Download all (.zip)
                    </button>
                  )}
                  <button type="button" className="dg-way-swap" onClick={onReload}>Reload</button>
                </div>
              </header>
              {replayNote && <p className="dg-way-note" role="status">{replayNote}</p>}

              {/* 1. Deliverables & files — full list on Final Overview; only files written by THIS step on step commits */}
              {((isFinalOverview && (allDeliverables.length > 0 || wsEntries.length > 0)) ||
                (!isFinalOverview && stepAuthoredFiles.length > 0)) && (
                <section className="dg-way-ws-block" aria-label="Outputs and files">
                  <h3>
                    {isFinalOverview
                      ? `Outputs & files (${allDeliverables.length + wsEntries.filter(([p]) => !allDeliverables.some((d) => d.name === p)).length})`
                      : `Files written in Step ${activeStepCoord} (${stepAuthoredFiles.length})`}
                  </h3>
                  <ul className="dg-way-ws-files">
                    {isFinalOverview && allDeliverables.map((f) => (
                      <li key={`del:${f.name}`} className="dg-way-ws-file">
                        <div className="dg-way-ws-file-info">
                          <span className="dg-way-fname">{f.name}</span>
                          {f.size_bytes ? <span className="wr-meta">{formatBytes(f.size_bytes)}</span> : null}
                        </div>
                        <div className="dg-way-ws-file-acts">
                          {onOpenFile && (
                            <button type="button" className="dg-way-swap" onClick={() => onOpenFile(f)}>
                              Open
                            </button>
                          )}
                          {f.url && (
                            <button type="button" className="dg-way-swap" onClick={() => void downloadArtifact(f.url, f.name)}>
                              Download
                            </button>
                          )}
                        </div>
                      </li>
                    ))}
                    {(isFinalOverview
                      ? wsEntries.filter(([path]) => !allDeliverables.some((d) => d.name === path || path.endsWith(`/${d.name}`)))
                      : stepAuthoredFiles
                    ).map(([path, ref]) => {
                      const sha = extractBlobSha(ref.uri)
                      const wsUrl = sha && roomId ? `/v1/rooms/${encodeURIComponent(roomId)}/blobs/${sha}` : undefined
                      const wsName = path.split("/").pop() || path
                      return (
                        <li key={`ws:${path}`} className="dg-way-ws-file" data-sensitivity={ref.sensitivity}>
                          <div className="dg-way-ws-file-info">
                            <span className="dg-way-fname">{path}</span>
                            <span className="wr-meta">{formatBytes(ref.size_bytes)} · {ref.author_step}</span>
                          </div>
                          {wsUrl && (
                            <div className="dg-way-ws-file-acts">
                              <button type="button" className="dg-way-swap" onClick={() => void downloadArtifact(wsUrl, wsName)}>
                                Download
                              </button>
                            </div>
                          )}
                        </li>
                      )
                    })}
                  </ul>
                </section>
              )}

              {/* 2. Your inputs — shown on Final Overview or Step 1 intake, not repeated on every step */}
              {buyerInputFields.length > 0 && (isFinalOverview || activeStepCoord === "1") && (
                <section className="dg-way-ws-block" aria-label="Your inputs">
                  <h3>Your inputs</h3>
                  <dl className="dg-way-ws-inputs">
                    {buyerInputFields.map(([key, f]) => {
                      const shown = displayFieldValue(key, f.value)
                      return (
                        <div key={key} className="dg-way-ws-input-row">
                          <dt>{humanLabel(key, f.label)}</dt>
                          <dd>
                            {isHead && editing?.key === key ? (
                              <div className="dg-way-ws-edit">
                                <input aria-label={`Edit ${humanLabel(key, f.label)}`} value={editing.text} autoFocus
                                  onChange={(e) => onEditing({ key, text: e.target.value })}
                                  onKeyDown={(e) => {
                                    if (e.key === "Enter") void onField(key, parseValue(editing.text))
                                    if (e.key === "Escape") onEditing(null)
                                  }} />
                                <button type="button" className="dg-way-swap" disabled={busy}
                                  onClick={() => void onField(key, parseValue(editing.text))}>Save</button>
                                <button type="button" className="dg-way-swap" onClick={() => onEditing(null)}>Cancel</button>
                              </div>
                            ) : (
                              <div className="dg-way-ws-input-val">
                                <span>{shown}</span>
                                {isHead && !isBlobRef(f.value) && (
                                  <button type="button" className="dg-way-ws-edit-btn" onClick={() => onEditing({ key, text: renderValue(f.value) })}>
                                    Edit
                                  </button>
                                )}
                              </div>
                            )}
                          </dd>
                        </div>
                      )
                    })}
                  </dl>
                </section>
              )}

              {/* 3. What changed in this revision */}
              {diff && ((diff.added?.length || 0) + (diff.modified?.length || 0) + (diff.deleted?.length || 0) > 0) && (
                <section className="dg-way-ws-block" aria-label="Changes in this revision">
                  <h3>Changed in rev {activeCommit.revision}</h3>
                  <ul className="dg-way-ws-diff-list">
                    {(diff.added || []).map((p) => (
                      <li key={`a:${p}`} data-kind="add"><span>+</span><code>{p}</code></li>
                    ))}
                    {(diff.modified || []).map((p) => (
                      <li key={`m:${p}`} data-kind="mod"><span>~</span><code>{p}</code></li>
                    ))}
                    {(diff.deleted || []).map((p) => (
                      <li key={`d:${p}`} data-kind="del"><span>−</span><code>{p}</code></li>
                    ))}
                  </ul>
                </section>
              )}

              {/* 4. Scoped Step Trace (on step commits) or Full-Run OTel Waterfall (on Final verified output) */}
              {commitSteps.length > 0 && (
                <StepTraceInspector
                  board={board}
                  commitSteps={commitSteps}
                  rawFields={rawFields}
                  wsTree={wsTree}
                  fallbackSteps={fallbackSteps}
                  fallbackOutputs={fallbackOutputs}
                  roomId={roomId}
                  focusCoord={activeStepCoord}
                  onSelectStepCoord={jumpToStepCommit}
                />
              )}

              {/* 5. Technical blackboard fields & pins (collapsible so buyers aren't overwhelmed) */}
              <details className="dg-way-ws-block dg-way-ws-details">
                <summary>
                  <span>All fields &amp; technical details ({fields.length})</span>
                  {diff?.new_tree_hash ? <code className="wr-meta">tree {diff.new_tree_hash.slice(0, 10)}</code> : null}
                </summary>
                <div className="dg-way-ws-details-body">
                  {hiddenCount > 0 && (
                    <div className="dg-way-ws-details-bar">
                      <button type="button" className="dg-way-swap" onClick={() => setShowInternal((v) => !v)}>
                        {showInternal ? "Hide internal fields" : `Show ${hiddenCount} internal fields`}
                      </button>
                    </div>
                  )}
                  <table className="dg-way-fields">
                    <thead>
                      <tr>
                        <th scope="col">Field</th>
                        <th scope="col">Value</th>
                        <th scope="col">Written by</th>
                        {isHead && <th scope="col">Pin</th>}
                      </tr>
                    </thead>
                    <tbody>
                      {fields.map(([key, f], fi) => {
                        const shown = displayFieldValue(key, f.value)
                        const rawText = typeof f.value === "string" ? f.value : renderValue(f.value)
                        const isBuyerInput = buyerInputFields.some(([bk]) => bk === key)
                        const claim = !isBuyerInput ? parseBlobClaim(f.value) : null
                        const claimFile = claim ? blobClaimToFileOut(key, claim, roomId, f.label || key) : null
                        const wsCanvasDoc = claimFile || (onOpenFile && !isBuyerInput ? extractCanvasDoc(rawText, f.label || key, fi + 1) : null)
                        return (
                          <tr key={key} data-field-key={key} data-pinned={f.pinned ? "true" : undefined} data-sensitivity={f.sensitivity}>
                            <th scope="row">
                              <code>{key}</code>
                              {!sameFieldName(key, f.label) && (
                                <span className="dg-way-ws-label">{f.label}</span>
                              )}
                              {f.sensitivity && f.sensitivity !== "INTERNAL" && (
                                <span className="dg-way-ws-sens" data-sensitivity={f.sensitivity}>{f.sensitivity.toLowerCase()}</span>
                              )}
                            </th>
                            <td>
                              {isHead && editing?.key === key ? (
                                <div className="dg-way-ws-edit">
                                  <input aria-label={`New value for ${key}`} value={editing.text} autoFocus
                                    onChange={(e) => onEditing({ key, text: e.target.value })}
                                    onKeyDown={(e) => {
                                      if (e.key === "Enter") void onField(key, parseValue(editing.text))
                                      if (e.key === "Escape") onEditing(null)
                                    }} />
                                  <button type="button" className="dg-way-swap" disabled={busy}
                                    onClick={() => void onField(key, parseValue(editing.text))}>Save &amp; pin</button>
                                  <button type="button" className="dg-way-swap" onClick={() => onEditing(null)}>Cancel</button>
                                </div>
                              ) : wsCanvasDoc && (onOpenFile || wsCanvasDoc.url) ? (
                                <div className="dg-way-filerow">
                                  <span className="dg-way-fname">
                                    {wsCanvasDoc.name}
                                    {wsCanvasDoc.size_bytes ? ` (${formatBytes(wsCanvasDoc.size_bytes)})` : ""}
                                  </span>
                                  {onOpenFile && (
                                    <button type="button" className="dg-way-swap" onClick={() => onOpenFile(wsCanvasDoc)}>
                                      Open in Canvas
                                    </button>
                                  )}
                                  {wsCanvasDoc.url && (
                                    <button type="button" className="dg-way-swap" onClick={() => void downloadArtifact(wsCanvasDoc.url!, wsCanvasDoc.name)}>
                                      Download
                                    </button>
                                  )}
                                </div>
                              ) : (
                                <span className="dg-way-ws-value" title={renderValue(f.value)}
                                  onDoubleClick={() => { if (isHead) onEditing({ key, text: renderValue(f.value) }) }}>
                                  {shown}
                                </span>
                              )}
                            </td>
                            <td><span className="wr-meta align-keep">{f.author || "—"}</span></td>
                            {isHead && (
                              <td>
                                <button type="button" className="dg-way-swap" disabled={busy}
                                  aria-pressed={f.pinned}
                                  title={f.pinned ? "Unpin: let the run write this field again" : "Pin: keep this value whatever the run writes"}
                                  onClick={() => void onField(key, null, !f.pinned)}>
                                  {f.pinned ? "Pinned" : "Pin"}
                                </button>
                              </td>
                            )}
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                  {fields.length === 0 && <p className="dg-way-note">No fields committed at this revision.</p>}
                </div>
              </details>

              {commits.length > 1 && (
                <footer className="wr-pager">
                  <button
                    type="button"
                    className="dg-way-swap"
                    disabled={activeIdx <= 0}
                    onClick={() => setSelectedRev(commits[Math.max(0, activeIdx - 1)].revision)}
                  >
                    Previous revision
                  </button>
                  <span className="wr-meta">Revision {activeIdx + 1} of {commits.length}</span>
                  <button
                    type="button"
                    className="dg-way-swap"
                    disabled={activeIdx >= commits.length - 1}
                    onClick={() => setSelectedRev(commits[Math.min(commits.length - 1, activeIdx + 1)].revision)}
                  >
                    Next revision
                  </button>
                </footer>
              )}
            </div>
          )}
        </div>
      </div>
    </section>
  )
}

/**
 * The Procedure tab: renders the Way's `procedure.md` source (fetched from the submission endpoint
 * when public/owned, or synthesized cleanly from the Way's steps) with Copy and Open Way actions.
 */
function ProcedureViewer({
  submissionId,
  title,
  steps,
  inputs,
}: {
  submissionId?: string
  title?: string
  steps: StepDef[]
  inputs: InputDef[]
}) {
  const [source, setSource] = useState<string | null>(null)
  const [isPrivate, setIsPrivate] = useState(false)
  const [loading, setLoading] = useState(false)
  const [copied, setCopied] = useState(false)

  useEffect(() => {
    if (!submissionId) return
    let cancelled = false
    setLoading(true)
    void (async () => {
      try {
        const tok = await getAccessToken()
        const origin = MCP_ORIGIN.replace(/\/+$/, "")
        const res = await fetch(`${origin}/v1/goals/submissions/${encodeURIComponent(submissionId)}`, {
          headers: tok ? { authorization: `Bearer ${tok}` } : {},
        })
        if (!res.ok || cancelled) return
        const data = await res.json() as {
          body_md?: string | null
          procedure_md?: string | null
          source_visibility?: string | null
        }
        if (cancelled) return
        const md = (data.body_md || data.procedure_md || "").trim()
        if (md) {
          setSource(md)
          setIsPrivate(false)
        } else if (data.source_visibility === "private") {
          setIsPrivate(true)
        }
      } catch {
        // Fallback to synthesized step outline below.
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => { cancelled = true }
  }, [submissionId])

  const fallbackMarkdown = useMemo(() => {
    const lines: string[] = [`# ${title || "Procedure"}`, ""]
    if (steps.length > 0) {
      lines.push("## Steps", "")
      for (const s of steps) {
        const kind = s.is_human
          ? "[human]"
          : s.locator?.type === "tool" && s.locator.value
          ? `[tool][${s.locator.value}]`
          : `[model][${s.model || "auto"}]`
        lines.push(`${s.order}. [${s.title}]${kind}`)
        const stepInputs = inputs.filter((i) => i.step === s.order)
        if (stepInputs.length > 0) {
          lines.push(`   - inputs: ${stepInputs.map((i) => `${i.label} (${i.kind || "text"}${i.required ? "" : ", optional"})`).join(", ")}`)
        }
        if (s.locator?.value && s.locator.type !== "tool") {
          lines.push(`   - locator: ${s.locator.value}`)
        }
        if (s.prompt?.trim()) {
          lines.push(`   - ${s.is_human ? "do" : "prompt"}: ${s.prompt.trim()}`)
        }
        lines.push("")
      }
    }
    return lines.join("\n").trim()
  }, [title, steps, inputs])

  const shownMarkdown = source || fallbackMarkdown

  const copyProcedure = () => {
    if (!shownMarkdown || !navigator.clipboard?.writeText) return
    void navigator.clipboard.writeText(shownMarkdown)
    setCopied(true)
    window.setTimeout(() => setCopied(false), 1800)
  }

  return (
    <section className="dg-way-workspace dg-way-procedure" aria-label="Procedure file">
      <header className="dg-way-ws-head">
        <div>
          <p className="wr-meta">procedure.md</p>
          <h3 className="wr-card-title">{title || "Procedure definition"}</h3>
        </div>
        <div className="dg-way-ws-actions">
          <button type="button" className="dg-way-swap" onClick={copyProcedure} disabled={!shownMarkdown}>
            {copied ? "Copied" : "Copy procedure.md"}
          </button>
          {submissionId && (
            <a
              href={`/way/${encodeURIComponent(submissionId)}`}
              target="_blank"
              rel="noopener noreferrer"
              className="dg-way-swap"
            >
              Open Way ↗
            </a>
          )}
        </div>
      </header>
      {loading && !source && <p className="dg-way-note" aria-busy="true">Loading procedure.md…</p>}
      {isPrivate && !source && (
        <p className="dg-way-note">
          The creator kept the raw prompt source private. Showing the public step outline below.
        </p>
      )}
      <section className="dg-way-ws-block dg-way-proc-block" aria-label="Procedure markdown source">
        <pre className="dg-way-proc-pre"><code>{shownMarkdown || "No procedure steps available."}</code></pre>
      </section>
    </section>
  )
}

/** An edit typed into the field table is a value, not a string: `42` and `true` stay numbers and booleans. */
function parseValue(text: string): unknown {
  const t = text.trim()
  if (!t) return ""
  if (t === "null") return null
  if (t === "true") return true
  if (t === "false") return false
  if (/^-?\d+(\.\d+)?$/.test(t)) return Number(t)
  if ((t.startsWith("{") && t.endsWith("}")) || (t.startsWith("[") && t.endsWith("]"))) {
    try { return JSON.parse(t) } catch { return text }
  }
  return text
}

/**
 * A refusal the page can act on, not just print. `detail` is the server's typed body (`{code, message, ...}`), which
 * is what lets a `422 InputExceedsTier` become a banner with two numbers instead of a sentence in an error line.
 */
class ApiError extends Error {
  constructor(message: string, readonly status?: number, readonly detail?: unknown) {
    super(message)
    this.name = "ApiError"
  }
}

async function call<T>(path: string, init?: { method?: string; body?: unknown }): Promise<T> {
  const token = await getAccessToken()
  const headers: Record<string, string> = { Accept: "application/json" }
  if (token) headers.Authorization = `Bearer ${token}`
  if (init?.body !== undefined) headers["Content-Type"] = "application/json"
  // A deploy or a sleeping laptop can drop one request, and Railway answers 502/503 for a few seconds while a new
  // container starts. Retry those before telling the person the server is unreachable (three attempts, ~1.2 s).
  // Only a GET is retried: a POST may have reached the server even when its response was lost, and repeating it
  // could start or continue a run twice. The person gets the "Try again" button for those instead.
  const method = init?.method || "GET"
  const attempts = method === "GET" ? 3 : 1
  for (let attempt = 0; attempt < attempts; attempt++) {
    let res: Response
    try {
      // The same request shape the rooms API uses (rooms-api.ts): no cookies, no referrer, no store. A bare fetch here
      // was the one call in the room that could fail with the browser's raw "Failed to fetch" and say nothing useful
      // (owner, 2026-11-26).
      res = await fetch(`${MCP_ORIGIN}${path}`, {
        method,
        headers,
        body: init?.body !== undefined ? JSON.stringify(init.body) : undefined,
        cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer",
      })
    } catch {
      if (attempt < attempts - 1) {
        await new Promise((r) => setTimeout(r, 400 * (attempt + 1)))
        continue
      }
      // A rejected fetch means the request never reached the server: blocked, offline, or the origin refused. Say which
      // host, so it is actionable, and never pretend it was the server answering.
      throw new Error(`Could not reach the keळ server at ${MCP_ORIGIN} — check your connection and try again.`)
    }
    if ((res.status === 502 || res.status === 503 || res.status === 504) && attempt < attempts - 1) {
      await new Promise((r) => setTimeout(r, 400 * (attempt + 1)))
      continue
    }
    const body = await res.json().catch(() => ({}))
    if (!res.ok) {
      const detail = body?.detail ?? body?.error ?? null
      const typed = detail && typeof detail === "object" ? (detail as { code?: string; message?: string }) : null
      throw new ApiError(
        String(typed?.message || body?.error?.message || body?.error || `the server answered ${res.status}`),
        res.status, detail,
      )
    }
    return body as T
  }
  throw new Error(`Could not reach the keळ server at ${MCP_ORIGIN} — check your connection and try again.`)
}

function kb(n?: number): string {
  if (n == null) return ""
  return n < 1024 ? `${n} B` : `${Math.max(1, Math.round(n / 1024))} KB`
}

/**
 * A supplied answer as text. A file answer is a mapping (`{name, b64, sha256, size}`); rendering it raw
 * throws "Objects are not valid as a React child" and takes the room to the error boundary, so show its
 * name. The server now flattens file answers in `view()`, but an older response must not crash the page.
 */
function shownAnswer(value: unknown): string {
  if (value && typeof value === "object") {
    const name = (value as { name?: unknown }).name
    return typeof name === "string" && name ? name : "file"
  }
  return value == null ? "" : String(value)
}

type CachedRoomSnapshot = {
  view: RunState
  steps?: StepDef[]
  outputs?: Output[]
  files?: FileOut[]
  refused?: Refused[]
  downloadAllUrl?: string
  runSteps?: RunStep[]
  runInputs?: Record<string, string | { name?: string }>
  runInput?: string
  sandbox?: Sandbox | null
  additions?: Addition[]
  board?: TrialDocument | null
  boardLoaded?: boolean
  updatedAt: number
}

const ROOM_CACHE = new Map<string, CachedRoomSnapshot>()
const MAX_ROOM_CACHE = 30
const INFLIGHT_PREFETCH = new Map<string, Promise<void>>()
let MODELS_CACHE: string[] | null = null

function writeRoomCache(roomId: string, patch: Partial<CachedRoomSnapshot> & { view?: RunState }) {
  if (!roomId) return
  const prev = ROOM_CACHE.get(roomId)
  const view = patch.view ?? prev?.view
  if (!view) return
  const next: CachedRoomSnapshot = { ...prev, ...patch, view, updatedAt: Date.now() }
  ROOM_CACHE.delete(roomId)
  ROOM_CACHE.set(roomId, next)
  if (ROOM_CACHE.size > MAX_ROOM_CACHE) {
    const oldest = ROOM_CACHE.keys().next().value
    if (oldest) ROOM_CACHE.delete(oldest)
  }
}

/**
 * Hover-intent prefetch for an execution room: warms `ROOM_CACHE` and `STEPS_CACHE`
 * before the user clicks so switching rooms renders synchronously on frame 0.
 */
export function prefetchWayRoom(roomId?: string, wayId?: string) {
  if (!roomId) return
  const existing = ROOM_CACHE.get(roomId)
  // Skip if freshly cached (< 15s) and not actively running.
  if (existing && Date.now() - existing.updatedAt < 15_000 && existing.view.state !== "running") return
  if (INFLIGHT_PREFETCH.has(roomId)) return

  const task = (async () => {
    try {
      const stepsPromise = wayId && !STEPS_CACHE.has(wayId)
        ? call<{ steps: StepDef[] }>(`/v1/goals/submissions/${encodeURIComponent(wayId)}/steps/cost`)
            .then((c) => {
              const list = c.steps || []
              if (list.length > 0) STEPS_CACHE.set(wayId, list)
              return list
            })
            .catch(() => undefined)
        : Promise.resolve(wayId ? STEPS_CACHE.get(wayId) : undefined)

      const boardPromise = getDocument(roomId).catch(() => null)
      const r = await call<RunState>(`/v1/rooms/${encodeURIComponent(roomId)}/run`)
      const cachedSteps = (await stepsPromise) ?? (r.submission_id ? STEPS_CACHE.get(r.submission_id) : undefined)
      writeRoomCache(roomId, { view: r, ...(cachedSteps ? { steps: cachedSteps } : {}) })

      if (r.submission_id && !STEPS_CACHE.has(r.submission_id)) {
        void call<{ steps: StepDef[] }>(`/v1/goals/submissions/${encodeURIComponent(r.submission_id)}/steps/cost`)
          .then((c) => {
            const list = c.steps || []
            if (list.length > 0) {
              STEPS_CACHE.set(r.submission_id!, list)
              writeRoomCache(roomId, { steps: list })
            }
          })
          .catch(() => {})
      }

      if (r.run?.run_id) {
        const [full, board] = await Promise.all([
          call<{
            outputs?: Output[]
            artifacts?: FileOut[]
            artifacts_refused?: Refused[]
            download_all?: string
            steps?: RunStep[]
            input?: string
            sandbox?: Sandbox
            additions?: Addition[]
            step_inputs?: Record<string, string | { name?: string }>
          }>(`/v1/goals/runs/${encodeURIComponent(r.run.run_id)}`).catch(() => null),
          r.execution === "python" ? Promise.resolve(null) : boardPromise,
        ])
        writeRoomCache(roomId, {
          ...(full ? {
            outputs: full.outputs || [],
            additions: Array.isArray(full.additions) ? full.additions : [],
            runInputs: full.step_inputs && typeof full.step_inputs === "object" ? full.step_inputs : {},
            runSteps: Array.isArray(full.steps) ? full.steps : [],
            runInput: typeof full.input === "string" ? full.input : "",
            sandbox: full.sandbox || null,
            files: full.artifacts || [],
            refused: full.artifacts_refused || [],
            downloadAllUrl: full.download_all || "",
          } : {}),
          board: board?.kind === "ok" ? board.data : null,
          boardLoaded: true,
        })
      } else {
        writeRoomCache(roomId, { board: null, boardLoaded: true })
      }
    } catch {
      /* best-effort background prefetch */
    } finally {
      INFLIGHT_PREFETCH.delete(roomId)
    }
  })()
  INFLIGHT_PREFETCH.set(roomId, task)
}

export default function WayRunPanel({
  roomId,
  wayId,
  title,
  onNothing,
  onShowChat,
  onOpenFile,
  onFilesChange,
  onNotify,
  onOpenRoom,
  onRoomActivity,
  onRunStateChange,
  startOnInputs,
}: {
  roomId?: string
  wayId?: string
  title?: string
  onNothing?: () => void
  /** Back to the conversation in this same room. A Way room hides the chat, so it needs a way back. */
  onShowChat?: () => void
  /** Open one of the run's output files in the right-hand canvas, where it is rendered as what it is. */
  onOpenFile?: (file: FileOut) => void
  /** The run's current output files, so the Canvas can switch between them without leaving the panel (S11 3.2). */
  onFilesChange?: (files: FileOut[]) => void
  /** Emit a room notification when a running Way pauses for input, finishes, or stops. */
  onNotify?: (kind: "task" | "approval", title: string, body: string) => void
  /** Switch directly to a newly created room in the leftmost sidebar without a full page reload. */
  onOpenRoom?: (next: { room_id: string; title?: string; display_name?: string; way_id?: string }) => void
  /** Promote the active room to the top of the leftmost sidebar when a run starts or resumes. */
  onRoomActivity?: () => void
  /** Report the live run state (`running`, `waiting_human`, `done`, ...) to the left sidebar. */
  onRunStateChange?: (state: string) => void
  /** Arrived from the Way page's "Run it": show the inputs even when the room's last run is finished. */
  startOnInputs?: boolean
}) {
  const initialSnap = roomId ? ROOM_CACHE.get(roomId) : undefined
  const initialSteps = initialSnap?.steps ?? (wayId ? STEPS_CACHE.get(wayId) : undefined)
  const [view, setView] = useState<RunState | null>(initialSnap?.view ?? null)
  const autoOpenedCanvasRef = useRef<Set<string>>(new Set())
  const prevStateRef = useRef<string | null>(null)
  useEffect(() => {
    const next = view?.state ?? null
    const prev = prevStateRef.current
    prevStateRef.current = next
    if (!onNotify || !prev || !next || prev === next) return
    const label = title || "Way run"
    if (next === "waiting_human") {
      onNotify("approval", `${label} needs you`, view?.waiting?.title || "A step is waiting on your input.")
    } else if (next === "done" && (prev === "running" || prev === "waiting_human" || prev === "waiting_session")) {
      onNotify("task", `${label} finished`, "Your outputs are ready to view.")
    } else if (next === "failed" && (prev === "running" || prev === "waiting_human" || prev === "waiting_session")) {
      onNotify("task", `${label} stopped`, view?.run?.error || "The run could not finish.")
    }
  }, [view?.state, view?.waiting?.title, view?.run?.error, title, onNotify])
  const [steps, setSteps] = useState<StepDef[]>(initialSteps ?? [])
  const [stepsLoaded, setStepsLoaded] = useState(Boolean(initialSteps))
  const [outputs, setOutputs] = useState<Output[]>(initialSnap?.outputs ?? [])
  const [files, setFiles] = useState<FileOut[]>(initialSnap?.files ?? [])
  const [runSteps, setRunSteps] = useState<RunStep[]>(initialSnap?.runSteps ?? [])
  const [runInput, setRunInput] = useState(initialSnap?.runInput ?? "")
  /** The run's frozen answers by `"{step}.{key}"`, grouped by step, as the step pages show them. */
  const [runInputs, setRunInputs] = useState<Record<string, string | { name?: string }>>(initialSnap?.runInputs ?? {})
  const isHumanOutput = useCallback((o: Output): boolean => {
    if (o.actor === "human") return true
    const stepDef = steps.find((s) => s.order === o.order)
    if (stepDef?.is_human) return true
    const rs = runSteps.find((x) => x.n === o.order)
    if (rs?.kind === "human") return true
    // Kernel runs sometimes omit `is_human` on Step 1 when echoing buyer inputs back into `outputs`:
    const trim = (o.output || "").trim()
    if (trim) {
      const suppliedVals = new Set<string>(
        [
          runInput.trim(),
          ...Object.values(runInputs || {}).map((v) => (typeof v === "string" ? v : v?.name || "").trim()),
          ...Object.values(rs?.supplied || {}).map((v) => String(v || "").trim()),
        ].filter(Boolean),
      )
      const lines = trim.split(/\n+/).map((l) => l.trim()).filter(Boolean)
      if (lines.length > 0 && suppliedVals.size > 0 && lines.every((l) => suppliedVals.has(l))) {
        return true
      }
    }
    return false
  }, [steps, runSteps, runInput, runInputs])

  // Combine server-stored files, per-step files, and inline Canvas docs extracted from automated step outputs
  // (HTML, LaTeX, JSON, CSV, Markdown) in step order — never including human intake inputs.
  const allCanvasFiles = useMemo<FileOut[]>(() => {
    const out: FileOut[] = []
    const seen = new Set<string>()
    const add = (f: FileOut) => {
      const k = `${f.url || ""}|${f.name.toLowerCase()}`
      if (seen.has(k)) return
      seen.add(k)
      out.push(f)
    }
    const sorted = [...outputs].sort((a, b) => (a.order ?? 0) - (b.order ?? 0))
    for (const o of sorted) {
      if (isHumanOutput(o)) continue
      if (Array.isArray(o.files)) {
        for (const f of o.files) add(f)
      }
      const stepDef = steps.find((s) => s.order === o.order)
      const doc = extractCanvasDoc(o.output, stepDef?.title || o.title || `Step ${o.order}`, o.order, {
        includeMarkdown: true,
      })
      if (doc) add(doc)
    }
    for (const f of files) add(f)
    return out
  }, [files, outputs, steps, isHumanOutput])
  // The Canvas's artifact strip reads this: one list, published from the component that owns it.
  useEffect(() => { onFilesChange?.(allCanvasFiles) }, [allCanvasFiles, onFilesChange])
  // When a run finishes (`done`), auto-open its final deliverable in the right-hand Canvas even if the user is on
  // an earlier step or just opened a completed room. Keyed per run+file so closing Canvas stays closed.
  useEffect(() => {
    if (!onOpenFile || view?.state !== "done") return
    const runKey = view?.run?.run_id || roomId
    const sorted = [...outputs].sort((a, b) => (a.order ?? 0) - (b.order ?? 0))
    let target: FileOut | null = null
    for (let i = sorted.length - 1; i >= 0; i--) {
      const o = sorted[i]
      if (isHumanOutput(o)) continue
      const stepDef = steps.find((s) => s.order === o.order)
      if (o.files && o.files.length > 0) {
        target = o.files[o.files.length - 1]
        break
      }
      const doc = extractCanvasDoc(o.output, stepDef?.title || o.title || `Step ${o.order}`, o.order, {
        includeMarkdown: true,
      })
      if (doc) {
        target = doc
        break
      }
    }
    if (!target && files.length > 0) target = files[files.length - 1]
    if (!target) return
    const openKey = `${runKey}:done:${target.name}`
    if (!autoOpenedCanvasRef.current.has(openKey)) {
      autoOpenedCanvasRef.current.add(openKey)
      onOpenFile(target)
    }
  }, [view?.state, view?.run?.run_id, roomId, outputs, files, steps, onOpenFile, isHumanOutput])
  // Per-file creator attribution from GET /v1/rooms/{id}/open (S09 3.2.2): `{sha256: {sub, name, display_name}}`.
  const [fileAuthors, setFileAuthors] = useState<Record<string, FileAuthor>>({})
  const [children, setChildren] = useState<ChildRoom[]>([])
  const [refutations, setRefutations] = useState<Refutation[]>([])
  const [wsAgents, setWsAgents] = useState<{ name: string; role: string }[]>([])
  const [agentMessages, setAgentMessages] = useState<{ id: string; from: string; role: string; text: string; at: string }[]>([])
  const [agentReply, setAgentReply] = useState("")
  const [collapsedSubways, setCollapsedSubways] = useState<Record<string, boolean>>({})
  const [stepsRailOpen, setStepsRailOpen] = useState(false)
  const [humanIdx, setHumanIdx] = useState(0)
  const [humanDriven, setHumanDriven] = useState(false)
  const [nestedNote, setNestedNote] = useState("")
  const [activeSubStep, setActiveSubStep] = useState<{
    parentOrder: number
    childRunId: string
    childTitle: string
    coord: string | null
    label: string
    status: string
    error?: string | null
  } | null>(null)
  const [childRunsCache, setChildRunsCache] = useState<Record<string, {
    outputs: Output[]
    files: FileOut[]
    status?: string
    error?: string | null
    loading?: boolean
  }>>({})
  useEffect(() => {
    setActiveSubStep(null)
    setChildRunsCache({})
    setHumanIdx(0)
    setHumanDriven(false)
    setNestedNote("")
  }, [roomId])
  useEffect(() => {
    if (!activeSubStep) return
    const cid = activeSubStep.childRunId
    let gone = false
    setChildRunsCache((prev) => prev[cid]?.outputs?.length
      ? prev
      : { ...prev, [cid]: { outputs: prev[cid]?.outputs || [], files: prev[cid]?.files || [], loading: true } })
    void call<{ outputs?: Output[]; files?: FileOut[]; status?: string; error?: string | null }>(
      `/v1/goals/runs/${encodeURIComponent(cid)}`,
    ).then((full) => {
      if (gone) return
      setChildRunsCache((prev) => ({
        ...prev,
        [cid]: {
          outputs: Array.isArray(full.outputs) ? full.outputs : [],
          files: Array.isArray(full.files) ? full.files : [],
          status: full.status,
          error: full.error ?? null,
          loading: false,
        },
      }))
    }).catch((e) => {
      if (gone) return
      setChildRunsCache((prev) => ({
        ...prev,
        [cid]: {
          outputs: prev[cid]?.outputs || [],
          files: prev[cid]?.files || [],
          error: String((e as Error)?.message || e),
          loading: false,
        },
      }))
    })
    return () => { gone = true }
  }, [activeSubStep?.childRunId, activeSubStep?.status])
  const runWsRef = useRef<WebSocket | null>(null)
  const [sandbox, setSandbox] = useState<Sandbox | null>(initialSnap?.sandbox ?? null)
  const [refused, setRefused] = useState<Refused[]>(initialSnap?.refused ?? [])
  const [downloadAllUrl, setDownloadAllUrl] = useState(initialSnap?.downloadAllUrl ?? "")
  const [values, setValues] = useState<Record<string, string>>({})
  /** The file chosen for each file input, by `"{step}.{key}"`. Held as the File itself until Start, so the bytes are
   *  uploaded once, at the moment the run is asked for -- not on every pick. (Named `pickedFiles`: `files` is already
   *  the run's OUTPUT files in this component.) */
  const [pickedFiles, setPickedFiles] = useState<Record<string, { file: File; name: string }>>({})
  const [busy, setBusy] = useState(false)
  /** The kernel's blackboard (fields, revision, DAG), for the Workspace view and for pin/unpin. Null until loaded. */
  const [board, setBoard] = useState<TrialDocument | null>(initialSnap?.board ?? null)
  const [boardLoaded, setBoardLoaded] = useState(Boolean(initialSnap?.boardLoaded))
  /** `Guided` is the full deck (default); `Your steps` shows only steps needing human intervention; `Workspace` shows deliverables, inputs & commits; `Procedure` shows `procedure.md`. */
  const [pane, setPane] = useState<"guided" | "human" | "workspace" | "procedure">("guided")
  const [shredConfirm, setShredConfirm] = useState(false)
  const [shredding, setShredding] = useState(false)
  const [shreddedInfo, setShreddedInfo] = useState<{ run_ids?: string[]; objects_deleted?: number } | null>(null)
  const [shredError, setShredError] = useState<string | null>(null)
  const [handoffBusy, setHandoffBusy] = useState(false)
  const [handoffCopied, setHandoffCopied] = useState<string | null>(null)
  const [agentPresence, setAgentPresence] = useState<{ connected: boolean; agent_client?: string | null } | null>(null)

  async function handoffToCodingAgent() {
    if (!roomId || handoffBusy) return
    setHandoffBusy(true)
    setShredError(null)
    try {
      const res = await call<{ prompt?: string; brief_url?: string }>(
        `/v1/rooms/${encodeURIComponent(roomId)}/agent-handoff`,
        { method: "POST", body: {} },
      )
      const promptText = res?.prompt || ""
      if (promptText && typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(promptText)
      }
      setHandoffCopied(promptText ? "Copied! Paste in Antigravity, Claude Code, or Cursor" : "Handoff ready")
      setTimeout(() => setHandoffCopied(null), 5000)
      try {
        const pres = await call<{ connected: boolean; agent_client?: string | null }>(
          `/v1/rooms/${encodeURIComponent(roomId)}/agent-presence`,
        )
        setAgentPresence(pres)
      } catch {
        // Presence check is best-effort
      }
    } catch (e) {
      setShredError(e instanceof Error ? e.message : "Failed to create coding-agent handoff")
    } finally {
      setHandoffBusy(false)
    }
  }

  async function shredRunData() {
    if (!roomId || shredding) return
    setShredding(true)
    setShredError(null)
    try {
      const res = await call<{ shredded?: boolean; run_ids?: string[]; objects_deleted?: number }>(
        `/v1/rooms/${encodeURIComponent(roomId)}/shred`,
        { method: "POST", body: {} },
      )
      setShreddedInfo(res)
      setShredConfirm(false)
      setBoard(null)
    } catch (e) {
      setShredError(e instanceof Error ? e.message : "Failed to shred run data")
    } finally {
      setShredding(false)
    }
  }
  /** A field the person is editing, by key, and what they have typed. */
  const [editing, setEditing] = useState<{ key: string; text: string } | null>(null)
  const [error, setError] = useState<string | null>(null)
  /** A `422 InputExceedsTier` from starting the run: two numbers and, when the server names one, a larger tier. */
  const [tierLimit, setTierLimit] = useState<TierLimit | null>(null)
  const [note, setNote] = useState("")
  /** What the person wants and the files they attach for the whole run -- asked on EVERY Way, declared inputs or not
   *  (owner, 2026-12-03: "user should be able to put anything anyways"). Sent as "0.task" / "0.fileN". */
  const [taskText, setTaskText] = useState("")
  const [startFiles, setStartFiles] = useState<Picked[]>([])
  /** Files with an answer to a step's question, or with a finished human step. */
  const [answerFiles, setAnswerFiles] = useState<Picked[]>([])
  /** True while the room stream is delivering frames; the 3 s poll stands down while it is. */
  const [streamLive, setStreamLive] = useState(false)
  /** Anything added while the run is going: a note and files, sent to /run/add. */
  const [addText, setAddText] = useState("")
  const [addFiles, setAddFiles] = useState<Picked[]>([])
  const [additions, setAdditions] = useState<Addition[]>(initialSnap?.additions ?? [])
  const [added, setAdded] = useState<string | null>(null)
  /** "Run again" on a finished room: reveal the inputs (and Start) even though the last run is done. */
  const [showAgain, setShowAgain] = useState(Boolean(startOnInputs))
  /** Available models for retrying a failed model step with another model. */
  const [availableModels, setAvailableModels] = useState<string[]>(MODELS_CACHE ?? [
    "glm-5.3-flash",
    "deepseek-v4.1-flash",
    "deepseek-v4-pro",
  ])
  const [retryModelByStep, setRetryModelByStep] = useState<Record<number, string>>({})
  useEffect(() => {
    if (MODELS_CACHE) return
    let live = true
    call<{ data?: { id?: string }[] }>("/v1/models")
      .then((res) => {
        if (!live) return
        const ids = (res?.data || [])
          .map((m) => String(m?.id || "").trim())
          .filter(Boolean)
        if (ids.length > 0) {
          MODELS_CACHE = ids
          setAvailableModels(ids)
        }
      })
      .catch(() => {})
    return () => { live = false }
  }, [])
  /** Which of the three things a paused step offers is armed: Accept, Edit inline, or Redo with a note. */
  const [pauseMode, setPauseMode] = useState<"accept" | "edit" | "redo">("accept")
  useEffect(() => { setPauseMode("accept") }, [roomId, view?.waiting?.order])
  // File creators are a display nicety: a failed read leaves the chips off, never blocks the run.
  useEffect(() => {
    if (!roomId) { setFileAuthors({}); return }
    let live = true
    void call<{ file_authors?: Record<string, FileAuthor> }>(`/v1/rooms/${encodeURIComponent(roomId)}/open`)
      .then((body) => { if (live) setFileAuthors(body?.file_authors || {}) })
      .catch(() => { if (live) setFileAuthors({}) })
    return () => { live = false }
  }, [roomId])
  // Bidirectional WebSocket for live nested Way steps + human/agent room messaging (zero browser polling).
  useEffect(() => {
    if (!roomId) {
      setChildren([]); setRefutations([]); setWsAgents([]); setAgentMessages([])
      return
    }
    let alive = true
    // Initial one-shot fetch (also serves jsdom / offline environments where WebSocket is unavailable).
    void call<{ children?: ChildRoom[]; refutations?: Refutation[] }>(
      `/v1/rooms/${encodeURIComponent(roomId)}/children`)
      .then((body) => { if (alive) { setChildren(body?.children || []); setRefutations(body?.refutations || []) } })
      .catch(() => { /* WebSocket hello will populate once connected */ })

    if (typeof WebSocket === "undefined") return () => { alive = false }

    let ws: WebSocket | null = null
    let reconnectTimer: number | null = null
    let delay = 1000

    const connect = async () => {
      const token = await getAccessToken().catch(() => null)
      if (!alive || !token) return
      const wsBase = MCP_ORIGIN.replace(/^http/i, "ws").replace(/\/+$/, "")
      try {
        ws = new WebSocket(`${wsBase}/v1/rooms/${encodeURIComponent(roomId)}/run/ws`)
      } catch {
        return
      }
      runWsRef.current = ws
      ws.onopen = () => {
        delay = 1000
        ws?.send(JSON.stringify({ type: "auth", token, role: "human" }))
      }
      ws.onmessage = (ev) => {
        if (!alive) return
        try {
          const msg = JSON.parse(String(ev.data || "{}")) as Record<string, unknown>
          if (msg.type === "hello" || msg.type === "children_update") {
            if (Array.isArray(msg.children)) setChildren(msg.children as ChildRoom[])
            if (Array.isArray(msg.refutations)) setRefutations(msg.refutations as Refutation[])
            if (Array.isArray(msg.presence)) {
              setWsAgents((msg.presence as { name: string; role: string }[]).filter((m) => m.role === "agent"))
            }
            if (Array.isArray(msg.messages)) {
              setAgentMessages(msg.messages as { id: string; from: string; role: string; text: string; at: string }[])
            }
          } else if (msg.type === "presence" && Array.isArray(msg.members)) {
            setWsAgents((msg.members as { name: string; role: string }[]).filter((m) => m.role === "agent"))
          } else if (msg.type === "agent_message" && typeof msg.id === "string") {
            setAgentMessages((prev) => [
              ...prev.slice(-49),
              {
                id: String(msg.id),
                from: String(msg.from || "Agent"),
                role: String(msg.role || "agent"),
                text: String(msg.text || ""),
                at: String(msg.at || ""),
              },
            ])
          } else if (msg.type === "ping") {
            ws?.send(JSON.stringify({ type: "pong" }))
          }
        } catch { /* ignore malformed frame */ }
      }
      ws.onclose = () => {
        if (runWsRef.current === ws) runWsRef.current = null
        if (!alive) return
        reconnectTimer = window.setTimeout(() => {
          delay = Math.min(delay * 2, 10000)
          void connect()
        }, delay)
      }
    }

    void connect()
    return () => {
      alive = false
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer)
      if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
        ws.close()
      }
      if (runWsRef.current === ws) runWsRef.current = null
    }
  }, [roomId])

  // Nudge the open WebSocket whenever the parent run transitions state so child updates arrive immediately.
  useEffect(() => {
    const ws = runWsRef.current
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "refresh" }))
    }
  }, [view?.state, view?.run?.status])

  const sendAgentMessage = () => {
    const text = agentReply.trim()
    const ws = runWsRef.current
    if (!text || !ws || ws.readyState !== WebSocket.OPEN) return
    ws.send(JSON.stringify({ type: "agent_message", text, to: "all" }))
    setAgentReply("")
  }
  const jumpToField = (field: string) => {
    setPane("workspace")
    window.setTimeout(() => {
      const el = document.querySelector<HTMLElement>(`[data-field-key="${field.replace(/"/g, '\\"')}"]`)
      el?.scrollIntoView({ behavior: "smooth", block: "center" })
    }, 0)
  }
  /** The key a person pastes for a tool the run is paused on (S04 §3.5). Never shown back, never stored here. */
  const [credentialDraft, setCredentialDraft] = useState("")
  // The room is reused per (owner, Way), so opening the Way again lands on the previous run. Arriving
  // from "Run it" means the person wants to start one, so reveal the inputs instead of the old files.
  useEffect(() => {
    if (startOnInputs) setShowAgain(true)
  }, [startOnInputs, roomId])
  /** Why the run's outputs could not be read, when they could not. Kept apart from `error` so it is not lost. */
  const [outputsError, setOutputsError] = useState<string | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const wayForRun = view?.submission_id || wayId || ""

  const load = useCallback(async () => {
    // No server id yet (sync is a few seconds behind a cold load): wait for the next pass rather than drawing a run
    // panel that can never load. The main pane treats a missing id as "not a Way" after a moment, so this cannot
    // leave the person staring at "Reading this Way…" forever.
    if (!roomId) { setView(null); return }
    // Start `/steps/cost` immediately in parallel with `/run` when `wayId` is already known (cuts a full round-trip
    // off room switches and prevents the misaligned flash before `.wr-body` mounts).
    let stepsStartedFor = ""
    if (wayId) {
      const cached = STEPS_CACHE.get(wayId)
      if (cached) {
        setSteps(cached)
        setStepsLoaded(true)
        stepsStartedFor = wayId
      } else {
        stepsStartedFor = wayId
        void call<{ steps: StepDef[] }>(`/v1/goals/submissions/${encodeURIComponent(wayId)}/steps/cost`)
          .then((c) => {
            const list = c.steps || []
            if (list.length > 0) STEPS_CACHE.set(wayId, list)
            setSteps(list)
          })
          .catch(() => { /* information only */ })
          .finally(() => setStepsLoaded(true))
      }
    }
    // Start `/canvas/document` immediately in parallel with `/run` since `roomId` is already known —
    // saves a full sequential round-trip on cold room switches.
    const eagerBoardPromise = getDocument(roomId).catch(() => null)
    try {
      const r = await call<RunState>(`/v1/rooms/${encodeURIComponent(roomId)}/run`)
      setError(null)
      setView(r)
      writeRoomCache(roomId, { view: r })
      // If `submission_id` wasn't known upfront (or differs from `wayId`), start `/steps/cost` NOW in parallel
      // with `/goals/runs/{run_id}` and `boardPromise`, instead of waiting until both finish.
      if (r.submission_id && r.submission_id !== stepsStartedFor) {
        const cached = STEPS_CACHE.get(r.submission_id)
        if (cached) {
          setSteps(cached)
          setStepsLoaded(true)
          writeRoomCache(roomId, { steps: cached })
        } else {
          void call<{ steps: StepDef[] }>(`/v1/goals/submissions/${encodeURIComponent(r.submission_id)}/steps/cost`)
            .then((c) => {
              const list = c.steps || []
              if (list.length > 0) {
                STEPS_CACHE.set(r.submission_id!, list)
                writeRoomCache(roomId, { steps: list })
              }
              setSteps(list)
            })
            .catch(() => { /* information only */ })
            .finally(() => setStepsLoaded(true))
        }
      } else if (!r.submission_id && !stepsStartedFor) {
        setStepsLoaded(true)
      }
      if (r.run?.run_id) {
        const boardPromise = r.execution === "python" ? Promise.resolve(null) : eagerBoardPromise
        try {
          const full = await call<{
            outputs?: Output[]
            artifacts?: FileOut[]
            artifacts_refused?: Refused[]
            download_all?: string
            steps?: RunStep[]
            input?: string
            sandbox?: Sandbox
            additions?: Addition[]
            /** The answers the run was frozen with, `"{step}.{key}": value` (a file is its name, never its bytes). */
            step_inputs?: Record<string, string | { name?: string }>
          }>(`/v1/goals/runs/${encodeURIComponent(r.run.run_id)}`)
          const nextOutputs = full.outputs || []
          const nextAdditions = Array.isArray(full.additions) ? full.additions : []
          const nextRunInputs = full.step_inputs && typeof full.step_inputs === "object" ? full.step_inputs : {}
          const nextRunSteps = Array.isArray(full.steps) ? full.steps : []
          const nextRunInput = typeof full.input === "string" ? full.input : ""
          const nextSandbox = full.sandbox || null
          const nextFiles = full.artifacts || []
          const nextRefused = full.artifacts_refused || []
          const nextDownload = full.download_all || ""
          setOutputs(nextOutputs)
          setAdditions(nextAdditions)
          setRunInputs(nextRunInputs)
          setRunSteps(nextRunSteps)
          setRunInput(nextRunInput)
          setSandbox(nextSandbox)
          setFiles(nextFiles)
          setRefused(nextRefused)
          setDownloadAllUrl(nextDownload)
          setOutputsError(null)
          writeRoomCache(roomId, {
            outputs: nextOutputs,
            additions: nextAdditions,
            runInputs: nextRunInputs,
            runSteps: nextRunSteps,
            runInput: nextRunInput,
            sandbox: nextSandbox,
            files: nextFiles,
            refused: nextRefused,
            downloadAllUrl: nextDownload,
          })
        } catch (e) {
          setOutputsError(String((e as Error)?.message || e))
        }
        // The kernel's blackboard, for the Workspace view and the pin affordance. Loaded separately and allowed to
        // fail: a room whose kernel is unreachable must still show its steps and files, not an error page.
        const board = await boardPromise
        const nextBoard = board?.kind === "ok" ? board.data : null
        setBoard(nextBoard)
        setBoardLoaded(true)
        writeRoomCache(roomId, { board: nextBoard, boardLoaded: true })
      } else {
        setBoard(null)
        setBoardLoaded(true)
        writeRoomCache(roomId, { board: null, boardLoaded: true })
      }
    } catch (e) {
      setError(String((e as Error)?.message || e))
    }
  }, [roomId, wayId])

  useEffect(() => { void load() }, [load])

  // A different room is a different run: restore synchronously from ROOM_CACHE when warm (0 ms switch),
  // otherwise clear the previous room's state so Room A never bleeds into Room B.
  useEffect(() => {
    watch.current?.abort()
    watch.current = null
    lastEvent.current = undefined
    const snap = roomId ? ROOM_CACHE.get(roomId) : undefined
    const cachedSteps = snap?.steps ?? (wayId ? STEPS_CACHE.get(wayId) : undefined)
    setView(snap?.view ?? null)
    setSteps(cachedSteps || [])
    setStepsLoaded(Boolean(cachedSteps))
    setAt(null)
    setDriven(false)
    setValues({})
    setOutputs(snap?.outputs ?? [])
    setFiles(snap?.files ?? [])
    setRefused(snap?.refused ?? [])
    setDownloadAllUrl(snap?.downloadAllUrl ?? "")
    setRunSteps(snap?.runSteps ?? [])
    setRunInputs(snap?.runInputs ?? {})
    setRunInput(snap?.runInput ?? "")
    setSandbox(snap?.sandbox ?? null)
    setAdditions(snap?.additions ?? [])
    setBoard(snap?.board ?? null)
    setBoardLoaded(Boolean(snap?.boardLoaded))
    setError(null)
    setStreamLive(false)
  }, [roomId, wayId])

  // A paused run's answers survive a reload (slice02spec §3.8 #1). Restored once per room; written as they
  // change, debounced so a keystroke does not touch storage on every character. Cleared when a run starts.
  const draftFor = useRef<string | null>(null)
  useEffect(() => {
    if (!roomId || draftFor.current === roomId) return
    draftFor.current = roomId
    const saved = readDraft(roomId)
    if (Object.keys(saved).length) setValues((live) => ({ ...saved, ...live }))
  }, [roomId])
  useEffect(() => {
    if (!roomId) return
    const t = window.setTimeout(() => writeDraft(roomId, values), 250)
    return () => window.clearTimeout(t)
  }, [roomId, values])

  // A room the server calls "execution" but whose id has not arrived cannot be read. Give sync a few seconds, then say
  // so rather than hanging: the caller lets go and the conversation returns, which is better than a blank pane.
  const [gaveUp, setGaveUp] = useState(false)
  useEffect(() => {
    if (roomId) { setGaveUp(false); return }
    const t = setTimeout(() => setGaveUp(true), 8000)
    return () => clearTimeout(t)
  }, [roomId])
  useEffect(() => { if (gaveUp) onNothing?.() }, [gaveUp, onNothing])

  useEffect(() => {
    // While the stream is live it says when anything moved, so the poll would only be a second, slower copy of the
    // same news. It resumes the moment the stream ends (a refusal, five drops), which is the degraded path.
    if (streamLive) return
    if (view?.state !== "running") return
    timer.current = setTimeout(() => void load(), 3000)
    return () => { if (timer.current) clearTimeout(timer.current) }
  }, [view, load, streamLive])

  /**
   * The live stream (S02 §3.2, §7). The 3 s poll above is still the source of truth — a reload redraws everything from
   * the server — but a run takes minutes, and polling is how a finished step sits on screen for three seconds after it
   * happened. While this room's run is going, the stream says when anything moved and the page reloads at once.
   *
   * The poll is not removed on purpose: `openRoomStream` resolves after five failed reconnects or a refusal it cannot
   * heal (a signed-out session, a room that is not ours), and when it does, the poll carries on alone. Degraded is not
   * broken. The stream is also re-opened after each local `load()`, reusing the newest event id, so it resumes rather
   * than replaying.
   */
  const watch = useRef<AbortController | null>(null)
  const lastEvent = useRef<string | undefined>(undefined)
  const loadRef = useRef(load)
  loadRef.current = load
  useEffect(() => {
    const runId = view?.run?.run_id
    watch.current?.abort()
    watch.current = null
    if (!roomId || view?.state !== "running" || !runId) return
    const ctrl = new AbortController()
    watch.current = ctrl
    let reloading = 0
    void (async () => {
      const token = await getAccessToken()
      if (!token || ctrl.signal.aborted) return
      try {
        await openRoomStream(roomId, token, {
          lastEventId: lastEvent.current,
          signal: ctrl.signal,
          onId: (id) => { lastEvent.current = id },
          onEvent: (e) => {
            // The first frame is proof the stream is up, which is what pauses the poll.
            setStreamLive(true)
            // A snapshot or a step update means the run has moved; `revision_updated` means a person edited a value.
            // Four a second at most: a fast run emits many, and each reload is a round trip.
            if (e.event === "done" || e.event === "room_verified" || e.event === "room_failed") {
              setStreamLive(false)
              void loadRef.current()
              return
            }
            const now = Date.now()
            if (now - reloading < 250) return
            reloading = now
            void loadRef.current()
          },
        })
      } catch {
        // The stream gave up; the poll above is the fallback and says nothing, because nothing is broken for the person.
      } finally {
        if (!ctrl.signal.aborted) setStreamLive(false)
      }
    })()
    return () => { ctrl.abort(); watch.current = null }
    // Restarting on the run's status is what re-subscribes after a pause, and what keeps the cursor across reloads.
  }, [roomId, view?.state, view?.run?.run_id])

  const noWay = view?.state === "no_way"
  useEffect(() => { if (noWay) onNothing?.() }, [noWay, onNothing])
  /** Whether a Start would be accepted. Defaults to true so an older server, or a free Way, keeps working. */
  const canRun = view?.can_run !== false

  /**
   * Upload one file input to the room, returning the `{file_id, name}` the run is started with.
   *
   * The server takes the raw bytes as the request body with `?name=`, and sniffs the type from the bytes rather than
   * trusting a header (app/mcp_server/room_file_routes.py) -- so this is a plain fetch, not `call`, which JSON-encodes.
   * The room's own size cap applies and its refusal is surfaced as-is.
   */
  async function uploadInput(id: string, chosen: { file: File; name: string }): Promise<{ file_id: string; name: string }> {
    const token = await getAccessToken()
    const headers: Record<string, string> = { Accept: "application/json" }
    if (token) headers.Authorization = `Bearer ${token}`
    const res = await fetch(`${MCP_ORIGIN}/v1/rooms/${encodeURIComponent(id)}/files?name=${encodeURIComponent(chosen.name)}`, {
      method: "POST", headers, body: chosen.file,
      cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer",
    })
    const json = (await res.json().catch(() => null)) as { file_id?: string; id?: string; name?: string; error?: string } | null
    if (!res.ok || !json) throw new Error(json?.error || `The upload was refused (${res.status}).`)
    const fileId = json.file_id || json.id
    if (!fileId) throw new Error("The upload was stored but no file id came back.")
    return { file_id: fileId, name: json.name || chosen.name }
  }

  async function start() {
    if (!roomId) return
    if (!wayForRun) { setError("this room does not name the Way it should run — open it from the Way's page"); return }
    setBusy(true); setError(null)
    try {
      // File inputs go up first, each to the room, and the run is started with their ids. Uploading before starting
      // means a refused file refuses the START rather than failing a run that has already spent the person's output.
      // S10 §3.9: an optional field left untouched is *absent* from the request, not `""` — sending the empty string
      // made the kernel write an empty blackboard row (and put it in every prompt) for something nobody supplied.
      const optional = new Set((view?.inputs ?? [])
        .filter((i) => i.required === false)
        .map((i) => `${i.step}.${i.key}`))
      const withFiles: Record<string, unknown> = {}
      for (const [ref, value] of Object.entries(values)) {
        if (optional.has(ref) && !String(value ?? "").trim()) continue
        withFiles[ref] = value
      }
      for (const [ref, chosen] of Object.entries(pickedFiles)) {
        withFiles[ref] = await uploadInput(roomId, chosen)
      }
      // The run-wide box: what they want, and whatever they attached for the whole run.
      if (taskText.trim()) withFiles["0.task"] = taskText.trim()
      for (const [n, chosen] of startFiles.entries()) {
        withFiles[`0.file${n + 1}`] = await uploadInput(roomId, chosen)
      }
      await call(`/v1/rooms/${encodeURIComponent(roomId)}/run/start`, {
        method: "POST", body: { submission_id: wayForRun, values: withFiles },
      })
      setTaskText(""); setStartFiles([])
      clearDraft(roomId)                 // the answers are the run's now; a reload must not re-offer them
      await load()
    } catch (e) {
      // A tier refusal is the one error that has a next step, so it gets the banner rather than the error line.
      const limit = tierLimitFrom((e as ApiError)?.detail)
      if (limit) setTierLimit(limit)
      else setError(String((e as Error)?.message || e))
    } finally { setBusy(false) }
  }

  async function resume(noteOverride?: string, answersOverride?: Record<string, unknown>) {
    if (!roomId) return
    const said = (noteOverride ?? note).trim()
    if (view?.waiting?.kind === "question" && !said && answerFiles.length === 0 && !answersOverride) {
      setError("Answer the question, or attach a file."); return
    }
    setBusy(true); setError(null)
    try {
      const file_ids: string[] = []
      for (const chosen of answerFiles) file_ids.push((await uploadInput(roomId, chosen)).file_id)
      // `seq` is the number the server last accepted (readiness `addition_seq`). A retried request sends the same
      // one and is acknowledged without storing the answer twice, which is how one Continue stored a PDF twice.
      const seq = (view as RunState & { addition_seq?: number })?.addition_seq
      await call(`/v1/rooms/${encodeURIComponent(roomId)}/run/resume`, {
        method: "POST",
        body: {
          note: said,
          file_ids,
          ...(answersOverride ? { answers: answersOverride } : {}),
          ...(typeof seq === "number" ? { seq: seq + 1 } : {}),
        },
      })
      setNote(""); setAnswerFiles([])
      await load()
    } catch (e) { setError(String((e as Error)?.message || e)) } finally { setBusy(false) }
  }

  /** Answer a suspended `[human]` step inside a nested/linked child (or grandchild) Way. */
  async function resumeNestedHumanStep(
    childRunId: string,
    coord: string,
    callbackId: string,
    replyText: string,
  ) {
    if (!roomId) return
    const trimmed = replyText.trim()
    setBusy(true); setError(null)
    try {
      await call(
        `/v1/rooms/${encodeURIComponent(roomId)}/canvas/steps/${encodeURIComponent(coord)}/human-callback`,
        {
          method: "POST",
          body: {
            callback_id: callbackId,
            child_run_id: childRunId,
            payload: trimmed ? { note: trimmed, text: trimmed, approved: true } : { approved: true },
          },
        },
      )
      setNestedNote("")
      await load()
    } catch (e) { setError(String((e as Error)?.message || e)) } finally { setBusy(false) }
  }

  /** Carry a failed run on from the step that did not produce: the steps that produced keep their output. */
  async function continueRun() {
    if (!roomId) return
    setBusy(true); setError(null)
    try {
      await call(`/v1/rooms/${encodeURIComponent(roomId)}/run/continue`, { method: "POST", body: {} })
      setShowAgain(false)
      onRoomActivity?.()
      await load()
    } catch (e) { setError(String((e as Error)?.message || e)) } finally { setBusy(false) }
  }

  /** Run one step again: only a step that produced, capped on the server. */
  async function retryStep(order: number) {
    if (!roomId) return
    setBusy(true); setError(null)
    try {
      await call(`/v1/rooms/${encodeURIComponent(roomId)}/run/retry`, { method: "POST", body: { order } })
      await load()
    } catch (e) { setError(String((e as Error)?.message || e)) } finally { setBusy(false) }
  }

  /**
   * Edit one blackboard field, or change only its pin.
   *
   * A pinned field is one the run must not overwrite: the kernel already skips it (`engine.rs`), so this only tells
   * the kernel what the person decided (S02 §3.6). Every edit carries the revision the person was looking at, so a
   * run that moved underneath is a `409` shown as "the run moved on — reload and try again", never a silent re-pin of
   * a value the run has since replaced.
   */
  async function setField(key: string, value: unknown, pinned?: boolean) {
    if (!roomId || !board) return
    setBusy(true); setError(null)
    const result = await editField(roomId, key, value, board.revision, undefined, pinned, newEditKey())
    setBusy(false)
    if (result.kind === "ok") {
      setBoard(result.data)
      setEditing(null)
      await load()                       // a pin or an edit re-runs the steps that read it: show them moving
      return
    }
    if (result.kind === "conflict") {
      setError(`The run moved on since you opened this (it is at revision ${result.revision ?? "?"}). Reload to see it, then try again.`)
      return
    }
    setError(result.kind === "unauthenticated" ? "Sign in again to change this." : result.message)
  }

  /** Anything the person adds while the run is going; every step that has not run yet reads it. */
  async function addToRun() {
    if (!roomId) return
    if (!addText.trim() && addFiles.length === 0) { setError("Write something or attach a file."); return }
    setBusy(true); setError(null); setAdded(null)
    try {
      const file_ids: string[] = []
      for (const chosen of addFiles) file_ids.push((await uploadInput(roomId, chosen)).file_id)
      await call(`/v1/rooms/${encodeURIComponent(roomId)}/run/add`, { method: "POST", body: { text: addText, file_ids } })
      setAddText(""); setAddFiles([])
      setAdded("Added. The next steps will use it.")
      await load()
    } catch (e) { setError(String((e as Error)?.message || e)) } finally { setBusy(false) }
  }

  async function downloadOne(f: FileOut) {
    setError(null)
    if (typeof f.inlineText === "string") {
      const blob = new Blob([f.inlineText], { type: f.media_type || "text/plain;charset=utf-8" })
      const href = URL.createObjectURL(blob)
      const a = document.createElement("a")
      a.href = href
      a.download = f.name
      document.body.appendChild(a)
      a.click()
      a.remove()
      setTimeout(() => URL.revokeObjectURL(href), 1000)
      return
    }
    try { await downloadArtifact(f.url, f.name) } catch (e) { setError(String((e as Error)?.message || e)) }
  }

  /**
   * Give the paused tool its credential (S04 §3.5). The key goes to the vault over the authenticated API and is
   * never written to this component's storage; posting it is also what wakes the parked run.
   */
  async function connectTool() {
    const registration = view?.needs_credential?.registration
    if (!roomId || !registration || !credentialDraft.trim()) return
    setBusy(true); setError(null)
    try {
      await call(`/v1/tools/${encodeURIComponent(registration)}/credentials`, {
        method: "POST", body: { secret: credentialDraft.trim() },
      })
      setCredentialDraft("")
      await load()
    } catch (e) { setError(String((e as Error)?.message || e)) } finally { setBusy(false) }
  }

  /**
   * Sign in to the tool instead of pasting a key (S04 §3.4, exit test 11). The authorization server is derived
   * from the tool's own metadata, never chosen here; the browser leaves for it and comes back to the callback page,
   * which exchanges the code. A scope escalation re-requests only the scopes the tool named.
   */
  async function startOauth() {
    const registration = view?.needs_credential?.registration
    if (!registration) return
    setBusy(true); setError(null)
    try {
      const started = await call<{ authorization_url: string }>(
        `/v1/tools/${encodeURIComponent(registration)}/oauth/start`,
        {
          method: "POST",
          body: { redirect_uri: `${window.location.origin}/account/tools/oauth/callback`,
                  scopes: view?.needs_credential?.scopes ?? [] },
        })
      window.location.assign(started.authorization_url)
    } catch (e) { setError(String((e as Error)?.message || e)); setBusy(false) }
  }

  async function downloadZip() {
    if (!downloadAllUrl) return
    setBusy(true); setError(null)
    try { await downloadArtifact(downloadAllUrl, "way-output.zip") } catch (e) { setError(String((e as Error)?.message || e)) }
    finally { setBusy(false) }
  }

  const done = outputs.length
  const total = steps.length || 0
  const pct = total ? Math.round((done / total) * 100) : 0
  const runStatusLower = String(view?.run?.status || "").toLowerCase()
  const boardStatusLower = String(board?.status || "").toLowerCase()
  const finished = Boolean(view) && (
    view?.state === "done" ||
    view?.state === "failed" ||
    runStatusLower === "done" ||
    runStatusLower === "failed" ||
    runStatusLower === "verified" ||
    runStatusLower === "rolled_back" ||
    runStatusLower === "cancelled" ||
    boardStatusLower === "verified" ||
    boardStatusLower === "rolled_back" ||
    boardStatusLower === "done" ||
    boardStatusLower === "failed" ||
    boardStatusLower === "cancelled"
  )
  const finishedState: "done" | "failed" =
    view?.state === "failed" ||
    runStatusLower === "failed" ||
    runStatusLower === "rolled_back" ||
    runStatusLower === "cancelled" ||
    boardStatusLower === "rolled_back" ||
    boardStatusLower === "failed" ||
    boardStatusLower === "cancelled"
      ? "failed"
      : "done"
  const kernelSuspended = (() => {
    // A terminal run (`done` / `failed` / `verified` / `rolled_back`) must never render a stale suspended human prompt.
    if (finished) return null
    const susp = board?.suspended?.[0]
    if (susp) {
      const order = Number(String(susp.coord).split(".")[0]) || 1
      const stepMeta = steps.find((s) => s.order === order)
      return {
        order,
        title: susp.label || stepMeta?.title || `Step ${order}`,
        description: runSteps.find((r) => r.n === order)?.description || "",
        kind: "step" as const,
        form_schema: null as Record<string, unknown> | null,
        inputs: null as InputDef[] | null,
      }
    }
    const bStep = (board?.steps || []).find((bs) => String(bs.status || "").toUpperCase() === "SUSPENDED")
    if (bStep) {
      const order = Number(String(bStep.coord).split(".")[0]) || 1
      const stepMeta = steps.find((s) => s.order === order)
      return {
        order,
        title: bStep.label || stepMeta?.title || `Step ${order}`,
        description: runSteps.find((r) => r.n === order)?.description || "",
        kind: "step" as const,
        form_schema: null as Record<string, unknown> | null,
        inputs: null as InputDef[] | null,
      }
    }
    return null
  })()
  const running = !finished && view?.state === "running" && !kernelSuspended
  const paused = !finished && (view?.state === "waiting_human" || view?.state === "waiting_session" || Boolean(kernelSuspended))
  useEffect(() => {
    if (!onRunStateChange) return
    if (finished) onRunStateChange(finishedState)
    else if (running) onRunStateChange("running")
    else if (paused) onRunStateChange("waiting_human")
    else if (view?.state) onRunStateChange(view.state)
  }, [finished, finishedState, running, paused, view?.state, onRunStateChange])
  const activeWaiting = finished
    ? undefined
    : ((view?.state === "waiting_human" || view?.state === "waiting_session" ? view?.waiting : null) ?? kernelSuspended ?? undefined)

  const stateOf = (order: number) => {
    if (outputs.some((o) => o.order === order)) return "done"
    if (view?.resume?.steps?.find((r) => r.order === order)?.stage === "failed") return "failed"
    if (paused && activeWaiting?.order === order) return "review"
    if (running && steps[done]?.order === order) return "running"
    return "waiting"
  }

  /* ---- One step per slide -------------------------------------------------------------------------------
   *
   * The steps were a single vertical list: sixteen rows you scrolled through, each a title and a truncated
   * output. The owner asked for a slide per step (2026-11-26: "for each step, there should be slide"), so the
   * surface is now a deck you move through -- one step filling the pane, with its own text and files on it.
   *
   * `at` is the step ORDER, not an array index, so it survives the step list arriving after the run (cost is
   * fetched separately) and stays right if an order is ever skipped. It follows the run while nobody has driven
   * it: the step working, else the one waiting on a person, else the last one done. Once the person uses the
   * arrows it is theirs until they leave, so a poll every 3s cannot yank the slide out from under them.
   */
  const [at, setAt] = useState<number | string | null>(null)
  const [driven, setDriven] = useState(false)
  // Only a position the RUN decided counts. `steps[0]` is a placeholder for "nothing has loaded yet"; latching it
  // would freeze the deck on step 1 and never move to the step the run is actually on once the list arrives
  // (found by tests/way-slides.test.tsx -- the slide opened on step 1 of a finished run).
  //
  // A finished run opens on its LAST SUBSTANTIVE step, not simply its last: step 16 of the academic-talk Way is a
  // 158-character "Rehearsed once. Approved." while step 15 holds 5.9k characters of the gate report. Landing on the
  // sign-off made the deck look empty and hid the work behind arrows nobody knew to press (owner, 2026-11-26:
  // "I'm not able to see previous output, it is just saying you've got an output"). A "substantive" step is one whose
  // text is more than a line or two; if none qualify, the last one is used as before.
  const SUBSTANTIVE_CHARS = 400
  const lastWithWork = (() => {
    for (let i = outputs.length - 1; i >= 0; i -= 1) {
      if ((outputs[i].output || "").trim().length >= SUBSTANTIVE_CHARS) return outputs[i].order
    }
    return outputs.length ? outputs[outputs.length - 1].order : undefined
  })()
  const settled = paused ? view?.waiting?.order
    : running ? steps[done]?.order
    : lastWithWork
  useEffect(() => {
    if (!driven && settled != null) setAt(settled)
  }, [driven, settled])

  const stepInfo = (order: number) => runSteps.find((r) => r.n === order)
  const answers = outputs.filter((o) => o.actor === "human")
  // What the run was started with is the same fact twice on one page: the run-wide box repeats every "step N: value"
  // line the step page already shows under "What this step used" (owner, 2026-12-08: "previous answers are coming up
  // twice"). The step page wins; the run-wide box speaks only when it has something the steps do not.
  const runInputIsPerStep = additions.some((a) => /^step \d+: /i.test(a.text || ""))
  const shownAdditions = uniqueAdditions(additions)
  // What each step actually did, from the server's own record (db/245), not inferred from a list length.
  const recordOf = (order: number): StepRecord | undefined => {
    const forStep = (view?.step_records ?? []).filter((r) => r.order === order)
    return forStep.length ? forStep[forStep.length - 1] : undefined
  }
  /** The step's own lifecycle, as the server folded it (S02 §3.9). `state` is about its OUTPUT; `stage` is about it. */
  const stageOf = (order: number) => view?.resume?.steps?.find((r) => r.order === order)
  /** The pill under a step's title, in the words a person uses: what it is doing now, and on which attempt. */
  const stepLabel = (order: number): string | null => {
    const s = stageOf(order)
    const r = recordOf(order)
    const attempt = s?.attempt ?? r?.attempt ?? 1
    const again = attempt > 1 ? ` · attempt ${attempt}` : ""
    switch (s?.stage) {
      case "inputs_recorded": return "has your answers, ready to run"
      case "queued": return "queued, not started yet"
      case "running": return `running${again}`
      case "retrying": return `re-running${again}`
      case "interrupted": return `was cut off${again}`
      default: break
    }
    if (!r) return null
    if (r.state === "produced") return r.files?.length ? `produced · ${r.files.length} file${r.files.length === 1 ? "" : "s"}` : "produced"
    if (r.state === "empty") return "ran · no output"
    if (r.state === "failed") return "did not produce"
    return "started, not finished"
  }
  /** The form was asked for explicitly ("Run again" / "Start a new run instead"). A failed run that can be continued
   *  shows the continue card instead: nothing is asked of the person again (owner, 2026-12-09). */
  const formAsked = showAgain
  const canContinue = Boolean(view?.resume?.can_continue) && !showAgain
  const formOpen = (formAsked || (!running && !paused && !finished)) && canRun && Boolean(view) && !canContinue
  // The step that carries the form: the first one that declares an input, or the first step when the
  // Way declares none (the task box still has to live somewhere, and it belongs on step 1). The form
  // used to be a page of its own before the steps, which made a 2-step Way look like 3 steps.
  const stepOrders = new Set(steps.map((s) => s.order))
  const declaredInputSteps = (view?.inputs ?? []).map((i) => i.step)
  const formStep = declaredInputSteps.find((o) => stepOrders.has(o)) ?? steps[0]?.order
  const inputsForStep = (order: number) =>
    (view?.inputs ?? []).filter((i) => i.step === order || (order === formStep && !stepOrders.has(i.step)))
  /** The declared inputs for one step, drawn on that step's own page. */
  /** The size of what has been typed, in the Way's own unit, against the tier that was bought. */
  const sizeMeter = (defs: InputDef[]) => {
    const scoped = Object.fromEntries(defs.map((d) => [`${d.step}.${d.key}`, values[`${d.step}.${d.key}`] ?? ""]))
    const size = countSize(scoped, view?.tier?.measure)
    const limit = view?.tier?.limit ?? null
    return (
      <span className="dg-way-meter" data-over={overLimit(size, limit) ? "true" : undefined}
        title={limit ? `This Way is sold by ${view?.tier?.measure}` : "How much you have written"}>
        {meterLabel(size, limit)}
      </span>
    )
  }

  const inputRows = (list: InputDef[]) => (
    <ul className="dg-way-inputs">
      {list.map((i) => {
        const ref = `${i.step}.${i.key}`
        const id = `wi-${i.step}-${i.key}`
        const kind = intakeKind(i)
        const value = values[ref] ?? ""
        const problem = kind === "file" ? null : validateIntake(kind, value, i)
        const set = (v: string) => setValues((all) => ({ ...all, [ref]: v }))
        const options = choicesOf(i)
        const picked = kind === "multi" ? value.split(",").map((s) => s.trim()).filter(Boolean) : []
        return (
          <li key={ref} data-kind={kind} data-invalid={problem && value ? "true" : undefined}>
            <label htmlFor={id}>
              <span>
                {i.label}
                {/* S10 §3.9: clearly distinguish Required vs Optional; an empty optional is always valid. */}
                {i.required === false
                  ? <span className="dg-way-stepof" data-optional="true"> Optional</span>
                  : <span className="dg-way-req" data-required="true">Required</span>}
              </span>
              <span className="dg-way-stepof">step {i.step}</span>
            </label>
            {kind === "file" ? (
              // A file input is answered with an upload, not an answer (owner, 2026-12-01). It sits under the same
              // label as a text one so a Way reads the same either way; only the control differs. `read={false}`:
              // the room uploads the raw file, so reading its bytes into a data URL here would only copy them.
              <div className="dg-way-file">
                <FilePick
                  id={id}
                  accept={i.accept || undefined}
                  read={false}
                  value={pickedFiles[ref]?.name}
                  hint={i.accept ? `Choose a file: ${i.accept}` : "Choose a file"}
                  onClear={() => setPickedFiles((all) => {
                    const next = { ...all }
                    delete next[ref]
                    return next
                  })}
                  onChange={(_event, results) => {
                    const f = results[0]?.file
                    if (!f) return
                    setPickedFiles((all) => ({ ...all, [ref]: { file: f, name: f.name } }))
                  }}
                />
              </div>
            ) : kind === "choice" || kind === "multi" ? (
              // Chips, not a select: a Way asks two or three things, and the options should be readable at a glance.
              // `role` follows the ARIA pattern for each (radio group vs. a group of toggles) so a screen reader
              // announces "selected" rather than a button that does nothing.
              <div className="dg-way-chips" role={kind === "choice" ? "radiogroup" : "group"} aria-label={i.label}>
                {options.map((option) => {
                  const on = kind === "choice" ? value === option : picked.includes(option)
                  return (
                    <button
                      key={option}
                      type="button"
                      className="dg-way-chip"
                      role={kind === "choice" ? "radio" : "checkbox"}
                      aria-checked={on}
                      data-on={on ? "true" : undefined}
                      onClick={() => {
                        if (kind === "choice") { set(option); return }
                        const next = on ? picked.filter((p) => p !== option) : [...picked, option]
                        set(next.join(", "))
                      }}
                    >
                      {option}
                    </button>
                  )
                })}
              </div>
            ) : kind === "number" ? (
              <div className="dg-way-number">
                <input id={id} type="number" inputMode="numeric" value={value}
                  min={i.min} max={i.max} step={i.step_by ?? 1}
                  onChange={(e) => set(e.target.value)} required={i.required} />
                {typeof i.min === "number" && typeof i.max === "number" && (
                  <input type="range" aria-label={`${i.label}: slider`} min={i.min} max={i.max}
                    step={i.step_by ?? 1} value={Number(value) || i.min}
                    onChange={(e) => set(e.target.value)} />
                )}
              </div>
            ) : kind === "json" ? (
              <textarea id={id} className="dg-way-json" rows={5} spellCheck={false} value={value}
                onChange={(e) => set(e.target.value)} placeholder={'{ "key": "value" }'} />
            ) : (
              <input
                id={id}
                type={kind === "url" || kind === "repo" ? "url" : "text"}
                inputMode={kind === "url" || kind === "repo" ? "url" : undefined}
                value={value}
                onChange={(e) => set(e.target.value)}
                required={i.required}
                placeholder={kind === "repo" ? "https://github.com/owner/repo"
                  : kind === "url" ? "https://…" : undefined}
              />
            )}
            {problem && value ? <span className="dg-way-invalid" role="alert">{problem}</span> : null}
            {i.help && <span className="dg-way-note">{i.help}</span>}
          </li>
        )
      })}
    </ul>
  )
  const pages: Page[] = steps.map((s) => ({ key: `s${s.order}`, kind: "step" as const, step: s }))
  // "Run it" means "show me the form": open the step that carries it, not the last run's last step.
  useEffect(() => {
    if (!showAgain || formStep == null) return
    setAt(formStep); setDriven(false)
  }, [showAgain, formStep])
  // Once the run is going, the form belongs to the start of the run, not to the page it is on. Clearing
  // `showAgain` also stops it sitting over a running step's output.
  useEffect(() => {
    if (view?.run?.run_id && view.state !== "done" && view.state !== "failed" && view.state !== "needs_inputs") {
      setShowAgain(false)
      onRoomActivity?.()
    }
  }, [view?.run?.run_id, view?.state])
  // "Run again" starts a NEW run. Clear the previous run's outputs, additions and error so its history is not drawn
  // around the new run's form (owner, 2026-12-08: "why are there fields given along the way, when this is the first
  // run?"). The stored run is untouched; a reload shows it again.
  useEffect(() => {
    if (!showAgain) return
    setOutputs([]); setAdditions([]); setRunSteps([]); setRunInput(""); setFiles([]); setRefused([])
    setDownloadAllUrl(""); setSandbox(null); setOutputsError(null); setError(null)
  }, [showAgain, roomId])
  // `at` is a step order, or "results" for the page after the steps.
  const idx = at == null ? 0 : Math.max(0, pages.findIndex((p) => (typeof at === "number" ? p.step?.order === at : p.key === at)))
  const slide = pages.length ? pages[idx] : undefined
  // Keep the current step's tab visible in the bottom strip as the deck moves: with sixteen steps the strip scrolls
  // sideways, and the one you are on must not be the one you cannot see.
  // The selected step stays in view in the rail, by scrolling the rail itself (scrollIntoView would also scroll the
  // page around it). Vertical beside the page; a row above it on a narrow pane.
  const stripRef = useRef<HTMLOListElement | null>(null)
  // The page's entrance comes from the side the person moved towards, as a master-detail pane does on iOS. `prevIdx` is
  // read during render, before the effect below writes it, so the direction is right on the very render that swaps pages.
  const prevIdx = useRef<number | null>(null)
  const dir: "next" | "prev" = prevIdx.current != null && idx < prevIdx.current ? "prev" : "next"
  useEffect(() => { prevIdx.current = idx }, [idx])
  // The rail's selection slides between rows instead of jumping (docs/ios_animation.md 4.2), through the same hook the
  // site's menus use. It only measures the row; chat.css draws the shape and moves it on the Apple ease.
  const highlight = useSlideHighlight()
  const slideRail = highlight("li .wr-item", '[aria-current="step"]')
  // The triad is a three-way selector, so it gets the same sliding shape the step rail has (ios_animation.md §4.2).
  const slideTriad = highlight(".dg-way-triad-btn", '[data-on="true"]')
  // Guided / Workspace switcher uses the same iOS sliding pill (docs/ios_animation.md §4.2).
  const slidePane = highlight(".dg-way-pane-tab", '[aria-selected="true"]')
  // Spring scrolling (docs/ios_animation.md 4.1) for the panel and deck boxes: the wheel glides instead of jumping by lines.
  const mainScroll = useSmoothScroll()
  const railScroll = useSmoothScroll()
  const paneScroll = useSmoothScroll()

  /** Open a brand-new room for another run of this Way so the finished run stays in the leftmost sidebar. */
  async function openNewRoom() {
    if (!wayForRun || busy) return
    setBusy(true); setError(null)
    try {
      const created = await call<{ room_id?: string; title?: string; display_name?: string }>("/v1/rooms/from-way", {
        method: "POST",
        body: { submission_id: wayForRun, new_room: true },
      })
      if (created?.room_id) {
        if (onOpenRoom) {
          onOpenRoom({
            room_id: created.room_id,
            title: created.title,
            display_name: created.display_name || title,
            way_id: wayForRun,
          })
          return
        }
        if (typeof window !== "undefined") {
          window.location.assign(
            `/chat?room=${encodeURIComponent(created.room_id)}&way=${encodeURIComponent(wayForRun)}`,
          )
          return
        }
      }
      setShowAgain(true)
    } catch (e) {
      setError(String((e as Error)?.message || e))
    } finally {
      setBusy(false)
    }
  }

  /** Retry a failed model step in a fresh room using a different model, keeping the saved inputs. */
  async function retryStepWithModel(stepOrder: number, model: string) {
    if (!roomId || !model.trim() || busy) return
    setBusy(true); setError(null)
    try {
      const res = await call<{ room_id?: string; title?: string; display_name?: string }>(
        `/v1/rooms/${encodeURIComponent(roomId)}/run/retry-model`,
        {
          method: "POST",
          body: { step: stepOrder, model: model.trim() },
        },
      )
      if (res?.room_id) {
        if (onOpenRoom) {
          onOpenRoom({
            room_id: res.room_id,
            title: res.title,
            display_name: res.display_name || title,
            way_id: wayForRun || undefined,
          })
          return
        }
        if (typeof window !== "undefined") {
          window.location.assign(
            `/chat?room=${encodeURIComponent(res.room_id)}${wayForRun ? `&way=${encodeURIComponent(wayForRun)}` : ""}`,
          )
          return
        }
      }
      await load()
    } catch (e) {
      setError(String((e as Error)?.message || e))
    } finally {
      setBusy(false)
    }
  }
  // One stable ref for both jobs, so a poll (every 3 s) does not tear the highlight's listeners down and rewire them.
  const railRef = useCallback((el: HTMLOListElement | null) => {
    stripRef.current = el; slideRail(el); railScroll.attach(el)
  }, [slideRail, railScroll.attach])
  useEffect(() => {
    const rail = stripRef.current
    const row = rail?.querySelector<HTMLElement>('[aria-current="step"]')
    if (!rail || !row) return
    // The move is a spring, not `scrollTop = x`: the rail glides to the step the run reached instead of snapping.
    if (rail.scrollHeight > rail.clientHeight + 1) {
      const top = row.offsetTop - rail.offsetTop
      if (top < rail.scrollTop) railScroll.scrollTo(top - 8, "y")
      else if (top + row.offsetHeight > rail.scrollTop + rail.clientHeight) railScroll.scrollTo(top + row.offsetHeight - rail.clientHeight + 8, "y")
    } else {
      const left = row.offsetLeft - rail.offsetLeft
      if (left < rail.scrollLeft) railScroll.scrollTo(left - 8, "x")
      else if (left + row.offsetWidth > rail.scrollLeft + rail.clientWidth) railScroll.scrollTo(left + row.offsetWidth - rail.clientWidth + 8, "x")
    }
  }, [idx])
  // A new page starts at its top, gliding there rather than cutting.
  useEffect(() => { paneScroll.scrollTo(0) }, [idx])
  // A new question always brings the person to it.
  const askedOrder = paused ? view?.waiting?.order : undefined
  useEffect(() => { if (askedOrder != null) { setAt(askedOrder); setDriven(false) } }, [askedOrder])
  const go = (n: number) => {
    if (!pages.length) return
    setActiveSubStep(null)
    setDriven(true)
    const p = pages[Math.min(pages.length - 1, Math.max(0, n))]
    setAt(p.step ? p.step.order : p.key)
  }
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!pages.length) return
      // Never steal an arrow from the message box or an input, and never from a dialog.
      const t = e.target as HTMLElement | null
      if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return
      // Arrows inside the right-hand canvas belong to the file open there (scrolling, slides, tabs), not to the run's page stepper:
      // this window-level handler used to take them and preventDefault, so the canvas never saw an arrow in a Way room.
      if (e.defaultPrevented || (t && t.closest && t.closest(".dg-canvas"))) return
      if (e.key === "ArrowRight" || e.key === "ArrowDown") { go(idx + 1); e.preventDefault() }
      if (e.key === "ArrowLeft" || e.key === "ArrowUp") { go(idx - 1); e.preventDefault() }
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [idx, pages.length])

  return (
    <section className="dg-way-main" ref={mainScroll.attach} data-run={pages.length > 0 || view === null ? "on" : undefined} data-pane={pane}
      aria-label={title ? `${title}: steps and run` : "Way run"}>
      {/* Two views of ONE snapshot (S02 §3.5): the deck a buyer reads, and the workspace an author inspects. They share
          `board` (the kernel's `snapshot_json`) and every action; switching is a display change, not a second state. */}
      <div className="dg-way-pane-switch" role="tablist" aria-label="How to read this run" ref={slidePane}>
        {(["guided", "human", "workspace", "procedure"] as const).map((p) => (
          <button key={p} type="button" role="tab" aria-selected={pane === p} className="dg-way-pane-tab"
            data-on={pane === p ? "on" : undefined} onClick={() => { setPane(p); mainScroll.scrollTo(0) }}>
            {p === "guided" ? "Guided" : p === "human" ? "Your steps" : p === "workspace" ? "Workspace" : "Procedure"}
          </button>
        ))}
        {roomId && !shreddedInfo && (
          <div style={{ marginLeft: "auto", display: "flex", alignItems: "center", gap: 6 }}>
            {agentPresence?.connected && (
              <span
                style={{
                  fontSize: "0.74rem",
                  padding: "2px 8px",
                  borderRadius: 999,
                  background: "rgba(22, 163, 74, 0.12)",
                  color: "#15803d",
                }}
              >
                Agent connected{agentPresence.agent_client ? ` · ${agentPresence.agent_client}` : ""}
              </span>
            )}
            <button
              type="button"
              className="dg-way-pane-tab"
              style={{ fontSize: "0.78rem" }}
              disabled={handoffBusy}
              title="Copy a 1-line read-only handoff prompt so Antigravity, Claude Code, or Cursor can answer this run's project questions"
              onClick={handoffToCodingAgent}
            >
              {handoffBusy ? "Creating…" : handoffCopied ? "Copied for Agent ✓" : "Hand off to Coding Agent"}
            </button>
            {!shredConfirm ? (
              <button
                type="button"
                className="dg-way-pane-tab"
                style={{ color: "var(--danger, #b91c1c)", fontSize: "0.78rem" }}
                title="Cryptographically destroy this run's encryption key, inputs, outputs, and blobs"
                onClick={() => setShredConfirm(true)}
              >
                Shred run data
              </button>
            ) : (
              <>
                <span style={{ fontSize: "0.75rem", color: "var(--danger, #b91c1c)" }}>
                  Permanently destroy key &amp; data?
                </span>
                <button
                  type="button"
                  className="dg-btn"
                  style={{ background: "#b91c1c", color: "#fff", padding: "3px 10px", fontSize: "0.75rem" }}
                  disabled={shredding}
                  onClick={shredRunData}
                >
                  {shredding ? "Shredding…" : "Confirm shred"}
                </button>
                <button
                  type="button"
                  className="dg-way-pane-tab"
                  style={{ fontSize: "0.75rem" }}
                  disabled={shredding}
                  onClick={() => setShredConfirm(false)}
                >
                  Cancel
                </button>
              </>
            )}
          </div>
        )}
      </div>
      {shredError && (
        <div role="alert" style={{ padding: "8px 12px", margin: "6px 0", borderRadius: 8, background: "rgba(185,28,28,0.08)", color: "#b91c1c", fontSize: "0.82rem" }}>
          {shredError}
        </div>
      )}
      {shreddedInfo && (
        <div role="status" style={{ padding: "10px 14px", margin: "8px 0", borderRadius: 10, border: "1px solid rgba(22,163,74,0.35)", background: "rgba(22,163,74,0.08)", fontSize: "0.84rem" }}>
          <strong>Run data cryptographically shredded.</strong> The per-run encryption key, inputs, outputs, revisions, and unreferenced blobs for {(shreddedInfo.run_ids || []).length || 1} run(s) have been permanently destroyed.
        </div>
      )}
      {(refutations.length > 0 || wsAgents.length > 0 || agentMessages.length > 0) && (
        <section className="dg-way-children" aria-label="Agents and refutations">
          {(wsAgents.length > 0 || agentMessages.length > 0) && (
            <div className="dg-subways" aria-label="Live agent channel">
              <h2>
                Live Agents {wsAgents.length > 0 ? `(${wsAgents.length} connected)` : ""}
              </h2>
              {agentMessages.length > 0 && (
                <ol className="dg-subway-steps">
                  {agentMessages.slice(-8).map((m) => (
                    <li key={m.id} className="dg-subway-step">
                      <span className="dg-subway-step-label">
                        <b>{m.from}</b>: {m.text}
                      </span>
                    </li>
                  ))}
                </ol>
              )}
              <div style={{ display: "flex", gap: 6, marginTop: 6 }}>
                <input
                  type="text"
                  className="wr-agent-input"
                  value={agentReply}
                  onChange={(e) => setAgentReply(e.target.value)}
                  onKeyDown={(e) => { if (e.key === "Enter") sendAgentMessage() }}
                  placeholder="Message connected agents in this room…"
                />
                <button type="button" className="dg-btn" onClick={sendAgentMessage} disabled={!agentReply.trim()}>
                  Send
                </button>
              </div>
            </div>
          )}
          {refutations.length > 0 && (
            <div className="dg-refutations">
              <h2>Refutations</h2>
              {refutations.map((r) => (
                <RefutationCard key={String(r.id)} refutation={r} onJump={jumpToField} />
              ))}
            </div>
          )}
        </section>
      )}
      {/* A tool credential pause (S04 §3.5): a first-class interruption in the same place a human step asks, not an
          error banner. The key is posted to the vault; nothing about it is kept here. */}
      {view?.needs_credential && (
        <section className="dg-way-consent" aria-label="Connect a tool">
          <div className="dg-way-consent-head">
            <h2>Connect {view.needs_credential.tool}</h2>
            <span className="dg-way-consent-why">
              {view.needs_credential.reason || "This step needs a credential before it can run."}
            </span>
          </div>
          {(view.needs_credential.scopes ?? []).length > 0 && (
            <p className="dg-way-note">Needs: {(view.needs_credential.scopes ?? []).join(", ")}</p>
          )}
          {view.needs_credential.signup_url && (
            <div className="dg-way-consent-oauth">
              <a
                href={view.needs_credential.signup_url}
                target="_blank"
                rel="noopener noreferrer"
                className="dg-way-swap"
              >
                Open {view.needs_credential.provider_name || "provider"} free tier &amp; keys ↗
              </a>
              {view.needs_credential.free_tier_note && (
                <span className="dg-way-note">{view.needs_credential.free_tier_note}</span>
              )}
            </div>
          )}
          {view.needs_credential.oauth && (
            <div className="dg-way-consent-oauth">
              <button type="button" className="dg-way-start" onClick={() => void startOauth()} disabled={busy}>
                {busy ? "Opening…" : view.needs_credential.code === "TOOL_INSUFFICIENT_SCOPE"
                  ? "Grant missing scopes" : "Connect with OAuth"}
              </button>
              <span className="dg-way-note">Sign in on the tool&rsquo;s own page; kell comes back here.</span>
            </div>
          )}
          <form className="dg-way-consent-form" onSubmit={(e) => { e.preventDefault(); void connectTool() }}>
            <input type="password" value={credentialDraft} autoComplete="off"
              onChange={(e) => setCredentialDraft(e.target.value)}
              placeholder={view.needs_credential.oauth ? "Or paste a key" : "Paste the key for this tool"}
              aria-label="Tool credential" />
            <button type="submit" className="dg-way-start" disabled={busy || !credentialDraft.trim()}>
              {busy ? "Connecting…" : "Connect"}
            </button>
          </form>
        </section>
      )}
      {/* Both views stay mounted: switching is a display change (S02 §3.5), and unmounting the workspace made every
          switch re-fetch workspace.html from the kernel (0e989810). `hidden` keeps the inactive view out of the
          layout and the accessibility tree while its loaded source and state survive. */}
      <div className={`dg-way-pane${pane === "workspace" ? " is-active" : ""}`} data-pane="workspace" hidden={pane !== "workspace"}>
        <WorkspaceInspector board={board} boardLoaded={boardLoaded} hasRun={Boolean(view?.run?.run_id)}
          runStatus={view?.state} files={files} downloadAllUrl={downloadAllUrl}
          fallbackInputs={runInputs} fallbackSteps={runSteps} fallbackOutputs={outputs}
          revision={board?.revision} busy={busy} editing={editing}
          onEditing={setEditing} onField={setField} onReload={() => void load()} onOpenFile={onOpenFile} roomId={roomId} />
      </div>
      {pane === "procedure" && (
        <div className="dg-way-pane is-active" data-pane="procedure">
          <ProcedureViewer
            submissionId={view?.submission_id || wayId || undefined}
            title={title}
            steps={steps}
            inputs={view?.inputs || []}
          />
        </div>
      )}
      {pane === "human" && (() => {
        const boardStepFor = (order: number) =>
          (board?.steps || []).find((bs) => String(bs.coord) === String(order) || String(bs.coord).startsWith(`${order}.`))

        type HumanDeckItem =
          | {
              key: string
              source: "root"
              step: StepDef
              state: string
              label: string
              meta: string
              description: string
              needsInputNow: boolean
            }
          | {
              key: string
              source: "nested"
              child: ChildRoom
              childStep: ChildStep
              state: string
              label: string
              meta: string
              description: string
              needsInputNow: boolean
            }

        const rootHumanItems: HumanDeckItem[] = steps
          .filter((s) => {
            const info = stepInfo(s.order)
            const st = stateOf(s.order)
            const bStatus = String(boardStepFor(s.order)?.status || "").toUpperCase()
            const isHuman = Boolean(s.is_human || info?.kind === "human")
            const needsAttention = st === "review"
              || bStatus === "SUSPENDED"
              || bStatus === "FAILED"
              || recordOf(s.order)?.state === "failed"
              || stageOf(s.order)?.stage === "failed"
            const hasIntake = inputsForStep(s.order).length > 0
            return isHuman || needsAttention || hasIntake
          })
          .map((s) => {
            const info = stepInfo(s.order)
            const bStatus = String(boardStepFor(s.order)?.status || "").toUpperCase()
            const st = bStatus === "SUSPENDED" ? "review" : bStatus === "DONE" ? "done" : stateOf(s.order)
            return {
              key: `root:${s.order}`,
              source: "root" as const,
              step: s,
              state: st,
              label: s.title,
              meta: `Step ${s.order} of ${steps.length}`,
              description: info?.description || "",
              needsInputNow: st === "review" || formOpen,
            }
          })

        const nestedHumanItems: HumanDeckItem[] = []
        for (const child of children) {
          const childTitle = child.title || `Nested Way (${child.coord ? `Step ${child.coord}` : child.run_id.slice(0, 8)})`
          const lineageText = Array.isArray(child.lineage) && child.lineage.length > 0
            ? `${child.lineage.join(" → ")} · ${childTitle}`
            : child.coord
              ? `Step ${child.coord} → ${childTitle}`
              : childTitle
          for (const cs of child.steps || []) {
            const cb = cs.callback_id || null
            const cbIsHuman = Boolean(cb && !cb.startsWith("tool:") && !cb.startsWith("cred:"))
            const csStatus = String(cs.status || "pending").toLowerCase()
            const isHuman = Boolean(cs.is_human || cs.kind === "human" || (csStatus === "suspended" && cbIsHuman))
            if (!isHuman) continue
            const mappedState = csStatus === "suspended"
              ? "review"
              : csStatus === "done" || csStatus === "verified"
                ? "done"
                : csStatus === "running"
                  ? "running"
                  : csStatus === "failed"
                    ? "failed"
                    : "waiting"
            nestedHumanItems.push({
              key: `nested:${child.run_id}:${cs.coord}`,
              source: "nested",
              child,
              childStep: cs,
              state: mappedState,
              label: cs.label || `Step ${cs.coord}`,
              meta: `${lineageText} · Step ${cs.coord}`,
              description: cs.description || "",
              needsInputNow: mappedState === "review",
            })
          }
        }

        const humanDeck: HumanDeckItem[] = [...rootHumanItems, ...nestedHumanItems]
        const firstWaitingIdx = humanDeck.findIndex((it) => it.state === "review")
        const safeHumanIdx = humanDeck.length === 0
          ? 0
          : !humanDriven && firstWaitingIdx >= 0
            ? firstWaitingIdx
            : Math.min(humanIdx, humanDeck.length - 1)
        const current = humanDeck[safeHumanIdx]
        const goHuman = (next: number) => {
          setHumanDriven(true)
          setHumanIdx(Math.max(0, Math.min(humanDeck.length - 1, next)))
        }

        if (humanDeck.length === 0) {
          return (
            <div key="human-pane" className="dg-way-pane is-active" data-pane="human" aria-label="Your steps">
              <article className="wr-page">
                <h2>No input needed</h2>
                <p className="dg-way-note">
                  This Way runs automatically — no human input steps are required.
                </p>
                {formOpen && (
                  <div className="wr-ask-row">
                    <button type="button" className="dg-way-start" disabled={busy} onClick={() => void start()}>
                      {busy ? "Starting…" : "Start Way"}
                    </button>
                  </div>
                )}
              </article>
            </div>
          )
        }

        const renderCurrentPage = () => {
          if (!current) return null
          if (current.source === "nested") {
            const { child, childStep, state: st, meta, label, description } = current
            const statusText = st === "review" ? "Needs input" : st === "done" ? "Done" : st === "running" ? "Running" : st === "failed" ? "Failed" : "Upcoming"
            return (
              <article key={current.key} className="wr-page" data-state={st} aria-label={label}>
                <div className="dg-way-slide-top">
                  <span className="wr-meta">{meta}</span>
                  <span className="dg-way-kind" data-tone={st === "review" ? "review" : st === "done" ? "done" : undefined}>
                    {statusText}
                  </span>
                </div>
                <h2>{label}</h2>
                {description && <p className="dg-way-ask-text">{description}</p>}
                {childStep.error && <p className="dg-way-err" role="alert">{childStep.error}</p>}
                {st === "review" && childStep.callback_id ? (
                  <section className="dg-way-pause wr-ask" aria-label="Answer nested step">
                    <form
                      className="dg-way-pause-form"
                      onSubmit={(e) => {
                        e.preventDefault()
                        void resumeNestedHumanStep(child.run_id, childStep.coord, childStep.callback_id!, nestedNote)
                      }}
                    >
                      <label htmlFor={`dg-nested-note-${child.run_id}-${childStep.coord}`}>
                        Your input for this nested Way step
                      </label>
                      <textarea
                        id={`dg-nested-note-${child.run_id}-${childStep.coord}`}
                        className="dg-way-answer"
                        rows={3}
                        value={nestedNote}
                        onChange={(e) => setNestedNote(e.target.value)}
                        placeholder="Write your answer or confirmation to continue this nested procedure…"
                        disabled={busy}
                      />
                      <div className="wr-ask-row">
                        <button type="submit" className="dg-way-start" disabled={busy}>
                          {busy ? "Continuing…" : "Continue"}
                        </button>
                      </div>
                    </form>
                  </section>
                ) : st === "done" ? (
                  <p className="dg-way-note">Completed in nested Way.</p>
                ) : (
                  <p className="dg-way-note">This nested step will ask for your input once earlier steps finish.</p>
                )}
              </article>
            )
          }

          const s = current.step
          const info = stepInfo(s.order)
          const st = current.state
          const mine = inputsForStep(s.order)
          const startedWith = view?.resume?.steps?.find((r) => r.order === s.order)?.given
          const startedEntries = Object.entries(startedWith || {})
          const gave = Object.entries(info?.supplied || {})
          const isFirstIntake = formOpen && safeHumanIdx === 0
          const statusText = st === "review" ? "Needs input" : st === "done" ? "Done" : st === "running" ? "Running" : formOpen ? "Start here" : "Upcoming"
          const waitingForThis = paused && activeWaiting?.order === s.order ? activeWaiting : undefined

          return (
            <article key={current.key} className="wr-page" data-state={st} aria-label={s.title}>
              <div className="dg-way-slide-top">
                <span className="wr-meta">{current.meta}</span>
                <span className="dg-way-kind" data-tone={st === "review" ? "review" : st === "done" ? "done" : undefined}>
                  {statusText}
                </span>
              </div>
              <h2>{s.title}</h2>
              {current.description && <p className="dg-way-ask-text">{current.description}</p>}
              {(formOpen || st === "review") && mine.length > 0 && inputRows(mine)}
              {isFirstIntake && (
                <div className="wr-ask-row">
                  <button type="button" className="dg-way-start" disabled={busy} onClick={() => void start()}>
                    {busy ? "Starting…" : mine.length > 0 ? "Start with these answers" : "Start Way"}
                  </button>
                </div>
              )}
              {st === "review" && (
                <section className="dg-way-pause wr-ask" aria-label="Continue this step">
                  {hasFields(waitingForThis?.form_schema as FormSchema) ? (
                    <HumanForm
                      key={`human-${roomId}:${s.order}`}
                      schema={waitingForThis!.form_schema as FormSchema}
                      busy={busy}
                      error={error}
                      submitLabel={waitingForThis?.kind === "question" ? "Answer and continue" : "Continue"}
                      onSubmit={(payload, extra) => {
                        const said = summarize(payload, waitingForThis!.form_schema as FormSchema)
                        void resume(extra ? `${said}\n\n${extra}` : said, payload as Record<string, unknown>)
                      }}
                    />
                  ) : (
                    <form
                      className="dg-way-pause-form"
                      onSubmit={(e) => {
                        e.preventDefault()
                        const stepAns: Record<string, unknown> = {}
                        for (const d of mine) {
                          const k = `${s.order}.${d.key}`
                          if (d.kind === "file") {
                            const f = pickedFiles[k]
                            stepAns[d.key] = f ? f.name : ""
                          } else {
                            stepAns[d.key] = (values[k] || "").trim()
                          }
                        }
                        const summary = mine.length > 0
                          ? Object.entries(stepAns).filter(([, v]) => String(v || "").trim()).map(([k, v]) => `${k}: ${v}`).join("\n")
                          : note.trim()
                        void resume(summary, mine.length > 0 ? stepAns : undefined)
                      }}
                    >
                      {mine.length === 0 && (
                        <textarea
                          className="dg-way-answer"
                          rows={3}
                          value={note}
                          onChange={(e) => setNote(e.target.value)}
                          placeholder="Write your reply or confirmation to continue this step…"
                          disabled={busy}
                        />
                      )}
                      <div className="wr-ask-row">
                        <button type="submit" className="dg-way-start" disabled={busy}>
                          {busy ? "Continuing…" : "Continue"}
                        </button>
                      </div>
                    </form>
                  )}
                </section>
              )}
              {!formOpen && st !== "review" && (startedEntries.length > 0 || gave.length > 0) && (
                <dl className="dg-way-given">
                  {(startedEntries.length > 0 ? startedEntries : gave).map(([k, v]) => (
                    <div key={k}>
                      <dt>{k}</dt>
                      <dd>{typeof v === "string" ? v : (v as { name?: string })?.name || shownAnswer(v as string)}</dd>
                    </div>
                  ))}
                </dl>
              )}
            </article>
          )
        }

        return (
          <div key="human-pane" className="dg-way-pane is-active" data-pane="human" aria-label="Your steps">
            <div className="wr-body">
              <nav className="wr-rail" aria-label="Your steps">
                <ol>
                  {humanDeck.map((item, hi) => (
                    <li key={item.key} style={{ "--i": hi } as CSSProperties}>
                      <div className="wr-item-row">
                        <button
                          type="button"
                          className="wr-item"
                          aria-current={hi === safeHumanIdx ? "step" : undefined}
                          data-state={item.state}
                          onClick={() => goHuman(hi)}
                          title={item.meta}
                        >
                          <span className="wr-mark" aria-hidden="true">
                            {item.state === "done" ? "✓" : item.source === "nested" ? "↳" : item.step.order}
                          </span>
                          <span className="wr-label">
                            {item.source === "nested" ? `${item.child.title || "Nested"}: ${item.label}` : item.label}
                          </span>
                          {item.state === "review" && <span className="wr-flag">you</span>}
                        </button>
                      </div>
                    </li>
                  ))}
                </ol>
              </nav>
              <div className="wr-pane">
                <div className="wr-scroll">
                  {renderCurrentPage()}
                  <div className="wr-pager">
                    <button type="button" className="dg-way-swap" onClick={() => goHuman(safeHumanIdx - 1)} disabled={safeHumanIdx === 0}>
                      ← Previous
                    </button>
                    <button type="button" className="dg-way-swap" onClick={() => goHuman(safeHumanIdx + 1)} disabled={safeHumanIdx === humanDeck.length - 1}>
                      Next →
                    </button>
                  </div>
                </div>
              </div>
            </div>
          </div>
        )
      })()}
      {pane === "guided" && (<div key="guided-pane" className="dg-way-pane is-active" data-pane="guided">
      {/* No headline, no progress line and no way back to the chat (owner, 2026-11-30: "2 of 55 steps done · finished
          and open the chat in this room, remove those"). The room's own header names it and the step strip already
          shows which step is current, so the line repeated what was on screen; chatting in a Way's room is reachable
          from the room's own menu, not from here. What is left is the one thing neither of those says: that the run is
          waiting on you. */}
      {running && view?.status_note && (
        <header className="dg-way-head">
          <p className="dg-way-note dg-way-status-note" role="status">
            {view.status_note === "waiting_tool_job" ? "Waiting for the external tool render…"
              : view.status_note === "waiting_child" ? "Running nested Way steps…"
                : view.status_note}
          </p>
        </header>
      )}      {/* Only render the zero-step fallback once BOTH the run snapshot (`view`) AND `/steps/cost` (`stepsLoaded`)
          have settled, so "Anything else you want to add?" never flashes before the Guided deck opens on reload. */}
      {view !== null && stepsLoaded && formOpen && steps.length === 0 && (
        <section className="dg-way-block" aria-label="What this Way needs">
          <h3>Anything else you want to add?</h3>
          <textarea
            className="dg-way-task"
            value={taskText}
            onChange={(e) => setTaskText(e.target.value)}
            rows={3}
            maxLength={4000}
            placeholder="Your goal, the details that matter, anything it should know. Optional."
          />
          <Attach id="dg-way-start-files" files={startFiles} onChange={setStartFiles} />
          {view?.inputs?.length ? inputRows(view.inputs) : null}
        </section>
      )}
      {pages.length > 0 && (() => {
        const page = pages[idx]
        const waitingOrder = paused ? activeWaiting?.order : undefined
        const onWaitingStep = page?.step && waitingOrder === page.step.order
        const fileItem = (f: FileOut, where: string) => {
          const full = files.find((x) => x.name === f.name) || f
          const author = full.author || (full.sha256 ? fileAuthors[full.sha256] : undefined)
            || (f.sha256 ? fileAuthors[f.sha256] : undefined)
          const withAuthor = author ? { ...full, author } : full
          const k = `${where}:${f.name}`
          return (
            <li key={k}>
              <div className="dg-way-filerow">
                <span className="dg-way-fname">{f.name}</span>
                {author && (
                  <span className="dg-way-fauthor" title="Who made this file">
                    Made by @{author.username || author.name || author.display_name || "a member"}
                  </span>
                )}
                <span className="dg-way-fsize">{kb(f.size_bytes)}</span>
                {full.url && (
                  <span className="dg-way-facts">
                    {/* One way to read a file: the right-hand canvas (RunFilePanel). No inline "View" beside it. */}
                    {onOpenFile && <button type="button" onClick={() => onOpenFile(withAuthor)} title="Open in the canvas" aria-label={`Open ${f.name} in the canvas`}>Open</button>}
                    <button type="button" onClick={() => void downloadOne(full)}>Download</button>
                  </span>
                )}
              </div>
            </li>
          )
        }
        // The answer box sits inside the step that asked (owner, 2026-12-04), not under the steps.
        const waiting = paused ? activeWaiting : undefined
        // What the step proposes, for the red/green view. A review step has not produced anything yet: the
        // document under review is the latest output BEFORE it (step 1 produced, step 2 is the person reading it),
        // or the step's own output when the run is re-reviewing something it already made.
        const proposed = waiting
          ? (outputs.find((o) => o.order === waiting.order)?.output
            ?? [...outputs].filter((o) => (o.order ?? 0) < (waiting.order ?? 0))
              .sort((a, b) => (a.order ?? 0) - (b.order ?? 0)).at(-1)?.output
            ?? "")
          : ""
        const changes = waiting && pauseMode === "edit" ? diffLines(proposed, note) : []
        const waitingDeclInputs: InputDef[] =
          Array.isArray(waiting?.inputs) && waiting.inputs.length > 0
            ? waiting.inputs
            : waiting?.order
              ? inputsForStep(waiting.order)
              : []
        const hasStructuredWaitingForm = hasFields(waiting?.form_schema as FormSchema) || waitingDeclInputs.length > 0
        const pauseCard = waiting && !view?.needs_credential ? (
          <section className="dg-way-pause wr-ask" data-kind={waiting.kind || undefined}
            data-mode={waiting.kind === "question" ? undefined : pauseMode} aria-label="Continue this step">
            {waiting.kind === "question" ? (
              <>
                <h2>Step {waiting.order} needs to know</h2>
                <p className="dg-way-pause-title">{waiting.description}</p>
              </>
            ) : (
              <>
                {/* Accept / Edit inline / Redo with note (§3.8 #2). Only meaningful when reviewing a prior AI draft
                    (`proposed`) on a free-form checkpoint; when this step declares its own structured inputs (e.g.
                    Step 6 `focus_angles` / `exclusions`), show those exact inputs instead of the generic triad. */}
                {proposed.trim().length > 0 && !hasStructuredWaitingForm && (
                  <div className="dg-way-triad" role="group" aria-label="What to do with this step"
                    ref={slideTriad}>
                    <button type="button" className="dg-way-triad-btn"
                      data-on={pauseMode === "accept" ? "true" : undefined}
                      onClick={() => setPauseMode("accept")}>Accept</button>
                    <button type="button" className="dg-way-triad-btn"
                      data-on={pauseMode === "edit" ? "true" : undefined}
                      onClick={() => { setPauseMode("edit"); if (proposed) setNote(proposed) }}>Edit inline</button>
                    <button type="button" className="dg-way-triad-btn"
                      data-on={pauseMode === "redo" ? "true" : undefined}
                      onClick={() => { setPauseMode("redo"); setNote("") }}>Redo step with note</button>
                  </div>
                )}
              </>
            )}
            {hasFields(waiting.form_schema as FormSchema) ? (
              <HumanForm
                key={`${roomId}:${waiting.order ?? "?"}`}
                schema={waiting.form_schema as FormSchema}
                busy={busy}
                error={error}
                submitLabel={waiting.kind === "question" ? "Answer and continue" : "Continue"}
                onSubmit={(payload, extra) => {
                  const said = summarize(payload, waiting.form_schema as FormSchema)
                  void resume(extra ? `${said}\n\n${extra}` : said, payload as Record<string, unknown>)
                }}
              />
            ) : waitingDeclInputs.length > 0 && waiting.kind !== "question" ? (
              <form className="dg-way-pause-form" onSubmit={(e) => {
                e.preventDefault()
                const stepAns: Record<string, unknown> = {}
                for (const d of waitingDeclInputs) {
                  const k = `${waiting.order}.${d.key}`
                  const required = d.required !== false
                  if (d.kind === "file") {
                    const f = pickedFiles[k]
                    // An optional file left unpicked is absent from the answer (S10 §3.9), not `""`.
                    if (f) stepAns[d.key] = f.name
                    else if (required) stepAns[d.key] = ""
                  } else {
                    const typed = (values[k] || "").trim()
                    if (typed || required) stepAns[d.key] = typed
                  }
                }
                const summary = Object.entries(stepAns)
                  .filter(([, v]) => String(v || "").trim())
                  .map(([k, v]) => `${k}: ${v}`)
                  .join("\n")
                void resume(summary, stepAns)
              }}>
                {inputRows(waitingDeclInputs)}
                <div className="wr-ask-row">
                  <button type="submit" className="dg-way-start" disabled={busy}>
                    {busy ? "Continuing…" : "Continue"}
                  </button>
                </div>
              </form>
            ) : (
            <form className="dg-way-pause-form" onSubmit={(e) => {
              e.preventDefault()
              const redo = pauseMode === "redo" && waiting.kind !== "question" && note.trim()
              void resume(redo ? `Redo this step: ${note.trim()}` : undefined)
            }}>
              {pauseMode === "edit" && waiting.kind !== "question" && changes.length > 0 && (
                <div className="dg-way-diff" aria-label="The proposed text and your edit">
                  <p className="dg-way-diff-badge">AI proposed<span aria-hidden="true"> · </span>your version</p>
                  <ol>
                    {changes.map((line, n) => (
                      <li key={n} data-kind={line.kind}>{line.text || " "}</li>
                    ))}
                  </ol>
                </div>
              )}
              <label htmlFor="dg-way-note">
                {waiting.kind === "question" ? "Your answer"
                  : pauseMode === "edit" ? "Your version"
                    : pauseMode === "redo" ? "What should change"
                      : "What you did or found"}
              </label>
              <textarea id="dg-way-note" value={note} onChange={(e) => setNote(e.target.value)} rows={3}
                placeholder={waiting.kind === "question" ? "Answer in your own words"
                  : pauseMode === "edit" ? "Edit the text above"
                    : pauseMode === "redo" ? "Tell the step what to do differently"
                      : "A line or two is enough"} />
              <div className="wr-ask-row">
                <Attach id="dg-way-answer-files" files={answerFiles} onChange={setAnswerFiles} />
                <button type="submit" className="dg-way-start" disabled={busy}>
                  {busy ? "Continuing…"
                    : waiting.kind === "question" ? "Answer and continue"
                      : pauseMode === "edit" ? "Send this version"
                        : pauseMode === "redo" ? "Redo with this note" : "Continue"}
                </button>
              </div>
            </form>
            )}
          </section>
        ) : null
        const body = (() => {
          if (activeSubStep) {
            const cached = childRunsCache[activeSubStep.childRunId]
            const childOutputs = cached?.outputs || []
            const coordNum = activeSubStep.coord ? Number(activeSubStep.coord) : NaN
            const matched = Number.isFinite(coordNum)
              ? childOutputs.find((o) => Number(o.order) === coordNum)
              : null
            const listToShow = matched ? [matched] : childOutputs
            const liveChild = children.find((c) => c.run_id === activeSubStep.childRunId)
            const liveStep = liveChild?.steps?.find((st) => String(st.coord) === String(activeSubStep.coord || ""))
            const subStatus = (liveStep?.status || liveChild?.status || cached?.status || activeSubStep.status || "pending").toLowerCase()
            const subError = liveStep?.error || liveChild?.last_error || cached?.error || activeSubStep.error
            return (
              <article
                key={`sub-${activeSubStep.childRunId}-${activeSubStep.coord || "all"}`}
                className="wr-page"
                data-dir={dir}
                data-state={subStatus}
                aria-label={`${activeSubStep.childTitle}: ${activeSubStep.label}`}
              >
                <div className="dg-way-slide-top">
                  <span className="wr-meta">
                    Step {activeSubStep.parentOrder} · {activeSubStep.childTitle}
                    {activeSubStep.coord ? ` · Sub-step ${activeSubStep.coord}` : ""}
                  </span>
                  <span className="dg-way-kind">{subStatus.replace(/_/g, " ")}</span>
                  <button
                    type="button"
                    className="dg-way-swap"
                    onClick={() => setActiveSubStep(null)}
                  >
                    ← Back to Step {activeSubStep.parentOrder}
                  </button>
                </div>
                <h2 className="dg-way-slide-title">{activeSubStep.label}</h2>
                {subError && <p className="dg-way-err" role="alert">{subError}</p>}
                {cached?.loading && listToShow.length === 0 && (
                  <p className="dg-way-note" aria-busy="true">Loading sub-step output…</p>
                )}
                {!cached?.loading && listToShow.length === 0 && !subError && (
                  <p className="dg-way-note">
                    {subStatus === "running" || subStatus === "queued"
                      ? "This sub-step is running…"
                      : "No output recorded for this sub-step yet."}
                  </p>
                )}
                {listToShow.map((o) => {
                  const subCanvasDoc = onOpenFile ? extractCanvasDoc(o.output, o.title || activeSubStep.label, o.order) : null
                  const subAnyDoc = subCanvasDoc ?? (onOpenFile ? extractCanvasDoc(o.output, o.title || activeSubStep.label, o.order, { includeMarkdown: true }) : null)
                  return (
                    <div key={`sub-out-${o.order}`}>
                      {listToShow.length > 1 && <p className="wr-meta">Sub-step {o.order}: {o.title}</p>}
                      {subCanvasDoc && onOpenFile ? (
                        <section className="wr-files" aria-label="Rendered sub-step output in canvas">
                          <h3>{canvasDocHeading(subCanvasDoc)}</h3>
                          <ul className="dg-way-files">{fileItem(subCanvasDoc, `sub-${activeSubStep.childRunId}-s${o.order}`)}</ul>
                        </section>
                      ) : o.output ? (
                        <>
                          {subAnyDoc && onOpenFile ? (
                            <section className="wr-files" aria-label="Open sub-step output in canvas">
                              <h3>{canvasDocHeading(subAnyDoc)}</h3>
                              <ul className="dg-way-files">{fileItem(subAnyDoc, `sub-md-${activeSubStep.childRunId}-s${o.order}`)}</ul>
                            </section>
                          ) : (
                            <div className="dg-way-slide-out"><Markdown text={o.output} /></div>
                          )}
                        </>
                      ) : null}
                      {(o.files?.length ?? 0) > 0 && (
                        <section className="wr-files">
                          <h3>Files from this sub-step</h3>
                          <ul className="dg-way-files">{o.files!.map((f) => fileItem(f, `subf-${activeSubStep.childRunId}-s${o.order}`))}</ul>
                        </section>
                      )}
                    </div>
                  )
                })}
                {(cached?.files?.length ?? 0) > 0 && (
                  <section className="wr-files">
                    <h3>Sub-Way files</h3>
                    <ul className="dg-way-files">{cached!.files.map((f) => fileItem(f, `suball-${activeSubStep.childRunId}`))}</ul>
                  </section>
                )}
              </article>
            )
          }
          if (!page) return null
          if (page.kind === "results") return (
            <article key="results" className="wr-page" data-dir={dir} aria-label="What this run produced">
              <div className="dg-way-slide-top">
                <span className="dg-way-kind">{view?.state === "done" ? "results" : "so far"}</span>
                {sandbox?.state === "unavailable" && <span className="dg-way-slide-count">ran without a sandbox</span>}
              </div>
              <h2 className="dg-way-slide-title">
                {view?.state === "done" ? "What this run produced" : view?.state === "failed" ? "What it produced before it stopped" : "What it has produced so far"}
              </h2>
              {files.length > 0 ? (
                <section className="wr-files">
                  <div className="wr-files-head">
                    <h3>Files ({files.length})</h3>
                    {files.length > 1 && (
                      <button type="button" className="dg-way-all" disabled={busy} onClick={() => void downloadZip()}>Download all</button>
                    )}
                  </div>
                  <ul className="dg-way-files">{files.map((f) => fileItem(f, "results"))}</ul>
                </section>
              ) : (
                <p className="dg-way-note">No files yet. Each step&apos;s own text is on its page.</p>
              )}
              {answers.length > 0 && (
                <section className="dg-way-used">
                  <h3>Your answers</h3>
                  <dl className="dg-way-given">
                    {answers.map((a) => (<div key={a.order}><dt>{a.title}<span className="dg-way-stepof">step {a.order}</span></dt><dd>{a.output}</dd></div>))}
                  </dl>
                </section>
              )}
              {refused.length > 0 && (
                <section className="dg-way-used">
                  <h3>Not kept</h3>
                  <ul className="dg-way-refused">
                    {refused.map((r) => (<li key={r.name}><span className="dg-way-fname">{r.name}</span><span className="dg-way-fsize">{r.why}</span></li>))}
                  </ul>
                </section>
              )}
            </article>
          )
          const s = page.step!
          const i = steps.findIndex((x) => x.order === s.order)
          const wrote = outputs.find((o) => o.order === s.order)
          const info = stepInfo(s.order)
          const reads = (info?.imports || []).filter(Boolean)
          const gave = Object.entries(info?.supplied || {})
          const asks = s.is_human || info?.kind === "human"
          const st = stateOf(s.order)
          const question = asks && st !== "review" ? (info?.description || "") : ""
          // The row that carries the run-wide box (the first step, or the first step that declares an input) also
          // carries the person's name for what the run is doing, read through `runInput`. It is not a declared input,
          // so it is kept out of the write rows and asked once, under its own heading.
          const mine = inputsForStep(s.order)
          // Human steps render their editable inputs inside "What this step asks you"; automated steps render ALL of
          // their editable inputs inside "What this step needs". Editable inputs only appear while `formOpen` is true
          // (before start or on "Run again"); once the run is underway, the frozen "What this step was given" block
          // is the single read-only display so inputs never appear three times on the same slide.
          const readRows = formOpen && asks ? mine : []
          const writeRows = formOpen && !asks ? mine : []
          const startedWith = view?.resume?.steps?.find((r) => r.order === s.order)?.given
          const startedEntries = Object.entries(startedWith || {})
          const hasStepGiven = !formOpen && (startedEntries.length > 0 || gave.length > 0)
          const runInputDuplicate = hasStepGiven && [
            ...startedEntries.map(([, v]) => (typeof v === "string" ? v : v?.name || "")),
            ...gave.map(([, v]) => shownAnswer(v)),
          ].some((v) => v.trim() === runInput.trim())
          return (
            <article key={`s${s.order}`} className="wr-page" data-dir={dir} data-state={st} aria-label={`Step ${i + 1} of ${total}: ${s.title}`}>
              <div className="dg-way-slide-top">
                <span className="wr-meta">Step {i + 1} of {total}</span>
                {s.is_human && <span className="dg-way-kind">you</span>}
                {st === "running" && <span className="dg-way-kind">running</span>}
              </div>
              <h2 className="dg-way-slide-title">{s.title}</h2>
              {formOpen && i > 0 && (() => {
                const readyToStart = !view?.inputs?.length || intakeComplete(view.inputs, values)
                return (
                  <div className="dg-way-step-first" role="note">
                    <span>
                      {readyToStart
                        ? "Required inputs are filled — you can start this Way now."
                        : "Complete the required inputs in Step 1 first to start this Way."}
                    </span>
                    {!readyToStart && (
                      <button type="button" className="dg-way-swap" onClick={() => go(0)}>
                        ← Go to Step 1
                      </button>
                    )}
                  </div>
                )
              })()}
              {/* The page reads in the order a person thinks (owner, 2026-12-09): what the procedure asks of you
                  first, then the chance to add anything else, then what the step actually runs, then how the run
                  fits together. "What do you want it to do?" came first and read as "describe a task" — but the
                  procedure already knows the task; the box is only for what it does not ask. */}
              {asks && (question || readRows.length > 0 || (!formOpen && gave.length > 0 && startedEntries.length === 0)) && (
                <section className="dg-way-used dg-way-asked" aria-label="What this step asks you">
                  {question && (
                    <>
                      <h3>This step asks you</h3>
                      <p className="dg-way-ask-text">{question}</p>
                    </>
                  )}
                  {readRows.length > 0 && inputRows(readRows)}
                  {/* What was given, shown once: here for this step's own answers, and left to the step's "What this
                      step was given" block when the run holds it in `resume` (that block reads the frozen value,
                      which survives a reload; this one is drawn from what was supplied). */}
                  {!formOpen && st !== "review" && gave.length > 0 && startedEntries.length === 0 && (
                    <dl className="dg-way-given">
                      {gave.map(([k, v]) => (<div key={k}><dt>{info?.inputs?.find((d) => d.key === k)?.label || k}</dt><dd>{shownAnswer(v)}</dd></div>))}
                    </dl>
                  )}
                </section>
              )}
              {/* Editable inputs only while `formOpen` is true (before start or on "Run again"). */}
              {formOpen && (s.order === formStep || writeRows.length > 0) && (
                <section className="dg-way-block" aria-label="What this step needs">
                  {writeRows.length > 0 && (
                    <>
                      <h3>{writeRows.some((i) => i.required) ? "Tell it what to work on" : "What you give it"}</h3>
                      {inputRows(writeRows)}
                    </>
                  )}
                  {s.order === formStep && (
                    <>
                      <h3>Anything else you want to add?</h3>
                      <textarea
                        className="dg-way-task"
                        value={taskText}
                        onChange={(e) => setTaskText(e.target.value)}
                        rows={3}
                        maxLength={4000}
                        placeholder="Optional. A detail, a constraint, something the steps cannot see — it is given to every step that has not run yet."
                      />
                      <Attach id="dg-way-start-files" files={startFiles} onChange={setStartFiles} />
                    </>
                  )}
                </section>
              )}
              {!formOpen && s.order === steps[0]?.order && runInput.trim() && !runInputIsPerStep && !runInputDuplicate && (
                <section className="dg-way-used" aria-label="What this run was given">
                  <h3>What this run was given</h3>
                  <div className="dg-way-slide-out"><Markdown text={runInput} /></div>
                </section>
              )}
              {s.order === steps[0]?.order && shownAdditions.length > 0 && (
                <section className="dg-way-used">
                  <h3>Given along the way</h3>
                  <ul className="dg-way-additions">
                    {shownAdditions.map((a, ai) => (
                      <li key={`${a.at || ai}-${ai}`}>
                        <span className="wr-meta">
                          {a.kind === "attachment" ? "At the start" : a.kind === "answer" ? `Answer · step ${a.order}`
                            : a.kind === "given" ? `Given with step ${a.order}` : "Added"}
                        </span>
                        {a.question && <span className="dg-way-note">Asked: {a.question}</span>}
                        {a.text && <span className="dg-way-addition-text">{a.text}</span>}
                        {(a.files || []).map((f) => <span key={f.name} className="dg-way-fname">{f.name}</span>)}
                      </li>
                    ))}
                  </ul>
                </section>
              )}
              {stepLabel(s.order) && (
                <p className="wr-meta dg-way-stepstate" data-state={stageOf(s.order)?.stage ?? recordOf(s.order)?.state}>
                  This step {stepLabel(s.order)}
                  {recordOf(s.order)?.attempt && (recordOf(s.order)!.attempt ?? 1) > 1
                    ? ` · attempt ${recordOf(s.order)!.attempt}` : ""}
                </p>
              )}
              {!formOpen && (recordOf(s.order)?.state === "failed" || stageOf(s.order)?.stage === "failed") && (() => {
                const rawErr = (recordOf(s.order)?.error || view?.run?.error || "").trim()
                const isToolStep = Boolean(s.locator?.value && s.locator.value.startsWith("tool:"))
                const isModelStep = !asks && !isToolStep
                const parsedErr = (() => {
                  if (!rawErr) return { what: `Step ${s.order} did not complete`, why: "", hint: "" }
                  const low = rawErr.toLowerCase()
                  if (low.includes("tool_unregistered")) {
                    return {
                      what: `Step ${s.order} could not call its tool`,
                      why: "The tool handle was not recognized as a registered catalog tool.",
                      hint: "Use a verified handle like keenable/search_web_pages or paste a live https:// MCP URL in Studio.",
                    }
                  }
                  if (low.includes("tool_definition_changed")) {
                    return {
                      what: `Step ${s.order} paused because the tool schema changed`,
                      why: "The remote MCP server updated its tool manifest since it was pinned.",
                      hint: "Re-verify the tool in Studio -> Models, tools, & MCP, or continue the run to re-pin official tools.",
                    }
                  }
                  if (low.includes("tool_credential_missing") || low.includes("tool_credential_rejected")) {
                    return {
                      what: `Step ${s.order} needs a tool credential`,
                      why: "The remote tool requires an API key or OAuth connection.",
                      hint: "Connect the tool in Studio or paste your API key when prompted.",
                    }
                  }
                  if (low.includes("timeout") || low.includes("timed out")) {
                    return {
                      what: `Step ${s.order} timed out`,
                      why: "The remote model, tool, or sandbox did not respond in time.",
                      hint: "Retry this step, or switch to a faster model below.",
                    }
                  }
                  if (low.includes("tool_unreachable") || low.includes("502") || low.includes("500")) {
                    return {
                      what: `Step ${s.order} hit an upstream service error`,
                      why: "The external tool or sandbox returned a temporary server error.",
                      hint: "Retry this step — earlier completed steps are preserved.",
                    }
                  }
                  const clean = rawErr
                    .replace(/^protocol:\s*/i, "")
                    .replace(/tool:(?:\/\/)?[0-9a-f-]{36}\//gi, "")
                    .slice(0, 260)
                  return {
                    what: `Step ${s.order} failed`,
                    why: clean,
                    hint: isModelStep ? "Try another model below or retry this step." : "Check the step inputs and retry.",
                  }
                })()
                const chosen = retryModelByStep[s.order]
                  || availableModels.find((m) => m !== s.model)
                  || availableModels[0]
                  || "glm-5.3-flash"
                return (
                  <section className="wr-step-error" role="alert" aria-label={`Step ${s.order} error`}>
                    <p className="wr-step-error-title">{parsedErr.what}</p>
                    {parsedErr.why && <p className="wr-step-error-msg">{parsedErr.why}</p>}
                    {parsedErr.hint && <p className="wr-meta" style={{ marginTop: 4 }}>{parsedErr.hint}</p>}
                    {rawErr && rawErr !== parsedErr.why && (
                      <details style={{ marginTop: 6 }}>
                        <summary className="wr-meta" style={{ cursor: "pointer" }}>Technical details</summary>
                        <pre className="wr-step-error-msg" style={{ whiteSpace: "pre-wrap", fontSize: 12, marginTop: 4 }}>{rawErr}</pre>
                      </details>
                    )}
                    {isModelStep && (
                      <div className="wr-step-retry-model">
                        <label htmlFor={`wr-model-${s.order}`} className="wr-meta">
                          Try another model for this step
                        </label>
                        <div className="wr-step-retry-row">
                          <select
                            id={`wr-model-${s.order}`}
                            className="wr-model-pick"
                            value={chosen}
                            disabled={busy}
                            onChange={(e) => setRetryModelByStep((prev) => ({ ...prev, [s.order]: e.target.value }))}
                          >
                            {availableModels.map((m) => (
                              <option key={m} value={m}>{m}</option>
                            ))}
                          </select>
                          <button
                            type="button"
                            className="dg-way-start"
                            disabled={busy || !chosen}
                            onClick={() => void retryStepWithModel(s.order, chosen)}
                          >
                            {busy ? "Starting…" : "Run with this model"}
                          </button>
                        </div>
                      </div>
                    )}
                  </section>
                )
              })()}
              {/* What this step was STARTED with, shown once cleanly when the run is underway or finished
                  (hidden while this step itself is actively paused waiting on the user, so it doesn't clutter above Waiting on you). */}
              {!formOpen && st !== "review" && startedEntries.length > 0 && (
                <section className="dg-way-used" aria-label={`What step ${s.order} was given`}>
                  <h3>What this step was given</h3>
                  <dl className="dg-way-given">
                    {startedEntries.map(([key, value]) => (
                      <div key={key}>
                        <dt>{key}</dt>
                        <dd>{typeof value === "string" ? value : value?.name || "file"}</dd>
                      </div>
                    ))}
                  </dl>
                </section>
              )}
              {/* The fields this run is holding fixed (S02 §3.6). A pin is the person's decision, and it belongs on the
                  step's own page — this is where they read what the step used. Unpin hands the field back to the run. */}
              {(() => {
                const pinned = Object.entries(board?.fields || {}).filter(([, f]) => f.pinned)
                return pinned.length > 0 ? (
                  <section className="dg-way-used" aria-label="Pinned values">
                    <h3>Pinned values</h3>
                    <dl className="dg-way-given">
                      {pinned.map(([key, f]) => (
                        <div key={key}>
                          <dt>{f.label || key}</dt>
                          <dd>
                            <span>{renderValue(f.value)}</span>
                            <button type="button" className="dg-way-swap" disabled={busy}
                              title="Unpin: let the run write this field again"
                              onClick={() => void setField(key, null, false)}>Unpin</button>
                          </dd>
                        </div>
                      ))}
                    </dl>
                  </section>
                ) : null
              })()}
              {st === "review" && pauseCard}
              {!formOpen && (() => {
                // On an auto-completed human intake step, the kernel echoes the buyer's supplied inputs back as
                // `wrote.output`. If those exact values are already shown above (`gave` / `startedEntries`), don't
                // repeat them a second time under "Your answer".
                const shownGivenValues = new Set(
                  [
                    ...(startedEntries.length === 0 ? gave.map(([, v]) => shownAnswer(v).trim()) : []),
                    ...startedEntries.map(([, v]) => (typeof v === "string" ? v : v?.name || "").trim()),
                  ].filter(Boolean),
                )
                const outTrim = (wrote?.output || "").trim()
                const outLines = outTrim ? outTrim.split(/\n+/).map((l) => l.trim()).filter(Boolean) : []
                const echoedIntake = asks && outLines.length > 0 && shownGivenValues.size > 0
                  && outLines.every((l) => shownGivenValues.has(l))
                if (echoedIntake) return null
                const canvasDoc = onOpenFile && !asks ? extractCanvasDoc(wrote?.output, s.title, s.order) : null
                const anyCanvasDoc = canvasDoc ?? (onOpenFile && !asks ? extractCanvasDoc(wrote?.output, s.title, s.order, { includeMarkdown: true }) : null)
                const primaryCanvasDoc = canvasDoc ?? anyCanvasDoc
                if (primaryCanvasDoc && onOpenFile) {
                  const openKey = `${view?.run?.run_id || roomId}:${s.order}:${primaryCanvasDoc.name}`
                  if (!autoOpenedCanvasRef.current.has(openKey)) {
                    autoOpenedCanvasRef.current.add(openKey)
                    queueMicrotask(() => onOpenFile(primaryCanvasDoc))
                  }
                }
                return (
                  <>
                    {asks && wrote?.output && !(info?.inputs?.length ?? 0) && <p className="wr-meta">Your answer</p>}
                    {(wrote?.files?.length ?? 0) > 0
                      ? null
                      : primaryCanvasDoc && onOpenFile
                      ? <section className="wr-files" aria-label="Rendered output in canvas">
                          <h3>{canvasDocHeading(primaryCanvasDoc)}</h3>
                          <ul className="dg-way-files">{fileItem(primaryCanvasDoc, `inline-s${s.order}`)}</ul>
                        </section>
                      : wrote?.output
                        ? <div className="dg-way-slide-out"><Markdown text={wrote.output} /></div>
                        : st === "running"
                          ? <p className="dg-way-sub" data-live="on">Running</p>
                          : outputsError
                            ? <p className="dg-way-note">{`This run's text could not be read: ${outputsError}`}</p>
                            : st === "done" && outputs.length > 0
                              ? <p className="dg-way-note">This step&apos;s text did not load. The run has it — press Run again, or reload the page.</p>
                              : st !== "review" && <p className="dg-way-note">
                                  {running ? "Waiting for earlier steps to finish." : "No output from this step yet."}
                                </p>}
                  </>
                )
              })()}
              {(wrote?.files?.length ?? 0) > 0 && (
                <section className="wr-files">
                  <h3>Files from this step</h3>
                  <ul className="dg-way-files">{wrote!.files!.map((f) => fileItem(f, `s${s.order}`))}</ul>
                </section>
              )}
              {(wrote?.files_refused?.length ?? 0) > 0 && (
                <ul className="dg-way-refused">
                  {wrote!.files_refused!.map((r) => (<li key={r.name}><span className="dg-way-fname">{r.name}</span><span className="dg-way-fsize">{r.why}</span></li>))}
                </ul>
              )}
              {/* Last on the page, not first (owner, 2026-12-09): what the camera actually runs is an explanation of
                  the step you have just read, not the thing to read first. Kept for every step — a person
                  reading a run should be able to see the instruction a model was given, the script it fetches, the
                  tool it calls — and the run's own pipeline after it, so a step's page says where it sits. */}
              {(s.prompt || s.locator?.value || s.model) && (
                <section className="dg-way-used dg-way-call" aria-label="What this step runs">
                  <h3>What this step runs</h3>
                  {s.model && <p className="wr-meta">model <code>{s.model}</code></p>}
                  {s.locator?.value && (
                    <p className="wr-meta">
                      {s.locator.type || "locator"}{" "}
                      <code className="dg-way-fname">{s.locator.value}</code>
                    </p>
                  )}
                  {reads.length > 0 && (
                    <p className="dg-way-reads">Read {reads.map((r, ri) => (
                      <span key={r}>{ri ? ", " : ""}<span className="dg-way-fname">{r}</span></span>
                    ))} from earlier steps</p>
                  )}
                  {s.prompt && <pre className="dg-way-prompt">{s.prompt}</pre>}
                </section>
              )}
              {/* The files this step reads from earlier steps, on every step (not only one that runs a prompt). */}
              {reads.length > 0 && !(s.prompt || s.locator?.value || s.model) && (
                <p className="dg-way-reads">Read {reads.map((r, ri) => (
                  <span key={r}>{ri ? ", " : ""}<span className="dg-way-fname">{r}</span></span>
                ))} from earlier steps</p>
              )}
              {/* A finished run is a `done` state, so the server sends no `resume` for it: the stored answers come from
                  the run's own record instead, drawn here unless a block above already showed them (and hidden while
                  the new-run form is open). */}
              {!formOpen && (() => {
                const stored = Object.entries(runInputs)
                  .filter(([k]) => k.startsWith(`${s.order}.`))
                  .map(([k, v]) => [k.slice(String(s.order).length + 1), v] as const)
                // The step's own `supplied` (from the run's record) as well: it is the same fact for a run whose row
                // carries it, and the thing the page must never hide.
                for (const [k, v] of Object.entries(info?.supplied || {})) {
                  if (!stored.some(([sk]) => sk === k)) stored.push([k, v] as const)
                }
                // Deduplicate against EVERY block above that already drew this step's answers:
                // `resume.steps[].given`, `startedEntries`, and `gave` (when `!formOpen`).
                const labelOf = (k: string) => info?.inputs?.find((d) => d.key === k)?.label || k
                const drawn = new Set<string>()
                for (const [k, v] of Object.entries(view?.resume?.steps?.find((r) => r.order === s.order)?.given || {})) {
                  drawn.add(`${k}\u0000${typeof v === "string" ? v : v?.name || ""}`)
                }
                if (!formOpen && startedEntries.length > 0) {
                  for (const [k, v] of startedEntries) {
                    const val = typeof v === "string" ? v : v?.name || ""
                    drawn.add(`${k}\u0000${val}`)
                    drawn.add(`${labelOf(k)}\u0000${val}`)
                  }
                } else if (!formOpen && gave.length > 0) {
                  for (const [k, v] of gave) {
                    const val = shownAnswer(v)
                    drawn.add(`${k}\u0000${val}`)
                    drawn.add(`${labelOf(k)}\u0000${val}`)
                  }
                }
                const left = stored.filter(([k, v]) => {
                  const val = typeof v === "string" ? v : v?.name || ""
                  return !drawn.has(`${k}\u0000${val}`) && !drawn.has(`${labelOf(k)}\u0000${val}`)
                })
                return left.length > 0 ? (
                  <section className="dg-way-used" aria-label={`What step ${s.order} was given`}>
                    <h3>What this step was given</h3>
                    <dl className="dg-way-given">
                      {left.map(([k, v]) => (
                        <div key={k}><dt>{k}</dt><dd>{typeof v === "string" ? v : v?.name || "file"}</dd></div>
                      ))}
                    </dl>
                  </section>
                ) : null
              })()}
            </article>
          )
        })()
        return (
          <>
            {paused && !onWaitingStep && waitingOrder != null && (
              <button type="button" className="wr-banner" onClick={() => { setAt(waitingOrder); setDriven(false) }}>
                <span className="dg-way-kind" data-tone="review">needs you</span>
                Step {waitingOrder} is waiting for your answer. Go to it
              </button>
            )}
            <div className="dg-way-ws-actions" style={{ marginBottom: 8 }}>
              <button
                type="button"
                className="dg-rail-icon-btn"
                aria-expanded={stepsRailOpen}
                aria-label={stepsRailOpen ? "Hide steps sidebar" : `Show steps sidebar (${pages.length})`}
                title={stepsRailOpen ? "Hide steps" : `Show steps (${pages.length})`}
                onClick={() => setStepsRailOpen((v) => !v)}
              >
                <PanelToggleIcon size={16} />
              </button>
            </div>
            <div className="wr-body" style={stepsRailOpen ? undefined : { gridTemplateColumns: "1fr" }}>
              {stepsRailOpen && (
                <nav className="wr-rail" aria-label="Steps">
                <ol ref={railRef}>
                  {pages.map((p, pi) => {
                    const st = p.step ? stateOf(p.step.order) : undefined
                    const stepOrderKey = p.step ? String(p.step.order) : ""
                    const stepChildren = stepOrderKey
                      ? children.filter((c) => String(c.coord || "") === stepOrderKey)
                      : []
                    const hasActiveChild = stepChildren.some((c) =>
                      ["queued", "running", "suspended"].includes(String(c.status || "").toLowerCase()),
                    )
                    const isExpanded = stepChildren.length > 0 && (
                      collapsedSubways[stepOrderKey] !== undefined
                        ? !collapsedSubways[stepOrderKey]
                        : (hasActiveChild || pi === idx)
                    )
                    return (
                      <li key={p.key} style={{ "--i": pi } as CSSProperties}>
                        <div className="wr-item-row">
                          <button type="button" className="wr-item" aria-current={pi === idx ? "step" : undefined}
                            data-state={st} data-extra={p.step ? undefined : "true"} onClick={() => go(pi)}
                            title={p.step ? `Step ${p.step.order}: ${p.step.title}` : undefined}>
                            <span className="wr-mark" aria-hidden="true">
                              {p.kind === "results" ? "★" : st === "done" ? "✓" : p.step!.order}
                            </span>
                            <span className="wr-label">
                              {p.kind === "results" ? `Results${files.length ? ` · ${files.length} files` : ""}` : p.step!.title}
                            </span>
                            {st === "review" && <span className="wr-flag">you</span>}
                          </button>
                          {stepChildren.length > 0 && (
                            <button
                              type="button"
                              className="wr-sub-toggle"
                              aria-expanded={isExpanded}
                              aria-label={`${isExpanded ? "Collapse" : "Expand"} nested steps for step ${stepOrderKey}`}
                              onClick={(e) => {
                                e.stopPropagation()
                                setCollapsedSubways((prev) => ({ ...prev, [stepOrderKey]: isExpanded }))
                              }}
                            >
                              {isExpanded ? "▾" : "▸"}
                            </button>
                          )}
                        </div>
                        {isExpanded && (
                          <ol className="wr-sub-list" aria-label={`Nested steps for step ${stepOrderKey}`}>
                            {stepChildren.flatMap((c) => {
                              const parentOrderNum = p.step?.order ?? 0
                              const childTitle = c.title || `Sub-Way ${c.coord || ""}`.trim()
                              if (c.steps && c.steps.length > 0) {
                                return c.steps.map((nst) => {
                                  const ns = (nst.status || "pending").toLowerCase()
                                  const isSelected = activeSubStep?.childRunId === c.run_id && String(activeSubStep?.coord || "") === String(nst.coord)
                                  return (
                                    <li key={`${c.run_id}-${nst.coord}`}>
                                      <button
                                        type="button"
                                        className="wr-sub-item"
                                        aria-current={isSelected ? "step" : undefined}
                                        data-status={ns}
                                        title={`${childTitle} · Step ${nst.coord}: ${nst.label}`}
                                        onClick={() => {
                                          if (p.step) { setAt(p.step.order); setDriven(true) }
                                          setActiveSubStep({
                                            parentOrder: parentOrderNum,
                                            childRunId: c.run_id,
                                            childTitle,
                                            coord: String(nst.coord),
                                            label: nst.label,
                                            status: ns,
                                            error: nst.error ?? null,
                                          })
                                        }}
                                      >
                                        <span className="wr-sub-mark" aria-hidden="true">
                                          {ns === "done" || ns === "verified" ? "✓" : ns === "failed" ? "!" : ns === "running" ? <i /> : "○"}
                                        </span>
                                        <span className="wr-sub-label">{nst.label}</span>
                                      </button>
                                    </li>
                                  )
                                })
                              }
                              const cs = (c.status || "queued").toLowerCase()
                              const isSelected = activeSubStep?.childRunId === c.run_id && !activeSubStep?.coord
                              return [
                                <li key={c.run_id}>
                                  <button
                                    type="button"
                                    className="wr-sub-item"
                                    aria-current={isSelected ? "step" : undefined}
                                    data-status={cs}
                                    onClick={() => {
                                      if (p.step) { setAt(p.step.order); setDriven(true) }
                                      setActiveSubStep({
                                        parentOrder: parentOrderNum,
                                        childRunId: c.run_id,
                                        childTitle,
                                        coord: null,
                                        label: childTitle,
                                        status: cs,
                                        error: c.last_error ?? null,
                                      })
                                    }}
                                  >
                                    <span className="wr-sub-mark" aria-hidden="true">
                                      {cs === "done" || cs === "verified" ? "✓" : cs === "failed" ? "!" : cs === "running" ? <i /> : "○"}
                                    </span>
                                    <span className="wr-sub-label">{childTitle}</span>
                                  </button>
                                </li>,
                              ]
                            })}
                          </ol>
                        )}
                      </li>
                    )
                  })}
                </ol>
              </nav>
              )}
              <div className="wr-pane">
                <div className="wr-scroll" ref={paneScroll.attach}>
                  {body}
                  <div className="wr-pager">
                    <button type="button" className="dg-way-swap" onClick={() => go(idx - 1)} disabled={idx === 0}>← Previous</button>
                    <button type="button" className="dg-way-swap" onClick={() => go(idx + 1)} disabled={idx === pages.length - 1}>Next →</button>
                  </div>
                </div>
                {/* Anything, any time: a note or a file while the run is going reaches every step that has not run yet.
                    Not while it is paused: the pause card above is already an answer box, and two boxes on one page
                    with different destinations read as two input pages (owner, 2026-12-08). */}
                {running && (
                  <form className="wr-compose" onSubmit={(e) => { e.preventDefault(); void addToRun() }}>
                    <div className="wr-compose-row">
                      <textarea className="dg-way-task" value={addText} rows={1} maxLength={4000} aria-label="Add to this run"
                        onChange={(e) => { setAddText(e.target.value); setAdded(null) }}
                        placeholder="Add a detail, a correction or a file for the steps still to run" />
                      <Attach id="dg-way-add-files" files={addFiles} onChange={setAddFiles} />
                      <button type="submit" className="dg-way-swap" disabled={busy}>{busy ? "Adding…" : "Add"}</button>
                    </div>
                    {added && <span className="dg-way-note" role="status">{added}</span>}
                  </form>
                )}
              </div>
            </div>
          </>
        )
      })()}

      {(showAgain || (!running && !paused && !finished)) && canRun && (
        <div className="dg-way-act">
          <button type="button" className="dg-way-start" disabled={busy || !view}
            title={view?.inputs?.length && !intakeComplete(view.inputs, values)
              ? "Some required answers are missing" : undefined}
            onClick={() => void start()}>
            {busy ? "Starting…" : view?.state === "needs_inputs" || showAgain ? "Start with these answers" : "Start"}
          </button>
          {/* The live size meter (§3.8 #1): what has been typed, in the unit the Way is sold in, against the
              tier that was bought. A free Way shows the count alone. */}
          {view?.inputs?.length ? sizeMeter(view.inputs) : null}
        </div>
      )}

      {/* What happened to the purchase (backend way_runs._settle_purchase): a finished run the quality review was not
          satisfied with says it was not charged and can run again, or that a refund is on its way; a failed run says
          why it stopped (owner, 2026-12-04). */}
      {finished && !showAgain && view?.run?.error && (
        <p className="wr-outcome" role="status" data-tone={view.state === "done" ? "info" : "bad"}>
          {view.run.error}
        </p>
      )}
      {finished && !showAgain && (
        <div className="dg-way-act">
          <p className="dg-way-note">
            {view?.state === "done"
              ? "Finished."
              : `Stopped with a failure — the steps above show how far it got. This run was continued ${
                  view?.resume?.continues ?? 0} time${(view?.resume?.continues ?? 0) === 1 ? "" : "s"}; it can be ${
                  view?.resume?.continues_left ?? 0} more.`}
          </p>
          {/* The failed run keeps what it produced: continue from the step that did not, instead of doing step 1
              again (owner, 2026-12-08). Capped on the server; the reason it is not offered is said here. */}
          {(view?.resume?.keeps?.length ?? 0) > 0 && (
            <div className="dg-way-act-row">
              {(view?.resume?.keeps || []).map((order) => (
                <button key={`k${order}`} type="button" className="dg-way-start" disabled={busy}
                  onClick={() => void retryStep(order)}>
                  {busy ? "Running…" : `Run step ${order} again with these answers`}
                </button>
              ))}
            </div>
          )}
          {view?.state !== "done" && (view?.resume?.retryable?.length ?? 0) > 0 && (
            <div className="dg-way-act-row">
              <span className="wr-meta">Re-run a step that produced:</span>
              {(view?.resume?.retryable || []).map((order) => (
                <button key={order} type="button" className="dg-way-swap" disabled={busy}
                  onClick={() => void retryStep(order)}>
                  Step {order}
                </button>
              ))}
            </div>
          )}
          {view?.state !== "done" && !canContinue && view?.resume?.why && (
            <p className="dg-way-note">{view.resume.why}</p>
          )}
          {canRun && canContinue && (
            <button type="button" className="dg-way-start" disabled={busy} onClick={() => void continueRun()}>
              {busy ? "Continuing…" : `Continue from step ${view?.resume?.from_step}`}
            </button>
          )}
          {canRun ? (
            /* A finished room could never run again from the UI, and its declared inputs were never shown: the form
               is rendered for needs_inputs only, while readiness returns them whatever the state. */
            <button type="button" className={canContinue ? "dg-way-swap" : "dg-way-start"} disabled={busy}
              onClick={() => { void openNewRoom(); }}>
              {busy ? "Opening…" : canContinue ? "Start a new run instead" : "Run again"}
            </button>
          ) : (
            /* A one-run Way produces one output per purchase (db/217). Once it is spent, "Run again" would call the
               licence gate and be refused, so the honest next step is another output, said where the button was. */
            <p className="dg-way-note">
              This Way is paid per output, and this output was already produced. Buy another output on the Way&apos;s
              page to run it again — the files above stay here.
            </p>
          )}
        </div>
      )}

      {tierLimit && (
        <TierLimitBanner
          limit={tierLimit}
          className="dg-way-tier-limit"
          onUpgrade={() => { setTierLimit(null); setError("Choose the larger size on the Way's page, then come back to this room.") }}
        />
      )}
      {error && (
        <p className="dg-way-error" role="alert">
          {error}{" "}
          <button type="button" className="dg-way-swap" onClick={() => { setError(null); void load() }}>Try again</button>
        </p>
      )}
      </div>)}
    </section>
  )
}
