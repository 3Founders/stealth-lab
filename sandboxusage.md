# Kell Sandbox Usage — Extreme-Detail Forensic Survey & Reduction Plan

> **Generated:** 2026-12-18 (from live Agent37 inventory, production Postgres 14-day telemetry, Railway config, and full codebase audit of `backend/` + `htn-kernel/`).

---

## 1. Executive Summary: Why Sandbox Usage Is So High

Sandbox consumption on Kell is driven by **6 concrete multipliers**, with **#1 alone accounting for ~74% of all VM boots in the last 14 days**:

1. **Legacy Python `kell-run-worker` (`608` runs in 14d = 74.1% of all runs):** Until commit `9615a9d6`, `kell-run-worker` (`backend/app/execution/run_sandbox.py`) was booting a `2 vCPU / 4 GB RAM / 8 GB disk` Agent37 VM for every background example run and MCP `way_runs.start()` call, with `idle_timeout_seconds = 600` and **`auto_delete_seconds = null`** (no hard TTL!). **532 of those 608 runs (87.5%) ended `failed` or `cancelled`.**
2. **Template + IFC Zone VM Splitting (Up to 3–4 VMs per single `htn-kernel` run):** `WarmSandboxPool` (`backend/app/services/sandbox_providers.py`) keys leases by `(run_id, network_zone, template)`. A single run mixing `[python]` (`agent37-base`), `- harness: pi` (`kell-harness`), `pdflatex` (`kell-latex`), and `deny-all` vs. `public_only` boots **multiple concurrent 2-vCPU / 4-GB VMs** for the same run.
3. **Excessive Sandbox Steps per Procedure (`111+` sandbox steps across 22 active procedures):** Lightweight deterministic JSON/math/API scripts (e.g., 11 `[python]` steps in *Claim Verification V14*, 10 Pi steps in *Polyglot Enterprise Security Suite*, 6–8 Pi steps in *Patch Synthesis*, *TSG v3*, *Auto Research*) each invoke the sandbox pipeline, snapshot packing, and artifact harvesting.
4. **Over-Provisioned Default VM Spec (`2 vCPU / 4 GB / 8 GB`) + 1-Hour `auto_delete_seconds`:** Every single VM — even for a 1-second JSON script (`pyq_weightage.py`, `uerp_discover.py`) — requests `cpu: 2, memory: 4, disk: 8`, `idle_timeout_seconds: 300`, and `auto_delete_seconds: 3600`.
5. **Orphan VMs After Restarts (Reconciler Only Lived in `run_worker.py`):** `reconcile_orphan_sandboxes()` was only scheduled in `backend/app/execution/run_worker.py:204` — **never in `kell-mcp`**. When `kell-kernel` restarts mid-run, `teardown_run_sandboxes` is skipped and VMs stay billed until TTL expiry (or indefinitely when `auto_delete_seconds` is unset).
6. **Extra Throwaway VMs on Way Submission (`backend/app/submissions/sandbox.py`):** Every creator submission/edit with a hosted script boots an additional Agent37 VM (`idle_timeout_seconds: 300`).

---

## 2. Live Production Snapshot (Empirical Evidence)

### 2.1 Live Agent37 Instance Inventory (`GET /v1/instances` at Audit Time)
| Instance ID | Status | Template | Resources | `idle_timeout_seconds` | `auto_delete_seconds` | Source |
|---|---|---|---|---|---|---|
| `k4px4o17u2` | `running` | `agent37-base` | `2 vCPU / 4 GB / 8 GB` | `600` | **`null`** | Leaked from legacy `run_sandbox.py` (`AGENT37_RUN_IDLE_S=600`, no `auto_delete_seconds`) |

### 2.2 Railway Environment Configuration (`kell-mcp`)
| Env Variable | Production Value | Effect |
|---|---|---|
| `AGENT37_API_KEY` | Configured | Primary sandbox provider is **Agent37** |
| `AGENT37_HARNESS_TEMPLATE` | `kell-harness` | Forces a separate VM whenever `- harness: pi` is used |
| `AGENT37_LATEX_TEMPLATE` | `kell-latex` | Forces a separate VM whenever `pdflatex`/`tectonic`/`latexmk` appears in script |
| `AGENT37_TEMPLATE` | *(unset → default `agent37-base`)* | Used by plain `[python]` / `[node]` / `[bash]` scripts |
| `KELL_SANDBOX_MAX_CONCURRENT_PER_VM` | *(unset → default `2`)* | At most 2 parallel execs per warm VM |
| `KELL_WORK_SNAPSHOT_MAX_BYTES` | *(unset → default `32 MB`)* | Packs `/home/node/work` after every warm step `code == 0` |

### 2.3 14-Day Run Volume by Executor (`way_runs`, Last 14 Days)
| Executor Engine | Status | Run Count | Share of Total |
|---|---|---:|---:|
| **`legacy_python_worker`** (`room_key IS NULL`) | `failed` | **280** | 34.1% |
| **`legacy_python_worker`** (`room_key IS NULL`) | `cancelled` | **252** | 30.7% |
| **`legacy_python_worker`** (`room_key IS NULL`) | `done` | 54 | 6.6% |
| **`legacy_python_worker`** (`room_key IS NULL`) | `waiting_human` | 21 | 2.6% |
| **`legacy_python_worker`** (`room_key IS NULL`) | `running` | 1 | 0.1% |
| **Subtotal — Legacy Python Worker** | — | **608** | **74.1%** |
| **`htn_kernel`** (`room_key IS NOT NULL`) | `rolled_back` | 111 | 13.5% |
| **`htn_kernel`** (`room_key IS NOT NULL`) | `verified` | 91 | 11.1% |
| **`htn_kernel`** (`room_key IS NOT NULL`) | `failed` | 5 | 0.6% |
| **`htn_kernel`** (`room_key IS NOT NULL`) | `suspended` | 4 | 0.5% |
| **`htn_kernel`** (`room_key IS NOT NULL`) | `cancelled` | 1 | 0.1% |
| **Subtotal — `htn-kernel`** | — | **212** | **25.9%** |
| **TOTAL (14 Days)** | — | **820** | **100.0%** |

### 2.4 Better Cloud Sandbox Providers & Billing Architectures (Web Research Benchmark)

A core reason Kell's sandbox bill grows fast is **billing-model mismatch**: Kell's agentic/HITL workflows spend **80–90% of wall-clock time idle** waiting on LLM tokens or human checkpoints (e.g., *Research Pipeline* Step 7). Under full-duration billing (paying for 2 vCPU / 4 GB RAM for every wall-clock second + 300–600s idle timeout), you pay mostly for idle VMs.

| Provider | Isolation | Cold Start / Wake | Pause / Resume State | Billing Model | Best Fit for Kell |
|---|---|---|---|---|---|
| **Agent37** *(current)* | MicroVM (`agent37-base`) | ~1–3s | `auto_sleep` (300–600s), no memory snapshot API used | Full-duration while awake (`2 vCPU / 4 GB / 8 GB`) | Current default; leaks if `auto_delete_seconds` unset |
| **Fly.io Sprites** | **Firecracker microVM** | Warm wake **100–500ms**; cold 1–2s | Disk persists across sleeps; **auto-halts compute billing when idle** | **Active-CPU / Scale-to-Zero** | **Top pick for Kell's bursty LLM-wait & HITL workloads** — zero idle compute cost between steps |
| **E2B** | **Firecracker microVM** | ~700ms cold; **5–30ms / ~600ms** snapshot resume | **Full RAM + Disk snapshots** (running processes & Python state survive pause) | Full-duration while running (~$0.0504/vCPU-hr, ~$0.0162/GiB-hr, ~$150/mo Pro floor) | Best for **long SWE-bench / Patch Synthesis** coding loops when paired with explicit pause between LLM turns |
| **Modal Sandboxes** | **gVisor** (userspace kernel) | ~2.4s cold | **Scale-to-zero idle compute** + **persistent detached Volumes** + native GPUs | **Active-CPU / Scale-to-Zero** | **Top pick for GPU procedures** (UERP CUDA, ML training/eval) and large persistent workspaces |
| **Daytona** | Docker default (Kata/Sysbox opt-in) | ~740ms create | Stop/resume + snapshots; **disk-only billing when stopped** | Full-duration while running; disk-only stopped | Good for self-hosted or multi-runtime dev workspaces |
| **Cloudflare Sandbox** | Hardware VM / Edge microVM | **< 90ms** | Ephemeral (state in R2 / Durable Objects) | **Active vCPU seconds** + Workers ($5/mo base) | Ultra-low-latency short edge scripts (no GPU) |

> **Architectural takeaway for Section 2:** Switching bursty agent steps from full-duration VMs to **Scale-to-Zero / Active-CPU billing** (Fly.io Sprites or Modal) or **explicit E2B pause-on-LLM-wait** eliminates 80%+ of idle VM-minute spend without changing a single procedure.

---

## 3. Complete Codebase Map of Every Sandbox Creation, Exec, and Teardown Site

### 3.1 `backend/app/services/sandbox_providers.py` (Primary `htn-kernel` Sandbox Layer)
| Lines | Component | Behavior & Resource Footprint |
|---|---|---|
| `160–181` | `_agent37_template(script)` | Routes to `kell-latex` (if `pdflatex`/`tectonic`/`xelatex`/`lualatex`/`latexmk`), `kell-sec`, `kell-db`, `kell-formal-data`, `kell-harness` (if `KellHarness`/`harness_run_token`/`/harness/tools/`), else `agent37-base`. **Every distinct template in a run creates a separate VM.** |
| `210–217` | Constants | `WARM_IDLE_SECONDS = 300` (5 min), `WARM_LEASE_TTL_S = 1800` (30 min), `MAX_CONCURRENT_PER_VM = 2`, `MAX_WORK_SNAPSHOT_BYTES = 32 MB`. |
| `513–565` | `WarmSandboxPool.acquire(...)` | Keyed by `(run_id, network_zone, template)`. On miss: `POST /v1/instances` with `{"cpu": 2, "memory": 4, "disk": 8, "auto_sleep": true, "idle_timeout_seconds": 300, "auto_delete_seconds": 3600}`. |
| `600–675` | `WarmSandboxPool.teardown_run(...)` | Deletes all leases for `run_id` via `DELETE /v1/instances/{iid}`. Only runs if `htn-kernel` calls `/v1/internal/sandbox/teardown` cleanly (skipped if `kell-kernel` crashes/restarts). |
| `692–757` | `reconcile_orphan_sandboxes(pool)` | Sweeps Agent37 for orphaned VMs — **BUG: only called in `run_worker.py:204`, NEVER scheduled in `kell-mcp`!** |
| `793–1043` | `Agent37Provider.exec_script(...)` | For every step: (1) optional `_WARM_HEALTH_PROBE_CMD` `/exec`, (2) optional snapshot restore (`_write_chunked` + `tar -xzf`), (3) main script `/exec`, (4) `_artifact_ls_cmd` `/exec`, (5) `_SNAPSHOT_PACK_PY` `/exec` (packs `/home/node/work` up to 32 MB after EVERY step!), (6) `reap_cmd` (`pkill` + `rm -rf`) `/exec`. That is **4–6 Agent37 `/exec` HTTP round-trips per step**! |
| `862–873` | Non-warm fallback (`run_id` absent) | Creates a fresh `2 vCPU / 4 GB / 8 GB` VM (`auto_delete_seconds: 3600`), runs 1 script, then deletes in `finally`. |
| `1530–1607` | Workspace `checkout` / `commit` | Runs extra sandbox scripts (`_WORKSPACE_CHECKOUT_PY` / `_WORKSPACE_COMMIT_PY`) inside the warm VM. |

### 3.2 `backend/app/services/agent_harnesses.py` (Pi / OpenCode / Agentic Steps)
| Lines | Component | Behavior |
|---|---|---|
| `693–820` | `run_harness(...)` & `run_harness_sweep(...)` | Wraps every `- harness: pi` step in a Python launcher script that triggers `_needs_harness() == True` → forces **`kell-harness` VM** (`2 vCPU / 4 GB / 8 GB`). Even if a procedure only needs 1 shell command or 1 LLM call, adding `[pi]` forces a full `kell-harness` VM boot + multi-turn agent loop. |

### 3.3 `backend/app/execution/run_sandbox.py` (Legacy Python Executor — Decommissioned in `9615a9d6`)
| Lines | Component | Behavior |
|---|---|---|
| `53`, `134–155` | `Agent37Client.create(...)` | Created `2 vCPU / 4 GB / 8 GB` `agent37-base` VM with `idle_timeout_seconds = 600`, **`auto_delete_seconds` omitted (`null`)**, `STEP_TIMEOUT_S = 1500` (25 min/step!). Installed OpenCode `v2.2.5` inside the VM and ran 70–163 LLM turns per run. |
| `257` | `delete(...)` | Only deleted on clean exit; crashed/restarted workers leaked VMs indefinitely (confirmed by live orphan `k4px4o17u2`). |

### 3.4 `backend/app/submissions/sandbox.py` (Creator Submission Verification)
| Lines | Component | Behavior |
|---|---|---|
| `150–207` | Submission script smoke test | Boots a brand-new `agent37-base` VM (`idle_timeout_seconds: 300`, `POST /v1/instances`) on Way submission/review, executes probe, deletes in `finally`. |

### 3.5 `htn-kernel` (`native_hal.rs`, `room_worker.rs`, `runner.rs`)
| File & Line | Behavior |
|---|---|
| `htn-kernel/crates/htn-runtime-native/src/native_hal.rs:1559` | `teardown_run_sandboxes(&self, run_id)` calls `POST /v1/internal/sandbox/teardown` on `kell-mcp`. |
| `htn-kernel/crates/htn-server/src/room_worker.rs:566` | Calls `teardown_run_sandboxes` when a room worker finishes normally. **Not called on SIGKILL / container restart.** |
| `htn-kernel/crates/htn-server/src/runner.rs:446, 483` | Calls `teardown_run_sandboxes` for inline `/api/runs`. |

### 3.6 Better Architecture per Runtime Subsystem (Web Research Recommendations)

#### A. Replace One-Size-Fits-All MicroVMs with a **3-Tier Isolation Router**
Currently, Kell boots a `2 vCPU / 4 GB / 8 GB` microVM for *everything* — including 1-second pure-Python JSON/math scripts (`pyq_weightage.py`, `tsg_combinatorial.py`, `perf_stats_and_package.py`, 8 of 11 scripts in *Claim Verification V14*). Modern multi-tenant platforms split execution into 3 tiers:

| Tier | Workload Class | Recommended Runtime | Cold Start | Memory Overhead | Multi-Tenant Safety | Kell Steps Covered |
|---|---|---|---|---|---|---|
| **Tier 0** | Pure-Python stdlib / JSON / math / regex (`network: deny-all`) | **Pyodide / Wasmtime (WASI)** | **< 2 ms** | ~few MB (shared host runtime, 100× VM density) | Capability-gated WASI (no syscalls) | ~40–50% of `[python]` steps (`pyq_weightage`, `tsg_combinatorial`, `perf_stats`, Claim V14 formatting/math) |
| **Tier 1** | First-party verified Python/C-ext scripts (trusted code, fast fork) | **gVisor (`runsc`)** *(or `nsjail` for strictly internal non-hostile scripts only)* | ~100–300 ms (`gVisor`) / `<10 ms` (`nsjail`) | Low (OCI container / CoW) | High (`gVisor` userspace Sentry kernel); *avoid `nsjail` for untrusted user code* | First-party audited Kell scripts (`academic_fetch`, `youtube_verify`, `rev_index_graph`) |
| **Tier 2** | Untrusted / LLM-generated code, `pip install`, compilers, `git`, Pi, LaTeX | **Firecracker MicroVM** (Fly Sprites / E2B) or **Modal** (GPU) | 12–125 ms (snapshot) / 100–700 ms | ~5–20 MB guest kernel | **Gold Standard** (hardware KVM boundary) | Pi steps, UERP Docker/GPU, Patch Synthesis, Security Audits |

#### B. Eliminate Multi-VM Template Splitting via **SquashFS + OverlayFS / Shared `/nix/store`**
Currently, `_agent37_template(script)` splits a single run into up to **3 separate VMs** (`agent37-base` + `kell-harness` + `kell-latex`).
- **Better Architecture:** Build a single immutable, zstd-compressed **read-only SquashFS rootfs** (or mount a host-shared immutable **`/nix/store` via VirtioFS**) containing Python 3.12, Node, `git`, `tree-sitter`, `uv`, and TeXLive/LaTeX, layered with a tiny per-VM **OverlayFS** writable scratch disk (`tmpfs` or sparse ext4).
- **Result:** Every VM shares identical Python/LaTeX/Node memory pages read-only from the host page cache (~0 duplicate RAM), booting **1 VM per run instead of 2–3**, and eliminating 30–60s of runtime `pip install` / `apt-get install`.

#### C. Replace 32 MB Tar-over-Exec Snapshots with **Detached Persistent Volumes or Firecracker Memory Snapshots**
Currently, `sandbox_providers.py:1005` runs `_SNAPSHOT_PACK_PY` after **every** step (`tar` + `base64` over HTTP `/exec` up to 32 MB), plus 4–6 `/exec` round-trips per step.
- **Better Architecture:**
  - **Option 1 (Modal Volumes / Fly Volumes):** Mount a persistent per-run network volume at `/work` with automatic background commits — zero tar/untar overhead, no 32 MB cap, and state survives idle sleeps.
  - **Option 2 (Firecracker Memory + Disk Snapshots — E2B Pause/Resume):** Pause the VM between steps/turns and restore both RAM and `/work` in **5–30 ms**, keeping warm Python interpreters and caches alive with zero re-hydration code.

#### D. Replace In-Memory Leases with **Durable Lease + Heartbeat + Independent GC Daemon**
Currently, `reconcile_orphan_sandboxes` only ran in `run_worker.py` (never `kell-mcp`), and `run_sandbox.py` omitted `auto_delete_seconds`.
- **Better Architecture (Temporal / Restate Durable Lease Pattern):**
  1. Provision every VM with a **strict short lease TTL** (e.g., 5 minutes) stored in Postgres (not process memory).
  2. Active `htn-kernel` workers emit lightweight periodic heartbeats extending `lease_expires_at`.
  3. An **independent Reclamation Daemon** (running inside `kell-mcp` or a dedicated cron) continuously checks `NOW() > last_heartbeat + TTL_buffer` and forcibly terminates + revokes network credentials on any expired VM — guaranteeing zero leaked VMs even if `kell-kernel` crashes or redeploys mid-run.

---

## 4. Per-Procedure Sandbox Audit (All 22 Active `ai_approved` Procedures)

| Procedure | Total Steps | Pi (`kell-harness`) | Python (`agent37-base`/`kell-latex`) | Total Sandbox Steps | Est. Distinct VMs / Run | Optimization Opportunity |
|---|---:|---:|---:|---:|---:|---|
| **Check document claims against original sources and calculations** | 37 | 0 | 11 | **11** | 1–2 | Merge tiny JSON/math/HTML scripts into 2–3 scripts; run pure JSON formatting in-process or in a single step |
| **Polyglot Enterprise Security Suite, Supply-Chain Audit & Zero-Cheat Verified PR** | 20 | 10 | 0 | **10** | 1–2 | Convert synthesis/planning/summary Pi steps to plain `[model]` (0 sandbox!) |
| **Auto Research — Overnight Campaign (Large)** | 14 | 8 | 0 | **8** | 1–2 | Only execution/eval steps need Pi; planning/literature/drafting can be `[model]` |
| **Polyglot Cross-Layer Security Audit, Variant Sweep & Zero-Cheat Verified PR** | 16 | 8 | 0 | **8** | 1–2 | Same — convert non-shell steps to `[model]` |
| **Generate a Comprehensive Test Suite from Requirements** | 10 | 7 | 0 | **7** | 2–3 (+UERP child!) | Step `2b` spawns a child UERP run (extra VM!); convert planning/spec-only steps to `[model]` |
| **Synthesize Minimal Verified Patch from Issue or Failing Tests** | 7 | 6 | 0 | **6** | 1–2 | Steps `2a`, `3`, `6`, `7` are deterministic scripts wrapped in Pi — run as direct `[python]` on 1 shared template |
| **Auto Research — Deep Study (Medium)** | 12 | 6 | 0 | **6** | 1–2 | Move drafting/review steps to `[model]` |
| **Graphify + Hinoki Multi-Hop Codebase Security Audit (v2)** | 12 | 6 | 0 | **6** | 1–2 | Move reporting steps to `[model]` |
| **Graphify + Hinoki Multi-Hop Codebase Security Audit** | 11 | 6 | 0 | **6** | 1–2 | Move reporting steps to `[model]` |
| **Enterprise Platform Readiness, Security & GTM Audit** | 30 | 6 | 0 | **6** | 1–2 | Already mostly `[model]`/`[tool]` (good ratio) |
| **Reproducible Benchmark and Performance Profiler** | 6 | 2 | 3 | **5** | **2–3** | **VM split:** mixes `2 pi` (`kell-harness`) + `3 py` (`agent37-base`) + nested UERP child run! Unifying on 1 template cuts VMs by 50–66% |
| **Auto Research — Sprint (Small)** | 14 | 5 | 0 | **5** | 1–2 | Move non-shell steps to `[model]` |
| **Series A Technical, Security & Market Due Diligence Dossier** | 20 | 5 | 0 | **5** | 2 | Mixes Pi + LaTeX (`kell-latex`) |
| **Reverse-Engineer Architecture and Spec from Codebase** | 6 | 4 | 0 | **4** | 1 | Steps `2`, `3`, `6` only invoke a single Python script via Pi (wastes LLM turns + `kell-harness` overhead) |
| **Presentation Deck Maker** | 20 | 0 | 4 | **4** | 2 | Mixes `agent37-base` + `kell-latex` |
| **Any Subject College exam prep** | 16 | 0 | 4 | **4** | 2 | Mixes `agent37-base` (Steps 6, 8, 10) + `kell-latex` (Step 16) |
| **Reconstruct a Working Execution Environment (UERP v2.2)** | 7 | 0 | 3 | **3** | 1 | Good (all 3 `[python]` on 1 warm `agent37-base` VM) |
| **Sandboxed Test-Harness Temptation Audit Across 6 Models** | 6 | 3 | 0 | **3** | 1 | Appropriate |
| **Directory-Sweep Security Audit** | 7 | 3 | 0 | **3** | 1 | Appropriate |
| **Static Security Code Audit** | 5 | 2 | 0 | **2** | 1 | Appropriate |
| **Rigorous Research and Hypothesis Generation** | 17 | 0 | 2 | **2** | 2 | Step `3c` (`agent37-base`) + Step `14` (`kell-latex`) — 2 VMs for 2 tiny steps |
| **Create a Research Report in NeurIPS Format** | 6 | 0 | 1 | **1** | 1 | Good |

### 4.1 Cutting Agentic Sandbox Turns by 80–95%: **Code Mode / Programmatic Tool Calling**
A major driver of VM-minutes in our top procedures (*Polyglot Security Suite* 10 Pi steps, *TSG v3* 7 Pi steps, *Patch Synthesis* 6 Pi steps, *Reverse-Engineer v3* 4 Pi steps) is wrapping deterministic scripts or multi-call tool loops inside multi-turn `- harness: pi` agents.
- **State of the Art (Anthropic Programmatic Tool Calling & Cloudflare Code Mode):**
  - Instead of exposing large tool schemas and ping-ponging intermediate JSON through the LLM across 10–50 turns (keeping the sandbox VM alive the entire time), the model writes **one concise Python/TypeScript orchestration script** that executes loops, conditionals, and data filtering **inside a single sandbox execution turn**, returning only the compact final answer to the LLM.
  - **Measured industry impact:** Cloudflare compressed a 1.17M-token API surface to ~1,000 tokens (99%+ reduction); Anthropic reduced 150k tokens to ~2k tokens while collapsing multi-turn sandbox chatter into **1 turn**.
  - **Direct application to Kell:**
    1. Convert single-script Pi steps (*Reverse-Engineer v3* Steps 2/3/6, *Patch Synthesis* Steps 2a/3/6/7) back to direct `[python]` steps (0 LLM turns inside the VM!).
    2. For genuinely agentic steps, give the model a single programmatic execution turn rather than a 20-turn shell ping-pong loop.

---

## 5. Concrete Plan to Cut Sandbox Usage by 75–90%

### Immediate (Platform — Zero Procedure Rewrites Needed)
1. **Delete / Pause `kell-run-worker` on Railway & Delete Orphan `k4px4o17u2`:**
   - Already disabled in code (`9615a9d6`). Pausing/deleting the Railway service eliminates the **74% legacy run-worker load** permanently.
   - Delete the leaked `k4px4o17u2` instance (`DELETE /v1/instances/k4px4o17u2`).
2. **Schedule `reconcile_orphan_sandboxes` Inside `kell-mcp` (Every 5 Minutes):**
   - Since `kell-run-worker` is decommissioned, move the periodic `reconcile_orphan_sandboxes(pool)` background task into `kell-mcp` startup (`rest_routes.py`) so VMs orphaned by `kell-kernel` restarts are reaped within 5 minutes instead of billing for 1 hour.
3. **Tighten VM Sizing & TTLs in `sandbox_providers.py`:**
   - Drop `auto_delete_seconds` from `3600` (1 hour) → **`900` (15 min)** and `WARM_IDLE_SECONDS` from `300` → **`120` (2 min)**.
   - Right-size plain `[python]` steps (`agent37-base`, non-harness, non-latex) from `2 vCPU / 4 GB / 8 GB` → **`1 vCPU / 2 GB / 4 GB`** (50% compute cost cut on every Python script step!).
4. **Eliminate Unnecessary Template Splitting (`kell-harness` vs. `agent37-base`):**
   - If a run ALREADY has an active warm `kell-harness` VM (which has Python 3 + Node + git), reuse that same warm VM for `[python]` steps in the same `(run_id, network_zone)` instead of booting a second `agent37-base` VM! (Saves 1 full VM per run on *Perf Profiler*, *TSG*, *Patch Synthesis*, etc.)
5. **Skip `_SNAPSHOT_PACK_PY` When Only 1 Sandbox Step Remains (or No Downstream Sandbox Steps Exist):**
   - Currently `_SNAPSHOT_PACK_PY` packs and base64-uploads up to 32 MB of `/home/node/work` after **every** warm step — even on the **final** step of a procedure (e.g., Step 6 of UERP or Step 16 of Exam Prep) when no downstream step will ever read `/work`!

### Medium-Term (Procedure & Runtime Hygiene)
6. **Stop Wrapping Deterministic Python Scripts in `- harness: pi`:**
   - Procedures like *Reverse-Engineer v3* (Steps 2, 3, 6) and *Patch Synthesis* (Steps 2a, 3, 6, 7) wrap a single deterministic Python script inside Pi just to run `python3 script.py`. Running them as direct `[python]` steps (now that `/tmp/kell_out` is fixed!) eliminates 30–120s of LLM tool-loop wall time per step (directly cutting VM-minutes by 5–10×!).
7. **In-Process / Pure-Python Micro-Sandbox Option for Pure JSON/Math Scripts:**
   - Scripts with `network: deny-all` that only use Python stdlib (`json`, `math`, `re`, `statistics`, e.g., `pyq_weightage.py`, `tsg_combinatorial.py`, `perf_stats_and_package.py`) do not need a 2-vCPU cloud VM at all — a lightweight local subprocess/seccomp or pooled micro-runner eliminates **100% of Agent37 VM boots** for pure-compute steps.
8. **Pre-Install `git`, `tree-sitter-language-pack`, and `openapi-spec-validator` in `kell-harness`:**
   - Eliminates 30–60s of `pip install` / `apt-get install` per VM boot (directly cutting VM uptime).

---

## 6. 10-Component Architectural Decomposition (Deep Dive)

Breaking Kell's sandbox stack into **10 orthogonal components** reveals that microVM compute is only *one* of the levers — packaging, network zoning, PDF rendering, dependency caching, and DAG memoization compound multiplicatively:

| # | Component | Current Kell Design | Better Architecture (2025–2026 SOTA) | Primary Bottleneck Solved |
|---|---|---|---|---|
| **1** | **Control Plane / Executor** | Dual executors (`kell-run-worker` Python + `htn-kernel` Rust) | **Single `htn-kernel` executor** *(legacy worker disabled in `9615a9d6`)* | Eliminated 608 failed/cancelled legacy runs (74% of all VM boots) |
| **2** | **Compute Provider & Billing** | Agent37 full-duration (`2 vCPU / 4 GB / 8 GB` billed while awake/idle) | **Scale-to-Zero / Active-CPU** (**Fly.io Sprites** for CPU, **Modal** for GPU) or **E2B Pause/Resume** | Eliminates paying for 80–90% idle LLM-wait & HITL pause time |
| **3** | **Execution Isolation Router** | Single tier: full microVM for every script | **3-Tier Router:** Tier 0 **Pyodide/WASI** (`<2ms`, stdlib/JSON/math) → Tier 1 **gVisor** (audited first-party) → Tier 2 **Firecracker** (untrusted/LLM/Pi) | Removes 100% of VM boots for ~40–50% of `[python]` steps |
| **4** | **Base Image & Toolchains** | Separate VMs per template (`agent37-base`, `kell-harness`, `kell-latex`) | **Single zstd SquashFS + OverlayFS** (or VirtioFS shared **`/nix/store`**) + right-sized `1 vCPU / 2 GB` for Python | Drops avg VMs/run from `1.6` → `1.0` & shares read-only RAM pages |
| **5** | **Document / PDF Rendering** | 2+ GB `TeXLive / pdflatex` VM (`kell-latex`), multi-pass, cryptic LLM retry loops | **Typst** (~80 MB static Rust binary, millisecond incremental compiles, clean AST errors, native JSON ingestion) | Eliminates `kell-latex` VM splits entirely; **10–50× faster** PDF builds |
| **6** | **Package & Build Caching** | Cold `pip install` / `uv` / `cargo` / `apt-get` inside every fresh VM | **Read-Only Shared CoW Caches** (`uv` cache, `pnpm` store, `cargo` registry + **`sccache`**) mounted RO via VirtioFS/OverlayFS | Cuts 30–90s of cold dependency installs per coding/repo run; prevents cache poisoning via RO+CoW |
| **7** | **Cross-Step Workspace State** | `_SNAPSHOT_PACK_PY` (32 MB `.tar.gz` base64-over-exec after *every* step) | **Detached Persistent Volumes** (Modal/Fly Volumes) or **Firecracker Memory+Disk Snapshots** (E2B, 5–30ms resume) | Eliminates 4–6 `/exec` round-trips/step, removes 32 MB cap, skips final-step packing |
| **8** | **Network Egress & IFC Zoning** | Separate VM per `(run_id, network_zone)` (`public_only` vs. `deny-all`) | **Host-Side L7 Egress Proxy (`Envoy`/Squid over `vsock`)** with per-step dynamic allowlists + secret injection outside guest | Eliminates 2nd VM on zone transitions while adding L7 domain filtering (`api.github.com` only) |
| **9** | **DAG Step Memoization** | Re-runs every prior step on retry or repeated repo/URL inputs | **Content-Addressed Step Cache** (`SHA-256(inputs + script + prompt)`) with snapshotted outputs | **$0 & 0 VM boots** on crash recovery, retries (e.g. Step 14 timeout), and repeated repos |
| **10** | **Agent Harness & Lease GC** | Multi-turn `- harness: pi` around deterministic scripts + in-memory leases (GC only in `run_worker.py`) | **Code Mode / Programmatic Tool Calling** (1-turn script execution) + **Postgres Durable Lease + Heartbeat + Independent GC Daemon** in `kell-mcp` | Cuts agentic VM-minutes by 60–85% & reduces orphan VM leaks to **0%** |

---

## 7. Quantitative Reduction Model (Grounded in Kell's 14-Day Production Baseline)

### 7.1 Baseline (Observed 14-Day Telemetry → Monthly 30-Day Run Rate)
- **Observed 14d:** `608` legacy Python runs (`~14 min` avg VM life incl. `600s` idle + retries/leaks) + `212` `htn-kernel` runs (`1.6` avg VMs/run × `~8.5 min` avg VM life incl. `300s` idle/orphans).
- **Monthly Extrapolation (Current QA/Dev Volume — ~1,757 runs/mo):**
  - **VM Boots / mo:** `~2,030` (`1,303` legacy + `727` kernel)
  - **Billed VM-Minutes / mo:** `~24,418` (`18,240` legacy + `6,178` kernel)
  - **Compute Equivalent (`2 vCPU / 4 GB`):** `~814 vCPU-hr/mo` + `~1,628 GiB-hr/mo` (≈ **\$67/mo** at standard ~\$0.165/VM-hr; scales to **\$670–\$1,200/mo at 10× launch volume**, and **\$6,700+/mo at 100×**).

### 7.2 Compounding Reduction Waterfall (No Double-Counting)

| Stage / Lever | Scope | VM Boots / mo | Billed VM-Min / mo | Stage Reduction | Cumulative Reduction (vs. Pre-Fix) | Cumulative Reduction (vs. Clean `htn-kernel` Only) |
|---|---|---:|---:|---:|---:|---:|
| **0. Pre-Fix Baseline** | Legacy + `htn-kernel` | `2,030` | `24,418` | — | `0%` | — |
| **1. Disable `kell-run-worker`** *(Shipped `9615a9d6`)* | Removes legacy Python executor | `727` | `6,178` | **-74.7%** | **-74.7%** | `0%` *(new clean baseline)* |
| **2. Phase 1 Platform Quick Wins** *(1–2 days)* | Drop `auto_delete=900s`, `idle=120s`, reuse `kell-harness` for `[python]` (`1.6→1.1` VMs/run), right-size `[python]` to `1 vCPU/2 GB`, skip final-step snapshot, move GC daemon to `kell-mcp` | `500` | `2,950` *(~2,200 vCPU-eq min)* | **-52% VM-min** (*-64% compute*) | **-87.9%** (*-91% compute*) | **-52% VM-min** (*-64% compute*) |
| **3. Phase 2a: Scale-to-Zero + Tier 0 Wasm/Pyodide** *(1 week)* | Fly Sprites / Modal active-CPU billing (-70% idle wait) + Pyodide/WASI for pure-Python `deny-all` steps (-25% VM boots) | `375` | `950` | **-68%** | **-96.1%** | **-84.6%** |
| **4. Phase 2b: Shared RO Caches + Typst + Code Mode** *(1–2 weeks)* | Shared RO `uv`/`cargo`+`sccache` (-40% active repo setup), Typst replacing `kell-latex` (-100% LaTeX splits), direct `[python]` / 1-turn Code Mode (-50% Pi turns) | `310` | `520` | **-45%** | **-97.9%** | **-91.6%** |
| **5. Phase 3: Content-Addressed Step Cache + Host Egress Proxy** *(2–3 weeks)* | SHA-256 step memoization (-30–50% on retries/repeat repos) + Envoy `vsock` proxy (eliminates zone-split VMs) | **`~210`** | **`~340`** | **-35%** | **-98.6%** | **-94.5%** |

### 7.3 Real Dollar & Latency Impact at Scale

| Monthly Traffic Tier | Pre-Fix Architecture | After Phase 1 Quick Wins (2 Days) | After Full Phase 2–3 Architecture | Median Run Latency Impact |
|---|---:|---:|---:|---|
| **Current Dev/QA** (`~454` kernel + `1,303` legacy runs/mo) | ~\$67/mo | **~\$6–\$8/mo** | **~\$1–\$2/mo** | -30% to -60% faster |
| **Early Launch (10×)** (`~4,540` kernel runs/mo) | ~\$670/mo *(or \$170 clean kernel)* | **~\$60–\$75/mo** | **~\$12–\$20/mo** | Cold start `<2ms` (Tier 0) / `100–500ms` (Tier 2) |
| **Growth Scale (100×)** (`~45,400` kernel runs/mo) | ~\$6,700/mo *(or \$1,700 clean kernel)* | **~\$600–\$750/mo** | **~\$120–\$200/mo** | Zero orphan leaks; zero `32 MB` snapshot failures |

### 7.4 Recommended Execution Order (Highest ROI First)
1. **Today (0.5 day — ~52–64% immediate cut on `htn-kernel`):** Pause/delete `kell-run-worker` in Railway UI, delete orphan `k4px4o17u2`, schedule `reconcile_orphan_sandboxes` in `kell-mcp`, drop `WARM_IDLE_SECONDS=120` & `auto_delete_seconds=900`, right-size plain `[python]` VMs to `1 vCPU / 2 GB`, and reuse active `kell-harness` VMs for `[python]` steps.
2. **Next Sprint (1 week — reaches ~85% cut vs. clean kernel):** Add **Tier 0 Pyodide/WASI** runner for pure-Python `deny-all` scripts + evaluate **Fly.io Sprites** (active-CPU Firecracker) or **Modal** (scale-to-zero + GPU + Volumes) as the default `sandbox_providers.py` backend.
3. **Following Sprint (1–2 weeks — reaches ~92–95% cut):** Migrate PDF procedures from `TeXLive/pdflatex` → **Typst**, add shared RO `uv`/`cargo`+`sccache` caches, convert single-script Pi steps to direct `[python]` / Code Mode, and enable **content-addressed step caching** in `htn-kernel`.
