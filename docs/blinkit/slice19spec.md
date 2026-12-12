# Slice 19 — HTN-Kernel Compiler Correctness, Hierarchical Escrow, Structured Parallelism & Unified Sub-Workflow Execution

**Status:** Specification (Phase 1 of Kernel Hardening)
**Date:** 2026-12-12
**Scope:** `htn-kernel/crates/htn-core` (`parser.rs`, `ifc.rs`, `projection.rs`, `engine.rs`, `escrow.rs`), `htn-kernel/crates/htn-runtime-native` (`native_hal.rs`), `htn-kernel/crates/htn-server` (`room_worker.rs`).
**Follow-up (Slice 20):** Phase 2 — HTML5 RAWTEXT `#htn-ledger` codec & delta revisions, SQLite WAL/`busy_timeout`, Axum route-scoped `DefaultBodyLimit`, gateway bulkhead separation, Canvas `<iframe>` CSP hardening.

---

## 1. Problem Statement

As Kell scales from simple 3–5 step Ways to **15-step parallel fan-outs, 5-layer nested Ways, and 200 KB+ multi-artifact procedures**, our compiler & runtime audit exposed **8 P0 correctness defects** across four core subsystems of `htn-kernel`:

1. **Missing Static Compiler Passes (`parser.rs`, `ifc.rs`, `projection.rs`):** DAG cycles & self-edges compile cleanly and spin `room_worker` forever; forward `after:` edges bypass static IFC taint order; negative/`NaN`/`Inf` costs bypass `BudgetOverflow`; parallel write conflicts are caught only *after* both branches spend money; `[$.a]` list literals fail lexing and `?.` optional paths misbehave.
2. **Hierarchical Escrow Drift (`escrow.rs`):** `release_run` and `rollback_and_refund` ignore `delegated_spent_inr`, over-paying or over-refunding parent runs that delegated budget to child rooms; unused `SubBudgetSliced` holds are never returned on child failure/under-spend.
3. **Unstructured Parallel Batch State Machine (`engine.rs`, `room_worker.rs`):** Partial `prepare()` / `ParallelWriteConflict` failures leak reservations; `complete_parallel_batch` crashes after a branch rollback; `apply_parallel_results` discards `RollbackAndFail` and overwrites DB status with `RUNNING`; non-`Completed` parallel outcomes (`Suspended`, `AsyncPending`, `ToolJobPending`) leave steps `Pending`, causing infinite 250 ms re-dispatch loops.
4. **Divergent Sub-Workflow & Eager Sweep Semantics (`engine.rs`, `native_hal.rs`, `room_worker.rs`):** `room_worker` hardcodes `depth = 0` on restore (defeating `MAX_DEPTH = 16`); `compose_chat_body` erases `{{item}}` to `""` before `run_sweep` ever sees it; inline `run_child` drops `commit: true` side effects, ignores `RollbackAndFail`, ignores parent budget slices, and aborts on parallel/human child steps.

---

## 2. Design Principles & Kell's Tradeoffs

Kell's kernel is a **deterministic, embeddable Rust core (`htn-core`)** compiled both to native (`htn-server` + `htn-tauri`) and `wasm32`, backed by **zero-external-broker durability** (SQLite + `BlackboardDoc`). Therefore, every architectural pattern in Slice 19 obeys four constraints:

1. **Compile-Time Rejection Over Runtime Rollback:** Catch cycles, write conflicts, invalid budgets, unsupported `sweep` executors, and malformed JSONPath expressions at **parse/compile time** (0 tokens spent, instant Studio feedback).
2. **Pure Append-Only Accounting:** Never mutate balances in place; every hold, slice, return, settlement, and refund is a balanced event in `doc.ledger`.
3. **Exhaustive State-Machine Handling:** Use Rust's type system (`#[must_use]` on `KernelAction` returns) so callers *cannot* silently drop `RollbackAndFail` or `Suspended`.
4. **Zero Divergence Between Execution Surfaces:** Inline `run_child` and room-backed `room_worker` must enforce identical invariants (`MAX_DEPTH`, budget slices, `RollbackAndFail`, `fallback:`, `commit: true`).

---

## 3. Component-by-Component Architecture & Patterns

### Component A — Multi-Pass Static Compiler Frontend (`parser.rs`, `ifc.rs`, `projection.rs`)

#### Current Defects
- `build_dag` (`parser.rs:1797-1881`): No cycle detection; `if !steps[i].after.is_empty()` overwrites `edges` *after* `dep != coord` filtering (allowing self-loops).
- `ifc::validate_workflow` (`ifc.rs:72`): Iterates steps in source listing order rather than topological order.
- `apply_attributes` (`parser.rs:949-956, 1468-1472`): Accepts negative, `NaN`, and `Inf` `max_cost_inr`.
- `check_prompt` (`parser.rs:1039-1050`): Skips `system:` placeholder validation when `prompt:` is `None`.
- `Step::read_keys()` (`parser.rs:793-795`): Scans `step.assert` as blackboard reads instead of self-output reads.
- `parser.rs:1342-1352`: Swallows malformed step headers into the previous step's YAML body.
- `parser.rs:1503-1508`: Accepts `- sweep:` on unsupported executors (`wasm`, `a2a`, `langserve`, `stdio`, `procedure`, `human`).
- `projection.rs`: `]` in `is_word_char` breaks `[$.a]`; malformed bracket indices (`foo[bar]`, `foo[-1]`) silently dropped; `optional` flag ignored in `walk()`; non-transitive `loose_eq` (`"1" == 1 == true`, `"1" != true`) and silent `NaN`/`Inf` coercion.

#### Chosen Pattern: **Linear-Time Compiler Pass Pipeline (Tarjan SCC + Parallel Write-Set Disjointness + Topological IFC)**

```mermaid
flowchart LR
    A["procedure.md"] --> B["1. Lex & Parse AST"]
    B --> C["2. Domain & Executor Check (finite cost, sweep target, system+prompt placeholders)"]
    C --> D["3. Tarjan SCC Cycle Check & Topo Order"]
    D --> E["4. Parallel Write-Set Disjointness (Antichain WAW Check)"]
    E --> F["5. Topological IFC Taint Pass"]
    F --> G["Validated Workflow IR"]
```

- **Tarjan's SCC (`O(V + E)`):** Runs immediately after `build_dag`. Rejects any SCC with `len > 1` or any self-edge `(u, u)` with an exact cycle trace (`cycle detected: 1 -> 2 -> 1`), and emits a canonical `topo_order: Vec<usize>` used by all downstream passes.
  - *Why Tarjan over naive DFS or runtime deadlock detection:* Single linear pass gives both exact cycle witnesses for Studio diagnostics and a guaranteed topological ordering for IFC.
- **Static Parallel Write-Set Disjointness (Compiler Alias/Hazard Analysis):** For every pair of steps `(u, v)` that are **unordered** in the DAG (neither `u` reaches `v` nor `v` reaches `u`, i.e., they can run in the same parallel batch), check `writes(u) ∩ writes(v) == ∅`. Reject overlapping output keys at compile time with `CompileError::ParallelWriteConflict { a, b, key }`.
  - *Tradeoff vs. runtime-only conflict detection:* Slightly stricter if two mutually-exclusive `when:` branches write the same key; **mitigation:** allow shared write keys ONLY when both steps have provably disjoint `when:` guards or explicit sequential `after:` ordering (or emit an explicit opt-in `merge:` rule later). For unguarded parallel siblings (`2a`, `2b`), compile-time rejection prevents wasted LLM spend and un-rolled-back side effects.
- **Strict Expression & JSONPath Semantics (`projection.rs`):**
  - Remove `]` from `is_word_char` so `[$.a, $.b]` lexes cleanly.
  - Return `ExprSyntax` on malformed/negative/unclosed bracket indices (`foo[bar]`, `foo[-1]`, `foo[0`).
  - Thread `optional: bool` into `walk()`: required paths fail cleanly on missing keys / non-object traversal; optional paths (`$.a.b?`) short-circuit to `Value::Null` at any missing or `Null` intermediate segment.
  - Enforce finite-number domain (`!n.is_finite()` → `EvalError::NonFiniteNumber`) and strict type equality in `loose_eq` (no `Bool`-to-`f64` coercion, preserving transitivity).
- **Separate `self_reads` vs. `blackboard_reads`:** `Step::read_keys()` excludes `step.assert` (which evaluates against the step's own output), eliminating false staleness invalidations and false IFC taint edges.

---

### Component B — Hierarchical Escrow & Double-Entry Budget Ledger (`escrow.rs`)

#### Current Defects
- `release_run` (`escrow.rs:407-409`) and `rollback_and_refund` (`escrow.rs:452`) compute `locked_inr(doc) - settled_inr(doc)` and ignore `delegated_spent_inr(doc)`.
- `SubBudgetSliced` holds are never returned when a child fails, rolls back, or spends less than its slice (`escrow.rs:173-185, 248-255`).
- `lock_run` (`escrow.rs:260-265`) and `slice_sub_budget` (`escrow.rs:282`) do not check `.is_finite()` and guard idempotency with `locked_inr > 0.0` / `released_inr > 0.0` instead of event-existence predicates (breaking ₹0.00-budget free runs).

#### Chosen Pattern: **Balanced Hierarchical Encumbrance Ledger (Double-Entry Parent-Child Settlement)**

```mermaid
flowchart TD
    L["RunLocked (Parent Pool: ₹100)"] --> R["StepReserved (Hold: ₹20)"]
    L --> S["SubBudgetSliced (Child Hold: ₹50)"]
    R --> ST["StepSettled (Actual: ₹12, Release ₹8)"]
    R --> RR["StepReservationReleased (Cancel: ₹20)"]
    S --> DS["SubBudgetSettled (Child Actual: ₹35, Return ₹15)"]
    S --> DR["SubBudgetReturned (Child Rollback: Return ₹50)"]
```

- **Conservation Invariant (asserted in property tests on every transition):**
  $$\text{locked} = \text{available} + \text{active\_step\_holds} + \text{active\_child\_slices} + \text{settled\_local} + \text{settled\_delegated} + \text{released} + \text{refunded}$$
- **New Balanced Event Variants:**
  - `SubBudgetReturned { coord, child_run_id, amount_inr }`: Counter-entry dissolving unused or rolled-back child slice liquidity back into parent `available_inr`.
  - When a child completes with `actual_spent <= sliced`: record `DelegatedSpent(actual_spent)` + `SubBudgetReturned(sliced - actual_spent)`.
  - When a child rolls back: record `SubBudgetReturned(sliced)` so parent fallbacks or subsequent steps aren't starved.
- **Exact Terminal Accounting:**
  - `total_spent(doc) = settled_inr(doc) + delegated_spent_inr(doc)`
  - `release_run` releases `max(0.0, locked_inr(doc) - total_spent(doc))` (and guards with `has_event(RunReleased)` instead of `released_inr > 0.0`).
  - `rollback_and_refund` refunds `max(0.0, locked_inr(doc) - total_spent(doc))` (or full `locked_inr` when child rooms were also rolled back and returned their slices).
- **Finite Non-Negative Domain Guard:** Centralize `validate_amount(amount_inr: f64)` (`amount.is_finite() && amount >= 0.0`) across `lock_run`, `reserve_step`, `settle_step`, `slice_sub_budget`, and `parser.rs`.

---

### Component C — Structured Parallel Batch Execution (`engine.rs`, `room_worker.rs`)

#### Current Defects
- `Engine::step` (`engine.rs:559-577`): Partial `prepare()` failure leaks reservations made for earlier siblings in the batch; human/sub-workflow steps in `ready` block independent ready siblings (`break` at line 565).
- `complete_parallel_batch` (`engine.rs:1152-1167`): `ParallelWriteConflict` leaks reservations; after branch 1 rolls back the run, continuing the loop on branch 2 crashes with `IllegalTransition("the run was rolled back")`.
- `room_worker.rs:849-894`: Non-`Completed` outcomes (`Suspended`, `AsyncPending`, `ToolJobPending`) in a parallel batch do NOT call `mark_running` / `suspend_step` / `open_callback`, leaving the step `Pending` for an infinite 250 ms re-dispatch loop.
- `room_worker.rs:322, 324, 962, 1014, 1424-1429`: `RollbackAndFail` returned by `complete_step` / `complete_parallel_batch` is silently discarded and overwritten with `db::RUNNING`.

#### Chosen Pattern: **Structured Concurrency Scope + Atomic Batch Reservation + `#[must_use]` Exhaustive Outcome Reconciliation**

1. **All-or-Nothing Batch Preparation (Transactional `prepare_batch`):**
   - Validate and project all ready parallel invocations *before* recording any `StepReserved` holds; if any branch fails preparation, zero reservations are leaked.
   - Partition `ready` steps cleanly: batch all immediately dispatchable non-human, non-subworkflow steps together without letting a human/subworkflow step in `ready[k]` starve `ready[k+1..]`.
2. **Per-Branch Heterogeneous Outcome Reconciliation (No Infinite Loops):**
   - Inside `room_worker`, each branch outcome in a parallel batch is reconciled individually against `Engine`:
     - `Completed` → collected for `complete_parallel_batch` (which short-circuits immediately on the first `RollbackAndFail` and releases remaining reservations cleanly).
     - `AsyncPending` / `ToolJobPending` → calls `engine.mark_running(...)` + records async poll handle so it is polled, **never** re-dispatched.
     - `Suspended` → calls `engine.suspend_step(...)` + `open_callback(...)` so the human/credential gate parks cleanly while sibling outputs are preserved.
     - `Err(e)` → routed through `engine.fail_step(...)` (honoring `on_error: continue` / `fallback:` / rollback).
3. **Compile-Time Safety (`#[must_use]`):**
   - Annotate `complete_step`, `complete_parallel_batch`, and `fail_step` with `#[must_use]` and route every call in `room_worker.rs` through a single helper `handle_terminal_action(db, room_id, doc, action)` so `RollbackAndFail` (and refutation recording) can **never** be ignored on resume, poll, inline-child, or parallel completion.

---

### Component D — Unified Sub-Workflow Execution, Durable `depth`, & Deferred Sweep Scoping (`engine.rs`, `native_hal.rs`, `room_worker.rs`)

#### Current Defects
- `room_worker.rs:257`: `Engine::restore(..., 0, "0")` hardcodes `depth = 0`, bypassing `MAX_DEPTH = 16` across child rooms.
- `engine.rs:440, 444-445`: `Engine::restore` wipes `context_threads`, `pending_turns`, and `creators` on every park/restart.
- `engine.rs:746-759, 1455` vs `native_hal.rs:2704-2763`: `compose_chat_body` eagerly interpolates `{{item}}` to `""` before `run_sweep` runs.
- `native_hal.rs:845-979`: `extract_sweep_items` silently truncates >25 items; empty list hard-fails; `per_item_budget` floor `0.01` can exceed `max_cost_inr`; mid-sweep `Suspended` discards completed items.
- `native_hal.rs:1805-2038`: Inline `run_child` uses `init_child` (ignores parent budget slice), ignores `RollbackAndFail` (returns `Completed` on rolled-back child!), drops `commit: true` side effects, breaks `fallback:`/`on_error: continue`, and silently returns `Completed` after 512 transitions.

#### Chosen Pattern: **Lexical Deferred Template Binding (for `sweep`) + Unified Child-Execution Invariants + Persisted `depth`**

1. **Durable Depth & Restore Preservation:**
   - Persist `depth: u32` in `BlackboardDoc` metadata (`htn-depth`) and pass `doc.depth` into `Engine::restore` in `room_worker.rs:257`. `MAX_DEPTH = 16` is now enforced identically across both inline `run_child` and room-backed child rooms.
   - Persist `creators` and active `context_threads` summary in `doc` (or DB sidecar) so parks/restarts never wipe royalty attribution or conversation continuity.
2. **Lexical Deferred Interpolation for `sweep`:**
   - When `step.sweep.is_some()`, `compose_chat_body` preserves `{{item}}` and `{{item.*}}` (leaving them unresolved in the template closure) while interpolating all outer-scope blackboard variables (`{{topic}}`, `{{rubric}}`, etc.).
   - `native_hal::run_sweep` then binds `item` lexically per fan-out instance — so `{{item}}` lands in the exact place the author wrote it instead of being erased and appended at the end!
   - **Sweep safety invariants:**
     - Empty sweep list → returns `Completed { output: { "items": [], "count": 0 } }` cleanly (not a hard crash).
     - List > `MAX_SWEEP_ITEMS` → returns explicit `HalError::Workflow("sweep list has N items, exceeding cap 25")` (or explicit `truncated: true` if configured) instead of silent data loss.
     - Per-item budget strictly `invocation.max_cost_inr / items.len()` (no `0.01` floor that overflows total step budget).
3. **Inline `run_child` Feature Parity (`native_hal.rs:1805-2038`):**
   - Switch `Engine::init_child` → `Engine::init_child_with_slice(..., invocation.max_cost_inr, ...)`.
   - Inspect `complete_step` return value: propagate `KernelAction::RollbackAndFail` as `Err(HalError::Workflow(...))` (never return `Ok(Completed)` on a rolled-back child!).
   - Route adapter errors through `engine.fail_step(...)` so `fallback:` and `on_error: continue` work identically inside nested children.
   - Execute `self.commit(...)` on `FlushCommitsAndFinish` before calling `release_after_commit`.
   - Returning from the 512-step loop without finishing returns `Err(HalError::Workflow("child exceeded 512 step transitions"))` instead of `Ok(Completed)`.
   - Resolve `https://kell.org.in/way/<id>` via the same Way-bridge resolver used by `room_worker`.

---

## 4. Implementation Checklist (File-by-File)

| File | Changes |
| :--- | :--- |
| [parser.rs](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/htn-kernel/crates/htn-core/src/parser.rs) | Tarjan SCC cycle + self-edge rejection; `topo_order`; static parallel write-set disjointness; finite non-negative `max_cost_inr`; validate `system:` placeholders even when `prompt:` is omitted; reject `sweep` on unsupported executors; exclude `assert:` from `read_keys()`; detect malformed step headers via `looks_like_step`. |
| [ifc.rs](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/htn-kernel/crates/htn-core/src/ifc.rs) | Iterate steps in `topo_order` instead of source listing order. |
| [projection.rs](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/htn-kernel/crates/htn-core/src/projection.rs) | Remove `]` from `is_word_char`; error on malformed/negative/unclosed bracket indices; thread `optional` into `walk()`; reject `NaN`/`Inf` in numeric ops; make `loose_eq` transitive (no `Bool`→`f64` coercion). |
| [escrow.rs](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/htn-kernel/crates/htn-core/src/escrow.rs) | Add `SubBudgetReturned`; include `delegated_spent_inr` in `release_run` and `rollback_and_refund`; enforce finite non-negative amounts; guard `lock_run`/`release_run` by event existence (fixing ₹0.00 runs). |
| [engine.rs](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/htn-kernel/crates/htn-core/src/engine.rs) | Transactional batch `prepare`; short-circuit `complete_parallel_batch` on rollback + release holds on conflict; mark `complete_step`/`complete_parallel_batch`/`fail_step` `#[must_use]`; defer `{{item}}` interpolation when `step.sweep.is_some()`; persist/restore `depth`. |
| [room_worker.rs](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/htn-kernel/crates/htn-server/src/room_worker.rs) | Restore `doc.depth` instead of `0`; reconcile heterogeneous parallel outcomes (`AsyncPending`/`Suspended`/`RollbackAndFail`); unify `RollbackAndFail` handling across `resume_human`, `PollAsyncStep`, `SpawnSubWorkflow`, and `apply_parallel_results`. |
| [native_hal.rs](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/htn-kernel/crates/htn-runtime-native/src/native_hal.rs) | Fix `run_sweep` (empty list, strict budget division, `{{item}}` binding); bring `run_child` to parity (`init_child_with_slice`, `RollbackAndFail`, `fail_step`, `commit`, 512-step error). |

---

## 5. Acceptance Tests (Required Before Closing Slice 19)

1. **Compiler & Expression Suite (`htn-core`):**
   - Self-loop (`1 -> 1`) and 3-node cycle (`1 -> 2 -> 3 -> 1`) rejected with exact cycle path.
   - Forward `after:` edge reading a `PRIVATE` step listed later is caught by topological IFC.
   - Negative / `NaN` / `Inf` `max_cost_inr` rejected at parse time.
   - Parallel siblings writing the same key rejected statically before execution.
   - `[$.a, $.b]` list literal, `$.a.b?` on `Null`, `foo[bar]` syntax error, and `"1" != true` transitivity all verified.
2. **Escrow Conservation Suite (`htn-core`):**
   - Parent locks ₹100 → slices ₹50 to child → child spends ₹35 → returns ₹15 → parent releases ₹65 (exact conservation: `100 == 35 + 65`).
   - Child rollback returns full ₹50 slice to parent `available_inr`.
   - ₹0.00-budget free run locks once and releases once cleanly.
3. **Structured Parallel & Crash/Restore Suite (`htn-server` + `htn-runtime-native`):**
   - Parallel batch where Branch 1 suspends for human input and Branch 2 completes: Branch 1 parks cleanly without 250 ms re-dispatch loop, Branch 2 output is preserved.
   - Parallel batch where Branch 1 fails `assert:` and rolls back: `RollbackAndFail` transitions DB to `ROLLED_BACK` (never `RUNNING`), zero leaked reservations.
   - Child room chain exceeding `MAX_DEPTH = 16` across persisted restarts is cleanly blocked.
4. **Sweep & Inline Child Parity Suite (`htn-runtime-native`):**
   - `[model]` sweep with `{{item}}` in the middle of `- prompt:` interpolates each item at the exact placeholder position.
   - Empty sweep list returns `{"items": [], "count": 0}` cleanly.
   - Inline child Way with failing `assert:` returns `Err` (never `Ok(Completed)`), and inline child with `commit: true` actually invokes `self.commit(...)`.
