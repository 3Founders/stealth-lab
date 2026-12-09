# Overview — the Way Room execution stack

> A summary of every slice in this folder, followed by what the product can do once they have all landed.
> Read `README.md` for the order to work them in; read each `sliceNNspec.md` for the contract.

## 1. The one-sentence version

A person describes an outcome, kell finds (or they author) a **Way** — an evidence-backed procedure — pays once, and
runs it in a **room** that shows each step live, pauses when only they can answer, resumes after a closed laptop, and
hands back files rendered as themselves.

## 2. The stack, layer by layer

| Layer | What it is | Where it lives | Slices |
|---|---|---|---|
| **Kernel** | A durable, resumable procedure engine: blackboard of fields, steps with `reads`/`writes`, human and tool calls, lease-fenced workers | `htn-kernel/` (Rust, `htn-server` on `PgRooms`) | S01 |
| **Product plane** | FastAPI: rooms, purchases, runs, artifacts, model gateway, tool gateway, search | `backend/` | S01–S07 |
| **UI** | One execution screen (step rail + page, canvas), one search box, one checkout | `routing_kell_frontend/` (Vercel) | S02, S05 |

## 3. Slice by slice — what each one does

| Slice | Title | The change in one line | The failure it removes |
|---|---|---|---|
| **S01** | Kernel execution safety & identity | Lease fences on every write, callbacks that survive a restart, the caller's identity forwarded, one blob namespace | Two workers both applying a step; a person answering a question after a deploy and getting `409 no live runner`; a PDF that exists in one half of the system and not the other |
| **S02** | Way Room: one UI, resumable events, rendered artifacts | `TrialRoomView` deleted; SSE with `Last-Event-ID` replay; pin → re-run; PDF/video/HTML rendered in the canvas; **step-level lifecycle** (§3.9) | The room that lies after a closed laptop; a run that says "done" over an empty step; "cannot be shown in the page" for a file the product just made |
| **S03** | Multi-model gateway | DeepInfra by default; platform / creator / bring-your-own specialised models behind one `auto` vs pinned rule | A buyer being asked for an API key to run a Way they paid for |
| **S04** | Self-serve tools | `POST /v1/tools`, a credential vault, a kernel bridge, inline connect when a step needs a sign-in | A Way that stops dead at "this tool needs auth" with nowhere to click |
| **S05** | Money & Goals | One Razorpay price, settlement and refunds, publish a tested Way to a canonical Goal, goal search | The price that is a guess; the run that is charged twice in practice because two workers settled it |
| **S06** | Experts | A Postgres `human_jobs` queue, reviewer roles, a schema-driven form, a `/review` inbox and expert payout | A human step that is a text box and an honour system |
| **S07** | Hypertasks | Child rooms from a `[procedure]` step, causal royalties, a proof viewer for refutations | A Way that cannot be composed, and a composition that cannot be attributed |

## 4. The two ideas the whole stack rests on

**Evidence over opinion.** Nothing in the product accepts a model name or a brand as a claim of capability. A Way is
priced from what it actually cost to run, quality is decided by checks and a judge that can fail, and every step's
outcome is a record — `produced`, `empty`, `failed` — written before and after the attempt. The `step-level lifecycle`
section of S02 (§3.9) is the same idea applied to the person's question: *what is this step doing right now?*

**At-least-once delivery, exactly-once effect.** Every layer retries: the browser's SSE reconnect, the backend's 30 s
proxy, the kernel's lease expiry, Razorpay's webhook. The design rule, taken from AWS Durable Execution, Temporal, and
Azure Durable Task, is that **a retry is safe only where the key is stable** — the human callback's `answered_at IS NULL`,
the refund's `refund_state = 'due' → 'requested'`, the artifact's `bb://sha256/<hex>`. Where the key is missing, the
retry is the bug. S02 §3.9.4 lists the four write paths that still need one.

## 5. What is true today vs. what this folder describes

| Now | After S01–S07 |
|---|---|
| A Way runs end to end in the room; steps pause, continue and retry with caps | The same, plus every step says which of eight things it is doing, and why |
| Runs survive a closed laptop by polling | Runs survive a closed laptop by replay, and a snapshot cannot clobber a field being edited |
| A failure shows the step that stopped | A failure offers the step again *with the same inputs*, without asking the person to retype |
| Files download; some render | Files render as themselves (video, PDF, HTML) with a source toggle and seekable ranges |
| Ways are published by hand | A tested Way is published to a canonical Goal and found by searching that Goal |

## 6. What happens when this is done

1. **The room stops being able to lie.** Close the browser mid-run, reopen it on another machine: the deck is on the
   step the run is on, the answer you gave an hour ago is still on its step, and a step that was claimed but never started
   says so instead of showing a spinner forever.
2. **A rerun is legible.** The rail reads *ready to run → running · attempt 2 → failed*, and the step page shows the
   inputs it was given, unchanged. Re-running uses those inputs; nobody retypes.
3. **Charging is boring.** One purchase, one run, one settle, one refund at most — because each of those four is a guarded
   compare-and-set rather than a check-then-write.
4. **The canvas is the product.** The deck, the PDF, the video and the workspace are the same three panes; a Way that
   makes a presentation ends by showing the presentation.
5. **Authors can price honestly.** Measured cost per run, a tier from measured size, a canonical Goal that search
   returns — and a creator gets paid from a settlement they can audit.

The measure of "done" is not the file list above; it is the exit tests in each slice, run green, plus the harness in
`experiments/harness/` showing the substrate beats the three arms it is compared against.
