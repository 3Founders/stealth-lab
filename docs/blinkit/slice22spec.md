# Slice 22 — Content-Addressed Revision DAG, Sub-Step Commits, CQRS Persistence, Claim-Check Spill, & Isolated 3-Way Merge

> **Agents:** Read [`rules.md`](../../rules.md) before starting work and record spec status in [`progress.md`](../../progress.md).

**Status:** Specification (v4 — component-by-component SOTA hardening: Postgres HOT/TOAST hygiene + `lease_epoch` fencing tokens, `zstd`-before-encrypt Claim-Check + mark-and-sweep GC, zombie-worker fencing + `input_digest` replay guard on `room_step_journal`, domain-separated NFC Merkle `tree_hash`, KV-cache prefix-stable Progressive Disclosure, and recursive JSON + Histogram `diff3` 3-way merge)
**Date:** 2026-12-13
**Builds on:** [`slice21spec.md`](./slice21spec.md) (`50073ce4` — `workspace_tree`, `bb:sha256/` blobs, warm `(run_id, zone)` sandboxes, `/internal/sandbox/workspace/checkout` & `/commit`)
**Deferred to Slice 23:** 2-axis CaMeL integrity/provenance (`Trusted | Untrusted` tags + human-edit endorsement on `commit: true` actions) will be implemented immediately after Slice 22.
**Scope:**
- `htn-kernel/crates/htn-core/src/blackboard.rs`, `engine.rs`, `error.rs`
- `htn-kernel/crates/htn-runtime-native/src/native_hal.rs`
- `htn-kernel/crates/htn-server/src/runner.rs`, `db.rs`, `routes.rs`
- `backend/app/services/sandbox_providers.py`, `backend/app/api/internal_sandbox.py`

---

## 1. Problem Statement & Composability Failures Solved

Traditional workflow engines (Zapier, n8n, Make, LangGraph) pass state over brittle point-to-point JSON wires (`{{step2.body.data.items[0]}}`) and serialize mutable state blobs between coarse step boundaries. In multi-step AI + code pipelines, this breaks down in **seven structural ways**:

1. **Brittle schema mapping & prose/fence breakage:** Models wrap JSON in prose or code fences, Python scripts print logs to `stdout`, and upstream API key shifts silently break downstream mappers or produce ghost "successful" runs.
2. **Binary & large-payload bloat (HTML-as-DB & inline fields):**
   - Storing `workspace.html` as the canonical DB row and parsing it back with `quick_xml` on every wake causes write amplification, blocks SQL queries on fields/escrow, and introduces HTML5 RAWTEXT vs XML escaping hazards.
   - Binary deliverables use `bb:sha256/<hex>`, **but** 200 KB LaTeX documents, scraped corpora, and large JSON arrays still live inline in `BlackboardDoc.fields`, bloating WAL writes and revision snapshots.
3. **"Inside-the-step" crash blindness:** Snapshotting only *between* steps means a crash or deploy at turn 14 of a 15-turn `pi` agent loop — or item 19 of a 20-item `- sweep:` — discards all in-flight progress, re-bills LLM tokens, and risks duplicate side effects.
4. **Context rot across steps:** Dumping full upstream outputs into every downstream prompt dilutes model attention and burns tokens.
5. **Parallel write races & broken nesting:** Concurrent sibling branches (`1a`, `1b`, `1c` or `2a`, `2b`) clobber shared state under last-writer-wins; nested sub-workflows leak global scope; naive hardlink clones (`cp -al`) silently corrupt shared inodes on in-place writes.
6. **Lossy inline revision cap & schema evolution risk:** Trimming `doc.revisions` to 12 inline entries drops early rollback points on 20+ step procedures, and lacking an explicit `schema_version` + upcaster chain risks breaking active runs parked on `[human]` or 72-hour dispute windows across deploys.
7. **Half-mutated state & zero reproducibility:** External local VCS state inside disposable containers suffers from lock-file races, staging friction, and data loss on VM sleep/failover.

**Slice 22 turns `htn-kernel` into a self-contained, content-addressed revision DAG with sub-step durability:**
- **Zero manual VCS commands:** Agents read and write ordinary files in `/home/node/work/`.
- **Sub-step commits + Draft-commit Trust Gate:** Long-running agent turns and sweep items journal incremental sub-step commits (`rev N.1`, `N.2`, …) with idempotency keys; `- check:` / `- assert:` / HITL acts as the trust gate that atomically squashes and promotes them to canonical `rev N+1` (or discards them cleanly).
- **CQRS JSONB + Claim-Check + Out-of-Line `room_revisions`:** Canonical state lives in Postgres/SQLite JSONB + append-only event log, large fields (`> 16 KiB`) auto-spill to `bb:sha256/<hex>`, full revision history lives in `room_revisions` with `schema_version` upcasters, and `workspace.html` is rendered strictly as a derived Canvas projection.
- **O(1) Merkle no-op checkout & 3-level Progressive Disclosure:** Sequential steps in the same warm sandbox skip checkout (`0 ms`, `0 bytes`) when `sandbox.tree_hash == doc.scoped_tree_hash(max_sens)`, and downstream prompts receive a compact commit diff stat instead of raw file dumps.

---

## 2. Architecture Overview

```mermaid
flowchart LR
    DB["Canonical Store (CQRS)\nroom_state (JSONB, schema_version)\nroom_events + room_revisions + room_step_journal"]
    CAS["Encrypted CAS Blob Store\nbb:sha256/<hex> (files + >16 KiB spilled fields)"]
    HTML["Derived Projection\nworkspace.html (read-only Canvas render)"]
    CO["1. O(1) Merkle / IFC-Scoped Checkout\nIf sandbox.tree_hash == scoped_hash -> NO-OP (0ms)\nElse POST /workspace/checkout (delta only)"]
    EX["2. Step Execution + Sub-Step Commits\nSequential: /home/node/work/\nParallel (1a/1b, 2a/2b): Inode-independent CoW workdir\nTurns / sweep items journal rev N.k sub-commits"]
    TG["3. Trust Gate (- check: / IFC / HITL)\nPass -> Squash & Promote (CAS expected_tree_hash)\nFail -> Discard Draft + Log Op::Discard"]
    CM["4. Atomic Revision Commit\nPOST /workspace/commit -> seal changed bb:sha256/\nInsert room_revisions(rev N+1) + WorkspaceCommitDiff"]

    DB <--> CAS
    DB --> HTML
    DB --> CO --> EX --> TG --> CM --> DB
```

---

## 3. Component-by-Component Specification

### Component A — CQRS Persistence, Out-of-Line `room_revisions`, & Schema Evolution (`db.rs`, `blackboard.rs`)

Replaces HTML-as-database storage and the rolling 12-revision inline cap with a clean CQRS write/read split:

1. **Canonical Tables (Postgres & SQLite parity):**
   - **`room_state` (hot current aggregate):**
     `(run_id PK, schema_version INT NOT NULL, current_revision INT NOT NULL, lease_epoch BIGINT NOT NULL DEFAULT 0, status TEXT, tree_hash TEXT, state_json JSONB NOT NULL, updated_at TIMESTAMPTZ)`
     - **Fencing-Token OCC:** Every worker lease claim increments `lease_epoch`. Every mutation executes `UPDATE ... WHERE run_id = $1 AND current_revision = $expected AND lease_epoch = $epoch`, preventing split-brain zombie workers from overwriting state after a lease timeout or deploy restart.
     - **HOT Updates & TOAST Hygiene:** Configure `WITH (fillfactor = 80)` and aggressive `autovacuum` on `room_state`, and **never** create a GIN index on `state_json` so revision bumps stay PostgreSQL Heap-Only Tuple (HOT) updates without TOAST write amplification.
   - **`room_revisions` (immutable full revision history — replaces inline 12-cap):**
     `(run_id, revision, schema_version, parent_revision, step_coord, tree_hash, diff_json JSONB, workspace_tree_json JSONB, fields_index_json JSONB, created_at)` with `PRIMARY KEY (run_id, revision)`.
     - Full history is preserved for 30+ step procedures without bloating `room_state`.
     - `rollback_to(rev)` reads `(run_id, rev)` from `room_revisions`, creates a new forward revision `N+1` pointing to `rev`'s exact `workspace_tree` and `fields` (preserving immutable audit history), and records `Op::Rollback`.
   - **`room_events` (append-only operation log & transactional outbox):**
     `(global_seq BIGINT IDENTITY PK, run_id, revision, lease_epoch, event_type, schema_version, payload JSONB, created_at)` with `UNIQUE (run_id, revision, global_seq)`.
     - SSE broadcasts and webhook deliveries tail committed `room_events` rows written in the **same transaction** as `room_state`, eliminating dual-write drift.
2. **`workspace.html` as Derived Read Projection:**
   - `BlackboardDoc::to_html()` remains for `GET /canvas/document` and human Canvas rendering, **generated on demand** from `room_state` (plus optional read-through cache). The kernel **never** parses `workspace.html` back into authoritative state on wake/resume.
3. **Explicit `schema_version` & Upcasting Chain:**
   - Add `pub schema_version: u32` (starting at `CURRENT_SCHEMA_VERSION = 2`) to `BlackboardDoc`, `room_state`, `room_revisions`, and `room_events`.
   - All deserialization flows through `upcast_blackboard(raw: Value) -> Result<BlackboardDoc>` (`v1 -> v2 -> ...`, additive-only defaults) so runs parked on `[human]` checkpoints or 72-hour dispute windows never fail across deployments.
   - Active runs remain pinned to their immutable `procedure_digest` recorded at start.

---

### Component B — Claim-Check Auto-Spill for Large Inline Fields (`blackboard.rs`, `runner.rs`, `engine.rs`)

Eliminates inline JSONB and WAL bloat while keeping the exact same `$.field` ergonomics:

1. **Threshold & Pointer Envelope:**
   - Constant `FIELD_CLAIM_CHECK_THRESHOLD_BYTES: usize = 16 * 1024` (`16 KiB`).
   - When `complete_step_inner()` / `runner.rs` commits a `FieldEntry` whose serialized JSON/UTF-8 value exceeds `16 KiB`, the host seals the bytes into the encrypted CAS blob store (`bb:sha256/<hex>`) and stores a lightweight Claim-Check descriptor inline on `FieldEntry.value`:
     ```json
     {
       "$bb_claim": "bb:sha256/<64-hex>",
       "bytes": 184320,
       "mime": "text/plain",
       "preview": "First 512 bytes of content..."
     }
     ```
2. **`zstd` Compression Before Encryption & Blob Lifecycle GC:**
   - **Compress-then-encrypt:** Text, JSON, Markdown, CSV, and LaTeX payloads (`≥ 1 KiB`) are compressed with `zstd` (level 3) *before* XChaCha20-Poly1305 encryption (`encoding: "zstd"` on blob metadata; ~4–8× storage/transfer reduction). Skip compression on already-compressed binary formats (`.pdf`, `.png`, `.jpg`, `.zip`) and never concatenate untrusted + secret strings into one compressed blob.
   - **Mark-and-Sweep + TTL GC:** Because discarded draft commits and expired runs leave unreferenced `bb:sha256/` blobs, a periodic background sweeper marks all digests reachable from active `room_state`, `room_revisions` (within retention/dispute window), and `room_step_journal`, and purges unreferenced blobs past TTL.
3. **Transparent Lazy Hydration:**
   - Listing room state, running `collect_ready()`, evaluating `when:` on other fields, or rendering step summaries **never** loads spilled bytes.
   - When a downstream step's `engine.prepare()` explicitly projects `$.large_field` (or `{{large_field}}`), the host lazily fetches, decrypts, and decompresses `bb:sha256/<hex>` (applying context budget for stateless `[model]` steps, or mounting directly as a file in `/home/node/work/.kell/fields/<key>` for `[pi]` / `[python]` steps).
   - Keeps every `room_state` JSONB row under `~50 KiB` regardless of procedure length or document size.

---

### Component C — Sub-Step Durable Commits Inside Long-Running Steps (`db.rs`, `runner.rs`, `internal_sandbox.py`, `native_hal.rs`)

Closes "inside-the-step" crash blindness by mapping content-addressed commits down to **sub-step granularity** (inspired by Restate / DBOS durable journals):

1. **Sub-Step Journal Table (`room_step_journal`):**
   - `(run_id, step_coord, attempt, sub_seq, lease_epoch, kind, idempotency_key, input_digest, tree_hash, payload_uri, cost_inr, created_at)` with `PRIMARY KEY (run_id, step_coord, attempt, sub_seq)` and `UNIQUE (run_id, idempotency_key)`.
   - `kind ∈ {'agent_turn', 'tool_call', 'sweep_item'}`.
   - **Zombie-Worker Fencing:** Every journal insert verifies `lease_epoch == room_state.lease_epoch`, rejecting stale writes from a paused or partitioned zombie worker immediately.
   - **Replay Integrity (`input_digest`):** Stores `sha256(step_inputs)` so a resumed worker detects non-deterministic input drift instead of silently replaying a mismatched memoized turn.
2. **How Inside-the-Step Commits Work:**
   - **Multi-turn `pi` / harness agent loop:** After each tool-calling turn that mutates files or completes an external call, the sandbox runner records a lightweight **sub-step commit** (`sub_seq = 1, 2, ...`): hashing only changed files into `bb:sha256/<hex>`, sealing the turn transcript delta, and posting `{sub_seq, idempotency_key, tree_hash, changed_blobs, cost_inr}` to `room_step_journal`.
   - **Parallel `- sweep:` fan-out:** Each completed sweep item (`item_0`, `item_1`, …) commits its own durable `sweep_item` row keyed by `idempotency_key = sha256(run_id, step_coord, item_index, item_digest)` + its harvested output URI (`bb:sha256/<hex>`).
3. **Zero-Waste Crash Recovery:**
   - If a container crashes, times out, or a Railway deploy restarts the worker at turn 14 of 15 (or sweep item 19 of 20):
     - The resumed worker reads `room_step_journal` for `(run_id, step_coord, attempt)`.
     - For `pi`: checks out the latest committed sub-step `tree_hash` into the warm sandbox, rehydrates the memoized turn history, and resumes directly at **turn 15**.
     - For `- sweep:`: skips all `item_index` rows already committed in `room_step_journal` and dispatches **only** the remaining uncompleted items.
   - **Idempotency vs Checkpointing:** Every external tool invocation carries `X-Idempotency-Key: <idempotency_key>` derived from `(run_id, step_coord, sub_seq)` so retries never duplicate external writes.
4. **Atomic Squash at the Step Trust Gate:**
   - When the step finishes and passes `- check:` / `- assert:` / HITL, all sub-step file diffs squash into one canonical `room_revisions` commit (`rev N+1`) with a clean `WorkspaceCommitDiff`.
   - If the step fails its Trust Gate, the sub-step draft commits are marked `Discarded` (`Op::Discard`), and the next retry starts cleanly from `rev N`'s `tree_hash`.

---

### Component D — Merkle `tree_hash`, O(1) CAS Checkout, & Operation Log (`blackboard.rs`, `runner.rs`, `sandbox_providers.py`)

1. **Domain-Separated, Canonical Merkle Tree Hash:**
   ```rust
   impl BlackboardDoc {
       /// Deterministic domain-separated SHA-256 over Unicode-NFC normalized, sorted
       /// `("kell-tree-v1\0" || path || "\0" || uri || "\0" || sensitivity || "\n")` entries
       /// visible at `max_sensitivity` (excluding symlinks).
       /// Drives O(1) no-op checkout on warm sandboxes and optimistic CAS on commit.
       pub fn scoped_tree_hash(&self, max_sensitivity: Sensitivity) -> String { ... }
   }
   ```
2. **Commit Diff Summary (`WorkspaceCommitDiff`):**
   ```rust
   #[derive(Clone, PartialEq, Eq, Serialize, Deserialize, Debug, Default)]
   pub struct WorkspaceCommitDiff {
       pub step_coord: String,
       pub base_tree_hash: String,
       pub new_tree_hash: String,
       #[serde(default, skip_serializing_if = "Vec::is_empty")]
       pub added: Vec<String>,
       #[serde(default, skip_serializing_if = "Vec::is_empty")]
       pub modified: Vec<String>,
       #[serde(default, skip_serializing_if = "Vec::is_empty")]
       pub deleted: Vec<String>,
       /// Compact per-file stat (e.g. `"metrics.json (1.2 KB)"`, `"findings.md (+42/-3 lines)"`).
       #[serde(default, skip_serializing_if = "Vec::is_empty")]
       pub stats: Vec<String>,
   }
   ```
3. **O(1) Fast-Path Checkout & CAS Commit:**
   - `WarmSandboxPool` tracks `checked_out_tree_hash: Optional[str]` per `(run_id, zone, template)` lease.
   - Before step execution: if `lease.checked_out_tree_hash == doc.scoped_tree_hash(max_sens)` (the common sequential case), checkout is a **0 ms no-op**. Otherwise `POST /internal/sandbox/workspace/checkout` transfers only missing/changed `bb:sha256/` blobs and deletes stale files.
   - After Trust Gate pass: `POST /internal/sandbox/workspace/commit` with `{known_hashes, expected_tree_hash}` returns HTTP `409 Conflict` if a stale worker races; on success, seals changed blobs into Postgres, writes `room_revisions(rev N+1)` + `Op::Promote`, and updates `lease.checked_out_tree_hash`.
   - On Trust Gate failure: logs `Op::Discard`, invalidates `lease.checked_out_tree_hash = None` (dirty), forcing a clean delta checkout back to `rev N` before the next retry or step.

---

### Component E — 3-Level Progressive Disclosure Handoffs (`engine.rs`, `native_hal.rs`)

Defeats **context rot** by treating the LLM context window as volatile RAM and `/home/node/work/` + `bb:sha256/` as durable storage:

| Level | Audience | What Is Injected | Token Cost |
|---|---|---|---|
| **Level 0 (Always On)** | All downstream steps (`[pi]`, `[python]`, `[model]`) | Compact `__htn_commit_log` (last 5 commits: `rev`, `step_coord`, `added/modified/deleted`, sizes & line stats) + IFC-filtered file index (`path`, `size`, `mime`) | ~50–150 tokens |
| **Level 1 (Targeted Inline)** | Stateless `[model]` (`- harness: none`) ONLY | Auto-inline **only** small text files newly added/modified by the **immediately preceding** commit (`.md`, `.json`, `.csv`, `.txt`, `.tex`; `≤ 8 KiB` each, max 2 files, `entry.sensitivity <= step_ceiling`). Images/scanned PDFs attach via `attach_image_inputs()`. | Bounded ≤ 16 KiB |
| **Level 2 (On-Demand Pull)** | Warm `[pi]` & `[python]` steps | Zero prompt stuffing — files are already checked out at `/home/node/work/<path>`. Python reads `open("assumptions.json")`; `pi` uses `read` / `grep` on exact lines needed. | 0 upfront tokens |

**KV-Cache Prefix Stability Rule (Critical Cost & TTFT Optimization):**
- Provider prompt caches (DeepInfra, Hinoki `$0.08` cached vs `$0.80` uncached — 10× cheaper, Anthropic, OpenAI) require **byte-for-byte prefix stability**.
- Lock static system instructions, tool schemas, and immutable prior step summaries at the **absolute front** of `messages` (never inject timestamps, random UUIDs, or shifting metadata into the prefix).
- Append dynamic commit diffs (`rev N`), Level-1 inlined files, and Level-2 tool observations strictly at the **tail** of `messages` so multi-turn `pi` loops and `- group:` chains maintain >85–95% KV-cache hit rates.

---

### Component F — Inode-Independent CoW Parallel Branch Workdirs & 3-Way Merge (`sandbox_providers.py`, `engine.rs`, `runner.rs`)

When sibling branches (`1a.`, `1b.`, `1c.` or `2a.`, `2b.`) execute concurrently inside the same warm `(run_id, zone)` sandbox:

1. **Inode-Independent CoW Isolation (NO `cp -al` Hardlinks!):**
   - **Why `cp -al` is forbidden:** Hard links share the underlying inode; any script or tool performing an in-place write (`open("f", "r+")`, `append`, `pwrite`, `mmap`) silently corrupts `/home/node/work/` and sibling branches simultaneously.
   - **Required unprivileged isolation hierarchy** (never rely on privileged kernel `overlayfs` inside untrusted sandboxes to avoid `metacopy`/SUID copy-up CVEs; strip SUID/SGID bits on branch init):
     1. **Primary (block-level CoW):** `cp -a --reflink=auto /home/node/work/. <branch_dir>/` — instant `FICLONE` block-level CoW on XFS/Btrfs/ZFS with **independent inodes** (full write isolation, zero upfront data copy).
     2. **Verified fallback (when filesystem lacks reflinks, e.g. ext4/overlay2):** Probe reflink support once per sandbox boot; if unsupported, use unprivileged `fuse-overlayfs` (read-only lower `/home/node/work` + private upper `<branch_dir>/upper`) when available, or clean `cp -a` full copy for workspaces `≤ 64 MiB`.
   - Commit scans `<branch_dir>` against `rev_base`'s `known_hashes`, returns that branch's isolated diff, and tears down `<branch_dir>` immediately.
2. **3-Way Merge at the Stage Barrier (`complete_parallel_batch()`):**
   - Given `base` (`rev_base`) and branch diffs `D_1, D_2, ...`:
     1. **Disjoint paths:** Merge cleanly in O(1).
     2. **Same path, identical new SHA-256:** Idempotent merge (no conflict).
     3. **Same UTF-8 JSON object (`*.json`), recursive deep key merge:** Recursively 3-way merge nested JSON objects against `base` (so branches adding sibling keys under `config.scoring.*` merge cleanly). For **JSON arrays**, identical arrays merge idempotently; differing concurrent mutations to the same array fail deterministically with `WorkspaceMergeConflict` (never silently interleave positional indices).
     4. **Same UTF-8 text file, non-overlapping line hunks:** Standard 3-way `diff3` merge against `base` using **Histogram diff** (Rust `similar` crate — Git's modern default, far more accurate than Myers on structured Markdown, LaTeX, and code with repeated headings/braces).
     5. **True conflict (overlapping lines, same JSON key with differing values, concurrent array edits, binary collision, or modify-vs-delete):** Record a first-class `WorkspaceConflict { path, base_uri, branches: Vec<(coord, Option<uri>)> }` and fail the batch deterministically with `KernelError::WorkspaceMergeConflict` (with an optional HITL / resolver hook).
3. **Post-Merge Sync:** After merging into `rev_base + 1`, mark `lease.checked_out_tree_hash = None` so the join step (`2.` / `3.`) checks out the merged tree once into `/home/node/work/`.

---

## 4. Rollout Phases & Acceptance Tests

### Phase 1 — CQRS Persistence, Claim-Check Spill, & Out-of-Line `room_revisions`
- Add `room_state`, `room_revisions`, `room_events`, and `schema_version` + `upcast_blackboard()` in `htn-server/src/db.rs` and `htn-core/src/blackboard.rs`.
- Make `workspace.html` a derived projection on read (`GET /canvas/document`), never parsed back as canonical state.
- Implement `> 16 KiB` Claim-Check auto-spill to `bb:sha256/<hex>` with lazy hydration in `engine.rs` / `runner.rs`.

### Phase 2 — Merkle CAS Checkout, Sub-Step Durable Commits, & Progressive Disclosure
- Add `scoped_tree_hash()`, `WorkspaceCommitDiff`, and `room_step_journal` for `agent_turn` and `sweep_item` sub-step commits.
- Wire `checked_out_tree_hash` O(1) checkout + `expected_tree_hash` CAS on `/workspace/commit` + crash-resume from `room_step_journal`.
- Wire Level 0/1/2 Progressive Disclosure in `engine.rs` / `native_hal.rs`.

### Phase 3 — Inode-Independent CoW Parallel Branches & 3-Way Merge
- Implement reflink-probed / overlay / full-copy `branch_workdir` isolation (zero hardlinks) in `sandbox_providers.py`.
- Implement 3-way merge (`disjoint → identical SHA → JSON key merge → diff3 → WorkspaceConflict`) in `htn-core` + `runner.rs`.

### Acceptance Tests
1. **CQRS & `schema_version` Upcasting:** A v1 `BlackboardDoc` row parked on `[human]` upcasts cleanly to v2 without data loss; `room_revisions` stores 25+ revisions with full rollback to `rev 1` while `room_state` stays `< 50 KiB`.
2. **Claim-Check Auto-Spill:** A step returning a `120 KiB` LaTeX string spills to `bb:sha256/<hex>` (`$bb_claim` inline in `room_state`), and downstream `$.exam_guide_tex` hydrates transparently without bloating `room_state`.
3. **Sub-Step Crash Recovery (Sweep & `pi`):** Killing the worker after sweep items `0..18` (of 20) or `pi` turn 8 (of 10) resumes from `room_step_journal` and executes **only** items `19..20` / turns `9..10` with zero duplicate side effects.
4. **O(1) No-Op Checkout & Draft-Commit Discard:** Sequential Steps 2 → 3 trigger **0** `/workspace/checkout` calls when `tree_hash` matches; a failed `- check:` records `Op::Discard`, dirties the lease, and forces a clean delta checkout back to `rev 2`.
5. **`Python ↔ Model` Progressive Disclosure:** Python writes `metrics.json` (2 KB) and `huge_dump.txt` (500 KB); stateless `[model]` receives Level-0 diff stat + Level-1 inline for `metrics.json` only; `[pi]` reads both from disk with zero prompt stuffing.
6. **Inode-Independent CoW & 3-Way Merge:** Sibling branches `1a.` and `1b.` performing **in-place** `r+` writes to the same file never mutate `/home/node/work/` or each other; disjoint paths / JSON keys merge cleanly, while overlapping writes fail deterministically with `WorkspaceMergeConflict`.
7. **IFC 2-Zone Checkout Isolation:** `Private` files committed in `deny_all` are excluded from `public_only`'s `scoped_tree_hash` and never checked out to the `public_only` VM.
