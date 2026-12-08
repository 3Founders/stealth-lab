"use client"
/**
 * Paste a GitHub URL, get a Trial room.
 *
 * The licence gate answers `403 LICENSE_REQUIRED` for a repository that may be tried but not sold,
 * and that is shown as an answer rather than an error: the import still happened, and the person is
 * told why the Way cannot be listed yet.
 */
import { useRouter } from "next/navigation"
import { useState } from "react"

import { importGithub } from "@/lib/trials"

export default function GithubImportDialog({ label = "Import from GitHub", defaultMode = "trial" }: {
  label?: string
  /** The page decides what an import is for: a trial from the catalogue, a publication from /submit. */
  defaultMode?: "trial" | "publish_way"
}) {
  const router = useRouter()
  const [open, setOpen] = useState(false)
  const [url, setUrl] = useState("")
  const [mode, setMode] = useState<"trial" | "publish_way">(defaultMode)
  const [sandbox, setSandbox] = useState<"agent37" | "daytona" | "docker">("agent37")
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<string | null>(null)

  const submit = async () => {
    if (!url.trim()) return
    setBusy(true)
    setMessage(null)
    const result = await importGithub(url.trim(), mode, sandbox)
    setBusy(false)
    if (result.kind === "ok") {
      router.push(`/trial/${result.data.room_id}`)
      return
    }
    if (result.kind === "unauthenticated") {
      setMessage("Sign in first — a trial belongs to an account.")
      return
    }
    setMessage(result.message)
  }

  if (!open) {
    return (
      <button type="button" className="tr-button" onClick={() => setOpen(true)}>
        {label}
      </button>
    )
  }

  return (
    <div className="tr-drawer" role="dialog" aria-label="Import from GitHub">
      <div className="tr-drawer-head">
        <h2>Import from GitHub</h2>
        <button type="button" className="tr-link" onClick={() => setOpen(false)}>
          Close
        </button>
      </div>
      <label className="tr-drawer-label">
        Repository or file URL
        <input
          type="url"
          placeholder="https://github.com/owner/repo"
          value={url}
          onChange={(event) => setUrl(event.target.value)}
          autoFocus
        />
      </label>
      <label className="tr-drawer-label">
        Mode
        <select value={mode} onChange={(event) => setMode(event.target.value as "trial" | "publish_way")}>
          <option value="trial">Trial — private, nothing listed</option>
          <option value="publish_way">Publish — requires a licence that permits sale</option>
        </select>
      </label>
      <label className="tr-drawer-label">
        Sandbox
        <select
          value={sandbox}
          onChange={(event) => setSandbox(event.target.value as "agent37" | "daytona" | "docker")}
        >
          <option value="agent37">Agent37</option>
          <option value="daytona">Daytona</option>
          <option value="docker">Docker</option>
        </select>
      </label>
      {message ? <p className="tr-banner tr-banner-warn">{message}</p> : null}
      <div className="tr-drawer-actions">
        <button type="button" className="tr-button" disabled={busy || !url.trim()} onClick={submit}>
          {busy ? "Resolving the commit…" : "Import"}
        </button>
      </div>
      <p className="tr-muted">
        The commit is pinned before anything is read, so the trial keeps working when the branch moves.
        A repository with no licence can be tried and cannot be published.
      </p>
    </div>
  )
}
