# Slice 21 — Warm `pi` Sandboxes, Kernel-Native `bb:` Workspace Tree, First-Class Locators, & IFC 2-Zone Isolation

> **Agents:** Read [`rules.md`](../../rules.md) before starting work and record spec status in [`progress.md`](../../progress.md).

**Status:** Specification (v2 — incorporating CaMeL/Fides integrity hygiene & single-colon `bb:sha256/` URNs)
**Date:** 2026-12-13
**Scope:**
- `htn-kernel/crates/htn-core/src/blackboard.rs`, `engine.rs`, `ifc.rs`, `parser.rs`
- `htn-kernel/crates/htn-runtime-native/src/native_hal.rs`, `adapters/mod.rs`
- `htn-kernel/crates/htn-server/src/runner.rs`, `blobs.rs`, `routes.rs`
- `backend/app/api/internal_sandbox.py`
- `backend/app/services/agent_harnesses.py`, `sandbox_providers.py`

---

## 1. Problem Statement

Today `htn-kernel` enforces strong blackboard CoW revisions, IFC taint checks, and two-phase commits, while `backend/app/api/internal_sandbox.py` provides Agent37-backed script and agent execution (`pi` as `DEFAULT_AUTO_HARNESS`). Four structural gaps remain before every procedure can run fast, cheaply, and safely with arbitrary agents, scripts, and files:

1. **Passive `- locator:` in `htn-kernel` (`engine.rs`, `native_hal.rs`):**
   - `Step.locator` is parsed in `parser.rs:1543` and attached as a top-level `"locator"` JSON key on `model` chat bodies (`engine.rs:1466-1468`, preserved in `CHAT_WIRE_KEYS`), but **never fetched, mounted, or injected into `messages`** — and is **completely ignored** by the other 12 executors (`http`, `python`, `wasm`, `mcp`, `stdio`, `langserve`, `a2a`, `webmcp`, `human`, `db`, `procedure`, `goal`).
2. **Per-Step Cold Boots & Heavy Sweep Overhead (`internal_sandbox.py`, `native_hal.rs`):**
   - `POST /agent` (`internal_sandbox.py:111-131`) creates and destroys a fresh Agent37 container on every step call. A 16-step Way incurs 16 cold boots, and a 20-item `- sweep:` over agent steps spawns 20 containers instead of running bounded concurrent workers inside one warm container.
   - Heavy coding harnesses (`opencode`, `claude-code`) add large system prompts and multi-turn overhead even for simple tasks, whereas `pi` (`@mariozechner/pi-coding-agent`: `read`, `write`, `edit`, `bash`) is lightweight and model-agnostic.
3. **Content-Addressed Blobs Without a Workspace Tree (`blobs.rs`, `blackboard.rs`, `runner.rs`):**
   - `bb://sha256/<hex>` already gives `htn-kernel` Git's immutable, deduplicated, XChaCha20-Poly1305 encrypted **object store**, and `RevisionSnapshot` gives it **revision commits**.
   - However, there is no `workspace_tree` (`path -> BlobRef`) manifest on `BlackboardDoc` and no incremental `checkout`/`commit` sync with the sandbox. File state survives only for explicitly returned `$KELL_OUTPUT_DIR` artifacts, not arbitrary workspace files across steps or VM restarts.
4. **IFC "Rule of Two" Conflict on Single-Sandbox Runs (`ifc.rs`):**
   - Running an entire procedure inside one `public_only` sandbox is fast and safe when no `Private` data exists, **but violates IFC's Rule of Two** (`ifc.rs:12-18`) whenever a procedure mixes `Private` inputs (bank statements, PII, secrets) with networked/browser sandbox steps — residual files in `/tmp`, caches, or processes could be exfiltrated by a prompt-injected downstream step.

---

## 2. Architecture Overview

```mermaid
flowchart TD
    K["htn-kernel (BlackboardDoc + RevisionSnapshot + workspace_tree)"]
    B["Postgres Encrypted Blob Store (bb://sha256/...)"]
    K <-->|"Seal / Fetch Blobs"| B

    K -->|"Public / Internal + Web/Browser"| Z2["Warm Sandbox Zone: public_only (1 per run_id, kell-pi-base)"]
    K -->|"Private Data (Zero Egress)"| Z1["Warm Sandbox Zone: deny-all (lazy, only if Private + networked steps coexist)"]
    K -->|"Stateless 1-shot / - harness: none"| GW["Governed Model Gateway (Direct HTTP)"]
    K -->|"External Protocols"| EXT["LangServe / MCP / A2A / HTTP / Wasm"]

    Z2 -->|"Incremental checkout(rev) + pi workers"| S1["Sequential step in /home/node/work"]
    Z2 -->|"Parallel branch / - sweep:"| S2["Bounded concurrent pi workers in isolated workdirs / worktrees"]
```

---

## 3. Component-by-Component Specification

### Component A — First-Class `- locator:` Processing Across All 13 Executors (`engine.rs`, `native_hal.rs`)

**Unified rule:** `step.url` (`[Title][executor][url]`) = **WHO** executes the step; `- locator:` = **WHAT** external resource, file, repo, or endpoint the step operates on (automatically promoting to `step.url` when `step.url` is omitted/placeholder on resource-executing steps).

| Executor | Final `- locator:` Behavior in `htn-kernel` |
|---|---|
| **`model`** (default `pi` / harness sandbox) | Host fetches `https://…` (SSRF-guarded) or decrypts `bb://sha256/…`, mounts at `/home/node/work/.kell/locator/<name>` (or clones if Git URL), and passes its local path + URI in the prompt so `pi` can read, browse, or execute it. |
| **`model`** (explicit `- harness: none`) | Host fetches `https://…` or decrypts `bb://sha256/…`. Images attach as multimodal parts; text/JSON/MD/CSV is injected into the prompt as untrusted data within context budget. |
| **`python`** | If `step.url` is omitted/placeholder, `locator` is the `.py` script URL to execute. Otherwise mounted/passed as `stdin["locator"]` + local path. |
| **`wasm`** | If `step.url` is omitted, `locator` is the digest-pinned `.wasm` URL. Otherwise host-fetched bytes / `bb://sha256/…` are passed in `inputs["locator"]` (preserving capability-zero sandbox). |
| **`http`** | If `step.url` is omitted, `locator` is the POST target. Otherwise passed in the JSON body as `"locator"`. |
| **`mcp`** | Promotes to `step.url` if `mcp+https://…#tool` and `step.url` is empty; otherwise passed as `{{locator}}` / `arguments.locator` when declared in tool schema. |
| **`stdio`** | Promotes to `step.url` if `mcp+stdio://…#tool` and `step.url` is empty; otherwise passed as `{{locator}}` / mounted file path. |
| **`langserve`** | Promotes to `step.url` if `langserve+https://…` and `step.url` is empty; otherwise passed inside `{"input": {..., "locator": ...}}`. |
| **`a2a`** | Promotes to `step.url` if `a2a+https://…` and `step.url` is empty; otherwise attached as an A2A `FilePart` / `DataPart` in `message/send`. |
| **`webmcp`** | Page URL (`https://…`) the hybrid browser tab opens/focuses before invoking `navigator.modelContext`. |
| **`human`** | Rendered as a clickable reference / embedded PDF or image preview (`bb://sha256/…`) on the Guided UI / Canvas checkpoint card. |
| **`db`** | Promotes to `step.url` if `db://procedures/<id>` or `db://goals/<id>` and `step.url` is empty; otherwise forwarded as a child input. |
| **`procedure` / `goal`** | Promotes to `step.url` if a `.procedure.md` / `.goal.md` / `kell.org.in/way/<id>` URL and `step.url` is empty; otherwise forwarded into the child run's initial inputs + `workspace_tree`. |

---

### Component B — Per-Run Warm Agent37 Sandbox + Pre-Baked `pi` & In-Sandbox Sweeps

#### B.1 Pre-Baked Agent37 Template (`kell-pi-base`)
Bake a dedicated Agent37 image containing:
- `@mariozechner/pi-coding-agent` (`pi` CLI) pre-installed globally (zero `npm install` on boot).
- Lightweight headless browser CLI (`playwright` / `chromium` or `agent-browser`) + `curl` / `jq`.
- Python 3 + `pypdf`, `pandas`, `openpyxl`, `requests`, `httpx`.
- TeX toolchain (`pdflatex` / `tectonic`) for native PDF compilation.

Target latency: **~1–2s cold boot once per run**, **~100ms per `exec`**.

#### B.2 Per-Run Warm Sandbox Lease & Per-Step Integrity Hygiene (`internal_sandbox.py`, `sandbox_providers.py`)
Add a run-scoped sandbox pool keyed by `(run_id, zone, template)` where `zone ∈ {"public_only", "deny_all"}`:
- **Lazy creation:** First sandboxed step in a zone provisions **one** Agent37 instance with `idle_timeout_seconds = 600` (auto-sleeps during `[human]` pauses, wakes on next `exec`).
- **Reuse:** All subsequent steps in that `(run_id, zone, template)` reuse the same warm instance via `exec` — zero additional container boots.
- **Per-Step Integrity & Secret Hygiene (CaMeL / Fides / Rule-of-Two):**
  - Every `exec` inside a warm sandbox gets its own isolated output dir `KELL_OUTPUT_DIR=/out/<step_id>` and `TMPDIR=/tmp/kell_step_<step_id>` (wiped immediately after artifact harvest) so parallel branches never clobber `/out` and stale temp files cannot leak across steps.
  - Transient credentials (`harness_run_token`, gateway bearer) are injected only into the single step process environment — never written to disk or shell profiles — and scrubbed on exit.
  - Workspace persistence is mediated explicitly through `/home/node/work` + kernel `workspace_tree` (`bb:sha256/<hex>`), keeping rollback & failover 100% provider-agnostic across Agent37, Modal, E2B, and Daytona.
- **Deterministic teardown:** `htn-server` (`runner.rs`) calls `DELETE /internal/sandbox/run/{run_id}` when the run reaches `VERIFIED`, `FAILED`, or `CANCELLED` (with a background sweeper reaping any orphaned leases past TTL).
- **Universal `pi` default harness policy:**
  - **Every `[model]` step defaults to `pi` inside the run's warm `kell-pi-base` Agent37 sandbox** (unless the author explicitly specifies another harness like `claude-code`, `opencode`, `codex`, `dsh`, or opts out with `- harness: none` for a pure 1-shot stateless call).
  - Authors get one consistent mental model: every `[model]` step can read `workspace_tree` files, inspect mounted `- locator:` resources, run bash/Python/LaTeX/browser tools, and emit artifacts into `$KELL_OUTPUT_DIR` — while simple text/JSON steps still finish in 1 turn (~2–4s, ~100ms exec overhead on the warm container).
  - **Structured output contract:** When a step declares `*_json` or `*_csv` outputs, the `pi` runner instructs `pi` to write the exact machine-readable payload to `$KELL_OUTPUT_DIR/output.json` (or `.csv`), and reads that file first before falling back to the final assistant message — preventing prose summaries (*"Done, wrote the file"*) from tripping `is_json` / `is_csv` checks.

#### B.3 In-Sandbox Parallel `- sweep:` (`native_hal.rs`, `internal_sandbox.py`)
When a sandboxed step declares `- sweep: <expr>` (e.g., 20 URLs, papers, or companies):
- Instead of calling `POST /agent` 20 times (20 containers), `native_hal.rs::run_sweep()` sends **one** batched `POST /agent/sweep` request to the run's warm sandbox with `{items, prompt_template, max_concurrency: 4..6, ...}`.
- Inside that **single** warm Agent37 container, the runner spawns bounded concurrent `pi` workers (each in its own isolated subdirectory `/tmp/sweep/<coord>/item_<idx>/` with its own `$KELL_OUTPUT_DIR`), collects each item's `result.json` + harvested artifacts, and returns the ordered JSON array to `htn-kernel`.
- **Result:** Zero extra VM boots, zero extra VM billing, shared browser binary/cache, and full bounded concurrency.

---

### Component C — Kernel-Native Git over `bb://sha256/<hex>` (`workspace_tree`)

Rather than relying on `.git/` state surviving inside a disposable container, `htn-kernel` owns the authoritative file tree directly on `BlackboardDoc`:

#### C.1 Data Model (`blackboard.rs`)
```rust
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct WorkspaceBlobRef {
    pub uri: String,              // "bb://sha256/<64-hex>"
    pub size_bytes: u64,
    pub mime: String,
    pub sensitivity: Sensitivity, // Public | Internal | Private (IFC-enforced per file)
    pub author_step: String,      // e.g. "step:3" or "human:buyer"
    pub updated_at_ms: u64,
}
```
- Add `pub workspace_tree: BTreeMap<String, WorkspaceBlobRef>` (normalized relative paths, e.g. `src/main.py`, `reports/exam_guide.pdf`) to `BlackboardDoc`.
- Add `pub workspace_tree: BTreeMap<String, WorkspaceBlobRef>` to `RevisionSnapshot` (only lightweight metadata — paths + 64-byte SHA-256 URIs, never raw bytes — so snapshots stay tiny and bounded!).

#### C.2 Checkout / Commit Sync Protocol (`runner.rs`, `internal_sandbox.py`)
1. **Incremental Checkout (before step execution):**
   - `htn-kernel` filters `doc.workspace_tree` by the step's IFC trust level (`entry.sensitivity <= step.trust`) and sends the resulting `{path -> uri}` manifest to the warm sandbox.
   - The sandbox compares each `path`'s local SHA-256 against the manifest:
     - **Matching hash:** no-op (0 bytes transferred).
     - **Missing / changed hash:** fetches decrypted bytes from `GET /internal/rooms/{run_id}/blobs/{digest}` and writes to `/home/node/work/<path>`.
     - **Path removed (e.g., after a rollback to an earlier revision):** deletes the stale file from `/home/node/work/<path>`.
2. **Atomic Commit (after step checks & assertions pass):**
   - The sandbox scans `/home/node/work` (excluding `.kell/`, `node_modules/`, `__pycache__/`, symlinks) plus `$KELL_OUTPUT_DIR`, computes SHA-256 per file, and uploads **only** new/changed blobs to `POST /internal/rooms/{run_id}/blobs` → returns `{path -> bb://sha256/<hex>}`.
   - If the step **fails** checks/assertions, the kernel discards the returned diff; on the next step or retry, incremental checkout restores `/home/node/work` to the last committed `doc.revision` automatically.
   - For **parallel branches (`2a`, `2b`)**, each branch runs in an isolated working subdir hydrated from the parent revision's `workspace_tree`. In `complete_parallel_batch()`, if two branches modify the same `path` to different digests, the batch fails deterministically (matching the existing no-last-writer-wins field rule).
3. **VM-Crash / Migration Independence:**
   - Because `workspace_tree` + encrypted blobs live in Postgres, if an Agent37 container dies, sleeps out, or fails over to Modal/E2B, the next step checks out `doc.revision` into a fresh container with zero state loss.

---

### Component D — Automatic 1-vs-2 Zone IFC Sandbox Partitioning (`ifc.rs`, `engine.rs`)

Before Step 1 executes, `ifc::validate_workflow()` already computes the static taint sensitivity of every step's read set (`Public`, `Internal`, `Private`). Extend it to compute a per-step `SandboxZone`:

| Procedure Profile | Warm Sandboxes Provisioned | Network Policy | IFC Guarantee |
|---|---|---|---|
| **No `Private` fields** (e.g. Exam Prep, NeurIPS report, Deck Maker) | **1** (`public_only`) | `public_only` | No `Private` data ever enters the VM |
| **Has `Private` fields, no networked sandbox steps** (web calls via server `[tool]`/MCP only) | **1** (`deny_all`) | `deny-all` | `Private` data has zero egress |
| **Has BOTH `Private` fields AND networked sandbox/browser steps** | **2** (`deny_all` + `public_only`) | `deny-all` for `Private` steps; `public_only` for `Public`/`Internal` steps | `Private` blobs are **never** checked out into the `public_only` VM; only outputs passing a declared sanitizer (`ifc::check_sanitizer_outputs`) cross into `public_only` via `bb://sha256/...` |

**Hard invariant:** A step with `max_input_sensitivity == Private` is **never** dispatched to a `public_only` sandbox. If a step attempts to declare both `Private` inputs and `network: public_only` without a sanitizer, `ifc::validate_workflow()` rejects the procedure statically before a single rupee is spent.

---

### Component E — Heterogeneous Black-Box Agent Envelope (Claude SDK ↔ LangServe / MCP / A2A)

To compose arbitrary agents with unknown schemas cleanly across steps:

1. **Canonical Adapter Envelope:** Every heterogeneous agent adapter (`pi` / `claude-code` / `a2a` / `langserve`) normalizes its return into:
   ```json
   {
     "text": "...",
     "data": { "...": "..." },
     "artifacts": [{ "name": "report.pdf", "mime": "application/pdf", "uri": "bb://sha256/..." }]
   }
   ```
2. **Schema Discovery at Registration / Preflight:**
   - Endpoints that expose schemas (LangServe `/input_schema` & `/output_schema`, MCP `tools/list`, A2A agent card) have their JSON schemas cached on the catalog listing.
   - Opaque agents (arbitrary Claude SDK / `pi` agents) default to schema `envelope`.
3. **Boundary Coercion Shim (only when needed):**
   - **Typed → Typed:** Direct `$.var` projection (zero LLM cost).
   - **Opaque → Strict (e.g., Claude SDK agent → LangServe `/invoke`):** Insert a lightweight structured-output projection step (direct gateway model call with `response_format` matching the consumer's probed `/input_schema`), validated before dispatching LangServe so schema mismatches never burn a downstream run.
   - **Opaque → Opaque:** Pass the canonical envelope (`text` + `artifacts` manifest) directly.

---

## 4. Rollout & Verification Plan

### Phase 1 — Locator Processing & Warm Sandbox Pool
- Wire `step.locator` fetch/mount/forwarding in `htn-core/src/engine.rs` and `htn-runtime-native/src/native_hal.rs`.
- Add run-scoped `(run_id, zone)` warm Agent37 lease + `DELETE /internal/sandbox/run/{run_id}` teardown in `internal_sandbox.py` and `runner.rs`.
- Add `POST /agent/sweep` in-sandbox bounded concurrent `pi` runner.

### Phase 2 — Kernel-Native `workspace_tree` & IFC 2-Zone Routing
- Add `workspace_tree: BTreeMap<String, WorkspaceBlobRef>` to `BlackboardDoc` and `RevisionSnapshot` (HTML5-safe JSON ledger round-trip).
- Implement incremental `checkout(manifest)` and `commit(diff)` endpoints between `htn-server` and the sandbox runner, plus parallel file-conflict detection in `complete_parallel_batch()`.
- Enforce automatic 1-vs-2 zone selection in `ifc.rs` + `native_hal.rs`.

### Acceptance Tests
1. **Locator E2E:** A `[model]` step with `- locator: https://...` receives the fetched content (direct gateway) or mounted file (warm `pi` sandbox); a `[python]` step with `- locator:` executes it even if `step.url` was omitted.
2. **Single Cold Boot:** A 10-step `Public` procedure using `pi` creates **exactly 1** Agent37 instance and deletes it on `VERIFIED`.
3. **In-Sandbox Sweep:** A 12-item `- sweep:` over `pi` runs inside the **same** warm Agent37 instance (0 additional container creates) and returns 12 ordered outputs.
4. **Kernel-Native CoW Rollback:** Step 1 creates `a.txt` (`rev-2`), Step 2 modifies `a.txt` and fails its `- check:`; on retry/rollback to `rev-2`, incremental checkout restores `a.txt`'s exact `rev-2` SHA-256 on disk.
5. **Parallel File Conflict:** Parallel branches `2a` and `2b` modifying the same `workspace_tree` path to different SHA-256s fail cleanly before committing.
6. **IFC 2-Zone Enforcement:** A procedure with a `Private` input + a networked browser step automatically provisions 2 zones (`deny_all` + `public_only`), never checks out `Private` blobs into `public_only`, and allows only sanitizer-approved outputs across the boundary.
