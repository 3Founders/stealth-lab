"use client"
/**
 * Paste a GitHub URL, get a Trial room.
 *
 * The licence gate answers `403 LICENSE_REQUIRED` for a repository that may be tried but not sold,
 * and that is shown as an answer rather than an error: the import still happened, and the person is
 * told why the Way cannot be listed yet.
 *
 * This is a native <dialog>, the same sheet pattern as Settings and Add agent: the backdrop fades,
 * the panel rises on the site's Apple curve, Esc closes it, and focus stays inside. The body is the
 * only scroll container, with `overscroll-behavior: contain` so a trackpad gesture cannot pull the
 * page behind it (docs/ios_animation.md §4.1 and §4.4).
 */
import { useRouter } from "next/navigation"
import { useEffect, useRef, useState } from "react"

import { importGithub } from "@/lib/trials"

export default function GithubImportDialog({ label = "Import from GitHub", defaultMode = "trial" }: {
  label?: string
  /** The page decides what an import is for: a trial from the catalogue, a publication from /submit. */
  defaultMode?: "trial" | "publish_way"
}) {
  const router = useRouter()
  const dialog = useRef<HTMLDialogElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const timer = useRef<number | null>(null)
  const [open, setOpen] = useState(false)
  const [url, setUrl] = useState("")
  const [mode, setMode] = useState<"trial" | "publish_way">(defaultMode)
  const [sandbox, setSandbox] = useState<"agent37" | "daytona" | "docker">("agent37")
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  /** A licence refusal: not an error, a different outcome, so it gets its own block. */
  const [license, setLicense] = useState<{ message: string; roomUrl: string | null } | null>(null)

  useEffect(() => {
    const d = dialog.current
    if (!d) return
    if (open && !d.open) {
      d.showModal()
      requestAnimationFrame(() => input.current?.focus())
    }
    if (!open && d.open) d.close()
  }, [open])

  useEffect(() => () => {
    if (timer.current !== null) window.clearTimeout(timer.current)
  }, [])

  const openDialog = () => {
    if (timer.current !== null) {
      window.clearTimeout(timer.current)
      timer.current = null
    }
    setOpen(true)
  }

  function close() {
    const d = dialog.current
    if (!d || !d.open) {
      setOpen(false)
      return
    }
    const calm = typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches
    d.setAttribute("data-closing", "")
    timer.current = window.setTimeout(() => {
      d.removeAttribute("data-closing")
      setOpen(false)
    }, calm ? 0 : 240)
  }

  const submit = async () => {
    if (!url.trim() || busy) return
    setBusy(true)
    setMessage(null)
    setLicense(null)
    const result = await importGithub(url.trim(), mode, sandbox)
    setBusy(false)
    if (result.kind === "ok") {
      // A Way runs in its room, not on the old trial screen (S05 §3.10.3). The server names the URL; the fallback
      // builds the same one from the id, so an older server still lands in the right place.
      router.push(result.data.room_url || `/chat?room=${encodeURIComponent(result.data.room_id)}`)
      return
    }
    if (result.kind === "unauthenticated") {
      setMessage("Sign in first. A trial belongs to an account.")
      return
    }
    if (result.kind === "error" && (result.status === 403 || result.code === "LICENSE_REQUIRED")) {
      // Distinct from a generic failure: nothing is broken, this repository's licence does not permit sale. Say so,
      // and offer the room when the server made one, so the person can still try it.
      setLicense({ message: result.message, roomUrl: result.roomUrl ?? null })
      return
    }
    setMessage(result.message)
  }

  return (
    <>
      <button type="button" className="btn-line gi-trigger" onClick={openDialog}>
        {label}
      </button>
      <dialog
        ref={dialog}
        className="gi-dialog"
        data-lenis-prevent
        aria-labelledby="gi-title"
        aria-describedby="gi-fine"
        onCancel={(event) => { event.preventDefault(); close() }}
        onClick={(event) => { if (event.target === dialog.current) close() }}
      >
        <form className="gi-frame" onSubmit={(event) => { event.preventDefault(); void submit() }}>
          <header className="gi-head">
            <div>
              <p className="gi-kicker">{mode === "publish_way" ? "Publish a Way" : "New trial room"}</p>
              <h2 id="gi-title">Import from GitHub</h2>
            </div>
            <button type="button" className="gi-close" onClick={close} aria-label="Close">
              Close
            </button>
          </header>

          <div className="gi-body">
            <label className="gi-field">
              <span>Repository or file URL</span>
              <input
                ref={input}
                type="url"
                placeholder="https://github.com/owner/repo"
                value={url}
                onChange={(event) => setUrl(event.target.value)}
                autoComplete="url"
                spellCheck={false}
              />
            </label>

            <div className="gi-row">
              <label className="gi-field">
                <span>Mode</span>
                <select value={mode} onChange={(event) => setMode(event.target.value as "trial" | "publish_way")}>
                  <option value="trial">Trial: private, nothing listed</option>
                  <option value="publish_way">Publish: needs a licence that permits sale</option>
                </select>
              </label>
              <label className="gi-field">
                <span>Sandbox</span>
                <select
                  value={sandbox}
                  onChange={(event) => setSandbox(event.target.value as "agent37" | "daytona" | "docker")}
                >
                  <option value="agent37">Agent37</option>
                  <option value="daytona">Daytona</option>
                  <option value="docker">Docker</option>
                </select>
              </label>
            </div>

            {license ? (
              <div className="gi-license" role="status">
                <p className="gi-license-head">This repository cannot be published</p>
                <p>{license.message || "Its licence does not permit sale."}</p>
                {license.roomUrl && (
                  <p>
                    You can still try it:{" "}
                    <a href={license.roomUrl}>open the trial room</a>.
                  </p>
                )}
              </div>
            ) : null}
            {message ? <p className="gi-note" role="alert">{message}</p> : null}

            <p className="gi-fine" id="gi-fine">
              The commit is pinned before anything is read, so the trial keeps working when the branch moves.
              A repository with no licence can be tried and cannot be published.
            </p>
          </div>

          <footer className="gi-foot">
            <button type="button" className="btn-line" onClick={close}>Cancel</button>
            <button type="submit" className="btn-ink" disabled={busy || !url.trim()}>
              {busy ? "Resolving the commit…" : "Import"}
            </button>
          </footer>
        </form>
      </dialog>
    </>
  )
}
