# Slice 22 — Kernel-Native Git Commit Loop (`checkout → exec → commit`), Commit-Diff Handoffs, & Parallel Merge Conflicts

> **Agents:** Read [`rules.md`](../../rules.md) before starting work and record spec status in [`progress.md`](../../progress.md).

**Status:** Specification
**Date:** 2026-12-13
**Builds on:** [`slice21spec.md`](./slice21spec.md) (`50073ce4` — `workspace_tree`, `bb:sha256/` blobs, warm `(run_id, zone)` sandboxes, `/internal/sandbox/workspace/checkout` & `/commit`)
**Scope:**
- `htn-kernel/crates/htn-core/src/blackboard.rs`, `engine.rs`
- `htn-kernel/crates/htn-runtime-native/src/native_hal.rs`
- `htn-kernel/crates/htn-server/src/runner.rs`, `routes.rs`
- `backend/app/services/sandbox_providers.py`, `backend/app/services/room_runs.py`

---

## 1. Problem Statement

Traditional workflow engines (Zapier, n8n, Make, LangGraph) pass data between steps through brittle JSON field-mapping wires (`{{step2.body.data.items[0]}}`). In AI-heavy `Python ↔ Model` pipelines, this breaks constantly:
1. Models wrap JSON in prose or ```` ```json ```` fences, crashing downstream `json.loads()` in Python.
2. Python scripts print debug logs to `stdout` or exceed 200 KB stdout caps, breaking JSON hoisting.
3. Binary deliverables (`.pdf`, `.png`, `.xlsx`) and multi-file outputs (codebases, LaTeX trees, datasets) do not fit cleanly into scalar JSON fields.
4. Retrying or rolling back after a failed `- check:` or human edit leaves stale/dirty files on disk inside a warm container.

Slice 21 already shipped the **Git object store** (`bb:sha256/<hex>` encrypted blobs), the **tree manifest** (`BlackboardDoc.workspace_tree` + `RevisionSnapshot.workspace_tree` + `scoped_workspace_manifest()`), and the **sandbox sync endpoints** (`POST /internal/sandbox/workspace/checkout` & `/commit`).

**Slice 22 wires the automatic `checkout → exec → commit` loop into the kernel**, so every step simply checks out the previous step's commit, reads/writes normal files in `/home/node/work/`, and commits its diff — eliminating Zapier/n8n-style wiring bugs entirely.

---

## 2. Architecture Overview

```mermaid
flowchart LR
    R1["Commit rev N (BlackboardDoc.workspace_tree + fields)"]
    CO["1. IFC-Scoped Checkout\nscoped_workspace_manifest(max_sens)\nPOST /workspace/checkout"]
    EX["2. Step Execution\n/home/node/work/ + commit diff summary\n(pi / python / model)"]
    CK["3. - check: & IFC Taint\nPass -> Commit\nFail -> Discard diff"]
    CM["4. Atomic Commit\nPOST /workspace/commit\nSeal new/changed -> bb:sha256/\nRecord WorkspaceCommitDiff"]
    R2["Commit rev N+1 (+ added, ~ modified, - deleted)"]

    R1 --> CO --> EX --> CK --> CM --> R2
```

---

## 3. Component-by-Component Specification

### Component A — Commit Diff Metadata on `RevisionSnapshot` (`blackboard.rs`)

Add a lightweight commit-diff record to every `RevisionSnapshot` so each commit explicitly records what changed:

```rust
#[derive(Clone, PartialEq, Eq, Serialize, Deserialize, Debug, Default)]
pub struct WorkspaceCommitDiff {
    pub step_coord: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub added: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub modified: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub deleted: Vec<String>,
}
```

- Attach `#[serde(default, skip_serializing_if = "Option::is_none")] pub workspace_diff: Option<WorkspaceCommitDiff>` to `RevisionSnapshot`.
- Add `BlackboardDoc::recent_commit_log(&self, limit: usize) -> Vec<serde_json::Value>` returning a compact, prompt-ready summary of the last *k* commits (revision, step coord, reason, added/modified/deleted paths + sizes).

### Component B — Automatic `checkout → exec → commit` Loop (`runner.rs`, `native_hal.rs`)

1. **Before dispatching any sandboxed step (`Executor::Python`, or `Executor::Model` with a warm harness):**
   - Compute `max_sensitivity = if zone == DenyAll { Sensitivity::Private } else { Sensitivity::Internal }`.
   - Call `manifest = doc.scoped_workspace_manifest(max_sensitivity)` (hard IFC guarantee: `Private` files never enter a `public_only` sandbox).
   - Fetch encrypted bytes for only the digests missing/stale on disk (via `state.read_blob(...)`) and call `POST /internal/sandbox/workspace/checkout` to hydrate `/home/node/work/` to exact `doc.revision`.
   - For **rollback / retry**, checkout automatically deletes any uncommitted or post-rollback files from `/home/node/work/`.
2. **After step execution, BEFORE committing to the blackboard:**
   - Run `- check:` / `- assert:` and sanitizer schema checks first.
   - **If checks fail:** Do **not** call commit (or discard any diff); the workspace stays at `doc.revision`, and the next retry/step checks out the clean prior commit.
   - **If checks pass:** Call `POST /internal/sandbox/workspace/commit` with `known_hashes` from `doc.workspace_tree`.
   - Seal each `changed` file into Postgres (`state.rooms.put_blob(...)` → `bb:sha256/<hex>`), compute `added` / `modified` / `deleted`, update `doc.workspace_tree` with the step's computed `Sensitivity` and `author_step = format!("step:{}", coord)`, and record `WorkspaceCommitDiff` on the new `RevisionSnapshot`.

### Component C — Commit-Diff Handoffs for `Python ↔ Model` (`engine.rs`, `native_hal.rs`)

Every downstream step automatically sees the previous step's commit without manual JSON plumbing:
- **Into sandboxed `[model][...][pi]` and `[python]` steps:**
  - Inject `__htn_commit_log` (last 5 commits: `rev`, `step_coord`, `added`, `modified`, `deleted`) and `__htn_workspace_files` (`{path: {uri, size_bytes, mime}}` filtered by step IFC ceiling) into `stdin` / prompt context.
  - Files are already sitting at `/home/node/work/<path>` — a Python step simply does `open("assumptions.json")` or `open("findings.md")`, and a `[pi]` step reads/edits them directly.
- **Into stateless `[model]` steps (`- harness: none`):**
  - Append a compact `Workspace files from previous commit` block listing changed paths.
  - For small newly-added/modified text files (`.md`, `.json`, `.csv`, `.txt`, `.tex`, ≤ 16 KiB each, max 3 files, respecting IFC sensitivity), automatically inline their text content into the prompt context (and attach `.png`/`.jpg`/scanned `.pdf` via `attach_image_inputs()`).

### Component D — Parallel Branch Merge & Conflict Detection (`engine.rs`, `runner.rs`)

When sibling branches (`2a.`, `2b.`) run concurrently:
1. Both branches check out the same base revision `rev_base` into isolated per-branch working directories (`/home/node/work_branch/<coord>/` or isolated subdirs).
2. Each branch returns its `(added, modified, deleted)` file diff against `rev_base`.
3. At the stage barrier (`complete_parallel_batch()`):
   - **Non-overlapping paths:** Merge cleanly into `doc.workspace_tree` in one atomic commit `rev_base + 1`.
   - **Same path, identical SHA-256:** Idempotent merge (no conflict).
   - **Same path, different SHA-256 (or modify vs delete):** Fail the batch deterministically with `KernelError::WorkspaceMergeConflict { path, branches }` (matching the existing no-last-writer-wins field rule).

---

## 4. Acceptance Tests

1. **`Python → Model` via Commit:** Step 2 (Python) writes `/home/node/work/metrics.json` and `/home/node/work/summary.md` without printing them to stdout; kernel commits `rev 2` (`added: [metrics.json, summary.md]`); Step 3 (`[model]`) receives the commit diff + content and produces a grounded memo.
2. **`Model → Python` via Commit:** Step 2 (`[model][auto][pi]`) writes `/home/node/work/assumptions.json`; kernel commits `rev 2`; Step 3 (Python) reads `open("assumptions.json")` directly with zero JSON-fence stripping.
3. **Atomic Rollback on Failed `- check:`:** Step 2 writes `a.txt` (`rev 2`); Step 3 overwrites `a.txt` and fails `- check:`; on retry or Step 4, checkout restores `a.txt` to `rev 2`'s exact SHA-256.
4. **IFC 2-Zone Checkout Isolation:** Step 1 commits `private/bank.csv` (`Sensitivity::Private`) and `public/brief.md` (`Sensitivity::Public`); Step 2 in `public_only` zone checks out ONLY `public/brief.md` — `private/bank.csv` never exists on disk in `public_only`.
5. **Parallel Merge & Conflict:** Sibling branches `2a.` (writes `a.md`) and `2b.` (writes `b.md`) merge cleanly into `rev 2`; sibling branches both writing `shared.md` with different content fail deterministically with `WorkspaceMergeConflict`.
