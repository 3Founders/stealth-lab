"use client"
// An execution: a Way run on this computer (lib/executions.ts). Master-detail (owner, 2026-12-04: "too cluttered ... the
// results window is extremely small"): the steps in a rail on the left, the chosen page filling the rest of the column,
// a step's question answered inside that step, and a small pinned box to add to a running run. Measurements follow
// Langfuse's trace view (rail >= 260px, detail >= 360px, text capped near 720px, stacked when both do not fit).
// The site's fonts, colours and dg-way content styles are kept (components/execution-deck.css).
//
// The difference is underneath: the AI steps are done by this app's engine in the execution's own folder, and a step
// waiting on the person is answered here.
import { useCallback, useEffect, useRef, useState, type CSSProperties } from "react"

import Markdown from "@/components/chat/Markdown"
import { useSlideHighlight } from "@/components/chat/useSlideHighlight"
import { useSmoothScroll } from "@/components/chat/useSmoothScroll"
import "./execution-deck.css"

type FileOut = { name: string; size_bytes?: number; media_type?: string; text?: boolean; url?: string }
type Refused = { name: string; why: string }
type Output = { order: number; title: string; output: string; actor?: string; files?: FileOut[]; files_refused?: Refused[] }
type RunStep = {
  n: number; title: string; by?: string; kind?: string; imports?: string[]; produces?: string | string[]
  inputs?: { key: string; label?: string }[]; supplied?: Record<string, string>; description?: string
}
type RunView = {
  status: string; steps: RunStep[]; outputs: Output[]; input?: string; error?: string | null
  artifacts?: FileOut[]; artifacts_refused?: Refused[]; download_all?: string
  waiting_on?: { kind?: string; order?: number; title?: string; description?: string } | null
  /** What the person gave the run besides declared inputs (backend: app/execution/run_additions.py). */
  additions?: { kind: string; text?: string; order?: number; question?: string; files?: { name: string; size: number }[] }[]
}

/** The person's picked files as {name, b64}, read in the page and sent to the app's server. */
async function asGiven(files: File[]): Promise<{ name: string; b64: string }[]> {
  return Promise.all(files.map((f) => new Promise<{ name: string; b64: string }>((resolve, reject) => {
    const r = new FileReader()
    r.onload = () => resolve({ name: f.name, b64: String(r.result || "").split(",", 2)[1] || "" })
    r.onerror = () => reject(new Error(`${f.name} could not be read`))
    r.readAsDataURL(f)
  })))
}

/** A multi-file picker with the picked files listed, each removable. */
function Attach({ id, files, onChange }: { id: string; files: File[]; onChange: (next: File[]) => void }) {
  return (
    <div className="dg-way-attach">
      <label htmlFor={id} className="dg-way-attach-btn">Attach files</label>
      <input id={id} type="file" multiple onChange={(e) => {
        const picked = Array.from(e.target.files || [])
        if (picked.length) onChange([...files, ...picked])
        e.target.value = ""
      }} />
      {files.length > 0 && (
        <ul className="dg-way-attached">
          {files.map((f, i) => (
            <li key={`${f.name}-${i}`}><span>{f.name}</span>
              <button type="button" aria-label={`Remove ${f.name}`} onClick={() => onChange(files.filter((_, j) => j !== i))}>×</button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
type Execution = {
  id: string; title: string; status: string; step?: number; error?: string; directory: string; runId?: string
  startedAt: number; endedAt?: number
}
type Page = { key: string; kind: "inputs" | "step" | "results"; step?: RunStep }

function kb(n?: number): string {
  if (n == null) return ""
  return n < 1024 ? `${n} B` : `${Math.max(1, Math.round(n / 1024))} KB`
}

const fileUrl = (runId: string, name: string) => `/api/way-artifact?run=${encodeURIComponent(runId)}&name=${encodeURIComponent(name)}`

/** One file, in a fixed frame: an image, a PDF, or text. Bytes come through this app's licence-checked route. */
function FileViewer({ runId, file }: { runId: string; file: FileOut }) {
  const [text, setText] = useState<string | null>(null)
  const [blob, setBlob] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const type = (file.media_type || "").toLowerCase()
  useEffect(() => {
    let url: string | null = null
    let gone = false
    void (async () => {
      try {
        // `view=1`: the backend's reading view, so a `.md` holding a JSON reply is shown as the document the step
        // declared rather than a wall of JSON (the download link keeps the stored bytes).
        const r = await fetch(`${fileUrl(runId, file.name)}&view=1`)
        if (!r.ok) throw new Error(`the file could not be read (${r.status})`)
        if (type.startsWith("image/") || type === "application/pdf") {
          url = URL.createObjectURL(await r.blob())
          if (!gone) setBlob(url)
        } else {
          const t = await r.text()
          if (!gone) setText(t)
        }
      } catch (e) { if (!gone) setErr(String((e as Error)?.message || e)) }
    })()
    return () => { gone = true; if (url) URL.revokeObjectURL(url) }
  }, [runId, file.name, type])
  if (err) return <p className="dg-way-viewerr">This file could not be read: {err}</p>
  if (type.startsWith("image/")) return blob ? <img className="dg-way-viewimg" src={blob} alt={file.name} /> : <p className="dg-way-note">Loading…</p>
  if (type === "application/pdf") return blob ? <embed className="dg-way-viewpdf" src={blob} type="application/pdf" /> : <p className="dg-way-note">Loading…</p>
  if (text == null) return <p className="dg-way-note">Loading…</p>
  if (type === "text/markdown" || /\.md$/i.test(file.name)) return <div className="dg-way-slide-out"><Markdown text={text} /></div>
  if (type === "application/json") {
    try { return <pre className="dg-way-viewsrc">{JSON.stringify(JSON.parse(text), null, 2)}</pre> } catch { /* shown as text */ }
  }
  return <pre className="dg-way-viewsrc">{text}</pre>
}

export default function ExecutionDeck({ id, onBack, onOpenChat, full = false, onToggleFull }: {
  id: string
  onBack?: () => void
  /** Full screen: the side columns are gone and the deck has the whole display (the page owns the state). */
  full?: boolean
  onToggleFull?: () => void
  /** Open the engine chat this execution ran in (its full conversation, tool calls included). */
  onOpenChat?: (directory: string) => void
}) {
  const [ex, setEx] = useState<Execution | null>(null)
  const [run, setRun] = useState<RunView | null>(null)
  const [runErr, setRunErr] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState("")
  const [answerFiles, setAnswerFiles] = useState<File[]>([])
  const [addText, setAddText] = useState("")
  const [addFiles, setAddFiles] = useState<File[]>([])
  const [added, setAdded] = useState<string | null>(null)
  const [openFile, setOpenFile] = useState<string | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const load = useCallback(async () => {
    try {
      const r = await fetch(`/api/executions?id=${encodeURIComponent(id)}`, { cache: "no-store" })
      const j = await r.json().catch(() => ({}))
      if (!r.ok) throw new Error(String(j?.error || `the app answered ${r.status}`))
      setEx(j.execution || null)
      if (j.run) setRun(j.run)
      setRunErr(j.run_error || null)
    } catch (e) { setError(String((e as Error)?.message || e)) }
  }, [id])

  useEffect(() => { setRun(null); setEx(null); setAt(null); setDriven(false); void load() }, [id, load])
  const live = !!ex && ["starting", "running", "needs_you"].includes(ex.status)
  useEffect(() => {
    if (!live) return
    timer.current = setTimeout(() => void load(), 2500)
    return () => { if (timer.current) clearTimeout(timer.current) }
  }, [live, ex, run, load])

  async function act(action: string, extra: Record<string, unknown> = {}) {
    setBusy(true); setError(null)
    try {
      const r = await fetch("/api/executions", { method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ action, id, ...extra }) })
      const j = await r.json().catch(() => ({}))
      if (!r.ok) throw new Error(String(j?.error || `the app answered ${r.status}`))
      await load()
    } catch (e) { setError(String((e as Error)?.message || e)) } finally { setBusy(false) }
  }

  const steps = run?.steps || []
  const outputs = run?.outputs || []
  const files = run?.artifacts || []
  const refused = run?.artifacts_refused || []
  const total = steps.length
  const done = outputs.length
  const pct = total ? Math.round((done / total) * 100) : 0
  const waiting = ex?.status === "waiting_human" || run?.status === "waiting_human"
  const finished = ["done", "failed", "cancelled"].includes(ex?.status || "")
  const stateOf = (order: number) => {
    if (outputs.some((o) => o.order === order)) return "done"
    if (waiting && run?.waiting_on?.order === order) return "review"
    if (live && (ex?.step === order || steps[done]?.n === order)) return "running"
    return "waiting"
  }
  const given = steps.flatMap((s) => Object.entries(s.supplied || {}).map(([k, v]) => ({
    step: s.n, label: s.inputs?.find((i) => i.key === k)?.label || k, value: v })))
  const answers = outputs.filter((o) => o.actor === "human")
  const additions = run?.additions || []
  const hasInputs = Boolean((run?.input || "").trim()) || given.length > 0 || additions.length > 0
  const hasResults = Boolean(ex?.runId) && (finished || files.length > 0)
  const pages: Page[] = [
    ...(hasInputs ? [{ key: "inputs", kind: "inputs" as const }] : []),
    ...steps.map((s) => ({ key: `s${s.n}`, kind: "step" as const, step: s })),
    ...(hasResults ? [{ key: "results", kind: "results" as const }] : []),
  ]

  // Where the run stands follows the run until the person picks a page (then it is theirs), as on the website.
  const [at, setAt] = useState<number | string | null>(null)
  const [driven, setDriven] = useState(false)
  const waitingOrder = waiting ? run?.waiting_on?.order : undefined
  const settled = waiting ? waitingOrder
    : live ? (ex?.step || steps[done]?.n)
    : finished && hasResults ? "results" : outputs[outputs.length - 1]?.order
  useEffect(() => { if (!driven && settled != null) setAt(settled) }, [driven, settled])
  // A new question always brings the person to it, even after they wandered off to read another step.
  useEffect(() => { if (waitingOrder != null) { setAt(waitingOrder); setDriven(false) } }, [waitingOrder])
  const idx = at == null ? 0 : Math.max(0, pages.findIndex((p) => (typeof at === "number" ? p.step?.n === at : p.key === at)))
  const go = (n: number) => {
    if (!pages.length) return
    setDriven(true)
    const p = pages[Math.min(pages.length - 1, Math.max(0, n))]
    setAt(p.step ? p.step.n : p.key)
  }
  const page = pages[idx]

  // The selected row stays in view by scrolling the rail itself: scrollIntoView would also scroll the column.
  const railRef = useRef<HTMLOListElement | null>(null)
  // The page enters from the side the person moved towards, as a master-detail pane does on iOS. `prevIdx` is read during
  // render, before the effect writes it, so the direction is right on the render that swaps the page.
  const prevIdx = useRef<number | null>(null)
  const dir: "next" | "prev" = prevIdx.current != null && idx < prevIdx.current ? "prev" : "next"
  useEffect(() => { prevIdx.current = idx }, [idx])
  // The rail's selection slides between rows instead of jumping (docs/ios_animation.md 4.2), through the same hook the
  // website's menus use. It only measures; chat.css draws the shape and moves it on the Apple ease.
  const highlight = useSlideHighlight()
  const slideRail = highlight("li > .dk-run-item", '[aria-current="step"]')
  // Spring scrolling (docs/ios_animation.md 4.1) for both boxes: the wheel glides instead of jumping by lines, and the
  // two moves the deck makes itself (a new page starts at its top, the selected step is kept in view) are springs too.
  const railScroll = useSmoothScroll()
  const paneScroll = useSmoothScroll()
  // One stable ref for both jobs, so the 2.5 s poll does not tear the highlight's listeners down and rewire them.
  const railEl = useCallback((el: HTMLOListElement | null) => {
    railRef.current = el; slideRail(el); railScroll.attach(el)
  }, [slideRail, railScroll.attach])
  useEffect(() => {
    const rail = railRef.current
    const row = rail?.querySelector<HTMLElement>('[aria-current="step"]')
    if (!rail || !row) return
    const vertical = rail.scrollHeight > rail.clientHeight + 1
    // The move is a spring, not `scrollTop = x`: the rail glides to the step the run reached instead of snapping.
    if (vertical) {
      const top = row.offsetTop - rail.offsetTop
      if (top < rail.scrollTop) railScroll.scrollTo(top - 8, "y")
      else if (top + row.offsetHeight > rail.scrollTop + rail.clientHeight) railScroll.scrollTo(top + row.offsetHeight - rail.clientHeight + 8, "y")
    } else {
      const left = row.offsetLeft - rail.offsetLeft
      if (left < rail.scrollLeft) railScroll.scrollTo(left - 8, "x")
      else if (left + row.offsetWidth > rail.scrollLeft + rail.clientWidth) railScroll.scrollTo(left + row.offsetWidth - rail.clientWidth + 8, "x")
    }
  }, [idx, pages.length])
  // A new page starts at its top, gliding there rather than cutting.
  const paneEl = paneScroll.attach
  useEffect(() => { paneScroll.scrollTo(0) }, [idx])
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null
      if (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return
      if (e.key === "ArrowDown" || e.key === "ArrowRight") { go(idx + 1); e.preventDefault() }
      if (e.key === "ArrowUp" || e.key === "ArrowLeft") { go(idx - 1); e.preventDefault() }
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  })

  const fileRow = (f: FileOut, where: string) => {
    const k = `${where}:${f.name}`
    const open = openFile === k
    return (
      <li key={k} data-open={open ? "true" : "false"}>
        <div className="dg-way-filerow">
          <span className="dg-way-fname">{f.name}</span>
          <span className="dg-way-fsize">{kb(f.size_bytes)}</span>
          {ex?.runId && (
            <span className="dg-way-facts">
              <button type="button" onClick={() => setOpenFile(open ? null : k)} aria-expanded={open}>{open ? "Hide" : "View"}</button>
              <a href={fileUrl(ex.runId, f.name)} download={f.name}>Download</a>
            </span>
          )}
        </div>
        {open && ex?.runId && <FileViewer runId={ex.runId} file={files.find((x) => x.name === f.name) || f} />}
      </li>
    )
  }

  const statusLine = !ex ? "Opening…"
    : ex.status === "starting" ? "Starting on this computer…"
    : ex.status === "needs_you" ? "waiting for your permission (see the Inbox)"
    : ex.status === "running" ? `running on this computer${ex.step ? ` · step ${ex.step}` : ""}`
    : ex.status === "waiting_human" ? "waiting on you"
    : ex.status === "done" ? "finished" : ex.status === "cancelled" ? "cancelled" : "stopped"
  // kell's instructions to the engine are never shown to the person as if they were the run's problem.
  const shownError = ex?.error && /^report the step's result as output=/i.test(ex.error)
    ? "A step finished without handing back its result." : ex?.error
  // What kell said about the purchase once the run ended (backend way_runs._settle_purchase): not charged and can run
  // again, or a refund on its way (owner, 2026-12-04). Shown once, not twice when it is also the local error.
  const outcome = finished && run?.error && run.error !== ex?.error ? run.error : null

  // The answer box, inside the step that asked (owner, 2026-12-04: one place to look, not a form under the deck).
  const pauseCard = waiting && run?.waiting_on ? (
    <section className="dg-way-pause dk-run-ask" data-kind={run.waiting_on.kind || undefined} aria-label="This step needs you">
      {run.waiting_on.kind === "question" ? (
        <>
          <h2>Step {run.waiting_on.order} needs to know</h2>
          <p className="dg-way-pause-title">{run.waiting_on.description}</p>
        </>
      ) : (
        <>
          <h2>Waiting on you</h2>
          <p className="dg-way-pause-title">{run.waiting_on.title}</p>
          {run.waiting_on.description && <p className="dg-way-note">{run.waiting_on.description}</p>}
        </>
      )}
      <form className="dg-way-pause-form" onSubmit={(e) => {
        e.preventDefault()
        if (run.waiting_on?.kind === "question" && !note.trim() && answerFiles.length === 0) {
          setError("Answer the question, or attach a file."); return
        }
        void (async () => {
          const given = answerFiles.length ? await asGiven(answerFiles) : undefined
          await act("answer", { note, files: given })
          setNote(""); setAnswerFiles([])
        })()
      }}>
        <label htmlFor="dk-exec-note">{run.waiting_on.kind === "question" ? "Your answer" : "What you did or decided"}</label>
        <textarea id="dk-exec-note" value={note} onChange={(e) => setNote(e.target.value)} rows={3}
          placeholder={run.waiting_on.kind === "question" ? "Answer in your own words" : "A line or two is enough"} />
        <div className="dk-run-ask-row">
          <Attach id="dk-exec-answer-files" files={answerFiles} onChange={setAnswerFiles} />
          <button type="submit" className="dg-way-start" disabled={busy}>
            {busy ? "Continuing…" : run.waiting_on.kind === "question" ? "Answer and continue" : "Continue"}
          </button>
        </div>
      </form>
    </section>
  ) : null

  const pageBody = (p: Page | undefined) => {
    if (!p) return null
    if (p.kind === "inputs") return (
      <article key="inputs" className="dk-run-page" data-dir={dir} aria-label="What this run was given">
        <div className="dg-way-slide-top"><span className="dg-way-kind">inputs</span></div>
        <h2 className="dg-way-slide-title">What this run was given</h2>
        {(run?.input || "").trim() && <div className="dg-way-slide-out"><Markdown text={run!.input!} /></div>}
        {given.length > 0 && (
          <dl className="dg-way-given">
            {given.map((g) => (<div key={`${g.step}.${g.label}`}><dt>{g.label}<span className="dg-way-stepof">step {g.step}</span></dt><dd>{g.value}</dd></div>))}
          </dl>
        )}
        {additions.length > 0 && (
          <section className="dg-way-used">
            <h3>Given along the way</h3>
            <ul className="dg-way-additions">
              {additions.map((a, i) => (
                <li key={i}>
                  <span className="dk-run-meta">
                    {a.kind === "attachment" ? "At the start" : a.kind === "answer" ? `Answer · step ${a.order}`
                      : a.kind === "given" ? `With step ${a.order}` : "Added"}
                  </span>
                  {a.question && <span className="dg-way-note">Asked: {a.question}</span>}
                  {a.text && <span className="dg-way-addition-text">{a.text}</span>}
                  {(a.files || []).map((f) => <span key={f.name} className="dg-way-fname">{f.name}</span>)}
                </li>
              ))}
            </ul>
          </section>
        )}
      </article>
    )
    if (p.kind === "results") return (
      <article key="results" className="dk-run-page" data-dir={dir} aria-label="What this run produced">
        <div className="dg-way-slide-top">
          <span className="dg-way-kind">{ex?.status === "done" ? "results" : "so far"}</span>
          <span className="dg-way-slide-count">ran on this computer</span>
        </div>
        <h2 className="dg-way-slide-title">{ex?.status === "done" ? "What this run produced" : "What it produced before it stopped"}</h2>
        {files.length > 0 ? (
          <section className="dk-run-files">
            <div className="dk-run-files-head">
              <h3>Files ({files.length})</h3>
              {files.length > 1 && ex?.runId && (
                <a className="dg-way-all" href={`/api/way-artifact?run=${encodeURIComponent(ex.runId)}`} download="way-output.zip">Download all</a>
              )}
            </div>
            <ul className="dg-way-files">{files.map((f) => fileRow(f, "results"))}</ul>
          </section>
        ) : <p className="dg-way-note">No files. Each step&apos;s own text is on its page.</p>}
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
            <ul className="dg-way-refused">{refused.map((r) => (<li key={r.name}><span className="dg-way-fname">{r.name}</span><span className="dg-way-fsize">{r.why}</span></li>))}</ul>
          </section>
        )}
      </article>
    )
    const s = p.step!
    const i = steps.findIndex((x) => x.n === s.n)
    const wrote = outputs.find((o) => o.order === s.n)
    const st = stateOf(s.n)
    const asks = s.kind === "human" || s.by === "you" || wrote?.actor === "human"
    const question = asks && !(waiting && waitingOrder === s.n) ? (s.description || "") : ""
    const gave = Object.entries(s.supplied || {})
    const reads = (s.imports || []).filter(Boolean)
    return (
      <article key={`s${s.n}`} className="dk-run-page" data-dir={dir} data-state={st} aria-label={`Step ${i + 1} of ${total}: ${s.title}`}>
        <div className="dg-way-slide-top">
          <span className="dk-run-meta">Step {i + 1} of {total}</span>
          {asks ? <span className="dg-way-kind">you</span>
            : s.by === "kell" ? <span className="dg-way-kind">kell</span>
            : <span className="dg-way-kind">this computer</span>}
          {st === "review" && <span className="dg-way-kind" data-tone="review">waiting on you</span>}
          {st === "running" && <span className="dg-way-kind">running</span>}
        </div>
        <h2 className="dg-way-slide-title">{s.title}</h2>
        {st === "review" && pauseCard}
        {(question || gave.length > 0 || reads.length > 0) && (
          <section className="dg-way-used" aria-label="What this step used">
            {question && <p className="dg-way-ask"><span className="dg-way-kind">asks you</span>{question}</p>}
            {gave.length > 0 && (
              <dl className="dg-way-given">{gave.map(([k, v]) => (<div key={k}><dt>{s.inputs?.find((d) => d.key === k)?.label || k}</dt><dd>{v}</dd></div>))}</dl>
            )}
            {reads.length > 0 && <p className="dg-way-reads">Read {reads.map((r, ri) => (<span key={r}>{ri ? ", " : ""}<span className="dg-way-fname">{r}</span></span>))} from earlier steps</p>}
          </section>
        )}
        {asks && wrote?.output && <p className="dk-run-meta">Your answer</p>}
        {wrote?.output
          ? <div className="dg-way-slide-out dk-run-out"><Markdown text={wrote.output} /></div>
          : st !== "review" && <p className="dg-way-note">
              {st === "running" ? "Working on this step on this computer…" : "No output from this step yet."}
            </p>}
        {(wrote?.files?.length ?? 0) > 0 && (
          <section className="dk-run-files">
            <h3>Files from this step</h3>
            <ul className="dg-way-files">{wrote!.files!.map((f) => fileRow(f, `s${s.n}`))}</ul>
          </section>
        )}
        {(wrote?.files_refused?.length ?? 0) > 0 && (
          <ul className="dg-way-refused">{wrote!.files_refused!.map((r) => (<li key={r.name}><span className="dg-way-fname">{r.name}</span><span className="dg-way-fsize">{r.why}</span></li>))}</ul>
        )}
      </article>
    )
  }

  const onWaitingStep = page?.step && waitingOrder === page.step.n

  return (
    <section className="dk-run" data-full={full ? "on" : undefined}
      aria-label={ex ? `${ex.title}: execution` : "Execution"}>
      <header className="dk-run-head">
        <div className="dk-run-title">
          {ex && <h2>{ex.title}</h2>}
          <p className="dg-way-sub" data-live={ex && (ex.status === "running" || ex.status === "starting") ? "on" : undefined}>{total > 0 ? `${done} of ${total} steps done · ` : ""}{statusLine}</p>
        </div>
        <span className="dk-exec-actions">
          {onBack && (
            <button type="button" className="dk-exec-ic" onClick={onBack} aria-label="Back to chats" title="Back to chats">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M15 18l-6-6 6-6" /></svg>
            </button>
          )}
          {ex && onOpenChat && (
            <button type="button" className="dk-exec-ic" onClick={() => onOpenChat(ex.directory)} aria-label="Open its folder" title="Open its folder">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" /></svg>
            </button>
          )}
          {onToggleFull && (
            <button type="button" className="dk-exec-ic" aria-pressed={full} onClick={onToggleFull}
              aria-label={full ? "Exit full screen" : "Full screen"} title={full ? "Exit full screen (Esc)" : "Full screen"}>
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                {full ? <path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5" /> : <path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" />}
              </svg>
            </button>
          )}
          {live && <button type="button" className="dg-way-swap" disabled={busy} onClick={() => void act("cancel")}>Stop</button>}
        </span>
        {total > 0 && (
          <div className="dg-way-bar" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
            <span style={{ transform: `scaleX(${pct / 100})` }} />
          </div>
        )}
      </header>

      {(runErr || shownError || outcome || error || (waiting && !onWaitingStep && waitingOrder != null)) && (
        <div className="dk-run-notes">
          {runErr && <p className="dg-way-error" role="alert">kell could not be reached for this run: {runErr}</p>}
          {shownError && <p className="dg-way-error" role="alert">{shownError}</p>}
          {outcome && <p className="dk-run-outcome" role="status">{outcome}</p>}
          {error && <p className="dg-way-error" role="alert">{error}</p>}
          {waiting && !onWaitingStep && waitingOrder != null && (
            <button type="button" className="dk-run-banner" onClick={() => { setAt(waitingOrder); setDriven(false) }}>
              <span className="dg-way-kind" data-tone="review">needs you</span>
              Step {waitingOrder} is waiting for your answer. Go to it
            </button>
          )}
        </div>
      )}

      {!run && !runErr && <p className="dg-way-note dk-run-loading">{ex?.status === "starting" ? "Asking kell for the Way's steps…" : "Reading this run…"}</p>}

      {pages.length > 0 && (
        <div className="dk-run-body">
          <nav className="dk-run-rail" aria-label="Steps">
            <ol ref={railEl}>
              {pages.map((p, pi) => {
                const st = p.step ? stateOf(p.step.n) : undefined
                return (
                  <li key={p.key} style={{ "--i": pi } as CSSProperties}>
                    <button type="button" className="dk-run-item" aria-current={pi === idx ? "step" : undefined}
                      data-state={st} data-extra={p.step ? undefined : "true"} onClick={() => go(pi)}
                      title={p.step ? `Step ${p.step.n}: ${p.step.title}` : undefined}>
                      <span className="dk-run-mark" aria-hidden="true">
                        {p.kind === "inputs" ? "↳" : p.kind === "results" ? "★" : st === "done" ? "✓" : p.step!.n}
                      </span>
                      <span className="dk-run-label">
                        {p.kind === "inputs" ? "Inputs" : p.kind === "results" ? `Results${files.length ? ` · ${files.length} files` : ""}` : p.step!.title}
                      </span>
                      {st === "review" && <span className="dk-run-flag">you</span>}
                    </button>
                  </li>
                )
              })}
            </ol>
          </nav>

          <div className="dk-run-pane">
            <div className="dk-run-scroll" ref={paneEl}>
              {pageBody(page)}
              <div className="dk-run-pager">
                <button type="button" className="dg-way-swap" onClick={() => go(idx - 1)} disabled={idx === 0}>← Previous</button>
                <button type="button" className="dg-way-swap" onClick={() => go(idx + 1)} disabled={idx === pages.length - 1}>Next →</button>
              </div>
            </div>

            {/* Anything, any time: copied into the run's folder (inputs/) and sent to kell, so the steps still to run use it. */}
            {(live || waiting) && ex?.runId && (
              <form className="dk-run-compose" onSubmit={(e) => {
                e.preventDefault()
                void (async () => {
                  if (!addText.trim() && addFiles.length === 0) { setError("Write something or attach a file."); return }
                  const given = addFiles.length ? await asGiven(addFiles) : undefined
                  await act("add", { text: addText, files: given })
                  setAddText(""); setAddFiles([]); setAdded("Added. The next steps will use it.")
                })()
              }}>
                <div className="dk-run-compose-row">
                  <textarea id="dk-exec-add" className="dg-way-task" value={addText} rows={1} maxLength={4000}
                    aria-label="Add to this run" onChange={(e) => { setAddText(e.target.value); setAdded(null) }}
                    placeholder="Add a detail, a correction or a file for the steps still to run" />
                  <Attach id="dk-exec-add-files" files={addFiles} onChange={setAddFiles} />
                  <button type="submit" className="dg-way-swap" disabled={busy}>{busy ? "Adding…" : "Add"}</button>
                </div>
                {added && <span className="dg-way-note" role="status">{added}</span>}
              </form>
            )}
          </div>
        </div>
      )}
    </section>
  )
}
