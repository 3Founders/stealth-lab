"use client"
/**
 * A Trial room: the blackboard as a React component instead of an HTML document.
 *
 * The kernel's `workspace.html` is a good document and a poor editor — a person can double-click a
 * `<data>` cell, and that is all. This renders the same state (`snapshot_json`) as typed fields, a
 * DAG of steps, and the run's own controls, and writes back through the same revision check the
 * document uses. The raw document is still one toggle away, so nothing is hidden: the React view is
 * a second view of one truth, not a replacement for it.
 *
 * A stale edit is shown, not swallowed. When the kernel answers `409` the person keeps their typing
 * and is told which revision the run has moved to.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react"

import {
  answerStep,
  editField,
  getCanvasHtml,
  getDocument,
  getTrial,
  isFileInput,
  preflight as fetchPreflight,
  runTrial,
  saveDocuments,
  uploadBlob,
  uploadInputFile,
  type Preflight,
  type Trial,
  type TrialDocument,
  type TrialField,
} from "@/lib/trials"

const POLL_MS = 1500

function rupees(amount: number | undefined | null): string {
  if (amount == null || !Number.isFinite(amount)) return "—"
  return `₹${amount.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`
}

function statusTone(status: string): string {
  switch (status) {
    case "VERIFIED":
      return "ok"
    case "ROLLED_BACK":
    case "FAILED":
      return "bad"
    case "SUSPENDED":
      return "warn"
    default:
      return "live"
  }
}

export default function TrialRoomView({ roomId }: { roomId: string }) {
  const [trial, setTrial] = useState<Trial | null>(null)
  const [doc, setDoc] = useState<TrialDocument | null>(null)
  const [raw, setRaw] = useState<string | null>(null)
  const [view, setView] = useState<"react" | "split" | "raw">("react")
  const [error, setError] = useState<string | null>(null)
  const [conflict, setConflict] = useState<{ revision: number | null; message: string } | null>(null)
  const [busy, setBusy] = useState(false)
  const [publishOpen, setPublishOpen] = useState(false)
  // Before the first run: what the document declares, and what the person typed for it.
  const [preflight, setPreflight] = useState<Preflight | null>(null)
  const [preflightError, setPreflightError] = useState<string | null>(null)
  const [values, setValues] = useState<Record<string, string>>({})
  const [files, setFiles] = useState<Record<string, { name: string; bb: string }>>({})
  const [uploading, setUploading] = useState<string | null>(null)
  const alive = useRef(true)

  const refresh = useCallback(async () => {
    const [t, d] = await Promise.all([getTrial(roomId), getDocument(roomId)])
    if (!alive.current) return
    if (t.kind === "ok") setTrial(t.data)
    if (d.kind === "ok") setDoc(d.data)
    else if (d.kind === "error" && d.status !== 409) setError(d.message)
  }, [roomId])

  useEffect(() => {
    alive.current = true
    void refresh()
    return () => {
      alive.current = false
    }
  }, [refresh])

  // A run that is queued, running or suspended is still moving, so the document is re-read. A
  // terminal run is not polled again: a finished room that keeps asking is a room that never
  // settles. (SSE from the kernel is the next step; the proxy has no event stream yet.)
  useEffect(() => {
    const status = doc?.status
    if (!status || ["VERIFIED", "ROLLED_BACK", "FAILED"].includes(status)) return
    const timer = setInterval(() => void refresh(), POLL_MS)
    return () => clearInterval(timer)
  }, [doc?.status, refresh])

  // The form exists only before the first run: after that the blackboard is the place to correct a
  // value, and the kernel has already seeded the fields from what was submitted.
  useEffect(() => {
    if (!trial || trial.way_run_id) return
    let live = true
    void (async () => {
      const result = await fetchPreflight(roomId)
      if (!live) return
      if (result.kind === "ok") {
        setPreflight(result.data)
        setPreflightError(null)
      } else if (result.kind === "error") {
        setPreflightError(result.message)
      }
    })()
    return () => {
      live = false
    }
  }, [roomId, trial])

  const required = useMemo(
    () => (preflight?.inputs ?? []).filter((input) => input.required),
    [preflight],
  )
  const missing = required.filter((input) => !(files[input.key]?.bb || values[input.key]?.trim()))
  const canRun = Boolean(trial && !trial.way_run_id) ? missing.length === 0 : true

  const onPickFile = async (key: string, file: File) => {
    setUploading(key)
    const result = await uploadInputFile(roomId, file)
    setUploading(null)
    if (result.kind === "ok") setFiles((prev) => ({ ...prev, [key]: { name: result.data.name, bb: result.data.bb } }))
    else if (result.kind === "error") setError(result.message)
  }

  const onEdit = async (key: string, value: unknown) => {
    if (!doc) return
    setConflict(null)
    const result = await editField(roomId, key, value, doc.revision)
    if (result.kind === "ok") setDoc(result.data)
    else if (result.kind === "conflict") setConflict({ revision: result.revision, message: result.message })
    else if (result.kind === "error") setError(result.message)
  }

  const onAnswer = async (coord: string, callbackId: string, payload: Record<string, unknown>) => {
    setBusy(true)
    const result = await answerStep(roomId, coord, callbackId, payload)
    setBusy(false)
    if (result.kind === "error") setError(result.message)
    else void refresh()
  }

  const onRun = async () => {
    if (!canRun) {
      setError(`these inputs are needed first: ${missing.map((input) => input.key).join(", ")}`)
      return
    }
    setBusy(true)
    // A file input is answered with the `bb://` name its upload returned; a text input with the
    // text. The kernel seeds the blackboard from this map before the first step runs.
    const submitted: Record<string, unknown> = { ...values }
    for (const [key, file] of Object.entries(files)) submitted[key] = file.bb
    const result = await runTrial(roomId, submitted)
    setBusy(false)
    if (result.kind === "ok") void refresh()
    else if (result.kind === "error") setError(result.message)
  }

  const onUpload = async (file: File) => {
    const result = await uploadBlob(roomId, file)
    if (result.kind === "ok") {
      setError(null)
      setConflict(null)
      await refresh()
    } else if (result.kind === "error") setError(result.message)
  }

  const onShowRaw = async () => {
    const html = await getCanvasHtml(roomId)
    setRaw(html)
    setView("raw")
  }

  const grouped = useMemo(() => groupFields(doc?.fields ?? {}), [doc?.fields])

  return (
    <main className="tr-page">
      <TrialHeader
        trial={trial}
        doc={doc}
        view={view}
        busy={busy}
        onView={(next) => (next === "raw" ? void onShowRaw() : setView(next))}
        onRun={onRun}
        onPublish={() => setPublishOpen(true)}
        canRun={canRun}
      />

      {error ? (
        <p className="tr-banner tr-banner-bad" role="alert">
          {error}
        </p>
      ) : null}

      {conflict ? (
        <div className="tr-banner tr-banner-warn" role="alert">
          <strong>Someone else moved this run to revision {conflict.revision ?? "?"}.</strong>{" "}
          Your edit was not applied. Copy it, reload, and apply it again — nothing you typed was sent.
          <button type="button" className="tr-link" onClick={() => void refresh()}>
            Reload the blackboard
          </button>
        </div>
      ) : null}

      {view === "raw" ? (
        <section className="tr-raw">
          {raw ? (
            <iframe title="workspace.html" srcDoc={raw} sandbox="" className="tr-raw-frame" />
          ) : (
            <p className="tr-muted">Loading the raw document…</p>
          )}
        </section>
      ) : (
        <div className={view === "split" ? "tr-split" : "tr-single"}>
          {!trial?.way_run_id ? (
            <section className="tr-card tr-inputs">
              <h2>Inputs</h2>
              {preflightError ? (
                <p className="tr-banner tr-banner-bad" role="alert">
                  {preflightError}
                </p>
              ) : null}
              {preflight && preflight.inputs.length === 0 ? (
                <p className="tr-muted">This procedure declares no inputs. Run it when you are ready.</p>
              ) : null}
              {(preflight?.inputs ?? []).map((input) => (
                <label key={input.key} className="tr-input-row">
                  <span className="tr-input-label">
                    <strong>{input.key}</strong>
                    <em className={input.required ? "tr-required" : "tr-optional"}>
                      {input.required ? "required" : "optional"}
                    </em>
                    <small className="tr-muted">
                      {input.type_name} · {input.sensitivity}
                      {input.first_read_by ? ` · read by step ${input.first_read_by}` : ""}
                    </small>
                  </span>
                  {isFileInput(input) ? (
                    <span className="tr-input-file">
                      <input
                        type="file"
                        disabled={uploading === input.key}
                        onChange={(event) => {
                          const file = event.target.files?.[0]
                          if (file) void onPickFile(input.key, file)
                        }}
                      />
                      {uploading === input.key ? (
                        <small className="tr-muted">uploading…</small>
                      ) : files[input.key] ? (
                        <small className="tr-muted">{files[input.key].name} · frozen</small>
                      ) : null}
                    </span>
                  ) : (
                    <input
                      type="text"
                      value={values[input.key] ?? ""}
                      placeholder={input.first_read_by ? `read by step ${input.first_read_by}` : ""}
                      onChange={(event) =>
                        setValues((prev) => ({ ...prev, [input.key]: event.target.value }))
                      }
                    />
                  )}
                </label>
              ))}
              {missing.length > 0 ? (
                <p className="tr-muted">
                  {missing.length} required {missing.length === 1 ? "input" : "inputs"} still empty.
                </p>
              ) : null}
            </section>
          ) : null}

          <section className="tr-card">
            <h2>Steps</h2>
            {doc ? (
              <StepsTable
                steps={doc.steps}
                suspended={doc.suspended}
                busy={busy}
                onAnswer={onAnswer}
              />
            ) : (
              <p className="tr-muted">Waiting for the first document…</p>
            )}
          </section>

          <section className="tr-card">
            <h2>Blackboard</h2>
            {doc ? (
              <FieldsEditor grouped={grouped} onEdit={onEdit} onUpload={onUpload} />
            ) : (
              <p className="tr-muted">No fields yet.</p>
            )}
          </section>

          {view === "split" ? (
            <section className="tr-card">
              <h2>workspace.html</h2>
              {raw ? (
                <iframe title="workspace.html" srcDoc={raw} sandbox="" className="tr-raw-frame" />
              ) : (
                <button type="button" className="tr-button" onClick={() => void onShowRaw()}>
                  Load the raw document
                </button>
              )}
            </section>
          ) : null}
        </div>
      )}

      {publishOpen ? (
        <PublishDrawer
          roomId={roomId}
          trial={trial}
          onClose={() => setPublishOpen(false)}
          onSaved={() => void refresh()}
        />
      ) : null}
    </main>
  )
}

// ------------------------------------------------------------------ header

function TrialHeader({
  trial,
  doc,
  view,
  busy,
  onView,
  onRun,
  onPublish,
  canRun,
}: {
  trial: Trial | null
  doc: TrialDocument | null
  view: "react" | "split" | "raw"
  busy: boolean
  onView: (view: "react" | "split" | "raw") => void
  onRun: () => void
  onPublish: () => void
  canRun: boolean
}) {
  const status = doc?.status ?? "—"
  const escrow = doc?.escrow
  return (
    <header className="tr-header">
      <div className="tr-title">
        <h1>{doc?.title || trial?.source_github_url || "Trial"}</h1>
        <div className="tr-meta">
          <span className="tr-pill" data-tone={statusTone(status)}>
            {status}
          </span>
          <span className="tr-muted">revision {doc?.revision ?? 0}</span>
          {escrow ? (
            <span className="tr-muted">
              escrow {rupees(escrow.locked_inr)} locked · {rupees(escrow.settled_inr)} spent
            </span>
          ) : null}
          {trial?.source_github_url ? (
            <span className="tr-source">
              {trial.source_github_url.replace("https://github.com/", "")}
              {trial.commit_sha ? ` @ ${trial.commit_sha.slice(0, 7)}` : ""}
              {trial.spdx ? <em className="tr-spdx">{trial.spdx}</em> : null}
            </span>
          ) : null}
        </div>
      </div>
      <div className="tr-actions">
        <div className="tr-toggle" role="group" aria-label="View">
          {(["react", "split", "raw"] as const).map((option) => (
            <button
              key={option}
              type="button"
              className={view === option ? "is-on" : ""}
              onClick={() => onView(option)}
            >
              {option === "react" ? "Blackboard" : option === "split" ? "Split" : "workspace.html"}
            </button>
          ))}
        </div>
        <button type="button" className="tr-button" disabled={busy} onClick={onRun}>
          {busy ? "Working…" : "Run"}
        </button>
        <button type="button" className="tr-button tr-button-ghost" onClick={onPublish}>
          Documents
        </button>
      </div>
    </header>
  )
}

// ------------------------------------------------------------------ steps

function StepsTable({
  steps,
  suspended,
  busy,
  onAnswer,
}: {
  steps: TrialDocument["steps"]
  suspended: TrialDocument["suspended"]
  busy: boolean
  onAnswer: (coord: string, callbackId: string, payload: Record<string, unknown>) => void
}) {
  return (
    <table className="tr-steps">
      <thead>
        <tr>
          <th>#</th>
          <th>Step</th>
          <th>Status</th>
          <th>After</th>
        </tr>
      </thead>
      <tbody>
        {steps.map((step) => {
          const waiting = suspended.find((item) => item.coord === step.coord)
          return (
            <tr key={step.coord} data-status={step.status}>
              <td className="tr-coord">{step.coord}</td>
              <td>
                <div className="tr-step-label">{step.label}</div>
                {waiting ? (
                  <HumanForm coord={step.coord} callbackId={waiting.callback_id} busy={busy} onAnswer={onAnswer} />
                ) : null}
              </td>
              <td>
                <span className="tr-pill" data-tone={step.status === "DONE" ? "ok" : step.status === "FAILED" ? "bad" : "live"}>
                  {step.status}
                </span>
              </td>
              <td className="tr-muted">{step.depends_on.length ? step.depends_on.join(", ") : "—"}</td>
            </tr>
          )
        })}
      </tbody>
    </table>
  )
}

function HumanForm({
  coord,
  callbackId,
  busy,
  onAnswer,
}: {
  coord: string
  callbackId: string
  busy: boolean
  onAnswer: (coord: string, callbackId: string, payload: Record<string, unknown>) => void
}) {
  const [reviewed, setReviewed] = useState(false)
  const [notes, setNotes] = useState("")
  return (
    <form
      className="tr-form"
      onSubmit={(event) => {
        event.preventDefault()
        onAnswer(coord, callbackId, { reviewed, notes })
      }}
    >
      <label>
        <input type="checkbox" checked={reviewed} onChange={(event) => setReviewed(event.target.checked)} /> reviewed
      </label>
      <input
        type="text"
        placeholder="notes"
        value={notes}
        onChange={(event) => setNotes(event.target.value)}
      />
      <button type="submit" className="tr-button" disabled={busy}>
        Answer
      </button>
    </form>
  )
}

// ------------------------------------------------------------------ fields

function groupFields(fields: Record<string, TrialField>) {
  const groups: Record<string, [string, TrialField][]> = {}
  for (const [key, field] of Object.entries(fields)) {
    const section = field.section || "fields"
    ;(groups[section] ??= []).push([key, field])
  }
  return groups
}

function FieldsEditor({
  grouped,
  onEdit,
  onUpload,
}: {
  grouped: Record<string, [string, TrialField][]>
  onEdit: (key: string, value: unknown) => void
  onUpload: (file: File) => void
}) {
  return (
    <div className="tr-fields">
      {Object.entries(grouped).map(([section, entries]) => (
        <section key={section}>
          <h3>{section}</h3>
          {entries.map(([key, field]) => (
            <FieldRow key={key} name={key} field={field} onEdit={onEdit} />
          ))}
        </section>
      ))}
      <label className="tr-upload">
        Attach a file
        <input
          type="file"
          onChange={(event) => {
            const file = event.target.files?.[0]
            if (file) onUpload(file)
          }}
        />
      </label>
    </div>
  )
}

function FieldRow({
  name,
  field,
  onEdit,
}: {
  name: string
  field: TrialField
  onEdit: (key: string, value: unknown) => void
}) {
  const [draft, setDraft] = useState<string>(() =>
    typeof field.value === "string" ? field.value : JSON.stringify(field.value),
  )
  const [editing, setEditing] = useState(false)
  const locked = field.sensitivity === "PRIVATE"

  const commit = () => {
    setEditing(false)
    let parsed: unknown = draft
    try {
      parsed = JSON.parse(draft)
    } catch {
      parsed = draft
    }
    onEdit(name, parsed)
  }

  return (
    <div className="tr-field" data-sensitivity={field.sensitivity}>
      <div className="tr-field-head">
        <span className="tr-field-name">{field.label || name}</span>
        <span className="tr-badge" data-level={field.sensitivity}>
          {field.sensitivity}
        </span>
        {field.pinned ? <span className="tr-badge" data-level="pinned">pinned</span> : null}
        <span className="tr-muted">{field.author}</span>
      </div>
      {locked ? (
        <p className="tr-muted">private — masked until an authorised reader opens it</p>
      ) : editing ? (
        <div className="tr-field-edit">
          <input value={draft} onChange={(event) => setDraft(event.target.value)} autoFocus />
          <button type="button" className="tr-button" onClick={commit}>
            Save
          </button>
          <button type="button" className="tr-link" onClick={() => setEditing(false)}>
            Cancel
          </button>
        </div>
      ) : (
        <button type="button" className="tr-field-value" onClick={() => setEditing(true)}>
          {draft || <em>empty</em>}
        </button>
      )}
    </div>
  )
}

// ------------------------------------------------------------------ publish

function PublishDrawer({
  roomId,
  trial,
  onClose,
  onSaved,
}: {
  roomId: string
  trial: Trial | null
  onClose: () => void
  onSaved: () => void
}) {
  const [procedure, setProcedure] = useState(trial?.procedure_md ?? "")
  const [goal, setGoal] = useState(trial?.goal_md ?? "")
  const [note, setNote] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const save = async () => {
    setBusy(true)
    const result = await saveDocuments(roomId, procedure, goal)
    setBusy(false)
    setNote(result.kind === "ok" ? "Saved. Run again to use the edited documents." : "That did not save.")
    if (result.kind === "ok") onSaved()
  }

  return (
    <aside className="tr-drawer" aria-label="Documents">
      <div className="tr-drawer-head">
        <h2>Documents</h2>
        <button type="button" className="tr-link" onClick={onClose}>
          Close
        </button>
      </div>
      <label className="tr-drawer-label">
        procedure.md
        <textarea value={procedure} onChange={(event) => setProcedure(event.target.value)} rows={14} />
      </label>
      <label className="tr-drawer-label">
        goal.md
        <textarea value={goal} onChange={(event) => setGoal(event.target.value)} rows={10} />
      </label>
      {note ? <p className="tr-muted">{note}</p> : null}
      <div className="tr-drawer-actions">
        <button type="button" className="tr-button" disabled={busy} onClick={save}>
          {busy ? "Saving…" : "Save"}
        </button>
        <button type="button" className="tr-button tr-button-ghost" disabled title="Publishing lands with the licence gate's marketplace path">
          Publish to Marketplace
        </button>
      </div>
      <p className="tr-muted">
        Publishing is disabled until the licence gate is wired to the catalogue: a Way that is listed
        must carry its SPDX text and its upstream royalty, and neither is stored on a trial yet.
      </p>
    </aside>
  )
}
