# Way room collaboration: component prompts

Generated 2026-12-09. Each prompt is self-contained: paste it into a fresh agent
session. The Exa reference under each component is the prior art the implementer
should read before writing code, not a decoration.

## Verified current state

| Fact | Where |
|---|---|
| `way_runs.owner_id` is one person; the run has no participant set | `backend/db/206_way_runs.sql` |
| Blackboard edits are owner-only | `backend/app/api/room_canvas.py:135` |
| `room_members.role` is `owner \| member` in SQL | `backend/db/157_rooms.sql:36` |
| The frontend already types roles as `owner \| admin \| member` | `routing_kell_frontend/lib/chat/rooms-api.ts:35` |
| `room_events` is append-only with `seq`, `lamport`, `sender_kind`, 8 kinds | `backend/db/157_rooms.sql:52` |
| Live doc editing has version + `merge3` + presence + cursors | `backend/app/mcp_server/room_doc_ws.py` |
| Presence lives in process-local dicts; the docstring assumes one worker | `backend/app/mcp_server/room_doc_ws.py:24` |
| `kell-mcp` runs 2 replicas | Railway |
| `procedures.body_md` / `goals.body_md` exist, nothing parses them | `backend/db/238_execution_rooms.sql` |
| Kernel already has revision-guarded field edits and human callbacks | `/api/rooms/{run_id}/fields`, `/steps/{coord}/human-callback` |
| Next free migration | **249** |

## Component index

| ID | Component | Layer | Blocks |
|---|---|---|---|
| C3 | Presence fan-out across replicas | collab | everything live |
| C1 | Roles: owner/admin/editor/reviewer/viewer | collab | C2, C5, D1 |
| C2 | Blackboard write path + revision guard + attribution | collab | D2 |
| C5 | Permission-aware field projection | collab | D2, D6 |
| C4 | Run timeline from `room_events` | collab | D3 |
| B3 | Human-step gate (first valid answer wins) | exec | D5 |
| A1 | Canonical procedure file + manifest + hash | file | A2, A4, D8 |
| A2 | Parser -> derived step index | file | A3, D8 |
| A4 | Publish reconciler (validate, then swap) | file | D8 |
| A3 | Score cache keyed by canonical hash | file | - |
| B1 | Run journal beside `workspace.html` | exec | B2, D3 |
| B2 | Workspace projection endpoint (HTML -> JSON) | exec | D6 |
| D1 | Participants and roles panel | UI | - |
| D2 | Blackboard field panel | UI | - |
| D3 | Run timeline view | UI | - |
| D4 | Presence on steps | UI | - |
| D5 | Human-step gate UI | UI | - |
| D6 | Kernel workspace view | UI | - |
| D7 | Export/import `workspace.html` | UI | - |
| D8 | Publish a Way from a procedure file | UI | - |

## Waves

```
Wave 0  C3, C1                      -- without these nothing live is testable
Wave 1  C2, C5, C4, B3, D1, D2, D3, D5
Wave 2  A1, A2, A4, B1, B2, D6, D7
Wave 3  A3, D8, D4
```

---

## Wave 0

### C3 · Presence fan-out across replicas

**Why:** `room_doc_ws.py` keeps `_DOCS` and `_PER_PERSON` as module-level dicts and
its own docstring says "one process holds the sockets (the server runs with one
worker)". `kell-mcp` now runs 2 replicas. Two people in one room can land on
different replicas and never see each other's edits, presence, or cursors. Any
multi-person feature fails intermittently and looks like a UI bug.

**Prompt:**

> Read `backend/app/mcp_server/room_doc_ws.py` and `backend/app/services/room_docs.py`.
> Presence and socket fan-out are process-local, but the service runs 2 replicas.
> Make presence and document broadcasts correct across replicas, without changing
> the wire protocol the frontend already speaks (`hello`, `ack`, `doc`, `presence`,
> `cursors`, `error`).
>
> Requirements:
> - Presence is authoritative across replicas: a roster that answers "who is
>   online" correctly when the same person has two tabs on two replicas, and that
>   expires a connection that dies without a clean close.
> - A new version saved on replica A reaches sockets on replica B.
> - Cursors stay ephemeral and are never written to the document.
> - Keep the existing per-person limits (`MAX_SOCKETS_PER_PERSON`, `CURSORS`,
>   `EDITS`) enforced globally, not per replica.
> - Prefer a Redis pub/sub channel plus a presence key with a heartbeat score.
>   If Redis is not already in the deployment, say so in the commit and pick the
>   smallest correct alternative (a single socket-serving replica with HTTP
>   polling for the rest) rather than shipping something that silently loses
>   messages.
>
> Do not touch `room_docs.save_doc` merge semantics. Do not change the migration
> for `room_events`.
>
> Exit criteria: a test that opens two sockets through two separate app instances
> (two `handle()` calls with distinct module state simulated) and asserts a
> `doc` frame and a `presence` frame cross between them. Paste the count in the
> commit.

**Search:** [Scaling WebSockets with Redis Pub/Sub](https://www.matthewswong.com/en/blog/websocket-scaling-redis-pubsub/)
- the sticky-session problem and what breaks when Redis is the bottleneck.
[Building a WebSocket Presence System with Redis](https://www.real-time-websocket.com/scaling-real-time-infrastructure/presence-and-online-tracking/building-a-websocket-presence-system-with-redis/)
- a per-process `Set` answers wrong the instant traffic spans two nodes; a
per-key `EXPIRE` deletes silently. Use a heartbeat score, not a TTL.
[vercel-labs/hono-websockets-presence](https://github.com/vercel-labs/hono-websockets-presence/blob/main/src/presence.ts)
- a compact reference implementation of the heartbeat + pub/sub shape.

---

### C1 · Roles: owner / admin / editor / reviewer / viewer

**Why:** `room_members.role` allows only `owner` and `member`, but the frontend
type already declares `owner | admin | member` and the room needs a distinction
between "may write the blackboard" and "may read private fields". Without roles,
widening the blackboard to non-owners is a security hole.

**Prompt:**

> Add a role vocabulary to rooms. Migration 249 (next free number; header must say
> 250). Widen `room_members.role` from `('owner','member')` to
> `('owner','admin','editor','reviewer','viewer')`. The CHECK is dropped and
> re-added with `IF EXISTS` so the file is idempotent. Existing `member` rows must
> map to a sensible default without a backfill: read `member` as `editor` at the
> service layer, or state in the migration why you chose otherwise.
>
> Define one permission table in `backend/app/services/rooms.py` (or a new
> `room_roles.py`) and make every check call it. Do not scatter `role == ...`
> comparisons through routers.
>
> Permissions to encode:
> - read room, read public fields: all roles
> - read PRIVATE fields: owner, admin, reviewer
> - write blackboard fields: owner, admin, editor
> - answer a human step: owner, admin, editor
> - invite and change roles: owner, admin
> - delete room, transfer ownership: owner
> - start a paid run: owner, admin (billing consequence)
>
> `room_canvas._room_for_caller` must return the caller's role, not just the room.
> Keep `rooms.owner_sub` as the single owner of record.
>
> Exit criteria: a table-driven test with one case per (role, permission) pair, and
> a migration test that re-running 249 twice is a no-op. Paste both counts.

**Search:** [Loomgrain roles and permissions](https://loomgrain.com/docs/roles)
- the closest published model to what kell needs: Owner/Admin/Editor/Reviewer/Viewer,
with Reviewers and Viewers free. The useful idea is that the reviewer role is a
first-class, non-writing seat, not a downgraded editor.
[Taskade roles](https://www.taskade.com/learn/account/roles-permissions)
- a second naming set (Owner/Maintainer/Editor/Checker/Viewer); "Checker" maps to
kell's reviewer.

---

## Wave 1

### C2 · Blackboard write path

**Why:** this is the single line that blocks multi-person collaboration.
`canvas_fields` refuses anyone but the room owner.

**Prompt:**

> Widen blackboard editing from owner-only to any role the permission table says
> may write (`backend/app/api/room_canvas.py:135`).
>
> Requirements:
> - Keep the kernel as the conflict authority. `base_revision` is passed through;
>   a stale base is the kernel's 409, not a new error shape.
> - Every accepted write appends one `room_events` row: `kind='edit'`,
>   `target = run_id`, `body` = the applied patch as JSON, `sender_sub` = the
>   caller, `sender_kind='person'`. Use the existing `seq` allocator; do not invent
>   a second counter.
> - A write to a field the caller may not read (see C5) is refused, not silently
>   applied.
> - A field whose current `author` is `step:*` may be overridden by a person; the
>   override sets `pinned=true` and `author=human:<sub>` via the kernel. A pinned
>   field is never overwritten by a step without an explicit unpin.
> - Return, on 409, the current value and the author who changed it, so the UI can
>   say "Anil changed this while you were typing" rather than a bare conflict.
>
> Do not add a CRDT. Fields are discrete; last-writer-wins per field plus the
> revision guard is the correct rule here.
>
> Exit criteria: tests for (a) editor succeeds, (b) viewer gets 403, (c) stale
> revision gets 409 with the current value, (d) a successful write appends exactly
> one `edit` event with the right `target`, (e) pinning survives a subsequent step
> write.

**Search:** [Optimistic concurrency (Bitwarden)](https://contributing.bitwarden.com/architecture/server/apis/optimistic-concurrency/)
- the rule worth copying: a `version` field is required on every update and the
server increments it after each success. Do not make it optional.
[409 Conflict (MDN)](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Status/409)
- 409 is for "state conflict the client can resolve"; include the current state in
the body.
[PatchBoard](https://arxiv.org/abs/2605.29313)
- replaces inter-agent dialogue with validated JSON Patch mutations over shared
structured state so intermediate state is attributable and auditable. This is the
academic statement of the design above; cite it in the docstring.

---

### C5 · Permission-aware field projection

**Why:** `workspace.html` carries `data-sensitivity` (`PRIVATE` / `INTERNAL` /
`PUBLIC`). Sending the whole document to every member leaks private values through
the network response even if the UI hides them.

**Prompt:**

> The room's canvas document is projected per caller. Build the projection in one
> place, used by `canvas`, `canvas_document`, the websocket frames, and any export.
>
> Rules:
> - `PUBLIC` and `INTERNAL`: visible to every role that can read the room.
> - `PRIVATE`: visible to owner, admin, reviewer; redacted for editor and viewer.
> - Redaction replaces the value with a same-type placeholder and marks the field
>   `redacted: true` with its `author` preserved, so the UI can show "value hidden
>   from you" rather than an empty field.
> - The ledger (`pending_commits`, `revisions`, `notes_html`) is never sent to
>   anyone below reviewer. It can contain private payloads.
> - A redacted field is not editable by that caller either.
>
> Do not rely on the frontend to hide anything. The server decides what leaves.
>
> Exit criteria: a test per role asserting the exact key set returned, and one
> asserting no `PRIVATE` value appears anywhere in the serialized response body
> for a viewer (grep the JSON string, not the parsed object).

**Search:** [Field-level responses (Atestum)](https://www.atestum.com/docs/authz/integrations/field-level-responses/)
- the key sentence: sending the complete record to the browser and hiding one
input still discloses it through network responses.
[API Response Projection](https://abstractopedia.org/mechanisms/api_response_projection/)
- shapes the response at the producer from an allow-list, so surplus data is never
serialized.
[Field-level security in FastAPI](https://dumbpotato.com/blogs/field-level-security-fastapi-dynamic-masking)
- practical patterns for role-aware reads and write allowlists in a Python API.

---

### C4 · Run timeline from `room_events`

**Why:** `room_events` is already an append-only, seq'd, lamport-stamped log with
`edit`, `note`, `task`, `task_update`. The room has the log and no reader.

**Prompt:**

> Expose the run's collaboration history as one ordered timeline.
>
> - One endpoint, `GET /v1/rooms/{room_id}/timeline?after=<seq>`, membership-checked,
>   returning events for the room's run oldest-first with `seq`, `sender_kind`,
>   `sender_handle`, `kind`, and a projected `body`.
> - The projection must respect C5: a viewer never receives a private payload.
> - Do not create a second events table. `room_events` is the log.
> - `lamport` is already stored; expose it so a client can order two events with
>   the same `created_at`.
> - Include a `next` cursor and `more` flag, matching the existing `EventsPage`
>   shape in `routing_kell_frontend/lib/chat/rooms-api.ts`.
>
> Exit criteria: pagination test (three pages, no duplicates, no gaps), a viewer
> redaction test, and a test that a blackboard edit from C2 appears in the
> timeline.

**Search:** [SaaS Activity Feed](https://www.raithub.com/blog/saas-activity-feed-build)
- build the feed on one append-only event stream written in the same transaction
as the change. A feed assembled from several sources drifts.
[Postman activity feed](https://blog.postman.com/how-we-built-postman-activity-feed-system/)
- a real multi-user workspace feed; the useful part is what they chose not to show.
[Building an Activity Feed: architecture and tradeoffs](https://getstream.io/blog/build-activity-feed/)
- when to fan out on write versus read.

---

### B3 · Human-step gate

**Why:** `canvas_callback` accepts any member. With several people in a room, two
can answer the same human step and the second silently wins or errors.

**Prompt:**

> Make a human step single-answer and explicit.
>
> - First valid callback for a `coord` wins. Record it as one `room_events` row
>   (`kind='task_update'`, `target=run_id`) naming who answered.
> - A second callback for the same `coord` returns 409 with the winning answer's
>   author, not a kernel error.
> - A callback from a role that may not answer (viewer, reviewer) returns 403
>   before it reaches the kernel.
> - The run's `waiting` payload must name the step, what it asks, and who is
>   currently looking at it if presence is available.
> - Do not change the kernel's `human-callback` contract.
>
> Exit criteria: concurrent-callback test (two tasks, exactly one 200), a 403 per
> disallowed role, and a timeline assertion that exactly one `task_update` exists.

**Search:** [HITL gateways: escalation, timeouts, approval state machines](https://akmalkhaniub.github.io/blog/orchestrator-hitl-gateways-escalation-approval-state-machines.html)
- the state machine shape: pending -> claimed -> decided -> resumed, with an
explicit expiry path.
[Rivet human-in-the-loop approvals](https://rivet.dev/guides/human-in-the-loop/)
- a durable wait that records who must answer and survives a restart.
[Approval (Dendrux)](https://www.dendrux.dev/docs/architecture/approval)
- the runtime refuses the step and pauses with `waiting_approval`; the approval is
a governance record, not a UI state.

---

## Wave 2

### A1 · Canonical procedure file + manifest + hash

**Why:** `procedures.body_md` exists but nothing treats the file as canonical. The
catalogue is the row.

**Prompt:**

> Make the procedure file the source of truth and the row a reference.
>
> - Canonical form: a normalized parse of `.procedure.md` (step text, locators,
>   declared reads/writes), not the raw bytes. Hash the normalized form with
>   SHA-256. Whitespace and comment edits must not change the hash.
> - Manifest beside the file: owner, goal id, version, status, price, signature,
>   and the hash of the procedure and of the goal it binds.
> - Store files in the object store; store the hash and a path in Postgres. Add a
>   `procedure_refs(hash, path, owner_id, goal_id, status, price_paise, version,
>   created_at)` table in migration 249+.
> - `procedures.body_md` stays as a cache of the canonical file for rows that have
>   one; a row without one keeps working through the existing renderer.
> - A changed file creates a new hash. Never mutate a hash.
>
> Exit criteria: round-trip test (file -> canonical -> hash -> parse -> same
> steps), a whitespace-invariance test, and a test that two identical uploads
> produce one hash and one ref.

**Search:** [Object storage for research data](https://focusonr.org/posts/sec-object-store-research-data/)
- a tested manifest-and-fetch pattern where a laptop is a cache, not a replica.
[block/buzz manifest.rs](https://github.com/block/buzz/blob/ee992ff0/crates/buzz-relay/src/api/git/manifest.rs)
- the manifest is the immutable content-addressed snapshot; a push installs a new
pointer to a new manifest digest.
[prolly object-store VCS design](https://github.com/crabbuild/prolly/blob/main/docs/object-store-vcs-design.md)
- what you must design for GC and distributed ref updates before you need them.

---

### A2 · Parser -> derived step index

**Why:** a whole-file embedding cannot answer "which Way has a step that extracts
invoice line items". Search needs per-step rows, rebuildable from the file.

**Prompt:**

> Parse the canonical procedure into `procedure_steps(hash, step_no, title, text,
> embedding, reads, writes)` in the same migration wave. The table is a
> projection: `DROP` and rebuild from files must produce identical rows.
>
> - Parsing lives in one module. The reconciler (A4) and the reader both call it.
> - A parse failure must not delete the previous index rows. Parse and embed
>   first, then swap in one transaction.
> - Index each step separately, and keep the whole-file embedding as a coarse
>   signal.
> - Reads/writes come from the procedure's own declarations; do not infer them
>   from prose.
>
> Exit criteria: rebuild-from-scratch produces the same row set as incremental
> update; a malformed file leaves the old index intact and records the error; a
> test that finds a Way by a phrase that appears only in step 3.

**Search:** [vera2-core incremental update](https://docs.rs/vera2-core/latest/src/vera2_core/indexing/update.rs.html)
- detects changed files by content hash, re-indexes only modified ones, and
"parsing and embedding finish before stored rows are replaced" so a failure leaves
the previous index readable. Copy that ordering.
[open-second-brain indexer](https://github.com/itechmeat/open-second-brain/blob/7e6a5672/src/core/search/indexer.ts)
- the two paths you need: incremental `indexVault` and atomic `reindexVault`
(write to `.new`, then rename).
[pluck-core indexer](https://docs.rs/crate/pluck-core/latest/source/src/indexer.rs)
- AST chunking plus BM25 over chunks; the same shape as step-level indexing.

---

### A4 · Publish reconciler

**Why:** a file write and an index update are not atomic. Without a reconciler a
half-published Way is visible to search but unparseable.

**Prompt:**

> Build one reconciler for procedure files. It is the only writer of
> `procedure_refs` and `procedure_steps`.
>
> - Input: a set of procedure files (an object-store prefix, or a Git checkout).
> - Steps: discover -> hash -> skip unchanged -> parse -> validate -> embed ->
>   write refs and steps in one transaction -> report.
> - Validation is the kernel's parser plus the product's checks (owner, goal
>   exists, price within bounds, every step has a locator). A file that fails
>   validation is recorded as rejected with its reason and is not indexed.
> - A crash mid-run leaves the previous state intact; a rerun is safe.
> - Expose a dry-run that prints what would change.
>
> Exit criteria: test for a new file, a changed file, a deleted file, an invalid
> file, and a crash injected between parse and write (old index still readable).

**Search:** [myriarch gitops.go](https://github.com/myriarch/myriarch/blob/v0.3.0/internal/gitops/gitops.go)
- poll + webhook, validation, atomic snapshot apply. The atomic apply is the part
that matters.
[nyl reconcile.rs](https://docs.rs/nyl/latest/src/nyl/gitops/reconcile.rs.html)
- ownership-indexed reconciliation of rendered files with an index version.
[sencho durable reconcile](https://github.com/Studio-Saelix/sencho/issues/1893)
- durable reconcile-attempt reservation and coalescing; what to add when a
reconciler starts running on a timer.

---

### A3 · Score cache keyed by canonical hash

**Why:** scoring must not silently carry across an edit. A new hash is a new
procedure.

**Prompt:**

> Add `procedure_scores(hash, scorer, score, evidence, updated_at)` with the
> primary key `(hash, scorer)`. Score the hash, never the row id.
>
> - Three scorers: whole-file retrieval score, step-level best match, and
>   evidence score (runs, checks passed, reviews, failure rate).
> - Evidence is keyed by the hash it was produced under. A run against hash A
>   never raises the score of hash B.
> - A scorer version bump invalidates its own rows only.
> - Never read a score for a hash that has no `procedure_refs` row.
>
> Exit criteria: test that editing one word changes the hash and the old score is
> not returned; test that two scorer versions coexist; test that evidence from
> hash A does not appear under B.

**Search:** [Hash-based scoring snapshot cache (SSRN)](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=6465098)
- eliminates redundant computation by keying snapshots on content hash.
[EvalCore cache and determinism](https://evalcore.cc/reference/cache-and-determinism/)
- what belongs in a cache key and the four modes; useful for deciding what
invalidates a score.
[repotoire incremental cache](https://docs.rs/repotoire/latest/src/repotoire/detectors/incremental_cache.rs.html)
- XXH3 for fast non-cryptographic fingerprinting; the right choice for change
detection, not for identity.

---

### B1 · Run journal beside `workspace.html`

**Why:** `workspace.html` is a snapshot. It cannot answer "who changed this and
when", and it cannot replay a crash.

**Prompt:**

> Write an append-only `runs/<run_id>/events.ndjson` beside the snapshot.
>
> - One line per event: `seq`, `at`, `type`, `actor` (`step:2a`, `human:<sub>`,
>   `worker`), and the payload.
> - Events for: step started, step output, step failed, field written, field
>   pinned, human answered, lease claimed, lease released, run finished.
> - `workspace.html` remains the snapshot and stays the kernel's format. Do not
>   change it.
> - On resume, load the snapshot, then replay events with `seq` greater than the
>   snapshot's revision. A missing or corrupt tail is a loud failure, not a silent
>   partial state.
> - The journal is the audit trail; the snapshot is the fast path.
>
> Exit criteria: crash-and-resume test that reconstructs the same final field set;
> a test that a corrupt tail is refused; a test that a replayed event never
> double-applies.

**Search:** [Restate: durable execution from first principles](https://restate.dev/blog/building-a-modern-durable-execution-engine-from-first-principles)
- the log is the system of record; state is a function of it.
[jamjet state and durability](https://github.com/jamjet-labs/jamjet/blob/main/docs/architecture/state-and-durability.md)
- the exact model here: append-only event sourcing with periodic snapshots.
[Azure durabletask replay](https://github.com/Azure/durabletask/blob/main/docs/concepts/replay-and-durability.md)
- why replay must be deterministic, and what breaks when it is not.

---

### B2 · Workspace projection endpoint

**Why:** the room should render state, not markup. Today the kernel can round-trip
`workspace.html`; nothing exposes the typed JSON the room needs.

**Prompt:**

> Add `GET /v1/rooms/{room_id}/canvas/workspace` returning the typed projection of
> the run's `workspace.html`, shaped exactly as:
>
> ```json
> { "run_id", "title", "status", "revision",
>   "steps": [{ "coord", "label", "status", "reads", "writes", "depends_on",
>               "completed_at", "actual_cost", "error" }],
>   "fields": [{ "key", "label", "section", "type", "sensitivity", "author",
>                "pinned", "value", "redacted" }],
>   "ledger": { "pending_commits", "escrow_events", "revisions", "notes_html" } }
> ```
>
> - Parse with the kernel's own `from_html` path; do not write a second HTML parser
>   in Python.
> - Apply C5 redaction to `fields` and drop `ledger` below reviewer.
> - Return 404 when the run has no snapshot yet, with a body the room can render.
> - This endpoint is read-only; writes stay on `PATCH .../canvas/fields`.
>
> Exit criteria: a golden-file test from
> `htn-kernel/examples/indian-sme-finance/fixtures/sample-invoice-workspace.html`
> asserting the full JSON, plus a viewer-redaction variant.

**Search:** [The JSON engine (CoreReflex)](https://corereflex.com/docs/user/json-engine.md)
- one programmable query layer over the persisted document, shared by the console,
the HTTP API, the SDK and the agent's tool registry. That is the shape here.
[cc-present contract](https://github.com/yasyf/cc-present/blob/main/docs/contract.md)
- Go structs and TypeScript declarations mirroring field for field; keeps the
projection honest.
[DTO mapping (Slingshot)](https://slingshot.lastshotlabs.com/app-authoring/dto-mapping/)
- outgoing projection and incoming field gating are separate, symmetric concerns.

---

## Wave 3

### D1 · Participants and roles panel

**Prompt:**

> In the room, add a participants surface that shows every `RoomMember` with their
> role and presence, and lets owner/admin change a role or remove someone.
>
> - Reuse `ManageRooms.tsx` and the existing `roomsApi` member calls. Do not build
>   a second members UI.
> - Roles come from C1's vocabulary; the type in `lib/chat/rooms-api.ts` already
>   declares `admin`, so align it with the server rather than inventing a fourth.
> - Show who is online, and mark the owner.
> - A person cannot change their own role, and cannot promote above their own.
> - Invite flow reuses `room_invites` (`backend/db/157_rooms.sql`) and
>   `app/room/join/page.tsx`.
>
> Exit criteria: component test for the role menu per role, and a test that the
> owner row has no role control.

**Search:** [Loomgrain roles](https://loomgrain.com/docs/roles) - the seat model
worth copying. [SaaS invite security](https://www.smashthepatriarchy.org/en/guides/saas-organization-invitation-security-guide)
- tenant-bound one-time tokens, role ceiling at acceptance.

---

### D2 · Blackboard field panel

**Prompt:**

> Render the run's blackboard as editable fields, grouped by `section`, inside the
> room's canvas.
>
> - One row per field: label, value editor by `type` (`string` text, `number`
>   numeric, `boolean` toggle, `json` code area), sensitivity badge, author
>   ("given by you", "step 2a.1", "Anil"), pinned state.
> - Editing sends `PATCH /v1/rooms/{room_id}/canvas/fields` with the current
>   `base_revision`. On 409, keep the person's text and show who changed it with a
>   "take theirs / keep mine" choice; never silently overwrite.
> - A redacted field shows "hidden from you", not an empty input.
> - A pinned field shows a pin control and cannot be edited by a step.
> - Use the site tokens (`--paper`, `--ink`, `--rule`, `--grey`, `--cobalt`,
>   `--soft`, `--ease`) and the existing input row styles. No new design system.
>
> Exit criteria: tests for each field type, the 409 path, and the redacted render.

**Search:** [Jazz collaborative text editing](https://jazz.tools/docs/recipes/data-patterns/collaborative-text-editing)
- why a plain string column is not enough for concurrent edits, and when a merge
column is.
[8sheets editing](https://8sheets.com/docs/data-grid/editing/) - typed in-place
editors, field rules, undo. [Liveblocks spreadsheet](https://liveblocks.io/docs/use-cases/spreadsheet)
- live selection and AI-fill alongside people.

---

### D3 · Run timeline view

**Prompt:**

> Add a timeline panel to the room that reads `GET /v1/rooms/{room_id}/timeline`
> and renders who did what, in order.
>
> - Group by day; each row is actor, action, and the affected step or field.
> - A blackboard edit links to the field; a human answer links to the step.
> - Infinite scroll on `next`; do not poll the whole log.
> - Respect redaction: a viewer never sees a private value in a timeline row.
>
> Exit criteria: pagination test and a redaction test.

**Search:** [RAITHub activity feed](https://www.raithub.com/blog/saas-activity-feed-build)
- one append-only stream, written in the same transaction as the change.
[getstream activity feed tradeoffs](https://getstream.io/blog/build-activity-feed/)
- fan-out on write versus read.

---

### D4 · Presence on steps

**Prompt:**

> Show who is looking at which step, using the presence frames from C3.
>
> - On each step in the deck, show small avatars of members with that step open.
> - On a `waiting_human` step, show who is currently answering.
> - Presence is ephemeral and never written to the run.
> - Degrade to nothing when the socket is unavailable; the HTTP view must still
>   work.
>
> Exit criteria: a test with two simulated members on the same step, and a test
> that the panel renders with no socket.

**Search:** [RTWebSocket presence with Redis](https://www.real-time-websocket.com/scaling-real-time-infrastructure/presence-and-online-tracking/building-a-websocket-presence-system-with-redis/)
- presence must survive `kill -9` and multiple tabs; the roster is authoritative,
not the local set.

---

### D5 · Human-step gate UI

**Prompt:**

> When a run is `waiting_human`, the room shows one gate, not a free-for-all.
>
> - The gate names the step, what it asks, and who is answering.
> - "Answer" claims it and shows the form; a second person sees "Anil is
>   answering" and a "take over" that is explicit, not a race.
> - Submitting calls `canvas_callback`; a 409 shows the winning answer.
> - Reviewers can see the gate and comment but have no answer control.
>
> Exit criteria: two-client test where exactly one answer lands, and a reviewer
> test with no control.

**Search:** [Rivet HITL](https://rivet.dev/guides/human-in-the-loop/) - a durable
wait with an explicit approver. [Dendrux approval](https://www.dendrux.dev/docs/architecture/approval)
- pause with `waiting_approval`, resume on decision, explicit reject path.

---

### D6 · Kernel workspace view

**Prompt:**

> Replace any raw-HTML or iframe rendering of `workspace.html` in the room with a
> React view over B2's JSON projection.
>
> - `KernelRoomView`: title, status, revision, actions.
> - Execution deck: the step rail, fed by `steps` instead of `way_runs` steps.
> - Field table: D2's component.
> - Ledger drawer behind "Advanced" / "Audit"; never in the main flow.
> - Keep the existing `WayRunPanel` for product runs; this is the kernel-backed
>   room. Do not fork the deck styles.
>
> Exit criteria: snapshot test from the sample invoice fixture, and a test that no
> `<iframe>` is rendered for a run.

**Search:** [PixilUI multi-step run timeline](https://pixilui.com/guides/multi-step-agent-run-timeline)
- the pattern: planned steps as a vertical list, active with a live timer, finished
with one line of evidence, waiting holds the approval inline.
[Cinder RunStepTimeline](https://cinder.website/page/run-step-timeline)
- the full status vocabulary a run rail actually needs: pending, running, waiting,
waiting approval, succeeded, failed, timed out, canceled, skipped.
[Stance StepTimeline](https://www.stanceui.com/components/step-timeline) - compact
in-message form versus full run view.

---

### D7 · Export/import `workspace.html`

**Prompt:**

> Add download and import for a run's workspace.
>
> - Download returns the exact `workspace.html`, owner/admin/reviewer only.
> - Import takes a file, checks run id and revision, and calls the kernel's
>   `sync_from_workspace_html`. A different run or older revision is refused with
>   a clear message.
> - Import is a recovery path, not the normal editing path; say so in the UI.
> - A redacted export uses the kernel's `redacted_for_repro` shape; never hand a
>   viewer the raw file.
>
> Exit criteria: round-trip test (download, edit one field, import, value changed),
> and a stale-revision refusal test.

**Search:** [Atomic op journal](https://docs.atomic.dev/commands/op) - undo and
re-projection by appending a new operation; the journal is never rewritten.
[Linea append-only op log](https://github.com/SunnyBagal/Linea) - time-travel
replay from a log, not from snapshots.

---

### D8 · Publish a Way from a procedure file

**Prompt:**

> On `/submit`, let a creator publish a Way by uploading a `.procedure.md` (plus
> its `.goal.md`) instead of filling in step rows.
>
> - Upload -> hash -> parse -> validate -> preview the parsed steps -> publish.
> - Preview shows every step, its locator, its declared reads/writes, and any
>   validation error with the line.
> - Publishing calls A4's reconciler; the row is a ref, the file is the truth.
> - An edit to a published Way creates a new version and a new hash; the old
>   version stays runnable for people who bought it.
> - Keep the existing step-form path working for Ways that have no file.
>
> Exit criteria: publish a fixture end to end, then run it; a test that an invalid
> file cannot be published; a test that a new version does not break an existing
> purchase.

**Search:** [spec-kit publishing](https://github.com/github/spec-kit/blob/b7e67f55/workflows/PUBLISHING.md)
- the catalog contract: prerequisites, verification, release, and what a rejected
submission tells the author.
[Formfeed GitHub Actions](https://docs.formfeed.dev/integrations/github-actions)
- every push validated and tested, a PR shows the changed documents, the default
branch publishes.
[Flow Steward publish](https://docs.flowsteward.org/docs/developer/publish-workflow)
- one exported file per template, catalog index as the source of truth.

---

## Notes for whoever picks this up

- Migrations are immutable once applied; 249 is free, and its header must state 250.
- Tenant/visibility SQL goes through `scope_predicates()`; write paths use
`tenant_transaction(...)`. Do not hand-roll a scope clause.
- Every new free-text column on a trace path goes through
`trace_redaction.redact_event`.
- Prove with numbers: paste pytest counts into the commit.
- Wave 0 is not optional. Shipping Wave 1 on top of a broken presence fan-out will
look like a UI bug for a week.
