# Slice S07 - Nested child rooms, causal royalties, and structured refutations

**Last edited:** 2026-12-10
**Status:** 🟡 **Backend & `db/258` landed (`9597ef6a` — `258`, `static_graph_problems` cycle/depth guard, `GET /v1/rooms/{id}/children`, `/v1/studio/rollouts/{procedure_row_id}`). Remaining:** Rust child-room execution (`WAITING_CHILD`), `Refutation` persistence, `settlement.rs` royalties, `clearinghouse` Postgres persistence + `§3A.1` Wasmtime/Escrow/2PC/SSRF/blob fixes, and `WayRunPanel` UI.**

> Source: `docs/agents.md` §3 (Wave D). Deepened with Exa + Parallel research on child workflows,
> budget reservations, affine capabilities, attribution without Shapley, and `unknown` as a solver
> result.

## 1. Goal

A `[procedure]` Hypertask stops running inline and becomes a **child room** with its own blackboard
and its own budget — resolving either a pinned `.procedure.md` URL or an abstract canonical `goal:<goal_id>` (legacy `goal://` accepted) URI — and a failed verification stops being a string and becomes a **counterexample**.

1. **A child room is a room.** It has its own `way_runs` row, its own document, its own lease, its
   own checkpoints. Restarting the parent does not restart the child, and vice versa.
2. **The child's budget is sliced, not shared.** `escrow::slice_sub_budget` moves the money; the
   parent's `available_inr` drops by exactly that amount before the child starts.
3. **Three invariants hold**: no aliasing (the child cannot read the parent's frame), no double
   spend (the slice is one event), no use-after-delegation (the parent cannot spend what it sliced).
4. **A refutation is typed and says whether the check failed or could not decide.** `unknown` is not
   `failed`; conflating them ships a false accusation.
5. **Royalties follow the read graph.** `settlement.rs` already has a causal tree and a
   `royalties()` split; nothing fills them, because nothing creates a child. Once a child exists, a
   parent's margin is attributed to the authors whose outputs it actually read - not by Shapley,
   which needs subset re-evaluation that a third-party tool cannot provide.

## 2. Non-Goals

- Do **not** add recursion limits beyond the existing `recursion_guard.py` bounds (`depth <= 5`, max children `20`). Nesting works cleanly up to `depth = 5` with deterministic cycle refusal and budget slicing.
- Do **not** invent a new `[procedure]` parser syntax. `Executor::Procedure` and `SpawnSubWorkflow`
  already exist (`htn-core/src/engine.rs:94`); this slice keeps that syntax and allows the link URL
  to be either a concrete `.procedure.md` URL (pinned implementation) or a canonical `goal:<id>`
  URN (legacy `goal://` accepted — resolved at spawn to the best verified Way implementing that Goal inside the sliced budget).
- Do **not** change pricing. A child's spend is inside the parent's reservation, which the parent's
  price already covers.
- Do **not** touch the human queue (S06) or the checkout (S05).

### 2.1 Reuse, do not duplicate: `recursion_guard.py` already owns these rules

`backend/app/execution/recursion_guard.py` already implements, for the Python execution plane:
cycle detection over the real ancestor chain (`assert_no_cycle`), a max-depth bound, a max-child
count, and atomic token/tool/cost/wall-clock budgets (`check_recursion_limits`,
`AncestorChain`, `decide_child_failure_strategy`), configured by
`settings.procedure_run_max_recursion_depth` (default 5) and
`procedure_run_max_child_executions` (default 20).

The kernel plane has none of it. This slice **ports those rules to `htn-core`/`htn-server` and
reuses the same names and defaults**; it does not invent a second policy. Where the two planes
disagree, `recursion_guard.py` is the reference, and the disagreement is a board note, not a new
rule.

## 3. Locked Boundary Contracts

### 3.1 Migration `backend/db/258_child_rooms_and_refutations.sql` (idempotent)

```sql
-- A child room already has a parent pointer (db/240 `parent_room_key`); it needs the step that
-- spawned it, so a restart can find the child for a coord instead of guessing.
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS parent_coord text;

CREATE UNIQUE INDEX IF NOT EXISTS uq_way_run_child
    ON way_runs (parent_room_key, parent_coord)
    WHERE parent_room_key IS NOT NULL AND parent_coord IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_way_runs_children
    ON way_runs (parent_room_key)
    WHERE parent_room_key IS NOT NULL;

-- The status vocabulary widens by one: a parent waiting on a child is neither running nor
-- waiting on a person. `waiting_session` is the caller's own model, not a child room.
ALTER TABLE way_runs DROP CONSTRAINT IF EXISTS way_runs_status_check;
ALTER TABLE way_runs ADD CONSTRAINT way_runs_status_check CHECK (status IN (
    'running', 'waiting_session', 'waiting_human', 'waiting_child',
    'done', 'failed', 'cancelled', 'queued', 'suspended', 'verified', 'rolled_back'
));

CREATE TABLE IF NOT EXISTS step_refutations (
    id          bigserial PRIMARY KEY,
    run_id      text NOT NULL,
    room_id     uuid,
    coord       text NOT NULL,
    code        text NOT NULL,                       -- ASSERT_FAILED | ASSERT_UNKNOWN
    outcome     text NOT NULL CHECK (outcome IN ('failed', 'unknown')),
    violated    text NOT NULL,                       -- the assert expression as written
    read_set    jsonb NOT NULL DEFAULT '[]',          -- exactly the fields the expression read
    values      jsonb NOT NULL DEFAULT '{}',          -- their values at evaluation
    minimal     boolean NOT NULL DEFAULT false,       -- every value in `values` was needed
    module_digest text,                               -- the .wasm that produced the value, if any
    detail      text NOT NULL DEFAULT '',
    at          timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_step_refutations_run ON step_refutations (run_id, at DESC);

-- Postgres mirror of `problem_bank` (SQLite db.rs already has this shape) so Creator Studio,
-- cross-Way Goal scoreboards, and mined regressions query Postgres alongside `procedures` & `goals`.
CREATE TABLE IF NOT EXISTS problem_bank (
    problem_id               text PRIMARY KEY,
    tenant_id                text NOT NULL,
    goal_id                  uuid REFERENCES goals (id) ON DELETE SET NULL,
    goal_sha256              text,
    title                    text NOT NULL,
    summary                  text NOT NULL,
    difficulty_tier          text NOT NULL DEFAULT 'REGRESSION',
    source_bb_uri            text,
    fixture_workspace_bb_uri text,
    created_from_run_id      text,
    reference_proce_id       text,
    pinned_json              jsonb,
    attempt_count            integer NOT NULL DEFAULT 0,
    pass_count               integer NOT NULL DEFAULT 0,
    created_at               timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_problem_bank_goal ON problem_bank (goal_id, difficulty_tier);

-- Durable persistence for `clearinghouse.rs` (`shadow_replay` & 5% `MicroCanary` weights)
-- so rollouts survive kernel restarts.
CREATE TABLE IF NOT EXISTS procedure_rollouts (
    procedure_row_id uuid PRIMARY KEY REFERENCES procedures (id) ON DELETE CASCADE,
    goal_id          uuid REFERENCES goals (id) ON DELETE SET NULL,
    stage            text NOT NULL DEFAULT 'stable'
                     CHECK (stage IN ('shadow_replay', 'micro_canary', 'stable', 'rolled_back')),
    canary_pct       integer NOT NULL DEFAULT 100 CHECK (canary_pct BETWEEN 0 AND 100),
    shadow_report    jsonb,
    updated_at       timestamptz NOT NULL DEFAULT now()
);
```

`read_set` is not new work: `projection::eval` already returns `EvalOut { value, reads }`
(`htn-core/src/projection.rs:33-63`). The refutation carries the reads and only those values, which
is what makes it a counterexample rather than a dump.

### 3.2 The spawn

`room_worker.rs`'s `SpawnSubWorkflow` arm currently dispatches the URL through the HAL as if it were
an ordinary step (`room_worker.rs:433-462`). It becomes:

```
KernelAction::SpawnSubWorkflow { coord, url, depth, inputs, budget_frame } =>
    resolved_doc = if url.starts_with("goal://") { top_verified_procedure_for_goal(url, max_cost = step.max_cost_inr) } else { url }
    amount = step.max_cost_inr                       (the sub-budget is the step's own cap)
    escrow::slice_sub_budget(doc, &engine.frame_id, &budget_frame, amount)?   // parent pays now
    child = rooms.create_child(parent = run_id, parent_coord = coord.raw_id,
                               document = resolved_doc, inputs = inputs, depth = depth + 1)
    child_doc = BlackboardDoc::init_at(depth + 1, ...)
    escrow::lock_run(&mut child_doc, amount, now)     // the child's root frame IS the slice
    persist(parent, doc, WAITING_CHILD)
    persist(child, child_doc, QUEUED)
```

The order is the contract. Slicing before creating means a crash between the two leaves the parent
short by `amount` with no child - recoverable, because the slice is an event and the retry is
idempotent per coord. Creating before slicing means a child exists with no budget, which runs until
its first reserve fails. Slice first.

`BlackboardDoc::init_at(depth + 1, ...)` and `lock_run` already exist; the child's root frame is
`ROOT_FRAME`, so `frame_inflow` returns `locked_inr(doc)` (`escrow.rs:125-128`) and the child can
spend exactly the slice and no more.

### 3.3 Completion and failure

```
child reaches done     -> parent: complete_step(coord, child_output, actual_cost, now)
                          child: status = verified (or done, per its own verification)
child reaches failed   -> parent: fail_step(coord, CHILD_FAILED, child's refutation, now)
                          the child's unspent slice is refunded by rollback_and_refund(child_doc)
child's lease expires  -> the parent stays WAITING_CHILD; the child is re-claimed by the pool
```

A parent does not poll. `WAITING_CHILD` sets `next_wake_at_ms` and the child's completion writes a
`wake` notification, exactly as a human answer does. A parent that polls is a parent that burns a
worker slot per second per child.

Depth is capped by `procedure_run_max_recursion_depth` (default 5, the same setting the Python plane
reads) and child count by `procedure_run_max_child_executions` (default 20). Both are
**publish-time** checks against the document's static nesting where possible, and run-time checks
otherwise; a run that fails at depth 6 has already spent money, so the static case is the one that
matters.

### 3.4 The refutation

```rust
pub enum RefutationOutcome { Failed, Unknown }

pub struct Refutation {
    pub code: String,                     // ASSERT_FAILED | ASSERT_UNKNOWN
    pub outcome: RefutationOutcome,
    pub violated: String,                 // the expression, verbatim
    pub read_set: Vec<String>,            // EvalOut.reads
    pub values: BTreeMap<String, Value>,  // only those keys
    pub minimal: bool,
    pub detail: String,
    pub module_digest: Option<String>,    // the .wasm that produced the value, when one did
}
```

Two changes to `engine.rs::complete_step`:

- **`projection::eval` returning `Err` is `Unknown`, not a crash.** Today an unresolvable path or a
  type error propagates as `KernelError`, which the host treats as a hard failure. That conflates
  "the assertion is false" with "the assertion could not be evaluated", and the second one is not
  evidence against the output. It becomes `ASSERT_UNKNOWN` with the error text in `detail`.
- **A false assertion carries its witness.** `fail_step` receives the `Refutation` instead of a
  formatted string, and the worker writes it to `step_refutations` before it rolls back.

`minimal` is `true` when `read_set` is non-empty and the expression, re-evaluated with each read
removed in turn, still returns false for at least one removal - i.e. the counterexample is not
obviously shrinkable. A full minimiser is out of scope; the flag is honest about which one it is.

`module_digest` is set when the step that produced the values ran a `.wasm` sanitizer or module, so
the proof viewer can name the exact module a counterexample came from. A counterexample you cannot
attribute to a module is a rumour.

### 3.5 Causal royalties: the tree already exists, nothing fills it

`settlement.rs` already models the causal tree - `RunNode { run_id, parent_run_id,
parent_budget_frame, margin_inr, depth }`, `tree(docs)`, and `royalties(nodes, weights)`
(`settlement.rs:82-149`). It is dead code today for one reason: nothing creates a child document, so
`parent_run_id` and `parent_budget_frame` are never set. §3.2 is what makes it real.

The weights are **the read graph**, not Shapley:

```
for each child node C of parent node P:
    for each parent step S that read a field C produced:
        P's margin is attributed to the authors of C in proportion to the fields read
```

- Shapley needs the system to be re-evaluated on arbitrary subsets of components. With
  third-party tools and non-deterministic models that subset evaluation does not exist, which is
  exactly the objection BOHM raises; a read-path attribution is computable from data the engine
  already records.
- `projection::reads` already gives the read set per evaluation, and `FieldEntry` already carries
  `author`, so the edge "P read C's output" is derivable with no new tracking.
- The double-count guard stays: a child's margin is settled once, from its own escrow events, and a
  node appears once in `tree(docs)` because `run_id` is the key.
- Attribution is capped at the parent's own margin: the sum of a node's shares never exceeds
  `own_margin_inr(node)`. `royalties` already normalises by total weight; the cap is a `CHECK` on
  `room_settlements`' siblings, asserted in a test.

### 3.6 The room UI

`WayRunPanel` shows a child as a collapsible node with its own status, its own budget bar
(`locked`, `spent`, `remaining` from the child's escrow events), and a link to `/chat?room={child_id}`.
Clicking it opens the child room - the same `RoomView`, because a child room is a room.

The proof viewer is one panel with three parts:

- `violated`, verbatim, with the coordinate;
- a table of `read_set` -> `values`, each row linking to the field it came from;
- `module_digest` when present, linked to the module, so a `.wasm` counterexample is inspectable.

An `unknown` renders in the same panel with a different label and a different colour, and shows
`detail` - never the word "failed". The distinction is the whole point: one says the output is
wrong, the other says kell could not tell.

**Design & Motion:** Follow `app/globals.css` / `chat.css` tokens and [`docs/ios_animation.md`](../ios_animation.md): animate collapsible Hypertask child nodes and Proof Inspector disclosures smoothly (`transform`/`opacity` only, no height/blur animations that repaint or shift `useSlideHighlight` rows), use `PanelShell` / `dg-canvas-in` (`--dg-smooth`) when inspecting `.wasm` modules, `--dg-micro` on child links, and honor `prefers-reduced-motion`.

### 3.7 Creator improvement loop (`step_refutations`, `shadow_replay` & `MicroCanary`)

`step_refutations`, `problem_bank::mine_regression`, and `clearinghouse.rs` (`shadow_replay`, `MicroCanary`) close the loop for improving existing Ways (`docs/blinkit/creators.md`):

- **Load failed cases into draft `v+1`:** Creators inspect grouped `step_refutations` + buyer `data-pinned` overrides and replay the redacted `pinned_json` fixture on their draft from the failing step onward.
- **Stage 0 Shadow Replay:** Run `clearinghouse::shadow_replay` offline against historical verified runs (skipping `commit: true` steps) to verify pass-rate, cost (`₹`), and latency diffs before shipping.
- **Stage 1 Micro-Canary:** Roll `v+1` out to 5% of new runs with automatic circuit-breaker fallback on failure spikes, plus sub-Goal (`goal:<id>`) upgrade nudges when a child dependency improves.
- **Kernel & Gateway Endpoints:** `GET /api/rooms/{id}/children` (forwarded via `room_canvas.py`), `POST /api/registry/{id}/replay` (`shadow_replay`), and `POST /api/registry/{id}/canary` (`MicroCanary` weight update stored in `procedure_rollouts`).

### 3.8 Rollout, Failure Matrix, Observability & UI Wirestates

- **Expand-Contract Rollout & Rollback:** Apply `258_child_rooms_and_refutations.sql` (`parent_coord`, `step_refutations`, `problem_bank`, `procedure_rollouts`, widened `way_runs` status check preserving all existing statuses) $\rightarrow$ deploy Rust (`htn-core` refutations + depth/cycle guard + `room_worker` `WAITING_CHILD` + `settlement.rs`) + Python (`procedures.py` publish depth check, `room_canvas.py` child tree) $\rightarrow$ deploy `components/chat/WayRunPanel.tsx` child + proof views. Rollback toggles inline child execution off only if needed before traffic shifts.
- **Failure Modes & Timeouts:** Child lease expires $\rightarrow$ parent stays cleanly parked `WAITING_CHILD` while worker re-claims child. Child exceeds slice budget (`BudgetExhausted`) or asserts false (`ASSERT_FAILED`) $\rightarrow$ refunds unused child slice once and surfaces child's typed `Refutation` on parent step (`CHILD_FAILED`). Missing field on assert (`ASSERT_UNKNOWN`) -> `outcome = 'unknown'` (never marks output wrong). Recursive self-reference -> rejected statically at publish (`400`) and dynamically at spawn (`RECURSION_CYCLE` / `RECURSION_DEPTH_EXCEEDED`).
- **Observability & Retention:** Emit `child_room.spawn` OTel spans (`parent_room_id`, `depth`), track `failed` vs `unknown` `step_refutations` ratio, `MicroCanary` circuit-breaker trips, and retain 100% of `step_refutations` + `problem_bank` regression fixtures indefinitely.
- **Kernel Robustness & Container SQLite Retirement (`revision.md §3.1` & `§3A.1`):**
  - **Migrate prod state out of ephemeral container SQLite:** Move `problem_bank` + `procedure_rollouts` + `clearinghouse` cluster/version stats (`clearinghouse.rs`) in hosted `htn-server` onto Postgres tables (`258`) so container redeploys never drop regression fixtures or canary weights; fix `clearinghouse.rs` `ClusterRing` 1-run premature promotion and `share = 1.0` starvation bugs and wire persistence into `room_worker`.
  - **Wasmtime multi-tenant hardening (`wasm_sandbox.rs:94,208,215-219`, `native_hal.rs:1178-1208`):** Keep deterministic **Fuel** (`consume_fuel = true`) + `Config::max_wasm_stack`, isolate `wasmtime::Engine`/epoch timers per call (so Call A's `increment_epoch()` cannot trap healthy Call B under shared `set_epoch_deadline(1)`), offload watchdog + `std::fs`/AEAD/`flate2`/HTTP onto `spawn_blocking` instead of raw OS threads on Tokio workers, pre-compile/cache remote `.wasm` artifacts once by digest (`.cwasm`) instead of re-fetching/re-hashing 4x per step, and clear `NativeHal::calls`/`workspace`/`hybrid` on reuse.
  - **Engine State Machine, Escrow, 2PC & Sub-Workflow Invariants (`engine.rs`, `escrow.rs`, `room_worker.rs`):** Enforce `StepStatus` transitions in `Engine::complete_step` (`engine.rs:784-920`) and release reservations on `Err`; reject `NaN`/negative costs in `escrow::reserve_step`/`settle_step` (`escrow.rs:283,310`) and make `escrow::rollback_and_refund` (`escrow.rs:394-402`) idempotent; sync `doc.status` cleanly across `SUSPENDED`/`FAILED`/`ROLLED_BACK` to stop double rollbacks (`routes.rs:1879-1891`); persist partial outputs in `InvokeParallelBatch` (`room_worker.rs:461-498`); preserve `Private` IFC taint + budget slicing in `SpawnSubWorkflow` (`native_hal.rs:978-995`); execute or synchronously retire `PendingCommit` 2PC records (`engine.rs:748,766`, `room_worker.rs:680-730`) instead of silently clearing them.
  - **Multi-Tenant Blobs & Network SSRF (`pg_rooms.rs`, `native_hal.rs`):** Key `way_run_blobs` by `(room_key, digest)` (avoiding `PRIMARY KEY(digest)` cross-tenant collision at `pg_rooms.rs:793`) and scope shared `'knowledge'` blob lookups (`pg_rooms.rs:831`) strictly; enforce `check_endpoint` + redirect refusal uniformly across `http.rs`, `fetch_wasm`, and `run_a2a` (`native_hal.rs:792-802`), never forwarding `PinnedDomain` auth headers to untrusted agent-card URLs.
  - **Short claim transactions & strict timeout nesting (`pg_rooms.rs:43`, `http.rs:28-29`, `revision.md §3B` & `§3C`):** Claim the row + bump `lease_epoch` and commit immediately before running external I/O, guarding writes solely by `(lease_owner, lease_epoch)` plus a stalled-lease reaper (`locked_until < clock_timestamp()`); configure bounded `.acquire_timeout` and Postgres `statement_timeout` on `PgRooms::connect` (`max_connections(8)`), and strictly nest downstream timeouts (`adapters/http.rs` `120 s` / gateway model calls / `tool_oauth.py` `15 s`) under upstream HTTP/gateway caller budgets (`room_canvas._kernel_call` `30 s`, `WayPage.tsx:446` `25 s`, `db/session.py:50` `command_timeout=300 s`).
  - **Graceful `SIGTERM`, Poison-Pill Quarantine, Bulkheads & Kill-Switch (`main.rs:169`, `room_worker.rs`, `revision.md §3C`):** Listen for Unix `SIGTERM` alongside `ctrl_c()` in `htn-server/src/main.rs` so Railway redeploys stop claiming new rooms and drain/release in-flight leases cleanly; track `claim_attempts` (or bounded poison-pill cap) so a room that crashes workers repeatedly transitions to `FAILED` instead of crash-looping forever; cap per-host outbound concurrency (`Semaphore` bulkhead + per-host cooldown breaker) in `htn-runtime-native`; and gate `SpawnSubWorkflow` behind a runtime `HTN_ENABLE_CHILD_ROOMS` kill-switch.

## 4. Allowed Files

- `backend/db/258_child_rooms_and_refutations.sql` *(new)*
- `htn-kernel/crates/htn-core/src/engine.rs` (the assert path, `Refutation`, depth/cycle checks)
- `htn-kernel/crates/htn-core/src/escrow.rs` (only if a test shows a gap; no formula change)
- `htn-kernel/crates/htn-server/src/room_worker.rs` (`SpawnSubWorkflow`, `WAITING_CHILD`)
- `htn-kernel/crates/htn-server/src/settlement.rs` (read-path weights for `royalties`)
- `htn-kernel/crates/htn-server/src/clearinghouse.rs` & `problem_bank.rs` (shadow replay / regression bridge into Studio endpoints)
- `htn-kernel/crates/htn-server/src/pg_rooms.rs` (`create_child`, `children`)
- `htn-kernel/crates/htn-server/src/db.rs` (the SQLite mirror of the same two calls)
- `htn-kernel/crates/htn-server/src/routes.rs` (child listing + shadow-replay/canary endpoints on `/api/rooms/{id}` / `/api/registry/...`)
- `backend/app/api/room_canvas.py` (child listing passthrough)
- `backend/app/api/procedures.py` (publish-time depth check only)
- `htn-kernel/crates/htn-core/tests/refutation.rs` *(new)*
- `htn-kernel/crates/htn-server/tests/child_rooms.rs` *(new)*
- `routing_kell_frontend/components/chat/WayRunPanel.tsx`

## 5. Exit Tests and Commands

1. **Slice before spawn.** After `SpawnSubWorkflow`, `available_inr(parent)` has dropped by exactly
   the step's `max_cost_inr`, and `locked_inr(child_doc)` equals it.
2. **Parent cannot spend the slice.** A parent step after the child tries to reserve more than
   `available_inr(parent)` -> `BudgetExhausted`. This is the no-use-after-delegation test.
3. **Child cannot exceed its slice.** A child step reserving more than its lock -> `BudgetExhausted`;
   the parent's remaining budget is untouched.
4. **No aliasing.** The child's doc has no field or frame belonging to the parent; a projection in
   the child that names a parent field fails to resolve.
5. **One child per coord.** Two spawns of the same coord (a retried worker) -> one child room,
   enforced by `uq_way_run_child`, and one slice.
6. **Restart mid-child.** Kill the worker while the parent is `WAITING_CHILD`; the child is
   re-claimed and finishes; the parent completes without a duplicate child.
7. **Child failure propagates as a refutation.** A child whose assert fails -> the parent's step
   fails with `CHILD_FAILED`, the child's refutation row is present, and the child's unspent slice is
   refunded exactly once.
8. **False is not unknown.** `assert: $.total > 100` with `total = 5` -> `failed` with
   `values.total = 5`. `assert: $.missing > 100` -> `unknown` with the error in `detail`. Both rows
   exist; only the first is a counterexample.
9. **Depth cap.** Publishing a document nested past `procedure_run_max_recursion_depth` -> 400 at
   publish; no `procedures` row. A document that only nests dynamically fails at spawn with
   `RECURSION_DEPTH_EXCEEDED`, matching `RecursionDepthExceeded` in `recursion_guard.py`.
10. **Refutation is minimal-ish.** `read_set` contains only the fields the expression actually read,
    not the whole blackboard.
11. **Cycle.** A procedure that reaches itself -> `RECURSION_CYCLE`, the same refusal
    `assert_no_cycle` gives the Python plane.
12. **The tree is populated.** After a spawn, `settlement::tree(&docs)` returns a child whose
    `parent_run_id` is the parent and whose `depth` is the parent's plus one.
13. **Royalties follow the read graph.** A parent step that read the child's output produces a
    `RoyaltyShare` for the child's author; a parent step that did not read it produces none.
14. **Royalties do not exceed the margin.** For every node, the sum of its shares is `<=`
    `own_margin_inr(node)`; a child appears once, so no author is paid twice for one node.
15. **Counterexample names its module.** A `.wasm` sanitizer step whose assert fails stores a
    `module_digest` equal to the module's hash.

```powershell
cd htn-kernel; cargo test -p htn-core; cargo test -p htn-server; cargo clippy -- -D warnings
$env:HTN_TEST_DATABASE_URL = "<scratch>"; cargo test -p htn-server -- --ignored
cd ..\backend; python -m pytest tests\test_room_*_offline.py tests\test_way_runs_e2e.py tests\test_recursion_guard_offline.py -q
cd ..\routing_kell_frontend; npx vitest run; npm run build
```

## 6. Evidence the evaluator must see

- `SELECT id, parent_room_key, parent_coord, status FROM way_runs WHERE parent_room_key = ...;` ->
  one row per spawned coord, before and after test 5.
- The escrow events for one run: `RunLocked`, `SubBudgetSliced`, `StepReserved` - printed in order,
  showing the parent's available dropping at the slice.
- `SELECT code, outcome, violated, read_set, values, module_digest FROM step_refutations
  WHERE run_id = ...;` for test 8 -> two rows, `failed` and `unknown`, with different `values`.
- `settlement::tree` output for one parent and one child, printed as `(run_id, parent_run_id, depth)`
  for test 12, and the `RoyaltyShare` list for test 13.
- Cargo and pytest counts.

## 7. What this slice must not make worse

- **The single-run budget.** A root run still locks once and spends within it. A slice is a transfer
  inside that lock, never a second lock.
- **`rollback_and_refund`.** A failed child refunds its own frame; it must not refund the parent's
  or the run's. `settlement.rs::royalties` walks `RunNode`; a child appearing twice would double a
  royalty, so children are counted once, from their own escrow events.
- **The worker's fairness.** A parent parked on a child must not hold a lease for the duration of
  the child. `WAITING_CHILD` releases the lease like `SUSPENDED` does.
- **`ASSERT_FAILED` as a string.** Existing documents and tests that read the error message keep
  working; the typed refutation is additive, and the message stays.

## 8. Research notes

- LittleHorse, *Child Workflows*: a child is a separate `WfRun` with its own `WfSpec`, launched by a
  parent that can continue and later wait for it - not a subroutine in the parent's state.
- runifold RFC 0024, *Budget Reservations and Durable Parallel Workflows*: atomic consumption does
  not give concurrent siblings deterministic ownership; without reservation the first-polled branch
  can consume the whole remaining budget, and a restart loses which branches completed.
- Microsoft Durable Task / sub-orchestration and flow-harness `budget.maxNodeStarts`: child runs get
  their own state and their own budget; the parent's budget is reduced at spawn.
- *Linear types and effect systems* and Rust's affine types: a capability that is moved cannot be
  used twice; that is the type-level statement of "no double spend".
- BOHM, *Zero-Cost Hierarchical Attribution for Compound AI Systems* (arXiv 2605.22866): Shapley
  attribution presupposes evaluating the system on arbitrary component subsets, which fails for
  third-party components; hierarchical path attribution is the computable alternative - and kell's
  `projection::reads` already records the paths.
- *Computational Copyright: Towards A Royalty Model for Music Generative AI* (arXiv 2312.06646) and
  *Attribution-by-design* (arXiv 2510.08062): royalty splits need an explicit, auditable attribution
  rule, not a negotiated percentage.
- cvc5, *SMT Solver Outputs*: the result is `sat`, `unsat`, or `unknown`, and `unknown` is a
  first-class answer, not an error and not `unsat`.
- *Satisfiability Modulo Theories: Applications and Challenges* (Dutertre & de Moura): "Most basic
  solver: just gives a Yes/No answer (or Unknown)" - the trichotomy is the model, not an edge case.
- *Token Budgets: An Empirical Catalog of 63 LLM-Agent Budget-Overrun Incidents*: the three
  invariants a delegated budget must hold are no aliasing, no double-spend, no use-after-delegation.
