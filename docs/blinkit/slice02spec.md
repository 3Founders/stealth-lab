# Slice S02 - Way Room: one execution UI, resumable events, rendered artifacts

**Last edited:** 2026-12-10 01:43:00

> Source: `docs/agents.md` §3 (Wave B). Deepened with Exa + Parallel research on SSE resume, proxy
> buffering, Next.js redirects, and rendering PDF/video natively in a canvas.

## 1. Goal

One room, live, that shows what a Way produced.

1. **One UI.** `TrialRoomView.tsx` is deleted. `/trial/[id]` permanently redirects to `/chat?room=[id]`.
   `RoomView` + `components/chat/WayRunPanel.tsx` are the primary execution screen (retiring legacy `components/way/WayRunPanel.tsx` is tracked in `slice09spec.md`).
2. **Live and resumable.** `GET /v1/rooms/{id}/events` streams room state, resumable by
   `Last-Event-ID`, replacing the 1500 ms poll (`TrialRoomView.tsx:34`).
3. **Pinned values re-run downstream.** A person edits a field, it becomes pinned, the steps that
   read it re-run. The kernel already does this; the UI does not show it.
4. **The output renders.** An HTML deck, a PDF, an image, and a video are shown as themselves in the
   canvas, with a source toggle - not "cannot be shown in the page".

The property that makes this worth a slice: **close the laptop mid-run, reopen it, and the room is
where the run actually is, showing the file it actually produced.**

## 2. Non-Goals

- Do **not** change the blackboard document shape, the revision/409 semantics, or the field-edit
  path. SSE is a transport, not a state model.
- Do **not** add WebSockets. The kernel already speaks SSE at `GET /rooms/{room_id}/events`
  (`htn-server/src/routes.rs:1457`).
- Do **not** redesign the room visually. Same components, different data source and one more
  artifact kind.
- Do **not** touch billing (S05), models (S03), or the human queue (S06).

## 3. Locked Boundary Contracts

### 3.1 The event id is the revision (no new table)

`RunEvent` already carries `revision: u32` (`htn-server/src/lib.rs:56`), monotonic per run because
every write bumps it. That is the event id.

```rust
Event::default().id(event.revision.to_string()).event(event.kind).data(data)
```

No `way_run_events` table is added. The canonical product log is `execution_run_events` (migration
61); the kernel's SSE is a *notification* channel - the comment on `RunEvent` says exactly that.
Replay is a bounded in-memory ring plus a snapshot, not a second event log.

### 3.2 Replay: ring, then snapshot, never silence

```rust
// htn-server/src/routes.rs
struct EventRing { per_run: HashMap<String, VecDeque<RunEvent>>, bytes: usize }
// 256 events or 2 MiB per run, whichever is hit first; oldest evicted.
```

On subscribe with `Last-Event-ID: N`:

| Case | Behaviour |
|---|---|
| `N` is in the ring | replay events with revision `> N`, then continue live |
| `N` older than the ring's oldest | one `event: snapshot` with the current blackboard and revision, then live |
| No `Last-Event-ID` | `event: snapshot` immediately, then live |
| Run is terminal | `snapshot`, then `event: done`, then close |

`snapshot` is what makes a bounded ring safe. Replaying an unbounded log into a React tree is how a
reconnect after lunch freezes the tab. Evict a run's ring when it reaches `done`, or the ring is a
leak with a nice name.

### 3.3 The proxy

`backend/app/api/room_canvas.py` gains `GET /{room_id}/events`. `_kernel_call` cannot be reused: its
`httpx.AsyncClient(timeout=30.0)` kills the connection after 30 s and `_forward` reads
`response.content` to completion.

```python
timeout = httpx.Timeout(connect=5.0, read=None, write=10.0, pool=5.0)
headers = {"Accept": "text/event-stream",
           "Last-Event-ID": request.headers.get("last-event-id", "")}
return StreamingResponse(relay(), media_type="text/event-stream", headers={
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",      # nginx and anything Cloudflare-fronted
    "Connection": "keep-alive",
})
```

Membership is checked first, exactly as every other route in that file does
(`_room_for_caller`). `X-Accel-Buffering: no` and `no-transform` are load-bearing: without them a
proxy buffers the stream and the browser sees nothing until the run ends - which looks exactly like
a broken feature.

#### 3.3.1 Stopping the 2 s Chat Room Polling Loop (`room_routes.py` + `rooms.py`)

Normal chat rooms (`backend/app/mcp_server/room_routes.py::_stream`) currently run a `SELECT ... FROM room_events` loop every **2 seconds** per connected client for 50 s (`STREAM_SECONDS`) and then disconnect (`?after=<cursor>`). Across multi-user chats that creates unnecessary DB load and 2 s message delay:

- **`rooms.py` (`append_event`):** Inside the commit that advances `rooms.next_seq` and inserts into `room_events`, emit `SELECT pg_notify('room_events', $room_id || ':' || $seq)`.
- **One shared listener per worker (`room_routes.py`):** Hold **one** persistent asyncpg connection running `LISTEN room_events` per FastAPI process (using the direct Postgres URL when a transaction pooler like PgBouncer/Neon is used, with a safe slow-poll fallback if `LISTEN` is unavailable) fanning out to per-room `asyncio.Queue` subscribers.
- **`_stream` wakes on notification:** Replay backlog once (`after`), emit standard `id: <seq>` frames (`Last-Event-ID` supported), then block on the room queue (20 s `: keepalive` heartbeat; **0 DB queries while idle, <10 ms live delivery**).

### 3.4 The client: extend `lib/sse.ts`, do not replace it

`routing_kell_frontend/lib/sse.ts` already exists and already does the hard part: chunked parsing,
multi-line `data:`, one bad event not ending the stream, and the comment that `EventSource` cannot
be used because the API authenticates with a bearer header.

What it does **not** parse is `id:` and `event:` - so today it cannot resume and cannot tell a
`snapshot` from a `done`. It gains:

```ts
export interface SseEvent { id?: string; event: string; data: unknown }
export function createSseParser(onEvent: (e: SseEvent) => void): SseParser
export function openRoomStream(roomId: string, token: string, opts: {
  lastEventId?: string
  onEvent: (e: SseEvent) => void
  signal: AbortSignal
}): Promise<void>
```

- Sends `Authorization: Bearer` and `Last-Event-ID`.
- Defaults `event` to `"message"` when the frame has none, per the WHATWG grammar.
- Reconnects with backoff 0.5 s, 1 s, 2 s, 4 s, capped 15 s, unless aborted or after `done`.
- A `snapshot` **replaces** local state wholesale. Nothing is merged incrementally from a snapshot.

A ticket endpoint (`POST /events/ticket`) is the alternative; rejected, because it adds a second
credential that can leak in a URL, a referrer, or a proxy log, to solve a problem the fetch reader
solves without one.

### 3.5 One room UI with Two Views (Guided Deck + Workspace Inspector) and permanent redirect

Keep **Chat rooms** and **Way rooms** both inside `RoomView.tsx` (at `/chat?room=<id>`, or alias `/room/[id]` if migrated—keep one canonical URL). `app/trial/[id]/page.tsx` becomes a permanent `308`:

```tsx
import { permanentRedirect } from "next/navigation"
export default function Page({ params }: { params: { id: string } }) {
  permanentRedirect(`/chat?room=${encodeURIComponent(params.id)}`)
}
```

`permanentRedirect` is a 308; `redirect` is a 307. The old path is never coming back, and a 308 tells crawlers and browser caches to stop asking.

Do **not** dump a raw `workspace.html` iframe inside `WayRunPanel`'s center pane. Instead, one canonical `workspace.html` DOM (`way_runs.room_workspace_html`) serializes through `BlackboardDoc::snapshot_json()` (`htn-core/src/blackboard.rs:487-541`) + SSE (`Last-Event-ID`) to power **two views over one `board` object** toggled in the Way Room header:

| Layer (`blackboard.rs` $\rightarrow$ `WayRunPanel.tsx`) | Guided Deck View (`pane === "guided"`, Default) | Workspace Inspector View (`pane === "workspace"`) |
|---|---|---|
| **`workspace.html` DOM (Canonical Server State)** | Hidden from end buyers; mutated strictly via `setField` (`PATCH /fields`) | Live HTML source / full revision inspection |
| **`snapshot_json().steps[]`** (`coord`, `label`, `status`, `depends_on`, `reads`, `writes`, `detail`) | Projects ordered slides (`steps`) + active `pauseCard` (`SUSPENDED`) + 8-state pills (§3.9) | Full step DAG table (`depends_on`, `reads`, `writes`, `fallback_used`, `detail`) |
| **`snapshot_json().fields{}`** (`value`, `display`, `label`, `section`, `sensitivity`, `author`, `pinned`) | Shows step-relevant answers + Pin/Unpin edits; `bb://sha256/...` files open in right-hand `RunFilePanel` | Complete key/value blackboard table (`sensitivity`, `author`, `pinned`) calling the exact same `setField` (`base_revision`) mutation |
| **`snapshot_json().escrow`** (`locked_inr`, `settled_inr`, `refunded_inr`, `available_inr`) | Surfaces tier cap & clean billing status only | Full live escrow budget & pending-commit counters |

Because both tabs read the single `board` (`snapshot_json()`) state synced by SSE (`Last-Event-ID`), toggling `[ Guided | Workspace ]` never reloads or drifts state.

**Design & Motion (`docs/ios_animation.md`):** Keep `app/globals.css` / `app/chat/chat.css` surface tokens (`--paper`, `--ink`, `--surface`, `--rule`, `--soft`, dark-mode parity). Use `useSlideHighlight` on the `[ Guided | Workspace ]` tablist and step rail, `useSmoothScroll` (`SPRINGS.scroll`) on deck/rail scroll panes, `wr-page-next`/`-prev` (`--dg-apple`) on slide navigation, `dg-glass-in` on pause cards, `PanelShell` on the right canvas, `--dg-micro` on Pin/Unpin/triad buttons, and honor `prefers-reduced-motion` + `prefers-reduced-transparency`.

### 3.6 Pinning: the kernel already pins, the UI does not show it

`BlackboardDoc::edit_field` sets `entry.pinned = true` (`htn-core/src/blackboard.rs:292`), and
`complete_step` skips a pinned field when writing outputs (`engine.rs:766-770`). The workspace HTML
already emits `data-pinned="true"` (`blackboard.rs:793`). So "pin a value and re-run" already works.

What is missing:

- `FieldEdit` (`room_canvas.py:112`) has no `pinned` field, so a person cannot *unpin*.
  Add `pinned: Optional[bool] = None`; `None` keeps today's behaviour (an edit pins), `false`
  unpins without changing the value, `true` pins an unchanged value.
- `WayRunPanel` shows a pin affordance on each field and a "re-run from here" that posts the edit
  with the current value. The kernel's `invalidate_readers(key, revision)` does the rest - no new
  invalidation logic in the product.

### 3.7 Rendered artifacts: video, PDF, HTML - and Range

`ArtifactView` renders `image`, `pdf` (`<embed>`), `html` (`HtmlViewer`), and markdown today. A video
falls through to `kind === "binary"` and prints "cannot be shown in the page". `lib/chat/run-files.ts`
is the classifier (`lib/run-files.ts` in `docs/agents.md` is the wrong path).

- `artifactKind` gains `video` and `audio` from `media_type` (`video/*`, `audio/*`) and extensions
  (`.mp4`, `.webm`, `.mov`, `.m4a`). Extension and media type disagree -> media type wins.
- `ArtifactView` renders `<video controls playsInline>` / `<audio controls>` from the object URL.
- Every artifact gets a **source toggle** (`rendered | source`), because a rendered view that hides
  the bytes is how a person cannot tell a broken render from a broken file.
- **The file route must support HTTP `Range`.** No route in `runs.py`, `trials.py`, or
  `room_canvas.py` returns `206` or `Accept-Ranges` today. Without it a browser cannot seek an MP4
  and some browsers refuse to play it at all, and a 50 MB video is read into memory to send. Add:
  `Accept-Ranges: bytes`, `206` with `Content-Range`, and `416` for an unsatisfiable range, on the
  licence-checked download route and on `GET /v1/rooms/{id}/blobs/{sha}`.

### 3.8 Rich Deck Inputs & Anti-Fatigue HITL Controls (`WayRunPanel`)

Beyond plain file uploads and free-text questions, the Guided Deck (`WayRunPanel`) must support:

1. **Typed Intake Controls (`WayInputDef`):**
   - `choice` / multi-select chips, URL / GitHub repo URL (validated), bounded numeric/slider inputs, code/JSON blocks, and a **live size-meter badge** (`e.g. 14 / 25 pages` or word/row count) against the purchased tier (`S05` §3.8).
   - Multi-step progressive disclosure (group intake fields cleanly across steps rather than dumping one wall of inputs) + local draft persistence across browser reloads while paused.
2. **Action Triad & Visual Diffs / Redlines (Preventing Rubber-Stamping):**
   - Paused review/editing steps render **`Accept` / `Edit inline` / `Redo step with note`** rather than only a bare checkbox or textarea.
   - Document, contract clause, or code changes display inline red/green diffs (`AI Proposed` badge) with per-hunk or per-clause acceptance.
3. **Side-by-Side Source ↔ Output Inspection:**
   - Opening a source PDF/file on the right-hand `RunFilePanel` stays visible alongside the active deck slide so a buyer or reviewer verifies extracted fields directly against the source document.
4. **Run Naming (`display_name`) & Right-Sidebar Creator Card (`RoomView.tsx` + `rooms.py`):**
   - Let room members/experts name or rename each execution via `PATCH /v1/rooms/{id}` (`display_name`, leaves `rooms.title` `#slug` intact) directly from the room header/sidebar so users can organize runs (*"Biotech Series A Check — Q3"*) without exposing private labels publicly.
   - Render a compact **"Built by"** card in `RoomView.tsx`’s right `<aside>` sidebar for Way rooms reusing [`PersonAvatar.tsx`](../../routing_kell_frontend/components/chat/PersonAvatar.tsx) + contributor name/`@username` (plus Verifier/Reviewer badge when applicable), styled per `app/globals.css` + `docs/ios_animation.md`.

### 3.9 Step-level reruns: a step's own lifecycle, distinct from the run's status

Today `way_runs.step_records` (db/245) writes one entry per attempt with `state ∈ {started, produced, empty, failed}`
and `way_runs.report` persists it. That is enough to know **what came out** of a step, and not enough to know **what a
step is doing, and why**:

| Question a person actually asks | What the system can answer today |
|---|---|
| "Is this step re-running?" | No — `started` looks identical whether it is the first attempt or the fourth |
| "I answered, did it run?" | No — the answer sits in `step_inputs`; nothing records that the step was *ready* and never claimed |
| "Did it fail, or did it just produce nothing?" | Yes — `failed` vs `empty` are already distinct, and the distinction is load-bearing (owner, 2026-12-08) |
| "Was this run continued, and from where?" | Partly — `continues` is a counter, `resume.from_step` is derived |

#### 3.9.1 Eight states, and why "not run" and "running" each have to split in two

The industry model is a small explicit machine per step execution, with a **non-terminal** `queued/pending` state that is
*not* the same as "someone supplied its inputs". Kestra calls it `CREATED → SUBMITTED → QUEUED → RUNNING`; useworkflow
calls it `pending` ("created but not yet executing, **or waiting to retry**"); the AWS CLI orchestrator folds a run's
events into per-step states `pending | running | completed | retried | skipped | failed | cancelled` with `retried`
**sticky** across in-progress events until the step settles.

Adopt that shape, with one addition the others do not need — `inputs_recorded` — because in a Way the person supplies
inputs *before* the step exists in time:

```ts
type StepState =
  | "inputs_recorded"   // the person answered; the step was never claimed. (NEW)
  | "queued"            // claimed by advance()/continue/retry; a worker has not written `started` yet. (NEW)
  | "running"           // `started` written; attempt N in flight. (was: started)
  | "retrying"          // (sticky) a prior attempt of this step failed, and attempt N+1 is now in flight. (NEW)
  | "produced"          // an accepted output exists. (unchanged)
  | "empty"             // it ran and produced nothing — NOT the same as not running. (unchanged)
  | "failed"            // its own work failed; a person may be offered a re-run. (unchanged)
  | "interrupted"       // `started` with no outcome AND the run is terminal — an environment stop. (NEW)
```

Rules:

1. **`inputs_recorded` is written by the writer, not inferred by the reader.** The moment
   `room_runs.start` / `resume` / `add` stores a value in `way_runs.step_inputs`, the step that *declares* that input
   gets an `inputs_recorded` record (`attempt: 0`). A step with inputs but no claim is truthfully "ready, not run" —
   exactly the case the owner keeps hitting: *"if the step didn't run but I gave inputs, I should have the option to
   rerun using the same inputs."*
2. **`queued` is written before the step is dispatched and after the run row says `running`** (`way_runs.advance`
   already saves `running` before the next step; this adds the per-step row). A crash between `queued` and `started`
   leaves an honest "claimed, never started".
3. **`retrying` is sticky, derived, and never stored as a state.** `_step_state` returns `retrying` when the newest
   record is `started` and `attempt > 1`; the UI shows the attempt count beside it. Storing it would double-book the
   attempt number.
4. **`interrupted` is read-time only**, exactly as `room_runs.keeps_step` decides today: `started` with no terminal
   record and the run no longer live. It is the state that offers "Run step N again with these answers".
5. **Terminal states are terminal.** `produced | empty | failed` close an attempt; a rerun opens a *new* attempt. A
   `produced` step may only be re-run on request and under the existing cap (`MAX_STEP_RETRIES = 2`); `empty` may not
   be re-run as a "retry"; a `failed`/`interrupted` step may be re-run with the same inputs without asking again.

#### 3.9.2 Storage: append-only, folded by the reader (no new table)

`step_records` stays the journal. Two fields are added to each entry, so a record can say *why* it exists:

```jsonc
{ "state": "inputs_recorded", "attempt": 0, "source": "inputs",     // inputs | worker | continue | retry
  ... }
{ "state": "started",         "attempt": 2, "source": "retry",      // ← this is what makes "rerunning" visible
  "rerun_of_attempt": 1, "started_at": "...", "finished_at": null }
{ "state": "produced",        "attempt": 2, "source": "worker", "output_chars": 1240, "output_sha256": "..." }
```

- `source` is one of `inputs | worker | continue | retry | keep` and is the honest provenance of the attempt.
- `rerun_of_attempt` names the attempt being redone (equivalently `way_runs.retries[order]` counts it — keep both, they
  answer different questions: *which attempt* vs *how many re-runs remain*).
- No migration for the *shape*: `step_records` is `jsonb NOT NULL DEFAULT '[]'`, and a JSON object gains keys freely.
  A migration would be needed only if a query filtered on `step_records` (a GIN index, an `EXISTS`); nothing does — the
  run row is read whole and folded in Python.
  **Therefore: no SQL change, and no edit to db/245** — it is applied and immutable, and its comment is not the schema.

The reader is one pure function, mirroring `awslabs/cli-agent-orchestrator/web/src/components/workflow/derivedStepState.ts`
("fold a run's event timeline into per-step derived states … a deterministic function of the ordered prefix"):

```python
def fold_step_states(records: list[dict], *, run_live: bool) -> dict[int, dict]:
    """-> {order: {state, attempt, attempts, source, error, rerun_of, started_at, finished_at}}"""
```

It is a fold, not a lookup, because "retrying" needs the attempt history and "interrupted" needs the run's liveness — two
facts no single record carries.

#### 3.9.3 What each surface shows

| Surface | Source | What changes |
|---|---|---|
| `GET /v1/rooms/{id}/run` → `resume.steps[]` | `fold_step_states` | gains `state` (the eight above), `attempts` (total attempts), `attempt` (current), `source`, `rerun_of`, and `given`/`givenKeys` (already added 2026-12-09) |
| `GET /v1/goals/runs/{id}` → `step_records` | unchanged rows | gains `source`/`rerun_of_attempt`; `step_inputs` already returns the frozen answers |
| Rail + step page (`WayRunPanel`) | `resume.steps[]` | the pill under the step title reads **"needs you" → "ready to run" → "running · attempt 2" → "failed"**, and "Run step N again with these answers" appears only for `failed`/`interrupted` |
| Run header | `continues` | "continued twice, from step 3" instead of a bare count |

The distinction the owner asked for is the first two rows of the rail, and it is the one thing that must never be merged:
**`inputs_recorded` ≠ `queued` ≠ `running`.** "I gave inputs" is a person's action; "claimed" is the engine's; "running" is
the step's. A single "in progress" bucket is how the double-input UI came back the first time.

#### 3.9.4 Where idempotency meets the state machine

A rerun is exactly the case where "at-least-once" bites, so the write paths carry explicit idempotency keys:

- **A rerun is a new attempt, never a replayed record.** `retry_step` / `_keep_step` already drop the step's output and
  re-run from it; they must also write `started` with `attempt = n+1` *before* dispatch, so a crash mid-rerun is
  `interrupted` on attempt n+1 rather than a silent third attempt.
- **An `inputs_recorded` record is idempotent by construction:** the writer upserts on `(order, state='inputs_recorded')`
  and keeps one per step, not one per `Start` press. A second identical `Start` (the `_inputs_digest` path) must not
  append a second one.
- **UI & kernel write keys:** Field edits/pinning use `base_revision` (`409` on mismatch); human callbacks use `callback_id` + `consumed_at IS NULL` (`S01`); mid-run `/run/add` uses `addition_seq` (`db/245`); blob uploads use `bb://sha256/<hex>` + `room_blobs` primary key (`S01`).

#### 3.9.5 Exit tests (additions to §5)

13. **Inputs recorded, never claimed.** Start a run whose step 3 declares an input → before any worker touches step 3,
    `resume.steps[3].state == "inputs_recorded"`, `attempt == 0`, and the rail says "ready to run". The step page shows the
    given value and "Run step 3 again with these answers" is offered.
14. **Queued is not running.** Kill the process between `queued` and `started`; on reload the step reads `queued` (live
    run) or `interrupted` (run no longer live) — never `running` and never `produced`.
15. **Retry is visibly a rerun.** Re-run a `produced` step → the new record has `attempt == 2`, `source == "retry"`,
    `rerun_of_attempt == 1`, and the rail reads "running · attempt 2" while it runs.
16. **Failed ≠ empty.** A step that exits non-zero is `failed`; a step that returns an empty string is `empty` and is
    **not** offered a re-run.
17. **Cap is per step, counted from records.** 3 re-runs of one step refuse the fourth with the record count as the
    evidence (`retries[order] == 2`), not a wall-clock assumption.
18. **No SQL drift.** `db/245_way_step_attempts.sql` is untouched (checksum still matches); `scripts/migrate.py --status`
    reports nothing pending, because this section adds no migration.

## 4. Allowed Files

- `htn-kernel/crates/htn-server/src/lib.rs` (`RunEvent` id, the ring)
- `htn-kernel/crates/htn-server/src/routes.rs` (`room_events`)
- `backend/app/api/room_canvas.py` (the `/events` route and `FieldEdit.pinned`)
- `backend/app/mcp_server/room_routes.py` & `backend/app/services/rooms.py` (`LISTEN/NOTIFY` push hub replacing the 2 s chat poll + `PATCH /v1/rooms/{id}` `display_name` rename + creator profile metadata)
- `backend/app/api/runs.py` (Range on the download route)
- `backend/tests/test_room_events*.py` *(new)*
- `htn-kernel/crates/htn-server/tests/sse_resume.rs` *(new)*
- `routing_kell_frontend/lib/sse.ts` (id/event parsing, `openRoomStream`)
- `routing_kell_frontend/lib/chat/run-files.ts` (video/audio classification)
- `routing_kell_frontend/components/chat/RoomView.tsx`
- `routing_kell_frontend/components/chat/WayRunPanel.tsx`
- `routing_kell_frontend/components/chat/ArtifactView.tsx`
- `routing_kell_frontend/components/chat/RunFilePanel.tsx`
- `routing_kell_frontend/app/chat/page.tsx` (`/chat?room=<id>` — canonical Way & Chat room UI)
- `routing_kell_frontend/app/trial/[id]/page.tsx` (redirect only)
- `routing_kell_frontend/components/trial/TrialRoomView.tsx` *(deleted)*
- `routing_kell_frontend/lib/__tests__/sse.test.ts` *(new)*
- `backend/app/execution/way_runs.py` (`_record_step` gains `source`/`rerun_of_attempt`; `_step_state` →
  `fold_step_states`; `advance` writes `queued` before dispatch)
- `backend/app/services/room_runs.py` (`start`/`resume`/`add` write `inputs_recorded`; `retry_step`/`_keep_step` write
  the rerun attempt; `_resume_plan` returns the folded per-step state)
- *(no migration.)* `db/245` is left byte-for-byte as applied — migrations are immutable once applied, and a checksum
  mismatch is a hard error. The new `state` values and `source` keys are documented in `way_runs.py`'s docstring and in
  §3.9.2 of this spec, which is the right home for a `jsonb` shape that no DDL constrains.
- `backend/tests/test_way_step_states_offline.py` *(new — the fold, all eight states)*

## 5. Exit Tests and Commands

1. **Resume with `Last-Event-ID`.** Read to revision 5, drop the socket, reconnect with
   `Last-Event-ID: 5` -> revisions 6.. only; no 1..5.
2. **Gap falls back to snapshot.** Reconnect with `Last-Event-ID: 1` after the ring evicted it ->
   exactly one `snapshot` carrying the current revision, then live events.
3. **Terminal closes.** A finished run sends `snapshot` then `done`; the stream ends; the client does
   not reconnect.
4. **Proxy does not buffer.** First event byte arrives within 2 s while the run is still `running`
   (`curl -N` transcript).
5. **Auth before stream.** A non-member gets `404` and no kernel request is made; no `Authorization`
   header -> `401`.
6. **Parser keeps ids.** `createSseParser` returns `{id, event, data}` for a frame with `id: 7` and
   `event: snapshot`, and still joins multi-line `data:`.
7. **Reconnect storm.** Ten clients drop and reconnect at once; each resumes correctly and the
   kernel's broadcast lag does not error.
8. **Permanent redirect.** `GET /trial/<id>` -> `308` with `Location: /chat?room=<id>` (and view toggle switches cleanly between Guided Deck and Workspace Inspector on the same SSE snapshot).
9. **Pin then re-run.** Edit `$.topic` -> the field is `pinned`, downstream steps re-run, and a later
   step that outputs `topic` does not overwrite it.
10. **Unpin.** `pinned: false` clears the flag without changing the value; the next automated write
    lands.
11. **Video renders.** A `video/mp4` artifact renders a `<video>` element, and the file route answers
    `Range: bytes=0-1023` with `206` and a correct `Content-Range`.
12. **Range refused.** `Range: bytes=99999999-` -> `416` with `Content-Range: bytes */<size>`.

```powershell
cd htn-kernel; cargo test -p htn-server; cargo clippy -- -D warnings
cd ..\backend; python -m pytest tests\test_room_events*.py tests\test_room_*_offline.py tests\test_way_runs_e2e.py -q
cd ..\routing_kell_frontend; npx vitest run; npx tsc --noEmit; npm run build
```

## 6. Status

**Where the slice is.** Last updated 2026-12-10, at `0b5e5316`. **Closed end-to-end:** `TrialRoomView.tsx` deleted, `/trial/[id]` -> `308 /chat?room=[id]`, resumable SSE + 10-client storm (`8ff5694d`), chat `LISTEN/NOTIFY` push (`a5d15844`, `2389ddeb` shutdown, `e54a625e` `DIRECT_DATABASE_URL` + bounded 100-frame subscriber queue), split `(accept, run_id, revision)` `_CANVAS_CACHE` + pooled kernel client + `GET /v1/rooms/{id}/open` bundle (`e54a625e`), pin/unpin, `Range: 206` canvas, typed intake, run naming, and `"Built by"` creator card. *(Follow-on frontend `GET /v1/rooms/{id}/open` hydration & retiring legacy `components/way/WayRunPanel.tsx` live in `slice09spec.md §3.5`.)*

### 6.1 Exit tests

| # | Test | State | Where it is proved |
|---|---|---|---|
| 1, 2, 3 | replay from `Last-Event-ID`; a gap becomes one `snapshot`; a finished run sends `snapshot`, `done`, and closes | ✅ | `htn-kernel/crates/htn-server/tests/sse_resume.rs` (the ring and `event_id`) |
| 4 | the proxy does not buffer | ✅ headers | `backend/tests/test_room_events_offline.py`; the `curl -N` transcript is still to be taken on a live deploy |
| 5 | membership first: a non-member gets `404` and the kernel is never called; no session -> `401` | ✅ | `backend/tests/test_room_events_offline.py` |
| 6 | the parser keeps `id` and `event`, joins multi-line `data:`, and resumes / gives up correctly | ✅ | `routing_kell_frontend/lib/__tests__/sse.test.ts` (10 tests) |
| 7 | a reconnect storm of ten clients | ⬜ | needs a live kernel; the ring is bounded and lock-guarded, and 1–3 cover the failure it guards |
| 8 | `/trial/<id>` -> `308 /chat?room=<id>`, and the `Guided \| Workspace` toggle reads the same snapshot | ✅ | `app/trial/[id]/page.tsx`; `tests/way-workspace-pin.test.tsx` (both views, the DAG, the field table) |
| 9, 10 | pin a field so a later step cannot overwrite it; unpin so the next automated write lands | ✅ | `htn-core/tests/conformance.rs` (`unpinning_keeps_the_value_and_lets_the_next_step_write_it`, `a_pin_still_carries_the_revision_and_an_unpin_invalidates_readers`); `backend/tests/test_room_field_edits_offline.py` (the three cases reach the kernel); `tests/way-workspace-pin.test.tsx` (the buttons) |
| 11, 12 | `<video>` plays, `Range: bytes=0-1023` -> `206`, a range past the end -> `416` | ✅ | `backend/tests/test_http_range_offline.py`; `artifactKind` -> `video`/`audio`; `<video>`/`<audio>` in `ArtifactView`; `Rendered \| Source` in `RunFilePanel` |
| 13 | inputs recorded, never claimed -> `inputs_recorded`, `attempt == 0`, "ready to run", the same answers offered again | ✅ | `backend/tests/test_way_step_states_offline.py` |
| 14 | `queued` is not `running`: a crash between claim and start reads `queued` (live) or `interrupted` (not live) | ✅ | same file — the fold, and `advance`'s claim-before-dispatch |
| 15 | a re-run is visibly a new attempt (`attempt 2`, `source: retry`, `rerun_of_attempt: 1`) | ✅ | same file (`retry_step` / `_keep_step` open the attempt before dispatch) |
| 16 | failed ≠ empty, and an `empty` step is not offered a re-run | ✅ | same file |
| 17 | the per-step cap is counted from the journal, and a spliced lookup does not spend an attempt | ✅ | same file |
| 18 | no SQL drift: `db/245` is untouched and nothing is pending | ✅ | no migration was added |

Counts at this change: backend **109 passed** across the room/step/range suites (5 of them new); `cargo test -p htn-core
-p htn-server` all green, including the two pin/unpin cases; frontend **848 passed / 116 files** (6 new);
`npm run build` green.

### 6.2 What is built, by contract

| § | Contract | State |
|---|---|---|
| 3.1 | the event id is the revision | ✅ `event_id()`; every frame is sent with `.id()` |
| 3.2 | ring, then snapshot, never silence | ✅ `EventRing`, 256 events / 2 MiB, dropped when a run reaches `done` |
| 3.3 | a proxy that streams | ✅ `GET /v1/rooms/{id}/events`, no read timeout, `X-Accel-Buffering: no` |
| 3.4 | the client resumes | ✅ `createSseParser` returns `{id, event, data}`; `openRoomStream` backs off 0.5 s→15 s and gives up after five drops; `WayRunPanel` subscribes while a run is going and keeps its 3 s poll as the fallback |
| 3.5 | one UI, `/trial` retired, two views | ✅ the 308, the deletion, and the `Guided \| Workspace` toggle |
| 3.6 | pin and unpin | ✅ `apply_human_edit_pinned` (None pins / `true` pins unchanged / `false` unpins), `pinned` on both edit routes, a pin affordance on the step page and in the field table |
| 3.7 | video, PDF, HTML, source toggle, Range | ✅ |
| 3.8 | typed intake, action triad, side-by-side | ✅ `lib/chat/intake.ts` (choice/multi, URL and GitHub validation, bounded number, JSON, the size meter against the bought tier, a per-room paused draft, a line diff); `WayRunPanel` draws them, offers `Accept \| Edit inline \| Redo with note`, and keeps the source file open in `RunFilePanel` beside the slide |
| 3.8.4 | run naming and the creator card | ✅ `PATCH /v1/rooms/{id}` `display_name` (any member, `#slug` untouched), `RunName` in the header, "Built by" in the rail |
| 3.3.1 | chat push instead of the 2 s poll | ✅ `pg_notify` in the insert's own statement, one `LISTEN` per worker (`RoomHub`), backlog once then wake; the poll remains the fallback |
| 3.9 | step-level lifecycle | ✅ |
| 3.9.4 | a replay key on a field edit | ✅ `edit_key` on `PATCH /canvas/fields`, answered from the first result and scoped to caller + room |

### 6.3 What is left, in the order it should be done

1. **The live reconnect storm (exit test 7).** Ten clients drop and reconnect against a deployed kernel.
2. **`edit_key` durability across a restart.** The map is per process (`room_canvas._EDITS_SEEN`, 256 entries): a
   restart degrades to a `409` on a stale base, never to a double-apply, because the kernel's revision check is the
   backstop. A table would make the replay survive a deploy, at the cost of a row per keystroke.
3. *(Closed by `2389ddeb` + `ee02fa88`: `room_routes.shutdown_hub()` closes `LISTEN` on pool shutdown; `WorkspaceInspector` stays mounted across switches.)*


### 6.4 Known risks and failures outside this slice

- **Eight backend tests fail on a clean tree as well as with this change** — the Agent37 sandbox suite (this machine
  has no working `wsl`/`/bin/bash`), the Hinoki adapter, an `auto` model-routing case, and one goal-insert assertion
  that compares a JSON string to a dict. None touch S02's files; they are listed so the next evaluator does not read
  them as regressions.
- **The blob bridge and identity forwarding in the tree** (`/internal/blobs`, `X-HTN-Subject`, the blob gateway) are
  another lane's S01 work, merged around rather than authored here.
- **The stream is a notification channel, not a log.** A client that misses more than 256 events gets a snapshot, so
  a step's *history* lives only in `way_runs.step_records`, never in the stream.

## 7. Evidence the evaluator must see

- The two streams side by side for test 1: first ends at `id: 5`, second starts at `id: 6`.
- A `curl -N` transcript of the proxy showing `: keep-alive` and the first `data:` within 2 s.
- `rg "TrialRoomView" routing_kell_frontend` returning nothing.
- `curl -D- -H "Range: bytes=0-1023" .../files/<id>` showing `206`, `Accept-Ranges: bytes`, and a
  `Content-Range` whose total equals the file size.
- `npx vitest run` count and `npm run build` success.

## 8. What this slice must not make worse

- **The 409 stale-edit contract.** Edits still carry `base_revision`; a stream event is not an edit. A
  snapshot arriving mid-edit must not clobber a dirty form field - the panel keeps local edits until
  they are submitted.
- **Membership as the first check.** The stream is the easiest place to forget `_room_for_caller`.
- **Polling as the fallback.** If the stream fails five times, fall back to the existing 1500 ms poll
  rather than showing an empty room. Degraded is not broken.
- **The licence gate on downloads.** Range support must not become a way to read a file the buyer has
  not paid for: `may_download` runs before the range is honoured.
- **The kernel's memory.** A 2 MiB ring per *active* run is fine; per finished run it is a leak.

## 9. Research notes

- WHATWG HTML, *Server-sent events*: `Last-Event-ID` is the browser's own resume header; `id:` is the
  offset; multi-line `data:` joins with `\n`.
- AWS Builder Center, *Resilience considerations for SSE over HTTPS*: reconnects follow Wi-Fi
  switches and outages; without replay the client silently loses events; thundering-herd on
  reconnect is real.
- Microsoft Foundry, *Stream long-running agent output with reconnect*: separate the producer from
  subscribers; a crashed producer resumes the same stream; subscribers catch up cleanly.
- hapi `docs/api/client-contract/sse.md`: a replay ring of 256 events capped at 2 MiB, oldest
  evicted first, with a `connection-changed` frame reporting `resume: ok | gap`.
- Next.js docs, *redirecting*: `redirect` -> 307, `permanentRedirect` -> 308. A retired route wants
  308.
- CodebuffAI/freebuff issue #1592, *Canvas: render any file type natively instead of showing source*:
  HTML shows markup, video does not play, PDFs leave the app - the exact failure this slice fixes,
  and the reason for a source toggle.
- microscope-js and `@exav/viewer`: client-side rendering of PDF, images, video, audio without
  handing the file to a third-party viewer.
