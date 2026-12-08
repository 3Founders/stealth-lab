"use client"
/**
 * Start a trial from a document, without a repository.
 *
 * The GitHub importer is one way into a trial; this is the other. It exists because a trial is a
 * pair of documents — a `.procedure.md` and optionally a `.goal` — and nothing about that requires
 * a commit. It is also the only way to try a document you are still writing.
 *
 * The page does not parse what you paste. It sends it, and the trial page asks the kernel what the
 * document needs (its inputs and steps) — one parser, the kernel's.
 */
import { useRouter } from "next/navigation"
import { useState } from "react"

import { createTrial } from "@/lib/trials"

const SAMPLE = `---
htn_type: procedure
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 10
---
# Summarise a note

## Inputs

- \`note\`: text

## Steps

1. [Summarise][model][https://api.deepinfra.com/v1/openai/chat/completions]
   - trust: PinnedDomain
   - max_cost_inr: 2
   - model_name: meta-llama/Llama-3.3-70B-Instruct
   - system: "You read short notes. Answer only from the text you are given."
   - prompt: |
       Summarise this note in two lines.

       {{note}}
   - inputs: { note: $.note }
   - outputs: { summary: $.text }
`

export default function NewTrialPage() {
  const router = useRouter()
  const [procedure, setProcedure] = useState("")
  const [goal, setGoal] = useState("")
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async () => {
    if (!procedure.trim()) return
    setBusy(true)
    setError(null)
    const result = await createTrial(procedure, goal.trim() || undefined)
    setBusy(false)
    if (result.kind === "ok") {
      router.push(`/trial/${result.data.room_id}`)
      return
    }
    if (result.kind === "unauthenticated") {
      setError("Sign in first — a trial belongs to an account.")
      return
    }
    setError(result.message)
  }

  return (
    <main className="tr-page">
      <header className="tr-header">
        <div className="tr-title">
          <h1>New trial</h1>
          <div className="tr-meta">
            <span className="tr-muted">
              Paste a procedure. The kernel parses it, and the trial page asks what inputs it needs.
            </span>
          </div>
        </div>
        <div className="tr-actions">
          <button type="button" className="tr-button" disabled={busy || !procedure.trim()} onClick={submit}>
            {busy ? "Opening…" : "Open the trial"}
          </button>
        </div>
      </header>

      {error ? (
        <p className="tr-banner tr-banner-bad" role="alert">
          {error}
        </p>
      ) : null}

      <section className="tr-card">
        <h2>Procedure</h2>
        <p className="tr-muted">
          A <code>.procedure.md</code>.{" "}
          <button type="button" className="tr-link" onClick={() => setProcedure(SAMPLE)}>
            Use the sample
          </button>
        </p>
        <textarea
          className="tr-textarea"
          rows={22}
          spellCheck={false}
          value={procedure}
          onChange={(event) => setProcedure(event.target.value)}
          placeholder="---&#10;htn_type: procedure&#10;---"
        />
      </section>

      <section className="tr-card">
        <h2>Goal (optional)</h2>
        <p className="tr-muted">
          The contract the procedure has to satisfy. Leave it empty for a procedure with no
          machine-checkable gate — a trial does not need one.
        </p>
        <textarea
          className="tr-textarea"
          rows={10}
          spellCheck={false}
          value={goal}
          onChange={(event) => setGoal(event.target.value)}
          placeholder="---&#10;htn_type: goal&#10;---"
        />
      </section>
    </main>
  )
}
