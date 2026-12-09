# Execution plan v2 — Agent37, the five blockers, human jobs

Generated 2026-12-09. Supersedes the sequencing in `.scratch/execution-readiness.md`.
The findings and gate in that file still hold; this file changes *how* each blocker
is built, and adds two components the earlier plan did not have.

## Method

Seven research prompts, each passed through **two** engines:

| Engine | How it was called |
|---|---|
| Exa | `backend/app/tool_providers/exa` (`web_search`, 4 results, 500-char excerpts) |
| Parallel | `https://mcp.parallel.ai/mcp` over MCP JSON-RPC (`web_search`, `objective` + 4 queries) |

Prompts: P1 lease fencing, P2 state unification, P3 inline→durable, P4
counterexamples, P5 sandbox contract, P6 typed contracts, P7 human job queue.

**Parallel is not actually loaded by OpenCode.** The config at
`~/.config/opencode/opencode.json` nests it as `mcp.servers["parallel-mcp"]`
instead of `mcp["parallel-mcp"]`, so `search()` returns nothing. The endpoint
also has two forms: `https://mcp.parallel.ai/mcp` answers anonymously,
`...?login` requires `x-api-key` or a Bearer token. I called the anonymous form
directly. Fixing the config is a one-line move plus a restart.

---

## 0. Agent37 is already the sandbox — the plan changes shape

This is the biggest correction. Agent37 is not a stub to be wired; it is the
substrate, and it is wired deeper than the audit's Section B6 suggests.

**What exists** (`backend/app/execution/run_sandbox.py`):

| Capability | State |
|---|---|
| One instance per run, lifetime = run | Built |
| Long steps via background `exec` + polling | Built |
| Auto-sleep while waiting on a person, wake with disk intact | Built |
| File transport over `exec` (1 MB body, 512 KB stdout, base64 chunks) | Built (workaround: `agent37-base` has no file API) |
| Produced files copied out to object storage | Built |
| **Run token** so provider keys never enter the sandbox | Built (`run_token.py`, `kr1.<payload>.<hmac>`) |
| Egress: `deny-all` for submissions, `allow-all` or a host list for runs | Built (`AGENT37_NETWORK`, `AGENT37_RUN_NETWORK`) |
| OpenCode inside the sandbox doing AI steps | Built (`KELL_RUN_ENGINE_VERSION`) |
| Snapshot / fork | Unknown — no code |
| Per-job structured event stream | Not built |

The run token is the credential-swap pattern the sandbox research recommends:
E2B's egress proxy "swaps a placeholder for a fresh token, so the credential
never enters the sandbox". Kell already does the equivalent, scoped to one run.
That part of the design is done; do not rebuild it.

**So the `sandbox` executor is not a new runtime.** It is a thin kernel-facing
contract over `run_sandbox.py`:

```
POST {HTN_SANDBOX_URL}/jobs
  { image|template, entrypoint, files[], env{}, limits{}, egress{}, stdin }
-> 202 { job_id }
GET /jobs/{id}/events        NDJSON: step_started, tool_call, tool_result,
                             output, artifact, usage, error, done
POST /jobs/{id}/cancel
GET /jobs/{id}/artifacts/{path}
```

`run_python` keeps its `{language, script, stdin}` contract and becomes a
degenerate job. The kernel's `Executor::Sandbox` names an allowlisted template
id, never a command line.

**Minimum runtime contract** (from the P5 comparison of E2B, Modal, Daytona,
Vercel, Fly, Cloudflare):

`create(from image | from snapshot)` · `exec(background, stream)` ·
`put_file` · `get_file` · `sleep` · `wake` · `snapshot` · `fork` · `destroy` ·
`egress(policy)` · `meter(per-second)`.

Agent37 implements all but `snapshot`/`fork`. Those must return an explicit
`Unsupported`, not silently degrade — the research is clear that providers differ
sharply here (E2B keeps FS+memory on pause indefinitely; Cloudflare deletes on
stop; Modal needs a snapshot before 24 h).

---

## 1. Lease fencing (audit D1)

**Research.** Both engines landed on the same rule.

- Parallel, Temporal: *"Lease expiry is recovery, not proof that the old holder
  stopped using the external resource. For resources that can be corrupted by
  overlap, pass the permit run ID as a fencing token to the Activity or
  downstream system and reject stale holders there."*
- Parallel, `pg_fenced_lease`: one row per job `(name, holder, epoch, expires_at)`;
  acquire **increments** `epoch`; renew matches `holder` + `epoch`; every write
  checks the epoch **inside the write transaction**; **all time comes from the
  database clock**.
- Exa: *"with the check in the write, a paused holder changed 0 rows. Without it,
  that holder overwrote a newer index build."* And: *"a lease with a timeout is
  not a lock"* — every lease check must be an `UPDATE`, never a `SELECT`.
- Exa: advisory locks alone do not make side effects safe; you need coordination
  **plus** fencing **plus** idempotency.

**Design.**

1. Migration 249: `way_runs.lease_epoch bigint NOT NULL DEFAULT 0`. Mirror in
   `db.rs` SQLite.
2. `claim_due` sets `lease_owner`, `lease_expires_at_ms = now() + lease_ms`, and
   `lease_epoch = lease_epoch + 1`, returning the new epoch.
3. `renew_lease`, `save_room_state`, `save_workspace`, `park`, `release` all
   predicate on `WHERE id = $1 AND lease_owner = $2 AND lease_epoch = $3`.
4. `room_worker` carries the epoch through `drive`; **0 rows updated = `LeaseLost`**,
   and it stops at the next checkpoint.
5. Use `now()` from Postgres, not the app clock, for every comparison.
6. The commit flush keeps `pending_commits.idempotency_key` as the third leg —
   fencing stops the stale writer, idempotency stops a duplicate effect.

**Exit criteria.** A test that pauses a worker past `lease_ms`, lets a second
claim, and asserts the first writes zero rows and returns `LeaseLost`; plus a
charge count proving no re-bill.

**Why this order.** It is the only blocker that can move money twice.

---

## 2. State unification (audit D2)

**Research.**

- Parallel, Prisma: expand-and-contract — add the new schema alongside, expand
  the interface, migrate, then contract. Never alter a column in place.
- Parallel, Render: dual-write costs **20-40% slower writes** and needs
  divergence monitoring; a maintenance window is the simple path under ~10 GB.
- Exa, `mire-sagas` embedded outbox: *"Persist saga events, awaits, signals,
  instance state and outbox rows in the same SQLite database… while keeping
  PostgreSQL the default backend and its API unchanged. Multi-process
  coordination and exactly-once external effects are not claimed."* That is
  kell's exact situation, including the honest limit.

**Design.** Do not copy SQLite into Postgres. Expand, dual-write, shadow-read,
switch, contract:

1. **Expand** — Postgres tables for `problem_bank`, `registry_*`, clearinghouse
   state. `knowledge_chunks` reuses the existing `VECTOR(1024)` columns rather
   than a second embedding store.
2. **Dual-write** behind `HTN_DUAL_WRITE=1`; SQLite stays authoritative.
3. **Shadow-read** — read both, log mismatches, no behaviour change.
4. **Switch reads** per table, not per service.
5. **Contract** — stop writing SQLite; keep the file for rollback for one release.

`Store` is already a trait (`RoomStore`, `HypertextStore`); add `PgRegistry`,
`PgKnowledge`, `PgProblemBank` implementations rather than a second code path.

**Exit criteria.** Zero shadow-read mismatches for 24 h on each table, then a
restart test that loses the SQLite file and serves the same data.

---

## 3. Inline → durable (audit D3)

**Research.**

- Parallel, Monk→Temporal: *"We never let any single workflow sit half-moved."*
  The sequence: characterise with tests → add the new scaffold alongside,
  **not wired** → cut over dispatch behind a per-tenant feature flag → remove the
  old receiver. *"The two paths were not two implementations of the logic. They
  were two wrappers around the same one."*
- Exa: strangler fig + parallel run + dual writes; build the flag **before** the
  migration; the cutover PR changes one thing (the dispatch) and nothing else.

**Design.**

1. Extract the step-execution logic that both paths call. Today `way_runs.advance`
   and the kernel room runner are separate; make the Python path call the same
   domain functions the kernel drives.
2. `way_runs` gains `runner text NOT NULL DEFAULT 'inline' CHECK (runner IN
   ('inline','kernel'))`.
3. A per-tenant flag routes a Way to `POST /api/rooms`; the row records which
   runner owned it.
4. Cut over **one Way at a time**, watch a full cycle, then flip the default.
5. Keep `inline` for one release; then delete it.

**Escrow bridge** (the other half of D3): the kernel already emits
`X-HTN-Metered-Cost-INR`; the product already has `provider_call_ledger`,
`tool_charges`, `creator_earnings`, `upstream_licences.royalty_bps`. The bridge is
one settlement writer that maps a finished room's escrow events to those tables,
with the run id as the idempotency key.

**Exit criteria.** One Way run on the kernel path, one on inline, same output,
same charge; then the flag flipped for one tenant for a day.

---

## 4. Counterexamples (audit D4)

**Research.**

- Parallel, Verum: extraction from the solver model into typed values; a
  description derived from the assignments and the violated constraint;
  **minimisation**; and critically — *"unknown (solver timed out or hit its
  resource limit) does NOT produce counterexamples… reported separately with a
  diagnostic distinguishing it from sat."*
- Exa, modality-ts: a shortest trace with pre/post state and *"the focused diff
  on the violated predicate's read set."*
- Exa, Oeritte: the explanation, not the raw model, is the product.

**Design.** `StepStatus::Failed` gains a structured payload:

```rust
struct Refutation {
    code: String,            // ASSERT_FAILED | VERIFIER_FAILED | VERIFIER_UNKNOWN
    violated: String,        // the assert: expression
    values: BTreeMap<String, Value>,   // name = value, from the verifier
    read_set: Vec<String>,   // the fields the expression touched
    minimal: bool,           // was it minimised
    note: Option<String>,    // "solver timed out", etc.
}
```

`Engine::complete_step` keeps it; `snapshot_json()` exposes it; the room renders
values + violated expression + read set. `VERIFIER_UNKNOWN` is a distinct state
from failure — the research is explicit that conflating them misleads.

**Exit criteria.** A run that fails `3` in the due-diligence example and shows
`arithmetic_errors` with values, not `ASSERT_FAILED`.

**Also in this item:** proxy `/rooms/{id}/events` SSE through `room_canvas` so the
trial room stops polling at 1500 ms.

---

## 5. Sandbox parity (audit D5)

**Research.**

- Parallel, Fly.io comparison: state between turns is the discriminator. E2B pause
  keeps FS **and memory**, indefinitely. Daytona keeps FS across stop, archives
  after 7 days. Vercel snapshots FS on stop and restarts services from an
  `onResume` hook. Modal needs a filesystem snapshot before the 24 h cap.
  Cloudflare **deletes everything** when the container stops.
- Egress differs by default: E2B open, Daytona restricted on low tiers, Vercel up
  to deny-all, Sprites read-only from inside so the agent cannot rewrite its own
  rules.
- Exa, OpenSandbox lifecycle spec: create / exec / pause / resume / dispose,
  restorable from snapshots.
- Exa, Hermitbox: sleep, archive, snapshot, fork — *"every verb but delete keeps
  the sandbox's data."*

**Design.**

1. `daytona` is removed from `GithubImportDialog` and from the
   `github_import.py` literal until a client exists. A picker that silently runs
   `agent37` is worse than no picker.
2. `SandboxRuntime` trait with the eleven verbs from §0. Agent37 implements nine;
   `snapshot`/`fork` return `Unsupported` explicitly.
3. Egress policy is a first-class field on the job, defaulting to deny. `allow-all`
   stays a named exception (`AGENT37_RUN_NETWORK`), never a default.
4. `htn-wasm-worker` + OPFS stays deferred — it is a capability, not a gate.

**Exit criteria.** A job that requests `snapshot` fails with `Unsupported` and a
readable message; a job with a host allowlist cannot reach an unlisted host.

---

## 6. New — Human steps are jobs (P7)

This is the addition the plan did not have. Today a human step is a paused row
and a form; it is not work anyone owns.

**Research.**

- Parallel, Encord: a queue per workflow stage, **role-adaptive layout**, statuses
  `New / Assigned / Released / Reopened / Skipped`, assign and release, and only
  admins/managers may assign.
- Parallel, AWS review queues: the reviewer sees the routing rule, the reason,
  the policy rules that failed, and the confidence alerts — not just the document.
- Exa, m3forge: a HITL **inbox** with a master-detail layout and an action bar of
  `claim / complete / escalate`, SLA-driven.
- Exa, Unstract: a queue is a named list of tickets **and the people who work
  them**; `Get Next` offers the next ticket; escalation goes to the queue's owners
  and supervisors.
- Exa, Hotmesh: claiming, routing, forms, resolution — *"the form is data."*

**What exists.** `way_run_callbacks(run_id, coord, payload, at_ms)` and
`room_callbacks`. **No assignee, no claimed_at, no due_at, no status, no queue.**
The kernel's `human` step already carries a `callback_id`, an HMAC over
`(run_id|coord|revision)`, an `expires_at_ms`, and an SLA fallback.

**Design.**

Migration 250 — `human_jobs`:

```sql
run_id, coord, room_id, queue,
role_required      -- reviewer | owner
assignee           -- null until claimed
status             -- open | claimed | done | expired | reassigned
priority           -- smallint, default 0
due_at, created_at, claimed_at, resolved_at
form_schema        -- JSON Schema: the form is data
payload            -- the step's projected inputs
resolution         -- the answer, once
UNIQUE (run_id, coord)
```

Rules, all from the research:

1. **Claim is an UPDATE, not a SELECT** — the same fencing discipline as §1:
   `UPDATE human_jobs SET assignee=$2, status='claimed', claimed_at=now()
    WHERE id=$1 AND status='open'`. Zero rows means someone else has it.
2. **Release** puts it back to `open` and clears the assignee.
3. **Escalation** on `due_at` moves it to the queue's owner and bumps priority.
4. **The form is data.** The kernel's `human` step declares `form_schema`; the UI
   renders from it; no second parser.
5. **The reviewer sees why.** Routing reason, the step's `reads`, the violated
   assertions that got the run here, and the fields the answer will unblock.

**Sign-in for reviewers.** A reviewer is a real principal, not a shared link:

- A `reviewer` role on the account, distinct from a room's `reviewer` ACL — the
  role decides *which queues you see*, the ACL decides *which rooms*.
- An invite flow bound to a tenant and a queue (the existing `room_invites` is
  per-room; this is per-queue).
- The job inbox is the default landing page for that role.

**Pages.**

| Route | What |
|---|---|
| `/review` | the inbox: queue tabs, filters, `Get next`, SLA clock |
| `/review/[job]` | one job: the form, the reason, the read set, claim/release/escalate |
| `/review/queues` | owner/admin: queue membership, escalation target, SLA |

**Exit criteria.** Two reviewers, one job: exactly one claim succeeds; the other
sees "claimed by X"; release returns it to the pool; an expired job escalates; a
viewer cannot claim; a reviewer with no queue membership sees an empty inbox.

---

## 7. New — Typed contracts (P6)

**Research.**

- Exa, dagron: *"build-time type checking for DAG edges… the validator checks that
  producer output types are compatible with consumer input types across every
  edge. This catches type mismatches before execution."* That is exactly the
  component.
- Parallel, Dagster: contracts as asset checks with a **version number**;
  validation results surface in the UI.
- Exa, arXiv 2604.16986 and Bauplan: shift schema drift left; compile-time
  enforcement beats runtime discovery.

**Design.** `outputs_schema` per step, mirroring the sanitizer's
`allowed_output_schema`. `preflight` walks every `inputs` path to its producing
step and reports incompatibility before the run. A step with no schema is `any`:
compatible, but flagged as untyped. Version the schema.

**Exit criteria.** A document where `2d` declares `total: number` and `3` reads it
as a string is refused at preflight with both sides named.

---

## Revised order

| Wave | Items | Why |
|---|---|---|
| 0 | `kell-api` green, migration 248/249 applied, Parallel config fixed | nothing is testable otherwise |
| 1 | §1 fencing, §2 expand+dual-write | money and data |
| 2 | §6 human jobs + reviewer sign-in, §4 counterexamples + SSE | the visible loop |
| 3 | §3 cutover, escrow bridge | the main path |
| 4 | §5 sandbox contract, §7 typed contracts | capability and safety |

Wave 2 before Wave 3 is a change from the earlier plan: a reviewer with a real
inbox is what makes a run observable, and observability is what makes a cutover
safe.

## What the two engines agreed on

- Fencing must live **inside the write**, not in a read-then-write.
- Migrations go expand → dual-write → switch → contract; never a big bang.
- Cut over one workflow at a time, behind a flag, with the old path intact.
- Counterexamples are a typed payload plus an explanation, and "unknown" is not
  "failed".
- Human work needs claim/release/escalate and a role that decides visibility.

## Where they differed

- **Sandbox lifetime.** Parallel's provider table treats state-between-turns as
  the main axis; Exa's lifecycle specs treat the *verbs* (sleep/archive/snapshot/
  fork) as the axis. The plan uses the verbs, because that is what a runtime
  contract can enforce, and notes the lifetime differences per provider.
- **Migration size.** Parallel offered a maintenance window under ~10 GB; Exa's
  outbox pattern assumes no downtime. Kell's registry is small enough for a
  window, so §2 uses dual-write only where the table is live during a run.
- **Human queue naming.** Encord/Unstract call it a queue; m3forge calls it an
  inbox. The plan calls the *store* a queue and the *page* an inbox, because both
  are true and people look for both words.

## 8. What v2 does not deliver: the commerce loop

**The four verbs a person needs are add, search, pay, execute. v2 delivers one.**

| Verb | Exists today | In v2 | Works for a kernel procedure after v2 |
|---|---|---|---|
| **Add** | `POST /v1/procedures`, `/from_text`, `/{id}/publish`, `/submit`, GitHub import | No — D8 is not sequenced | No. The catalogue indexes `procedures` rows; a file-first Way is a hash + ref |
| **Search** | `GET /v1/procedures/search`, hybrid RRF (`retrieval.py`) | No | No. A procedure that is only a file is not in the index |
| **Pay** | `procedure_purchases`, `create_purchase`, payment links, `check_entitlement`, refunds | Partly — settlement only | **No.** The purchase binds inside `way_runs.start`, which is the inline path |
| **Execute** | Inline (`way_runs.start`) and kernel (`POST /api/rooms`, trials only) | Yes | Yes |

The blocker is structural: **pay and kernel-execute are mutually exclusive today.**
`room_runs` checks purchase standing, then calls `way_runs.start`, which runs
inline. The kernel room path is used only by trials, which are free. So a person
can run a kernel procedure for free, or a paid procedure inline — not a paid
procedure on the kernel.

### Wave 5 — the commerce loop

| # | Item | Change |
|---|---|---|
| C1 | Bind the purchase at the room, not the runner | `POST /api/rooms` takes `submission_id` + `purchase_id`, verifies entitlement, binds it to the room id, refuses before queueing. The kernel never learns about money |
| C2 | Publish from a procedure file | D8: upload `.procedure.md` -> hash -> parse -> validate -> preview -> write `procedures` row with `body_md` + hash, so the existing search sees it |
| C3 | Search returns runnable things | each result says free/paid, price, and whether this person already owns it |
| C4 | Price before start | the Way price plus a tool/model cost estimate, on the start screen, before the purchase |
| C5 | Settle on the kernel path | a finished kernel room calls the same `_settle_purchase` the inline path uses, keyed by run id |

**Exit criteria.** One paid Way: buy it, see it in search, start it, run it on the
kernel, get charged once, restart it and be charged only for the steps that
re-run.

### Wave 5b — the pricing model, researched

How the market actually bills, and what kell should take from each.

| Platform | Unit | What counts | What it means |
|---|---|---|---|
| **Zapier** | task | one successful action; failures are free | simplest to explain; a 10-step Zap costs 10 tasks |
| **n8n** | execution | one whole run, any number of steps; production only | complexity-independent; €20 for 2,500 runs (~$0.0096 each) |
| **Make** | credit (was "operation") | one module run; AI modules also include token usage | step-level, with AI priced differently from non-AI |
| **Intercom Fin** | outcome | $0.99 per *resolved* conversation | charges only when the work succeeded |
| **MeinGPT / Voiceflow** | credit | 1 credit = 1 euro cent; credits per unit of work | a currency fraction, so vendor price changes do not force a repricing |

Two findings that matter more than the unit:

- **Nobody prices from measured cost.** They count units. Kell is the only one of
  these that knows what a run actually cost, which means it can price close to
  cost + margin instead of guessing a unit price. That is the defensible position,
  not a feature to copy.
- **Human review is the dominant cost.** A published unit-economics model puts
  $1.167 of a $1.682 task in human review — more than tokens and tool calls
  combined. Kell's `way_pricing` floor has **no human-review line at all**, so a
  Way with an expert step is underpriced today, sometimes badly.

What kell keeps and what it takes:

| Keep | Because |
|---|---|
| Per-run price, not per-step | n8n's unit is the one a buyer understands; kell already has it |
| Measured floor + tiers | nobody else can do this; it is the whole differentiator |

| Take | From | Change |
|---|---|---|
| **Charge only a verified run** | Zapier's "only successful actions" | the kernel already flushes commits only on `VERIFIED`; make the charge follow that flush, so a failed run refunds automatically |
| **Human review in the floor** | RevenueLab unit economics | `expected_cost` gains a `human_review` term when the Way has a `human` step: reviewer rate x expected minutes, measured from past review durations |
| **Optional outcome pricing** | Intercom / Sierra | a Way whose `assert:` is checkable can charge per outcome ("per invoice reconciled"), not per run. The verifier is what makes the claim honest |
| **Credits as the wallet unit** | Make / MeinGPT | the buyer tops up credits; the price in credits moves with model cost without repricing the plan |

**Anti-pattern to avoid:** Zapier's opaque task multipliers. Kell's tier table is
already more legible ("up to 20 pages, ₹299"), and it should stay that way.

| # | Item | Change |
|---|---|---|
| C6 | Human review in the price | `expected_cost` + `Terms` gain `human_review_rupees`; `way_pricing.floor_rupees` includes it; a Way with no human step is unaffected |
| C7 | Success-only billing | the purchase settles on `VERIFIED`; a `FAILED` or `ROLLED_BACK` run refunds without a support ticket |
| C8 | Outcome pricing (opt-in) | a Way may declare `pricing: per_outcome` with the `assert:` that defines it; the charge fires when that assert passes |
| C9 | Price on publish | queue the sampler on approval; when it has enough samples, write the tiers **and** set the single price from the smallest tier. A creator never has to know a switch exists |
| C10 | Credits wallet (defer) | only if buyers ask to prepay; the per-run price already absorbs model cost changes through the tier floor |

C9 also closes the trap found in the current code: a Way with `price_paise = NULL`
is free, and tiers are ignored even when they exist. Two facts have to be true to
sell a Way today, and only one of them has a UI.


## Honest limits

- Agent37's `snapshot`/`fork` are unverified. If they do not exist, a long agent
  run cannot be forked and a failed run restarts from the journal, not from a
  snapshot.
- `agent37-base` has no file API; every file moves through `exec` at 1 MB per
  chunk. Large artifacts are slow, and that is a real ceiling on artifact size.
- The reviewer role is a product concept; the kernel only knows `room_acl`. The
  mapping has to be maintained in one place or the two will drift.
- Dual-write costs 20-40% on writes. Budget for it during the migration window,
  not after.
