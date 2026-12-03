// GET  /api/executions            -> { executions }                 the list, newest first
// GET  /api/executions?id=<id>    -> { execution, run }             one, with the run's steps, outputs and files
// POST /api/executions {action: "start", submissionId, title, input, files?} -> { execution }
// POST /api/executions {action: "answer", id, note, files?}         -> { execution }   a person's step or a step's question
// POST /api/executions {action: "add", id, text, files?}            -> { execution }   anything, while it runs
//   files: [{name, b64}] -- the person's own files; copied into the run's folder (inputs/) and sent to kell
// POST /api/executions {action: "cancel" | "remove", id}            -> { execution }
//
// The page's door to lib/executions.ts, which runs on the server (it reads the sign-in and drives the engine).
import { NextResponse } from "next/server"

import { addToExecution, answerStep, cancelExecution, getExecution, listExecutions, removeExecution, resumeExecutions, runView,
  startExecution } from "@/lib/executions"

export const dynamic = "force-dynamic"

let resumed = false

/** [{name, b64}] from the page, or undefined: anything else is dropped rather than written to disk. */
function givenFiles(raw: unknown): { name: string; b64: string }[] | undefined {
  if (!Array.isArray(raw)) return undefined
  const out = raw.filter((f) => f && typeof f.name === "string" && typeof f.b64 === "string")
    .map((f) => ({ name: String(f.name), b64: String(f.b64) }))
  return out.length ? out : undefined
}

export async function GET(req: Request) {
  if (!resumed) { resumed = true; try { resumeExecutions() } catch { /* the list still answers */ } }
  const id = new URL(req.url).searchParams.get("id")
  if (!id) return NextResponse.json({ executions: listExecutions() })
  const execution = getExecution(id)
  if (!execution) return NextResponse.json({ error: "no such execution" }, { status: 404 })
  try {
    return NextResponse.json({ execution, run: await runView(id) })
  } catch (err: any) {
    // The execution is real even when kell cannot be reached: show it, and say why its run could not be read.
    return NextResponse.json({ execution, run: null, run_error: String(err?.message || err).slice(0, 300) })
  }
}

export async function POST(req: Request) {
  let body: any
  try { body = await req.json() } catch { return NextResponse.json({ error: "JSON body" }, { status: 400 }) }
  try {
    switch (String(body?.action || "")) {
      case "start": {
        const submissionId = String(body.submissionId || "")
        if (!submissionId) return NextResponse.json({ error: "give the Way's submission id" }, { status: 400 })
        return NextResponse.json({ execution: startExecution({ submissionId, title: String(body.title || "A Way"),
          input: String(body.input || ""), files: givenFiles(body.files) }) })
      }
      case "answer": return NextResponse.json({ execution: await answerStep(String(body.id), String(body.note || ""),
        givenFiles(body.files)) })
      case "add": return NextResponse.json({ execution: await addToExecution(String(body.id), String(body.text || ""),
        givenFiles(body.files)) })
      case "cancel": return NextResponse.json({ execution: await cancelExecution(String(body.id)) })
      case "remove": removeExecution(String(body.id)); return NextResponse.json({ ok: true })
      default: return NextResponse.json({ error: "unknown action" }, { status: 400 })
    }
  } catch (err: any) {
    const status = Number(err?.status) || 502
    return NextResponse.json({ error: String(err?.message || err).slice(0, 400) }, { status: status >= 400 && status < 600 ? status : 502 })
  }
}
