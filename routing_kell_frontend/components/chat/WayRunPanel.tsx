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
 * needs from a person when it pauses, and the files it produced -- each of which can be read in place or downloaded.
 */
import { useCallback, useEffect, useRef, useState } from "react"

import { MCP_ORIGIN } from "@/lib/connector"
import { getAccessToken } from "@/lib/session"
import { downloadArtifact } from "@/lib/api"
import Markdown from "@/components/chat/Markdown"
import { ChevronIcon } from "@/components/chat/icons"

type InputDef = {
  step: number; step_title: string; key: string; label: string; required: boolean; help: string
  /** What the person gives: an answer they type, or a file they upload (owner, 2026-12-01). A file's bytes go into the
   *  step's workspace under the name they uploaded it as. */
  kind?: "text" | "file"; accept?: string
}
type StepDef = { order: number; title: string; price_low_paise: number; price_high_paise: number; is_human?: boolean }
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
  run: { run_id: string; status: string } | null
  inputs: InputDef[]
  submission_id?: string
  waiting?: { kind?: string; order?: number; title?: string; description?: string } | null
  /** This buyer's standing on this version: none | paid | used | refunded | nobody (priced, not signed in). */
  purchase?: "none" | "paid" | "used" | "refunded" | "nobody"
  /** Whether a Start would be accepted now. False on a paid Way whose one output was already produced. */
  can_run?: boolean
  /** A finished run is on screen AND another run is available (the re-buyer's case). */
  can_start_again?: boolean
  /** The version's price in paise, or null for a free Way. */
  price_paise?: number | null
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
/** A page of the deck: the run's inputs, one step, or the results. Steps keep their order as the key. */
type Page = { key: string; kind: "inputs" | "step" | "results"; step?: StepDef }
type FileOut = { name: string; size_bytes?: number; media_type?: string; text?: boolean; url: string }
type Refused = { name: string; why: string }
/** A file the person picked, held until it is uploaded to the room with the action that sends it. */
type Picked = { file: File; name: string }
/** What the person gave the run besides declared inputs (backend: app/execution/run_additions.py). */
type Addition = {
  kind: "attachment" | "note" | "answer" | "given"; at?: string; text?: string; order?: number; question?: string
  files?: { name: string; size: number }[]
}

/** Pick files to send with an action: a multi-file picker and the list of what is picked, each removable. */
function Attach({ id, files, onChange, label = "Attach files" }: {
  id: string; files: Picked[]; onChange: (next: Picked[]) => void; label?: string
}) {
  return (
    <div className="dg-way-attach">
      <label htmlFor={id} className="dg-way-attach-btn">{label}</label>
      <input
        id={id}
        type="file"
        multiple
        onChange={(e) => {
          const picked = Array.from(e.target.files || []).map((f) => ({ file: f, name: f.name }))
          if (picked.length) onChange([...files, ...picked])
          e.target.value = ""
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

async function call<T>(path: string, init?: { method?: string; body?: unknown }): Promise<T> {
  const token = await getAccessToken()
  const headers: Record<string, string> = { Accept: "application/json" }
  if (token) headers.Authorization = `Bearer ${token}`
  if (init?.body !== undefined) headers["Content-Type"] = "application/json"
  let res: Response
  try {
    // The same request shape the rooms API uses (rooms-api.ts): no cookies, no referrer, no store. A bare fetch here
    // was the one call in the room that could fail with the browser's raw "Failed to fetch" and say nothing useful
    // (owner, 2026-11-26).
    res = await fetch(`${MCP_ORIGIN}${path}`, {
      method: init?.method || "GET",
      headers,
      body: init?.body !== undefined ? JSON.stringify(init.body) : undefined,
      cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer",
    })
  } catch (err) {
    // A rejected fetch means the request never reached the server: blocked, offline, or the origin refused. Say which
    // host, so it is actionable, and never pretend it was the server answering.
    throw new Error(`Could not reach the keळ server at ${MCP_ORIGIN} — check your connection and try again.`)
  }
  const body = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(String(body?.error?.message || body?.error || `the server answered ${res.status}`))
  return body as T
}

/** A file's text, fetched through the same licence-checked route the download uses. */
async function fetchText(url: string): Promise<string> {
  const token = await getAccessToken()
  const target = url.startsWith("http") ? url : `${MCP_ORIGIN}${url}`
  let res: Response
  try {
    res = await fetch(target, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      redirect: "follow",
      cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer",
    })
  } catch {
    throw new Error(`could not reach ${MCP_ORIGIN} for ${url} — the request never got an answer`)
  }
  if (!res.ok) throw new Error(`the file could not be read (${res.status})`)
  return await res.text()
}

/**
 * One file, shown in place, fixed and unpannable: an image, a PDF, an HTML page, or text laid out by its own kind.
 *
 * The bytes come from `/v1/goals/runs/<id>/artifacts/<name>?mode=view`, which answers with the file's real media type
 * and `Content-Disposition: inline`. Nothing here is fetched twice: text is fetched by `viewFile` (so it can be shown
 * as markdown or CSV), while images, PDFs and HTML are handed to the browser by URL, which lets it use its own viewer
 * and keeps a paid file out of this component's memory.
 */
function FileViewer({ file, text, error }: { file: FileOut; text: string; error: string | null }) {
  const src = `${file.url}${file.url.includes("?") ? "&" : "?"}mode=view`
  const type = (file.media_type || "").toLowerCase()

  if (error) return <p className="dg-way-viewerr" role="alert">This file could not be read: {error}</p>

  if (type.startsWith("image/")) {
    // eslint-disable-next-line @next/next/no-img-element
    return <img className="dg-way-viewimg" src={src} alt={file.name} />
  }
  if (type === "application/pdf") {
    return <embed className="dg-way-viewpdf" src={src} type="application/pdf" title={file.name} />
  }
  if (type === "text/html") {
    // The same sandbox the room uses for an agent's page: it cannot read this tab, the room or the account.
    return (
      <iframe className="dg-way-viewframe" title={file.name} src={src}
              sandbox="allow-scripts allow-forms allow-modals allow-popups" referrerPolicy="no-referrer" />
    )
  }
  if (!file.text) {
    return (
      <p className="dg-way-note">
        {file.name} cannot be shown in the page. Use Download to open it.
      </p>
    )
  }
  if (!text) return <p className="dg-way-note" aria-busy="true">Reading {file.name}…</p>

  if (type === "text/csv") return <CsvTable text={text} />
  if (type === "application/json") {
    try {
      return <pre className="dg-way-viewsrc"><code>{JSON.stringify(JSON.parse(text), null, 2)}</code></pre>
    } catch {
      return <pre className="dg-way-viewsrc"><code>{text}</code></pre>   // not valid JSON: show it as it came
    }
  }
  if (type === "text/markdown") return <div className="dg-way-slide-out"><Markdown text={text} /></div>
  return <pre className="dg-way-viewsrc"><code>{text}</code></pre>
}

/**
 * A CSV as a table. Deliberately a small reader, not a CSV library: Way outputs are machine-written, so quoted commas
 * and doubled quotes are handled and anything stranger falls back to the raw text rather than guessing.
 */
function CsvTable({ text }: { text: string }) {
  const rows = parseCsv(text)
  if (!rows.length) return <pre className="dg-way-viewsrc"><code>{text}</code></pre>
  const [head, ...body] = rows
  return (
    <div className="dg-way-viewtable">
      <table>
        <thead><tr>{head.map((h, i) => <th key={i}>{h}</th>)}</tr></thead>
        <tbody>
          {body.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>)}
        </tbody>
      </table>
    </div>
  )
}

function parseCsv(text: string): string[][] {
  const rows: string[][] = []
  let row: string[] = []
  let cell = ""
  let quoted = false
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i]
    if (quoted) {
      if (ch === '"' && text[i + 1] === '"') { cell += '"'; i += 1 }
      else if (ch === '"') quoted = false
      else cell += ch
      continue
    }
    if (ch === '"') { quoted = true; continue }
    if (ch === ",") { row.push(cell); cell = ""; continue }
    if (ch === "\n") { row.push(cell); rows.push(row); row = []; cell = ""; continue }
    if (ch !== "\r") cell += ch
  }
  if (cell.length || row.length) { row.push(cell); rows.push(row) }
  return rows.filter((r) => r.some((c) => c.trim().length > 0))
}

function kb(n?: number): string {
  if (n == null) return ""
  return n < 1024 ? `${n} B` : `${Math.max(1, Math.round(n / 1024))} KB`
}

export default function WayRunPanel({
  roomId,
  wayId,
  title,
  onNothing,
  onShowChat,
}: {
  roomId?: string
  wayId?: string
  title?: string
  onNothing?: () => void
  /** Back to the conversation in this same room. A Way room hides the chat, so it needs a way back. */
  onShowChat?: () => void
}) {
  const [view, setView] = useState<RunState | null>(null)
  const [steps, setSteps] = useState<StepDef[]>([])
  const [outputs, setOutputs] = useState<Output[]>([])
  const [files, setFiles] = useState<FileOut[]>([])
  const [runSteps, setRunSteps] = useState<RunStep[]>([])
  const [runInput, setRunInput] = useState("")
  const [sandbox, setSandbox] = useState<Sandbox | null>(null)
  const [refused, setRefused] = useState<Refused[]>([])
  const [downloadAllUrl, setDownloadAllUrl] = useState("")
  const [values, setValues] = useState<Record<string, string>>({})
  /** The file chosen for each file input, by `"{step}.{key}"`. Held as the File itself until Start, so the bytes are
   *  uploaded once, at the moment the run is asked for -- not on every pick. (Named `pickedFiles`: `files` is already
   *  the run's OUTPUT files in this component.) */
  const [pickedFiles, setPickedFiles] = useState<Record<string, { file: File; name: string }>>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [note, setNote] = useState("")
  /** What the person wants and the files they attach for the whole run -- asked on EVERY Way, declared inputs or not
   *  (owner, 2026-12-03: "user should be able to put anything anyways"). Sent as "0.task" / "0.fileN". */
  const [taskText, setTaskText] = useState("")
  const [startFiles, setStartFiles] = useState<Picked[]>([])
  /** Files with an answer to a step's question, or with a finished human step. */
  const [answerFiles, setAnswerFiles] = useState<Picked[]>([])
  /** Anything added while the run is going: a note and files, sent to /run/add. */
  const [addText, setAddText] = useState("")
  const [addFiles, setAddFiles] = useState<Picked[]>([])
  const [additions, setAdditions] = useState<Addition[]>([])
  const [added, setAdded] = useState<string | null>(null)
  /** "Run again" on a finished room: reveal the inputs (and Start) even though the last run is done. */
  const [showAgain, setShowAgain] = useState(false)
  /** Why the run's outputs could not be read, when they could not. Kept apart from `error` so it is not lost. */
  const [outputsError, setOutputsError] = useState<string | null>(null)
  /** The file open for reading: its name, and its text once it has arrived. */
  const [openFile, setOpenFile] = useState<string | null>(null)
  const [openText, setOpenText] = useState<string>("")
  const [openErr, setOpenErr] = useState<string | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const wayForRun = view?.submission_id || wayId || ""

  const load = useCallback(async () => {
    // No server id yet (sync is a few seconds behind a cold load): wait for the next pass rather than drawing a run
    // panel that can never load. The main pane treats a missing id as "not a Way" after a moment, so this cannot
    // leave the person staring at "Reading this Way…" forever.
    if (!roomId) { setView(null); return }
    try {
      const r = await call<RunState>(`/v1/rooms/${encodeURIComponent(roomId)}/run`)
      setView(r)
      if (r.run?.run_id) {
        // Loaded separately from the state, so a failure here cannot hide the run's state too: before, one throw
        // left `outputs` empty and every slide said "No output from this step yet" over a run that had all of them.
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
          }>(`/v1/goals/runs/${encodeURIComponent(r.run.run_id)}`)
          setOutputs(full.outputs || [])
          setAdditions(Array.isArray(full.additions) ? full.additions : [])
          setRunSteps(Array.isArray(full.steps) ? full.steps : [])
          setRunInput(typeof full.input === "string" ? full.input : "")
          setSandbox(full.sandbox || null)
          setFiles(full.artifacts || [])
          setRefused(full.artifacts_refused || [])
          setDownloadAllUrl(full.download_all || "")
          setOutputsError(null)
        } catch (e) {
          setOutputsError(String((e as Error)?.message || e))
        }
      }
      if (r.submission_id) {
        void call<{ steps: StepDef[] }>(`/v1/goals/submissions/${encodeURIComponent(r.submission_id)}/steps/cost`)
          .then((c) => setSteps(c.steps || []))
          .catch(() => { /* information only */ })
      }
    } catch (e) {
      setError(String((e as Error)?.message || e))
    }
  }, [roomId])

  useEffect(() => { void load() }, [load])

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
    if (view?.state !== "running") return
    timer.current = setTimeout(() => void load(), 3000)
    return () => { if (timer.current) clearTimeout(timer.current) }
  }, [view, load])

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
      const withFiles: Record<string, unknown> = { ...values }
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
      await load()
    } catch (e) { setError(String((e as Error)?.message || e)) } finally { setBusy(false) }
  }

  async function resume() {
    if (!roomId) return
    if (view?.waiting?.kind === "question" && !note.trim() && answerFiles.length === 0) {
      setError("Answer the question, or attach a file."); return
    }
    setBusy(true); setError(null)
    try {
      const file_ids: string[] = []
      for (const chosen of answerFiles) file_ids.push((await uploadInput(roomId, chosen)).file_id)
      await call(`/v1/rooms/${encodeURIComponent(roomId)}/run/resume`, { method: "POST", body: { note, file_ids } })
      setNote(""); setAnswerFiles([])
      await load()
    } catch (e) { setError(String((e as Error)?.message || e)) } finally { setBusy(false) }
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

  async function viewFile(f: FileOut, where = "results") {
    const k = `${where}:${f.name}`
    if (openFile === k) { setOpenFile(null); return }
    setOpenFile(k); setOpenText(""); setOpenErr(null)
    // Images, PDFs and HTML are handed to the browser by URL, so only text-like files are read into memory here.
    const type = (f.media_type || "").toLowerCase()
    const byUrl = type.startsWith("image/") || type === "application/pdf" || type === "text/html" || !f.text
    if (byUrl) return
    try {
      // `?mode=view` answers with the bytes inline. The download route redirects to a presigned storage URL, which
      // fetch() cannot read cross-origin (no CORS headers from the bucket), so View would fail without this.
      setOpenText(await fetchText(`${f.url}${f.url.includes("?") ? "&" : "?"}mode=view`))
    } catch (e) {
      setOpenErr(String((e as Error)?.message || e))
    }
  }

  async function downloadOne(f: FileOut) {
    setError(null)
    try { await downloadArtifact(f.url, f.name) } catch (e) { setError(String((e as Error)?.message || e)) }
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
  const running = view?.state === "running"
  const paused = view?.state === "waiting_human" || view?.state === "waiting_session"
  const finished = view?.state === "done" || view?.state === "failed"

  const stateOf = (order: number) => {
    if (outputs.some((o) => o.order === order)) return "done"
    if (running && steps[done]?.order === order) return "running"
    if (paused && view?.waiting?.order === order) return "review"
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
  /** Every input the person gave, by step: the declared label next to the value. */
  const given = runSteps.flatMap((r) => Object.entries(r.supplied || {}).map(([key, value]) => ({
    step: r.n, title: r.title || steps.find((s) => s.order === r.n)?.title || `Step ${r.n}`,
    label: r.inputs?.find((i) => i.key === key)?.label || view?.inputs?.find((i) => i.step === r.n && i.key === key)?.label || key,
    value,
  })))
  const answers = outputs.filter((o) => o.actor === "human")
  const hasInputs = Boolean(runInput.trim()) || given.length > 0
  const hasResults = Boolean(view?.run?.run_id) && (finished || files.length > 0 || refused.length > 0)
  const pages: Page[] = [
    ...(hasInputs ? [{ key: "inputs", kind: "inputs" as const }] : []),
    ...steps.map((s) => ({ key: `s${s.order}`, kind: "step" as const, step: s })),
    ...(hasResults ? [{ key: "results", kind: "results" as const }] : []),
  ]
  // `at` is a step order, or "inputs" / "results" for the two pages around the steps.
  const idx = at == null ? 0 : Math.max(0, pages.findIndex((p) => (typeof at === "number" ? p.step?.order === at : p.key === at)))
  const slide = steps.length ? (pages[idx]?.step || steps[0]) : undefined
  // Keep the current step's tab visible in the bottom strip as the deck moves: with sixteen steps the strip scrolls
  // sideways, and the one you are on must not be the one you cannot see.
  const stripRef = useRef<HTMLOListElement | null>(null)
  useEffect(() => {
    const el = stripRef.current?.querySelector<HTMLElement>('[aria-current="step"]')
    // Optional call: `scrollIntoView` is absent in some embedded webviews and in jsdom, and a missing scroll helper
    // must never take the pane down with it.
    el?.scrollIntoView?.({ block: "nearest", inline: "nearest" })
  }, [idx])
  const go = (n: number) => {
    if (!pages.length) return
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
      if (e.key === "ArrowRight") { go(idx + 1); e.preventDefault() }
      if (e.key === "ArrowLeft") { go(idx - 1); e.preventDefault() }
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [idx, pages.length])

  return (
    <section className="dg-way-main" aria-label={title ? `${title}: steps and run` : "Way run"}>
      {/* No headline, no progress line and no way back to the chat (owner, 2026-11-30: "2 of 55 steps done · finished
          and open the chat in this room, remove those"). The room's own header names it and the step strip already
          shows which step is current, so the line repeated what was on screen; chatting in a Way's room is reachable
          from the room's own menu, not from here. What is left is the one thing neither of those says: that the run is
          waiting on you. */}
      {(paused || running) && (
        <header className="dg-way-head">
          <p className="dg-way-sub">{paused ? "Waiting on you" : "Running"}</p>
        </header>
      )}

      {/* Every Way takes a task and files, declared inputs or not (owner, 2026-12-03): before this, a Way that declared
          nothing started with nothing from the person at all. */}
      {(showAgain || (!running && !paused && !finished)) && canRun && view && (
        <section className="dg-way-block">
          <h2>What do you want it to do?</h2>
          <textarea
            className="dg-way-task"
            value={taskText}
            onChange={(e) => setTaskText(e.target.value)}
            rows={3}
            maxLength={4000}
            placeholder="Your goal, the details that matter, anything it should know. Optional."
          />
          <Attach id="dg-way-start-files" files={startFiles} onChange={setStartFiles} />
        </section>
      )}

      {(view?.state === "needs_inputs" || (showAgain && view?.inputs?.length)) && (
        <section className="dg-way-block">
          <h2>What it needs from you</h2>
          <ul className="dg-way-inputs">
            {view.inputs.map((i) => (
              <li key={`${i.step}.${i.key}`}>
                <label htmlFor={`wi-${i.step}-${i.key}`}>
                  {i.label}<span className="dg-way-stepof">step {i.step}</span>
                </label>
                {i.kind === "file" ? (
                  // A file input is answered with an upload, not an answer (owner, 2026-12-01). It sits under the same
                  // label as a text one so a Way reads the same either way; only the control differs.
                  <div className="dg-way-file">
                    <input
                      id={`wi-${i.step}-${i.key}`}
                      type="file"
                      accept={i.accept || undefined}
                      onChange={(e) => {
                        const f = e.target.files?.[0]
                        const ref = `${i.step}.${i.key}`
                        setPickedFiles((all) => {
                          const next = { ...all }
                          if (f) next[ref] = { file: f, name: f.name }
                          else delete next[ref]
                          return next
                        })
                      }}
                    />
                    <span className="dg-way-note">
                      {pickedFiles[`${i.step}.${i.key}`]?.name || (i.accept ? `Choose a file: ${i.accept}` : "Choose a file")}
                    </span>
                  </div>
                ) : (
                  <input
                    id={`wi-${i.step}-${i.key}`}
                    value={values[`${i.step}.${i.key}`] || ""}
                    onChange={(e) => setValues((v) => ({ ...v, [`${i.step}.${i.key}`]: e.target.value }))}
                    required={i.required}
                  />
                )}
                {i.help && <span className="dg-way-note">{i.help}</span>}
              </li>
            ))}
          </ul>
        </section>
      )}

      {total > 0 && slide && (
        <section className="dg-way-deck" aria-roledescription="carousel" aria-label="The steps">
          {/* A horizontal track: every step is laid out side by side and the track slides, so moving between steps is
              one transform, not a re-render of different content. Nothing here pans or zooms -- the frame is fixed and
              a step's output is VIEWED inside it (owner, 2026-11-26: "unmovable and unpannable, we should just have a
              viewer for each step's outputs"). Only transform and opacity animate (docs/ios_animation.md §6). */}
          <div className="dg-way-track-frame">
            <div className="dg-way-track" style={{ transform: `translate3d(-${idx * 100}%, 0, 0)` }}>
              {pages.map((page, pi) => {
                const current = pi === idx
                if (page.kind === "inputs") return (
                  <article key="inputs" className="dg-way-page" data-current={current ? "true" : undefined}
                    aria-hidden={current ? undefined : true} aria-label="What this run was given">
                    <div className="dg-way-slide-top"><span className="dg-way-kind">inputs</span></div>
                    <h2 className="dg-way-slide-title">What this run was given</h2>
                    {runInput.trim() && <div className="dg-way-slide-out"><Markdown text={runInput} /></div>}
                    {given.length > 0 && (
                      <dl className="dg-way-given">
                        {given.map((g) => (
                          <div key={`${g.step}.${g.label}`}>
                            <dt>{g.label}<span className="dg-way-stepof">step {g.step}</span></dt>
                            <dd>{g.value}</dd>
                          </div>
                        ))}
                      </dl>
                    )}
                  </article>
                )
                if (page.kind === "results") return (
                  <article key="results" className="dg-way-page" data-current={current ? "true" : undefined}
                    aria-hidden={current ? undefined : true} aria-label="What this run produced">
                    <div className="dg-way-slide-top">
                      <span className="dg-way-kind">{view?.state === "done" ? "results" : "so far"}</span>
                      {sandbox && <span className="dg-way-slide-count">{sandbox.state === "unavailable"
                        ? "ran without a sandbox (none could be created)"
                        : `ran in an isolated ${sandbox.provider === "agent37" ? "Agent37" : sandbox.provider} sandbox`}</span>}
                    </div>
                    <h2 className="dg-way-slide-title">
                      {view?.state === "done" ? "What this run produced" : view?.state === "failed" ? "What it produced before it stopped" : "What it has produced so far"}
                    </h2>
                    {answers.length > 0 && (
                      <section className="dg-way-used">
                        <h3>Your answers</h3>
                        <dl className="dg-way-given">
                          {answers.map((a) => (<div key={a.order}><dt>{a.title}<span className="dg-way-stepof">step {a.order}</span></dt><dd>{a.output}</dd></div>))}
                        </dl>
                      </section>
                    )}
                    {files.length > 0 ? (
                      <section className="dg-way-used">
                        <h3>Files ({files.length})</h3>
                        <ul className="dg-way-slide-files">
                          {files.map((f) => (
                            <li key={f.name} data-open={openFile === `results:${f.name}` ? "true" : "false"}>
                              <div className="dg-way-filerow">
                                <span className="dg-way-fname">{f.name}</span>
                                <span className="dg-way-fsize">{kb(f.size_bytes)}</span>
                                <span className="dg-way-facts">
                                  <button type="button" onClick={() => void viewFile(f, "results")} aria-expanded={openFile === `results:${f.name}`}>
                                    {openFile === `results:${f.name}` ? "Hide" : "View"}
                                  </button>
                                  <button type="button" onClick={() => void downloadOne(f)}>Download</button>
                                </span>
                              </div>
                              {openFile === `results:${f.name}` && <FileViewer file={f} text={openText} error={openErr} />}
                            </li>
                          ))}
                        </ul>
                        {files.length > 1 && (
                          <p><button type="button" className="dg-way-all" disabled={busy} onClick={() => void downloadZip()}>
                            Download all ({files.length})
                          </button></p>
                        )}
                      </section>
                    ) : (
                      <p className="dg-way-slide-out dg-way-note">No files yet. Each step&apos;s own text is on its page.</p>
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
                const question = asks ? (info?.description || (view?.waiting?.order === s.order ? view?.waiting?.description : "")) : ""
                return (
                  <article
                    key={s.order}
                    className="dg-way-slide"
                    data-state={stateOf(s.order)}
                    data-human={s.is_human ? "true" : "false"}
                    data-current={current ? "true" : undefined}
                    // A step off-screen is hidden from the reader and from tab order, but stays mounted so the track
                    // can slide: unmounting would make the move a jump.
                    aria-hidden={current ? undefined : true}
                    aria-label={`Step ${i + 1} of ${total}: ${s.title}`}
                  >
                    <div className="dg-way-slide-top">
                      <span className="dg-way-n" aria-hidden="true">{stateOf(s.order) === "done" ? "✓" : s.order}</span>
                      <span className="dg-way-slide-count">{i + 1} / {total}</span>
                      {s.is_human && <span className="dg-way-kind">you</span>}
                      {stateOf(s.order) === "review" && <span className="dg-way-kind" data-tone="review">waiting</span>}
                    </div>
                    <h2 className="dg-way-slide-title">{s.title}</h2>
                    {/* What the step used: the question it put to the person, what they supplied for it, and the files
                        it read from earlier steps. Shown before its output, the order a reader needs them in. */}
                    {(question || gave.length > 0 || reads.length > 0) && (
                      <section className="dg-way-used" aria-label="What this step used">
                        {question && <p className="dg-way-ask"><span className="dg-way-kind" data-tone="review">asks you</span>{question}</p>}
                        {gave.length > 0 && (
                          <dl className="dg-way-given">
                            {gave.map(([k, v]) => (<div key={k}><dt>{info?.inputs?.find((d) => d.key === k)?.label || k}</dt><dd>{v}</dd></div>))}
                          </dl>
                        )}
                        {reads.length > 0 && (
                          <p className="dg-way-reads">Read {reads.map((r, ri) => (
                            <span key={r}>{ri ? ", " : ""}<span className="dg-way-fname">{r}</span></span>
                          ))} from earlier steps</p>
                        )}
                      </section>
                    )}
                    {asks && wrote?.output && <p className="dg-way-kind dg-way-answered">your answer</p>}
                    {wrote?.output
                      ? <div className="dg-way-slide-out"><Markdown text={wrote.output} /></div>
                      : outputs.length > 0 || outputsError
                        ? <p className="dg-way-slide-out dg-way-note">
                            {outputsError
                              ? `This run's text could not be read: ${outputsError}`
                              : "This step's text did not load. The run has it — press Run again, or reload the page."}
                          </p>
                        : <p className="dg-way-slide-out dg-way-note">
                            {stateOf(s.order) === "running" ? "Working on this step now…"
                              : stateOf(s.order) === "review" ? "This step waits for you." : "No output from this step yet."}
                          </p>}
                    {(wrote?.files?.length ?? 0) > 0 && (
                      // The step's files open on its own slide, in the fixed viewer, so a step's page holds everything
                      // it made. The same file also appears on the Results page.
                      <ul className="dg-way-slide-files">
                        {wrote!.files!.map((f) => {
                          const full = files.find((x) => x.name === f.name) || f
                          const open = openFile === `s${s.order}:${f.name}`
                          return (
                            <li key={f.name} data-open={open ? "true" : "false"}>
                              <div className="dg-way-filerow">
                                <span className="dg-way-fname">{f.name}</span>
                                <span className="dg-way-fsize">{kb(f.size_bytes)}</span>
                                {full.url && (
                                  <span className="dg-way-facts">
                                    <button type="button" onClick={() => void viewFile(full, `s${s.order}`)} aria-expanded={open}>{open ? "Hide" : "View"}</button>
                                    <button type="button" onClick={() => void downloadOne(full)}>Download</button>
                                  </span>
                                )}
                              </div>
                              {open && <FileViewer file={full} text={openText} error={openErr} />}
                            </li>
                          )
                        })}
                      </ul>
                    )}
                    {(wrote?.files_refused?.length ?? 0) > 0 && (
                      <ul className="dg-way-refused">
                        {wrote!.files_refused!.map((r) => (<li key={r.name}><span className="dg-way-fname">{r.name}</span><span className="dg-way-fsize">{r.why}</span></li>))}
                      </ul>
                    )}
                  </article>
                )
              })}
            </div>
          </div>

          {/* The steps, along the bottom: numbered, named, and one click from any step. This is where the Way's shape
              lives -- the slide is always one step, so the strip is what tells you how far through you are. */}
          <nav className="dg-way-strip" aria-label="Steps">
            <button type="button" className="dg-way-arrow" onClick={() => go(idx - 1)} disabled={idx === 0} aria-label="Previous step"><ChevronIcon dir="left" /></button>
            <ol className="dg-way-strip-list" ref={stripRef}>
              {hasInputs && (
                <li key="inputs">
                  <button type="button" className="dg-way-xtab" aria-current={pages[idx]?.key === "inputs" ? "step" : undefined}
                    onClick={() => go(0)} title="What this run was given">
                    <span className="dg-way-tab-t">Inputs</span>
                  </button>
                </li>
              )}
              {steps.map((s) => (
                <li key={s.order}>
                  <button
                    type="button"
                    className="dg-way-tab"
                    aria-current={pages[idx]?.step?.order === s.order ? "step" : undefined}
                    data-state={stateOf(s.order)}
                    onClick={() => go(pages.findIndex((p) => p.step?.order === s.order))}
                    title={`Step ${s.order}: ${s.title}`}
                  >
                    <span className="dg-way-tab-n">{stateOf(s.order) === "done" ? "✓" : s.order}</span>
                    <span className="dg-way-tab-t">{s.title}</span>
                  </button>
                </li>
              ))}
              {hasResults && (
                <li key="results">
                  <button type="button" className="dg-way-xtab" aria-current={pages[idx]?.key === "results" ? "step" : undefined}
                    onClick={() => go(pages.length - 1)} title="What this run produced">
                    <span className="dg-way-tab-t">Results{files.length ? ` · ${files.length}` : ""}</span>
                  </button>
                </li>
              )}
            </ol>
            <button type="button" className="dg-way-arrow" onClick={() => go(idx + 1)} disabled={idx === pages.length - 1} aria-label="Next step"><ChevronIcon dir="right" /></button>
          </nav>
        </section>
      )}

      {paused && view?.waiting && (
        <section className="dg-way-pause" data-kind={view.waiting.kind || undefined}>
          {view.waiting.kind === "question" ? (
            /* A step asked something it cannot go on without; it runs again once this is answered. */
            <>
              <h2>Step {view.waiting.order} needs to know</h2>
              <p className="dg-way-pause-title">{view.waiting.description}</p>
            </>
          ) : (
            <>
              <h2>Waiting on you — step {view.waiting.order}</h2>
              <p className="dg-way-pause-title">{view.waiting.title}</p>
              {view.waiting.description && <p className="dg-way-note">{view.waiting.description}</p>}
            </>
          )}
          <form className="dg-way-pause-form" onSubmit={(e) => { e.preventDefault(); void resume() }}>
            <label htmlFor="dg-way-note">{view.waiting.kind === "question" ? "Your answer" : "What you did or found"}</label>
            <textarea id="dg-way-note" value={note} onChange={(e) => setNote(e.target.value)} rows={2}
              placeholder={view.waiting.kind === "question" ? "Answer in your own words" : "A line or two is enough"} />
            <Attach id="dg-way-answer-files" files={answerFiles} onChange={setAnswerFiles} />
            <button type="submit" className="dg-way-start" disabled={busy}>
              {busy ? "Continuing…" : view.waiting.kind === "question" ? "Answer and continue" : "Continue"}
            </button>
          </form>
        </section>
      )}

      {/* Anything, any time: a note or a file while the run is going reaches every step that has not run yet. */}
      {(running || paused) && (
        <section className="dg-way-block dg-way-add">
          <h2>Add something to this run</h2>
          <textarea
            className="dg-way-task"
            value={addText}
            onChange={(e) => { setAddText(e.target.value); setAdded(null) }}
            rows={2}
            maxLength={4000}
            placeholder="A detail it should use, a correction, another file — the steps still to run will see it."
          />
          <div className="dg-way-add-row">
            <Attach id="dg-way-add-files" files={addFiles} onChange={setAddFiles} />
            <button type="button" className="dg-way-swap" disabled={busy} onClick={() => void addToRun()}>
              {busy ? "Adding…" : "Add"}
            </button>
          </div>
          {added && <p className="dg-way-note" role="status">{added}</p>}
        </section>
      )}

      {additions.length > 0 && (
        <section className="dg-way-block">
          <h2>What you gave this run</h2>
          <ul className="dg-way-additions">
            {additions.map((a, i) => (
              <li key={`${a.at || i}-${i}`}>
                <span className="dg-way-kind">
                  {a.kind === "attachment" ? "at the start" : a.kind === "answer" ? `answer · step ${a.order}`
                    : a.kind === "given" ? `with step ${a.order}` : "added"}
                </span>
                {a.question && <span className="dg-way-note">Asked: {a.question}</span>}
                {a.text && <span className="dg-way-addition-text">{a.text}</span>}
                {(a.files || []).map((f) => <span key={f.name} className="dg-way-note">File: {f.name}</span>)}
              </li>
            ))}
          </ul>
        </section>
      )}

      {(showAgain || (!running && !paused && !finished)) && canRun && (
        <div className="dg-way-act">
          <button type="button" className="dg-way-start" disabled={busy || !view} onClick={() => void start()}>
            {busy ? "Starting…" : view?.state === "needs_inputs" || showAgain ? "Start with these answers" : "Start"}
          </button>
          <p className="dg-way-note">
            {view ? "A human step pauses the run and waits for you." : "Reading this Way — Start opens when it has loaded."}
          </p>
        </div>
      )}

      {finished && (
        <div className="dg-way-act">
          <p className="dg-way-note">
            {view?.state === "done"
              ? view?.can_start_again
                /* The person bought another output and came back to this same room (one room per owner and Way):
                   the files below are the previous output, and a new run is ready. */
                ? "Finished. This is the output you already have — the run below will produce a new one."
                : "Finished."
              : "Stopped with a failure — the steps above show how far it got."}
          </p>
          {canRun ? (
            /* A finished room could never run again from the UI, and its declared inputs were never shown: the form
               is rendered for needs_inputs only, while readiness returns them whatever the state. */
            <button type="button" className="dg-way-start" disabled={busy} onClick={() => { setShowAgain(true); }}>
              Run again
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

      {error && <p className="dg-way-error" role="alert">{error}</p>}

    </section>
  )
}
