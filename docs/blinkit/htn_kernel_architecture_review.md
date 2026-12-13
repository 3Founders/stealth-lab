# `htn-kernel` Architecture Review, Literature Survey, Composability & Edge-Case Audit

> **Scope:** Full architectural review of `htn-kernel/` (~28,400 LOC across 6 Rust crates) as of Slice 22 (`54f3c6ca`), grounded directly in the codebase and benchmarked against 2024–2026 primary systems & AI-agent literature.

---

## 1. System Topology & Component Inventory

`htn-kernel` is structured around a **strict Functional Core / Imperative Shell** split: a `#![forbid(unsafe_code)]`, WASM-compilable pure state machine (`htn-core`) emits declarative effect intents (`KernelAction`), while host runtimes (`htn-runtime-native`, `htn-server`, `htn-wasm-worker`, `htn-tauri`, `htn-cli`) execute I/O, sandboxes, persistence, and settlement.

```mermaid
flowchart TD
    MD["procedure.md / goal.md"] --> Parser["htn-core::parser + urn\n(2,286 LOC)"]
    Parser --> IFC["htn-core::ifc + preflight\n(626 LOC)"]
    IFC --> Engine["htn-core::engine\n(1,804 LOC — Pure FSM)"]
    Engine <--> BB["htn-core::blackboard + projection + merge\n(3,044 LOC — Rev DAG, Merkle, 3-Way Merge)"]
    Engine <--> Escrow["htn-core::escrow + pricing\n(1,050 LOC — Hierarchical Ledger)"]
    Engine -- "KernelAction (Effects)" --> Worker["htn-server::room_worker + runner\n(3,201 LOC — Stage Barriers, Sweeps, Child Rooms)"]
    Worker --> HAL["htn-runtime-native::native_hal + adapters\n(5,200+ LOC — 13 Executors, SSRF, Bulkheads)"]
    Worker <--> DB["htn-server::db + pg_rooms + blobs\n(4,246 LOC — CQRS, Lease Fencing, KZ01 Blobs)"]
    Routes["htn-server::routes\n(3,186 LOC — Axum API, CAS, Auth)"] <--> DB
    Clearing["htn-server::clearinghouse + settlement\n(1,424 LOC — Canary Cascade, TaskRank)"] <--> Worker
```

### Crate & Component Map

| # | Component | Primary Files | LOC | Core Responsibility & Invariants |
|---|---|---|---|---|
| **C1** | **Markdown HTN Compiler & URN Layer** | `htn-core/src/parser.rs`, `urn.rs` | 2,286 | Compiles human-readable `procedure.md` / `goal.md` into typed `Workflow` AST; parses hierarchical coordinates (`1`, `2a`, `2a.1`), parallel sibling branches, `- sweep:`, 13 `Executor` kinds, and normalizes `tool:` / `bb:sha256/` / `human:` URNs. |
| **C2** | **Pure State-Machine Engine** | `htn-core/src/engine.rs`, `hal.rs`, `refutation.rs` | 2,028 | Deterministic step scheduler (`KernelAction` effect enum). Enforces strict stage barriers, retry/refutation budgets, human suspension/resume, and rollback transitions with zero I/O inside `htn-core`. |
| **C3** | **Content-Addressed Blackboard & Revision DAG** | `htn-core/src/blackboard.rs` | 1,484 | Single source of truth (`schema_version=2` + `upcast_blackboard()`): typed fields, step records, `workspace_tree` (`bb:sha256/`), O(1) Merkle `scoped_tree_hash()`, bounded revision history, HTML5 RAWTEXT ledger codec, and 3-level KV-cache-stable Progressive Disclosure. |
| **C4** | **Projection & Bounded Expression Evaluator** | `htn-core/src/projection.rs` | 1,029 | Evaluates bounded JSONPath (`$.key`, `$.nested.field`, optional `$.key?`), `- check:` predicates, and extracts exact **static read sets** used by IFC taint analysis. |
| **C5** | **3-Way Workspace Merge Engine** | `htn-core/src/merge.rs` | 531 | Pure-Rust, zero-C-dependency 3-way merge for parallel branches: disjoint paths, identical SHAs, recursive deep JSON object merge (failing closed on concurrent array edits), Histogram-weighted 3-way text merge, and deterministic conflict records. |
| **C6** | **Static & Runtime Information-Flow Control (IFC)** | `htn-core/src/ifc.rs`, `preflight.rs` | 626 | Denning lattice (`Public < Internal < Private`), projection-derived taint propagation, "Rule of Two" (no step may simultaneously read `Private`, run outside sandbox, and write externally), and runtime `allowed_output_schema` sanitizer verification. |
| **C7** | **Hierarchical Event-Sourced Escrow & Pricing** | `htn-core/src/escrow.rs`, `pricing.rs` | 1,050 | Append-only ledger (`RunLocked`, `SubBudgetSliced`, `SubBudgetReturned`, `StepHeld`, `StepSettled`, `RoyaltySplit`). Balance is strictly derived from events; child rooms receive sliced sub-frames so a runaway child cannot overdraw its parent. |
| **C8** | **Multi-Protocol HAL & Sandboxes** | `htn-runtime-native/src/native_hal.rs`, `adapters/*`, `wasm_sandbox.rs`, `manifest.rs` | ~5,400 | 13 executor adapters (`Http`, `Mcp`/`tool:`, `Stdio`, `A2a`, `Langserve`, `WebMcp`, `Human`, `Db`, `Model`, `Sandbox`/`pi`/`claude-agent-sdk`), DNS-pinned SSRF guard, tiered HTTP bulkheads, `model_context_budget_bytes`, local WASM sandbox, Ed25519 JWS manifest verification. |
| **C9** | **CQRS Durable Persistence & Claim-Check Blobs** | `htn-server/src/db.rs`, `pg_rooms.rs`, `blobs.rs` | 4,246 | Dual-backend (SQLite WAL local / Postgres prod): `room_state` (`fillfactor=80` + `lease_epoch` fencing), `room_revisions`, `room_kernel_events` outbox, `room_step_journal`, `>16 KiB` Claim-Check auto-spill with `KZ01` deflate-then-encrypt + mark-and-sweep GC. |
| **C10** | **Durable Room Worker & Child-Room Orchestrator** | `htn-server/src/room_worker.rs`, `runner.rs` | 3,201 | Claims leased rooms, drives `Engine` ↔ `NativeHal`, fans out `- sweep:` up to 25 children, spawns recursive child rooms with inherited IFC sensitivity + sliced escrow frames, handles async `202` tool jobs and human callbacks. |
| **C11** | **HTTP Gateway, CAS Workspace & Auth** | `htn-server/src/routes.rs`, `identity.rs`, `lib.rs` | 4,094 | Axum API with body limits, Canvas CSP, `X-HTN-Subject-Token` HMAC verification, `auto_complete_intake`, optimistic CAS workspace checkout/commit (`409 WORKSPACE_CAS_CONFLICT`) + `/workspace/invalidate`. |
| **C12** | **Clearinghouse, Canary Cascade & `TaskRank`** | `htn-server/src/clearinghouse.rs`, `settlement.rs`, `knowledge.rs`, `problem_bank.rs`, `telemetry.rs` | 3,088 | Goal-contract routing: `/.well-known/htn.json` Ed25519 discovery, 5-min EWMA/p95 liveness probes, 4-stage Canary Cascade (offline shadow replay → 5% → 20% → ranked pool), anti-wash-trading `TaskRank` (20% per-buyer cap). |
| **C13** | **Portable Edge Hosts** | `htn-wasm-worker/`, `htn-tauri/`, `htn-cli/` | 2,256 | Browser WASM worker, desktop Tauri runtime, and CLI — all sharing the exact `htn-core` engine. |

---

## 2. Literature Survey by Component

| Component | Seminal Papers & Industry Systems (2024–2026) | How `htn-kernel` Aligns | Key Delta vs. State of the Art |
|---|---|---|---|
| **C1. HTN Compiler** | Erol, Hendler & Nau (*HTN Planning*, 1994); Anthropic/Microsoft *Agent Skills (`SKILL.md`)* & Progressive Disclosure (2025–2026); `llm.md` Markdown-first DSLs. | Combines classical HTN goal/method decomposition with Markdown-native authoring so both humans and LLMs write executable specs without YAML/JSON AST boilerplate. | Most agent frameworks (LangGraph, CrewAI) require Python code; `htn-kernel` compiles declarative Markdown into a statically checkable DAG. |
| **C2. Pure Engine** | **Algebraic Effects** (Plotkin & Pretnar; Koka, OCaml 5); **Structured Concurrency** (Sustrik, Trio, Kotlin/Swift); **Temporal / Restate / DBOS** durable execution (2025–2026). | `Engine` returns `KernelAction` values instead of executing I/O (a lightweight algebraic-effect protocol). Stage barriers enforce structured concurrency for sibling branches. | Unlike Temporal (which requires full deterministic code replay), `htn-kernel` uses Restate/DBOS-style step journaling + CQRS snapshots, avoiding replay nondeterminism traps. |
| **C3 & C5. Content-Addressed State & 3-Way Merge** | **Merkle-DAG VCS** (Git, Jujutsu, Pijul); **Histogram Diff** (JGit / Bram Cohen's Patience); **JSON CRDTs** (Kleppmann & Beresford, 2017); **Context Engineering & KV-Cache Prefix Stability** (Manus, Anthropic, vLLM 2025–2026). | Content-addressed `workspace_tree` (`bb:sha256/`) + O(1) Merkle CAS + recursive JSON + Histogram 3-way merge + 3-level KV-cache-stable Progressive Disclosure. | Unlike Git (which shells out to C `libgit2`/CLI), `merge.rs` is pure `#![forbid(unsafe_code)]` Rust that runs identically in WASM and native server. |
| **C6. Information-Flow Control (IFC)** | **Denning Lattice** (1976); **CaMeL** (*Defeating Prompt Injections by Design*, Google DeepMind / ETH Zurich, SaTML 2026); **FIDES** (*Flow Integrity Deterministic Enforcement System*, Microsoft Research, 2025–2026). | Separates control flow (compiled Markdown DAG) from data flow (blackboard fields), tracks confidentiality lattice (`Public/Internal/Private`), enforces Rule-of-Two, and uses schema-checked sanitizers. | **Big gap vs. CaMeL/FIDES:** `htn-kernel` tracks *confidentiality* (`Public/Internal/Private`) well, but does **not** yet track a separate *integrity* lattice (`Trusted` vs. `Untrusted/Tainted` tool output) to prevent untrusted data from steering downstream tool arguments. |
| **C7 & C12. Escrow & Clearinghouse** | **Event Sourcing** (Fowler / Young); **PageRank / EigenTrust** Sybil-resistant ranking; **Progressive Delivery / Canary Releases** (Kayenta, Argo Rollouts). | Event-sourced hierarchical escrow frames + 4-stage Canary Cascade (shadow replay → 5% → 20% → ranked) + 20% buyer-capped `TaskRank`. | Almost no other agent runtime has economic isolation (sub-budget slicing) or adversarial marketplace routing built into the kernel. |
| **C8. Sandboxes & Tool Security** | **Firecracker / gVisor / Unprivileged CoW (`--reflink=auto`)**; **MCPTox** & Tool Poisoning (2025–2026); **OAuth 2.1 / RFC 9207**; **SSRF DNS-pinning**. | Registered `tool:<id>/<tool>` bridge (never raw host URLs from untrusted docs), manifest SHA-256 pinning, 2-zone IFC sandboxes (`deny_all` vs `public_only`), warm pools with CoW branches. | Ahead of most MCP hosts (which blindly trust remote manifests and pass raw URLs). |
| **C9 & C10. CQRS, Fencing & Outbox** | **Martin Kleppmann** (*How to do distributed locking* — Fencing Tokens, 2016); **Transactional Outbox** (Richardson); **Claim-Check Pattern** (Enterprise Integration Patterns); **DBOS** Postgres-native checkpointing. | `lease_epoch` fencing on `room_state`, `room_kernel_events` outbox, `room_step_journal`, `fillfactor=80` HOT updates, and `>16 KiB` Claim-Check `KZ01` blob spill. | Textbook distributed-systems hygiene applied to AI orchestration. |

---

## 3. Deep Dive: Composability Architecture

Most agent frameworks fail at **composability** because their unit of composition is an opaque Python function or an unstructured chat history. `htn-kernel` achieves composability across **five orthogonal axes**:

1. **Contract-Implementation Decoupling (`Goal` ↔ `Procedure`)**
   - A `goal.md` defines *what* must be true (postconditions, trust ceiling, max cost); a `procedure.md` defines *how*.
   - Because procedures declare `implements: <goal>`, the **Clearinghouse** can hot-swap implementations behind a stable goal URN (`goal:<id>`) using shadow replay and canary traffic — identical to how HTTP/gRPC interfaces decouple callers from services.
2. **Recursive Procedure Composition (Nested Child Rooms)**
   - Any step can invoke `[procedure][https://.../proc/<id>]` (or `db:procedures/<id>`).
   - `room_worker.rs` spawns an isolated child room with:
     - **Inherited IFC sensitivity** (`field.sensitivity = field.sensitivity.max(inherited)` — preventing private data laundering across sub-workflow boundaries).
     - **Sliced Escrow frame** (`SubBudgetSliced` from parent frame `"0"` to child frame `coord`, with `SubBudgetReturned` on rollback/unused budget).
     - **Cycle & depth guards** (`RECURSION_CYCLE`).
3. **13-Executor Protocol Polymorphism**
   - A single DAG seamlessly composes `[human]`, `[model]`, `[model][...][pi]` (sandbox harness), `[model][...][claude-agent-sdk]`, `[tool]` (MCP/OpenAPI/REST), `[agent]` (A2A / LangServe), hosted scripts (`- locator:`), and nested `[procedure]` steps — all reading/writing the **exact same typed Blackboard + `workspace_tree`**.
   - Changing step order (e.g., `LangServe → Claude Agent SDK` vs `Claude Agent SDK → LangServe`) requires zero glue code because every transition goes through content-addressed blackboard commits.
4. **Parallel Branch Composition via Content-Addressed DAG + 3-Way Merge**
   - Sibling branches (`2a`, `2b`, `2c`) execute on isolated CoW checkouts of the same base revision and join at Stage `3` via `merge.rs` (disjoint files + recursive JSON + Histogram text 3-way merge), solving the classic Zapier/n8n/LangGraph "parallel branches overwrite each other's state" bug.
5. **Host-Portable Core (`htn-core` → Server / WASM / Tauri / CLI)**
   - Because `htn-core` forbids `unsafe` and performs zero I/O, the exact same parser, IFC checker, escrow ledger, and merge engine run in the Rust server, browser WASM worker, desktop app, and CLI.

---

## 4. How `htn-kernel` Solves the Big Problems in Agentic Systems

| Big Problem in Industry (Zapier / n8n / LangGraph / AutoGPT) | How `htn-kernel` Solves It Structurally |
|---|---|
| **1. "State soup" between heterogeneous steps** (Python → LLM → MCP → PDF) | Every step commits typed fields + content-addressed files (`bb:sha256/`) to an immutable revision DAG with Claim-Check blob spilling and `/out/` artifact harvesting. |
| **2. Parallelism causes silent overwrites & race conditions** | Strict stage barriers + unprivileged `--reflink=auto` CoW branch workdirs + O(1) Merkle CAS (`409 WORKSPACE_CAS_CONFLICT`) + deterministic 3-way merge (`merge.rs`). |
| **3. Prompt injection & accidental secret exfiltration** | Control flow is compiled from Markdown (not improvised by an LLM), static IFC + Rule-of-Two blocks private→external leaks before step 1 runs, and `tool:` bridge pins manifests & isolates credentials from sandboxes. |
| **4. Context-window rot & KV-cache thrashing on 20+ step runs** | 3-level Progressive Disclosure (`Level 0/1/2`) keeps static prefixes cache-hot while spilling `>16 KiB` payloads to encrypted blobs and passing compact handles. |
| **5. Crash / deploy mid-run loses hours of work or double-charges** | CQRS `room_state` + `lease_epoch` fencing + `room_step_journal` + event-sourced escrow holds/refunds survive worker restarts without re-running completed steps. |
| **6. Unverifiable, fragile third-party procedures & tools** | Static preflight + MCPTox manifest vetting + 4-stage Canary Cascade (offline shadow replay before live traffic) + anti-wash-trading `TaskRank`. |

---

## 5. What We Can Do Better — Per Component

1. **C1. Parser (`parser.rs`):**
   - **Split the 2,105-LOC monolith** into `lexer`, `ast`, `coord`, and `lower` modules with span-accurate `(line, col)` diagnostics so failed parses return self-correcting LLM hints (expected vs. found + drop-in fix).
   - **Single source of truth for `Inputs:`:** Unify top-level `Inputs:` and Step 1 `- inputs:` in the AST so authors never have to repeat intake declarations.
2. **C2. Engine (`engine.rs`):**
   - **Add explicit conditional branching & bounded loops** (`- if: $.risk_score > 7`, `- until: $.verified == true` with hard `max_iterations` cap). Today, procedures approximate retries/conditionals via refutations or custom scripts; a first-class bounded loop/branch with static termination bounds unlocks iterative verification cleanly.
   - **Fine-grained DAG dependencies (`- after: 2a`)** alongside stage barriers so fast branches don't always have to wait for the slowest sibling in a wide stage when they don't depend on it.
3. **C3 & C5. Blackboard & Merge (`blackboard.rs`, `merge.rs`):**
   - **Keyed JSON array merge:** `merge.rs` currently fails closed on *any* concurrent array mutation (`three_way_merge_json` line 44). Supporting identity-keyed arrays (e.g., merging arrays of objects with unique `id` / `url` / `file` keys, or set-union for append-only finding lists) would let parallel security/research branches append to a shared `findings[]` list without conflict.
   - **Garbage-collection lifecycle for `room_revisions`:** Cap or compact old full snapshots into delta patches beyond N revisions so 100-step runs with large fields don't bloat Postgres storage.
4. **C6. IFC (`ifc.rs`):**
   - **Add an explicit Integrity Lattice (`Trusted` > `Untrusted` / `Tainted`) alongside Confidentiality** (matching **FIDES** & **CaMeL**): tag all web search, fetched pages, and third-party MCP outputs as `Untrusted`, and prevent `Untrusted` fields from flowing unchecked into high-privilege sinks (`R2+` mutating tools, shell scripts, `public_only` network destinations, or payment/email actions) without a declared sanitizer or HITL gate.
5. **C8. Native HAL (`native_hal.rs` — 3,524 LOC):**
   - **Decompose `native_hal.rs`** into per-protocol modules (it is currently the largest file in the repo at 3,524 LOC).
   - **Idempotency keys on every outbound mutating call:** Propagate `X-Idempotency-Key: <run_id>:<coord>:<attempt>` to `Http`, `Mcp`, `A2a`, and `Langserve` adapters so retries after network timeouts never duplicate external side effects.
   - **Adaptive per-tool timeouts & circuit breakers** (currently many tool calls share a fixed timeout, causing long MCP/sandbox calls to time out prematurely while dead hosts stall workers).
6. **C9 & C10. Persistence & Worker (`db.rs`, `pg_rooms.rs`, `room_worker.rs`):**
   - **Listen/Notify (`PG LISTEN/NOTIFY`) or work queue** instead of pure polling in `room_worker.rs` to cut step-to-step scheduling latency from seconds to <50 ms and reduce idle Postgres load.
   - **True end-to-end atomic step journal:** Ensure `room_step_journal` write + `room_state` CAS + `room_kernel_events` outbox commit in a single Postgres transaction on every step completion.
7. **C11 & C12. Clearinghouse & Routes (`clearinghouse.rs`, `routes.rs`):**
   - **Wire `clearinghouse.rs` metrics into `TaskRank` continuously** and expose explainable routing reasons in telemetry (`why procedure X was chosen over Y`).
   - **Structured error taxonomy** across `routes.rs` so clients never parse free-text `protocol: ...` strings.

---

## 6. Brutally Honest Catalog of Obvious Problems & Edge Cases

These are concrete failure modes and sharp edges visible in the current codebase:

### A. Execution & Concurrency Edge Cases
1. **Half-committed side effect on crash ("At-Least-Once" hazard):** If a `commit: true` external tool/HTTP step succeeds on the remote server, but `kell-kernel` crashes or loses its lease *before* persisting the `room_step_journal` commit, the next worker replays the step and **executes the external side effect twice** unless the remote endpoint honors an idempotency key.
2. **Stale `lease_epoch` during long-running sandbox/harness steps:** A `pi` or `claude-agent-sdk` step can run 5–15 minutes. If the lease heartbeat pauses (e.g., async task starvation or transient Postgres hiccup), another worker can claim the room with `lease_epoch + 1` and start a duplicate sandbox while the first sandbox is still running until its final commit gets fenced out.
3. **One failing sibling rolls back the entire stage (no partial-failure tolerance):** In a 4-way parallel stage (`2a`, `2b`, `2c`, `2d`) or a 15-item `- sweep:`, if **one** external MCP endpoint (like DeepWiki) fails, the entire run rolls back instead of supporting `- on_error: continue | optional` for best-effort research branches.
4. **Silent divergence between `way_runs` (Python/Postgres) and `room_state` (Rust/Postgres):** Two tables track run status (`way_runs.status` vs `room_state.status`). If a status sync fails or a new kernel status (like `rolled_back` or `waiting_tool_job`) isn't mapped in both `room_runs.py` and `WayRunPanel.tsx`, the UI shows stale `"Needs you"` or `"running"` states (we literally hit this today!).

### B. Security & IFC Edge Cases
5. **No Integrity Taint Tracking (Prompt Injection via Tool Output):** `ifc.rs` enforces *confidentiality* (`Private` cannot leak out), but does **not** enforce *integrity*. An attacker-controlled web page fetched in Step 2b (`Public`) can inject instructions into a Step 3 `[model][...][pi]` sandbox or Step 4 mutating tool call — `ifc.rs` allows it because `Public <= Public`.
6. **Implicit Flows & Covert Channels in `ifc.rs`:** `ifc.rs` honestly notes it only checks explicit dataflow declarations (`projection.rs` read sets). A step that reads `Private` data, computes a boolean branch (`- check:`), or changes execution timing/failure can still leak bits across boundaries.
7. **Sanitizer Schema Bypass via Free-Text Fields:** `allowed_output_schema` validates JSON *shape* (e.g., `{"summary": "string"}`), not semantics. A compromised or prompt-injected sanitizer step can copy a `Private` secret verbatim into `"summary"` and pass the schema check.
8. **Nested Sub-Procedure Schema / Pin Drift:** When a parent procedure calls a nested procedure `[procedure][id]`, if the child procedure is edited or a tool it uses drifts after the parent was approved, the parent can fail mid-run after already spending budget on earlier stages.

### C. State, Storage & Scale Edge Cases
9. **Dual-Engine Split (`ROOM_RUNS_USE_KERNEL` flag):** Keeping both the legacy Python `way_runs` executor and the Rust `kell-kernel` alive creates subtle parity bugs (e.g., Python runner missing tool gateway, different `step_inputs` shapes, different `outputs` formats).
10. **Sweep Fan-Out Explosion & Context Bloat:** A `- sweep:` over 25 items that each return 20 KB of Markdown produces 500 KB of raw output. Even with Claim-Check spilling `>16 KiB` blobs, a downstream `[model]` reducer step that reads the sweep array can overflow `model_context_budget_bytes` or truncate the tail items silently.
11. **Non-Idempotent `auto_complete_intake` on Re-Runs / Edits:** If a user edits a pinned Step 1 field mid-run (triggering downstream invalidation), `auto_complete_intake` only runs at `CreateRoom` — mid-run field edits rely on separate invalidation logic that must stay in sync with `workspace_tree` CAS.
12. **SQLite vs. Postgres Drift:** `htn-server` maintains ~3,000 LOC in `db.rs` (SQLite) AND ~1,075 LOC in `pg_rooms.rs` (Postgres). Schema migrations or query tweaks applied to one backend can silently drift from the other (as seen when `room_events` collided with an existing E2EE table in prod Postgres and had to be renamed to `room_kernel_events`).
13. **Escrow Trust Gap (Self-Reported Costs):** As `escrow.rs` notes, `settle_step` trusts the cost reported by the HAL adapter rather than reconciling asynchronously against provider billing receipts (e.g., token usage returned by Hugging Face / Hinoki / DeepInfra or missing `usage` fields on keyless tools).

---

## 7. Recommended Next Architectural Priorities (High-Leverage Order)

1. **P0 — Unify on `kell-kernel` only** (retire legacy Python `way_runs` execution path and eliminate dual-status drift between `way_runs` and `room_state`).
2. **P0 — Add `- on_error: continue` (best-effort branches & sweeps)** so 1 flaky external MCP or URL doesn't roll back a 20-step run.
3. **P1 — Add FIDES/CaMeL Integrity Taint (`Trusted` vs `Untrusted`)** in `htn-core/src/ifc.rs` so untrusted web/tool outputs cannot drive mutating tools without a sanitizer or HITL gate.
4. **P1 — Propagate `X-Idempotency-Key` + lease renewal watchdog** in `native_hal.rs` and `room_worker.rs` to close the crash-replay duplicate side-effect window.
5. **P2 — Decompose `native_hal.rs` (3,524 LOC) & `parser.rs` (2,105 LOC)** and add identity-keyed JSON array merging in `merge.rs`.
