# Slice 22 — Kernel-Native Jujutsu/Git Commit Loop, Merkle CAS Checkout, Progressive-Disclosure Handoffs, & 3-Way Branch Merge

> **Agents:** Read [`rules.md`](../../rules.md) before starting work and record spec status in [`progress.md`](../../progress.md).

**Status:** Specification (v2 — incorporating SOTA research: Jujutsu `jj` draft-commit/oplog model, Merkle `tree_hash` O(1) no-op checkout + CAS, 3-level Progressive Disclosure context handoffs, CoW branch workdirs, and 3-way merge)
**Date:** 2026-12-13
**Builds on:** [`slice21spec.md`](./slice21spec.md) (`50073ce4` — `workspace_tree`, `bb:sha256/` blobs, warm `(run_id, zone)` sandboxes, `/internal/sandbox/workspace/checkout` & `/commit`)
**Scope:**
- `htn-kernel/crates/htn-core/src/blackboard.rs`, `engine.rs`, `error.rs`
- `htn-kernel/crates/htn-runtime-native/src/native_hal.rs`
- `htn-kernel/crates/htn-server/src/runner.rs`, `routes.rs`
- `backend/app/services/sandbox_providers.py`, `backend/app/api/internal_sandbox.py`

---

## 1. Problem Statement & Why This Beats Zapier / n8n / Raw Git

Traditional workflow engines (Zapier, n8n, Make, LangGraph) pass state between steps over brittle JSON field-mapping wires (`{{step2.body.data.items[0]}}`). In `Python ↔ Model` AI pipelines, this fails constantly:
1. Models wrap JSON in prose or ```` ```json ```` fences, crashing downstream `json.loads()`.
2. Python scripts print logs to `stdout` or exceed 200 KB stdout caps, breaking JSON hoisting.
3. Binary deliverables (`.pdf`, `.png`, `.xlsx`) and multi-file trees do not fit in scalar JSON fields.
4. Dumping full upstream outputs into every downstream prompt causes **context rot** (attention dilution + token burn).
5. Conversely, naive raw `.git/` inside containers suffers from `index.lock` races, `detached HEAD` errors, staging friction, and lost state when a VM sleeps or fails over.

Slice 21 already shipped the **encrypted CAS object store** (`bb:sha256/<hex>`), the **tree manifest** (`BlackboardDoc.workspace_tree` + `RevisionSnapshot.workspace_tree` + `scoped_workspace_manifest()`), and the **sandbox sync endpoints** (`/workspace/checkout` & `/commit`).

**Slice 22 wires a Jujutsu-inspired, Merkle-verified commit loop directly into `htn-kernel`:**
- **No agent git commands:** Agents just read/write normal files in `/home/node/work/`.
- **Draft-commit + Trust Gate (`jj` model):** Every step produces an automatic draft snapshot; `- check:` / `- assert:` / HITL acts as the trust gate that promotes it to canonical `rev N+1` (or discards it cleanly).
- **O(1) Merkle no-op checkout:** Sequential steps in the same warm sandbox skip checkout entirely when `sandbox.tree_hash == doc.scoped_tree_hash(max_sens)` (`0 ms`, `0 bytes`).
- **3-level Progressive Disclosure handoffs:** Downstream steps receive a tiny commit diff stat (`+ metrics.json, ~ findings.md`) instead of full raw file dumps, defeating context rot.

---

## 2. Architecture Overview

```mermaid
flowchart LR
    R1["Commit rev N\n(workspace_tree + Merkle tree_hash)"]
    CO["1. O(1) Merkle / IFC-Scoped Checkout\nIf sandbox.tree_hash == scoped_hash -> NO-OP (0ms)\nElse POST /workspace/checkout (delta only)"]
    EX["2. Step Execution\nSequential: /home/node/work/\nParallel (2a/2b): CoW hardlink /tmp/kell_branch/<coord>/\nPrompt gets Level-0 Commit Diff Stat"]
    TG["3. Trust Gate (- check: / IFC / HITL)\nPass -> Promote Draft Commit (CAS expected_tree_hash)\nFail -> Discard Draft + Log Op::Discard"]
    CM["4. Atomic Commit\nPOST /workspace/commit -> seal changed bb:sha256/\nUpdate workspace_tree + tree_hash + WorkspaceCommitDiff"]
    R2["Commit rev N+1\n(oplog: Promote / Merge / Rollback)"]

    R1 --> CO --> EX --> TG --> CM --> R2
```

---

## 3. Component-by-Component Specification

### Component A — Merkle `tree_hash`, Commit Diffs, & Operation Log (`blackboard.rs`)

1. **Deterministic Merkle Tree Hash:**
   ```rust
   impl BlackboardDoc {
       /// Deterministic SHA-256 over sorted `(path, uri, sensitivity)` entries visible at `max_sensitivity`.
       /// Used for O(1) no-op checkout on warm sandboxes and optimistic CAS on commit.
       pub fn scoped_tree_hash(&self, max_sensitivity: Sensitivity) -> String { ... }
   }
   ```
2. **Commit Diff + Unified Text Diff Summary (`RevisionSnapshot`):**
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
3. **Jujutsu-Style Operation Log (`BlackboardDoc.workspace_oplog`, bounded to last 64 entries):**
   - Records every tree transition (`Promote { rev, step_coord, tree_hash }`, `Discard { step_coord, reason }`, `Rollback { from_rev, to_rev, tree_hash }`, `Merge { rev, branches, tree_hash }`) for full auditability and time-travel debugging.

---

### Component B — O(1) Merkle Checkout, Draft-Commit Trust Gate, & CAS (`runner.rs`, `native_hal.rs`, `sandbox_providers.py`)

1. **Fast-Path O(1) Checkout (Before Step Execution):**
   - `WarmSandboxPool` tracks `checked_out_tree_hash: Optional[str]` per `(run_id, zone, template)` lease.
   - Before running a sandboxed step, `htn-server` computes `target_hash = doc.scoped_tree_hash(max_sens)`.
   - If the warm lease already holds `checked_out_tree_hash == target_hash` (the 95% sequential case!), **checkout is a 0 ms no-op**.
   - Otherwise (after a rollback, VM wake/failover, zone switch, or parallel merge), `htn-server` calls `POST /internal/sandbox/workspace/checkout` with `{manifest, blobs_b64, target_tree_hash}` — transferring only missing/changed digests and deleting any stale files on disk.
2. **Draft-Commit Trust Gate (After Step Execution):**
   - Run `- check:` / `- assert:` and sanitizer schema checks **first**.
   - **On failure:** Record `Op::Discard { step_coord, reason }` and mark the warm lease's `checked_out_tree_hash = None` (dirty), so the very next retry or step forces a clean checkout back to `doc.revision`'s exact SHA-256s.
   - **On pass:** Call `POST /internal/sandbox/workspace/commit` with `{known_hashes, expected_tree_hash}`.
     - If `expected_tree_hash` mismatches (stale worker race), return HTTP `409 Conflict` instead of silently clobbering.
     - Seal each changed file into Postgres (`bb:sha256/<hex>`), compute `WorkspaceCommitDiff` (including `+added/-deleted` line counts for UTF-8 text files), update `doc.workspace_tree` with the step's computed `Sensitivity`, update `lease.checked_out_tree_hash = new_tree_hash`, and record `Op::Promote`.

---

### Component C — 3-Level Progressive Disclosure Handoffs (`engine.rs`, `native_hal.rs`)

Defeats **context rot** by treating the LLM context window as volatile RAM and `/home/node/work/` as durable storage:

| Level | Audience | What Is Injected | Token Cost |
|---|---|---|---|
| **Level 0 (Always On)** | All downstream steps (`[pi]`, `[python]`, `[model]`) | Compact `__htn_commit_log` (last 5 commits: `rev`, `step_coord`, `added/modified/deleted`, file sizes & line stats) + IFC-filtered file index (`path`, `size`, `mime`) | ~50–150 tokens |
| **Level 1 (Targeted Inline)** | Stateless `[model]` (`- harness: none`) ONLY | Auto-inline **only** small text files newly added/modified by the **immediately preceding** commit (`.md`, `.json`, `.csv`, `.txt`, `.tex`; `≤ 8 KiB` each, max 2 files, `entry.sensitivity <= step_ceiling`). Images/scanned PDFs attach via `attach_image_inputs()`. | Bounded ≤ 16 KiB |
| **Level 2 (On-Demand Pull)** | Warm `[pi]` & `[python]` steps | Zero prompt stuffing — files are already checked out at `/home/node/work/<path>`. Python reads `open("assumptions.json")`; `pi` uses `read` / `grep` on exact lines needed. | 0 upfront tokens |

---

### Component D — CoW Parallel Branch Workdirs & 3-Way Merge (`sandbox_providers.py`, `engine.rs`, `runner.rs`)

When sibling branches (`2a.`, `2b.`) execute concurrently inside the same warm `(run_id, zone)` sandbox:
1. **Isolated CoW Branch Workdirs (`< 5 ms`):**
   - Each parallel branch runs in `/tmp/kell_branch/<coord>_<rand>/`, initialized via `cp -al /home/node/work/. <branch_dir>/` (hardlink CoW snapshot — 0 bytes duplicated; scripts/editors replace or copy-on-write modified files without mutating `/home/node/work/`).
   - Commit scans `<branch_dir>` against `rev_base`'s `known_hashes`, returning that branch's isolated diff, then removes `<branch_dir>` immediately.
2. **3-Way Merge at the Stage Barrier (`complete_parallel_batch()`):**
   - Given `base` (`rev_base`) and branch diffs `D_1, D_2, ...`:
     1. **Disjoint paths:** Merge cleanly in O(1).
     2. **Same path, identical new SHA-256:** Idempotent merge (no conflict).
     3. **Same UTF-8 JSON object (`*.json`), disjoint top-level keys:** Structural 3-way JSON merge against `base` (auto-merges cleanly when branches added different keys).
     4. **Same UTF-8 text file, non-overlapping line hunks:** Standard 3-way `diff3` merge against `base` (via lightweight Rust `diffy` crate).
     5. **True conflict (overlapping lines, same JSON key with different values, binary collision, or modify-vs-delete):** Record a Jujutsu-style first-class `WorkspaceConflict { path, base_uri, branches: Vec<(coord, Option<uri>)> }` and fail the batch deterministically with `KernelError::WorkspaceMergeConflict` (with an optional future hook for a designated resolver step / HITL gate).
3. **Post-Merge Sync:** After merging into `rev_base + 1`, mark the warm lease dirty so the join step (`3.`) checks out the merged tree once into `/home/node/work/`.

---

## 4. Rollout Phases & Acceptance Tests

### Phase 1 — Merkle `tree_hash`, Commit Diffs, & Sequential `checkout → exec → commit`
- Add `scoped_tree_hash()`, `WorkspaceCommitDiff`, and `workspace_oplog` to `blackboard.rs` (HTML5 `#htn-ledger` round-trip).
- Track `checked_out_tree_hash` on `WarmSandboxPool` leases + `expected_tree_hash` CAS on `/workspace/commit`.
- Wire automatic `checkout → exec → - check: → commit` in `runner.rs` + Level 0/1/2 Progressive Disclosure in `engine.rs` / `native_hal.rs`.

### Phase 2 — CoW Parallel Branch Workdirs & 3-Way Merge
- Add `branch_workdir` support (`cp -al`) in `sandbox_providers.py` for concurrent sibling branches.
- Implement 3-way merge (disjoint paths → identical SHA → JSON key merge → `diff3` text merge → `WorkspaceMergeConflict`) in `htn-core` + `runner.rs`.

### Acceptance Tests
1. **O(1) No-Op Checkout:** Sequential Steps 2 → 3 in the same warm `(run_id, zone)` sandbox trigger **0** `/workspace/checkout` calls when Step 2's commit matches `lease.checked_out_tree_hash`; forcing a rollback to `rev 1` triggers **1** delta checkout that deletes Step 2's file.
2. **`Python → Model` Progressive Disclosure:** Step 2 (Python) writes `metrics.json` (2 KB) and `huge_dump.txt` (500 KB) to `/home/node/work/`. Kernel commits `rev 2`. Downstream stateless `[model]` receives Level-0 diff stat for both + Level-1 inline for `metrics.json` only (never `huge_dump.txt`); downstream `[pi]` reads both directly from disk.
3. **`Model → Python` Zero-Fence Handoff:** Step 2 (`[model][auto][pi]`) writes `/home/node/work/assumptions.json`; Step 3 (Python) reads `open("assumptions.json")` directly with zero stdout parsing or fence stripping.
4. **Draft-Commit Trust Gate Rollback:** Step 2 commits `a.txt` (`rev 2`); Step 3 overwrites `a.txt` and fails `- check:`; oplog records `Op::Discard`, and Step 4 / retry checks out `a.txt` with `rev 2`'s exact SHA-256.
5. **IFC 2-Zone Checkout Isolation:** `private/bank.csv` (`Private`) + `public/brief.md` (`Public`) committed in `deny_all`; subsequent `public_only` step's `scoped_tree_hash` excludes `private/bank.csv` and checkout never writes it to the `public_only` VM.
6. **Parallel CoW 3-Way Merge & Conflict:** Sibling branches `2a.` and `2b.` editing disjoint files (or disjoint keys in `state.json`) merge cleanly into `rev 2`; sibling branches editing the same line/key to conflicting values fail deterministically with `WorkspaceMergeConflict` naming both branches and URIs.
