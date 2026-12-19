# Slice 37 Spec — Five-POV Systems Architecture Review & Production Hardening

> **Status: RESEARCHED & SCOPED (Awaiting Approval — Not Yet Implemented)**
> **Companion docs:** [`docs/blinkit/pricingsystem.md`](./pricingsystem.md) · [`docs/blinkit/slice27observabilityspec.md`](./slice27observabilityspec.md) · [`docs/blinkit/slice28_release_and_operations.md`](./slice28_release_and_operations.md) · [`docs/blinkit/slice36spec.md`](./slice36spec.md)

---

## 1. POV 1 — Context, Workloads, NFRs & Team Constraints (Before Code)

Before grading any implementation choice, establish what **Kell** is actually optimizing for today:

### 1.1 Organizational & Operational Constraints
- **Team size:** 2-person founder duo (IISc + IIT Bombay) shipping product, kernel, billing, and infra simultaneously.
- **Architectural imperative:** Every extra moving part (Redis, Kafka, Kubernetes, standalone microservice) carries an ongoing on-call tax that a 2-person team cannot afford. The right architecture is a **boring, well-isolated modular monolith (`kell-mcp`) + 1 Rust execution kernel (`kell-kernel`) + Postgres (Neon) + Vercel**, with **zero split-brain** and **zero silent failure modes**.
- **Current Topology Reality Check:**
  - **Vercel (`routing_kell_frontend`)**: Next.js SSR/Edge + SPA (`/chat`, `/way/[id]`, `/studio`, `/task`, `/pricing`).
  - **Railway `kell-mcp` (`railway.mcp.json`)**: `2 replicas × 2 uvicorn workers = 4 processes`. Serves `/mcp`, `/v1/*` REST API (`user_app`), and `/internal/*` (`internal_app`). *(Note: `backend/app/main.py` / `Dockerfile.api` is not deployed in production.)*
  - **Railway `kell-kernel` (`railway.kernel.json`)**: `1 replica` Rust `htn-server` (`HTN_WORKERS=4`, `HTN_LEASE_MS=15000`). Sole active Way execution engine; uses Neon Postgres (`HTN_ROOMS_URL`) for `way_runs` + local `/data/htn.sqlite` for registry/knowledge/problem bank.
  - **Railway `kell-run-worker` (`railway.run-worker.json`)**: `1 replica`. Legacy Python executor is decommissioned (`claim()` returns `None` by default); its **only** live production job is a 300s Agent37 orphan-VM reaper.
  - **External Dependencies:** Neon Postgres (`-pooler` PgBouncer transaction mode), Supabase Auth (JWKS), Razorpay / RazorpayX, DeepInfra, Agent37 sandboxes, S3/R2 object storage.

### 1.2 Primary Workload Profile
| Workload Class | Pattern | Characteristics |
| :--- | :--- | :--- |
| **Discovery & Catalog** (`/`, `/task`, `/way/[id]`, `/v1/models/catalog`) | Read-heavy, bursty | Public, cacheable (`public_feed_cards` CQRS table + Vercel Edge). Target p95 `< 150ms`. |
| **Room Open & Live Run Watching** (`/chat?room=...`, SSE, WS) | Read-heavy + long-lived streams | High fan-out on room open; spiky during active multi-step runs. Target p95 `< 300ms` initial load, `< 500ms` event propagation. |
| **Way Execution & Blackboard Commits** (`kell-kernel` → DeepInfra/Tools/Agent37) | Async, long-running (10s–30m), write-amplified | Encrypted `workspace_html` + `current_revision` + `room_spans` + `way_run_blobs` per step. Strongly consistent per-run via `lease_epoch` fencing. |
| **Billing, Purchases & Creator Ledger** (Razorpay webhooks, `room_settlements`, `creator_earnings`) | Low-QPS, strict financial integrity | Strong consistency, idempotency, double-entry ledger, TDS/GST auditability. Zero duplicate charges or lost payouts. |

### 1.3 Target NFRs & Compliance Rules
- **Availability SLO:** `99.5%` on public discovery & checkout; `99.0%` on run start & completion (excluding upstream model/sandbox outages).
- **Consistency:** Strong consistency for billing, purchases, `way_runs` leases/revisions, and CAitL `expected_revision` CAS; eventual consistency (`≤ 30s`) acceptable for public feed search projections and catalog telemetry.
- **Security & Compliance:** Zero raw API keys inside sandboxes (`krt1.*` gateway-only tokens), XChaCha20-Poly1305 per-run encryption (`dek1:`/`ke2:`), strict SSRF/DNS-pinning on creator endpoints, no `allow-same-origin` in `HtmlViewer`, Indian GST/TDS (194-O) compliance.

---

## 2. POV 2 — End-to-End Critical Path Traces

### 2.1 Critical Path A: Paid Way Checkout → Room Start → Execution → Artifact View

```mermaid
flowchart LR
  B["Browser (WayPage / WayRunPanel)"] -->|JWT REST| M["kell-mcp (4 procs)"]
  M -->|Payment Link| RZP["Razorpay"]
  RZP -->|HMAC Webhook| M
  M -->|SQL| PG["Neon Postgres"]
  M -->|HTTP POST /api/rooms| K["kell-kernel (1 proc)"]
  K -->|FOR UPDATE SKIP LOCKED| PG
  K -->|HTTP /internal/*| M
  M -->|krt1.* Sandbox| A37["Agent37 / DeepInfra / MCP"]
  K -->|SSE /rooms/id/events| M
  M -->|SSE + 7 REST/WS calls| B
```

- **Hop-by-hop bottlenecks & bugs found:**
  1. **Start-Before-Blob-Upload Race (`backend/app/services/room_runs.py:1650-1689`):** `room_runs.start()` calls `POST {HTN_KERNEL_URL}/api/rooms` (which immediately inserts `QUEUED` and wakes `room_worker`), and *only afterward* runs `UPDATE way_runs SET plan, step_inputs` and loops sequentially over `POST /api/rooms/{raw}/blobs` for every uploaded file/PDF page. A fast Step 1 can claim the run before its blobs or `step_inputs` finish landing.
  2. **Heavy Synchronous Work Inside `POST /run/start` (`room_runs.py:656-1635`):** Before returning, one HTTP request runs 1+N recursive `inputs_needed` DB queries, synchronous PDF-to-PNG rasterization, and optional live `fetch_github_repo` HTTP fetches.
  3. **7-Way Sync Fan-Out on Room Open (`WayRunPanel.tsx:1458-2220`):** Opening a room triggers 7 concurrent connections (`/run`, `/canvas/document`, `/steps/cost`, `/goals/runs/{id}`, `/open`, `/children` + WS `/run/ws`, SSE `/events`), and non-surface SSE events re-trigger 3 REST calls.

### 2.2 Critical Path B: Creator Studio Authoring → Submission → AI Review → Discovery
- **Studio AI Assistant (`studio_assistant.py:185-409`):** Runs up to **2 sequential DeepInfra calls (60s timeout each) + 2 kernel preflight calls (15s each)** synchronously in one HTTP request using unpooled `httpx.AsyncClient`s, while its 3 Postgres `rate_windows` checks **silently fail on every request** (see POV 3.2).
- **Submission & AI Review (`submissions/api.py:20, 55-97`):** `POST /v1/goals/submissions` **blocks the HTTP request up to `90.0s`** (`REVIEW_WAIT`) waiting for deterministic URL reachability checks (`4 redirects × 10s` per locator) + MCP probing + DeepInfra AI review.

### 2.3 Critical Path C: Chat Room & CAitL SSE Handoff
- **Per-Frame Amplification Bug (`room_agent_handoff.py:397-410`):** Inside `GET /v1/rooms/{id}/agent-wait` (SSE), **every single `data:` line** from `kell-kernel` (including every streamed token!) calls `await get_pending_question(pool, room_id, owner_id)` → **1 Postgres membership query + 1 full `GET /api/rooms/{run_id}` kernel HTTP call + XChaCha20 workspace decrypt per SSE frame**.
- **PgBouncer + `LISTEN` Drop (`room_routes.py:372-579`):** `RoomHub` opens 1 `LISTEN room_events` connection per worker (4 total), which Neon's transaction pooler silently drops, falling back to 60s safety polls.

---

## 3. POV 3 — Data Layer, State Ownership, Indexing & Caching

### 3.1 Dual-Writer & Schema Ownership Hazards
| Table | Writers | Concrete Risk |
| :--- | :--- | :--- |
| **`way_runs`** | `kell-kernel` (`pg_rooms.rs`) **AND** `kell-mcp` (`room_runs.py:1662-1676`) | Race between kernel claiming a newly queued run and `kell-mcp` back-patching `plan`/`step_inputs`/`room_id`. Kernel also executes inline `ALTER TABLE way_runs` on boot (`pg_rooms.rs:61-68`) outside `schema_migrations`. |
| **`human_jobs`** | `kell-kernel` (`pg_rooms.rs:452`) **AND** `kell-mcp` (`human_jobs.py` + `room_canvas.py:136`) | Reconciled both on-read (`sync_run` on every canvas GET) and by 4 duplicate `maintenance_loop` workers. |
| **`problem_bank`** | `kell-kernel` (`pg_bank.rs`) **AND** `kell-mcp` | Shared mutations without a single owning service. |
| **SQLite `/data/htn.sqlite`** | `kell-kernel` (`db.rs`) | Registry, knowledge base, and legacy tables live on local container disk — **hard blocker to scaling `kell-kernel` > 1 replica**. |

### 3.2 Concrete Query, Schema & N+1 Defects
1. **Broken `rate_windows` Schema in `studio_assistant.py:134-160`:** Migration `263` defines `(key, window_start, hits)`, but `studio_assistant.py` queries `(key, bucket, count)`. Every call throws `UndefinedColumnError`, silently falls back to `_MEM_WINDOWS`, wastes 3 DB round-trips, and makes quotas **4× looser** across 4 workers.
2. **N+1 BFS + N+1 Kernel HTTP Loop (`room_canvas.py:540-668`, `room_run_ws.py:93-120`):** `_fetch_descendant_children()` issues 1 SQL query per BFS node instead of a single `WITH RECURSIVE`, followed by N parallel `GET /api/rooms/{rkey}` kernel HTTP calls — executed repeatedly by `_room_watcher` per open WebSocket.
3. **Index-Breaking `::text` Casts on UUID PKs:**
   - `room_canvas.py:592`: `way_runs WHERE id::text = $1`
   - `room_canvas.py:621`: `step_refutations WHERE run_id IN ($1,$2) OR room_id::text = $2`
   - `internal_blobs.py:72-73`: `rooms WHERE id::text = $1 OR way_run_id = $1` (no index on `rooms(way_run_id)`)
   - `room_runs.py:73`: `goal_submissions WHERE g.id::text = $1`
4. **Unbounded Queries:** `room_runs.py:98-99` (`SELECT title FROM rooms WHERE owner_sub = $1` with no `LIMIT`); `room_runs.py:378-428` recursive sequential `inputs_needed` queries; `public_catalog.py:157-200` unindexed `LIKE '%...%'` + `word_similarity` fallback.

### 3.3 Multi-Worker Split-Brain (4 Uvicorn Workers in `kell-mcp`)
Because `railway.mcp.json` runs `2 replicas × 2 workers = 4 processes`, all per-process state is fractured:
- **`_AGENT_PRESENCE` & `_IDEMPOTENCY_CACHE` (`room_agent_handoff.py:43-45`):** Presence flaps across workers; `Idempotency-Key` retries hitting another worker miss deduplication; `_IDEMPOTENCY_CACHE` has no max-size bound (memory leak under high-cardinality keys).
- **WebSocket Hub (`room_run_ws.py:48-63`):** Users/agents connected to different workers never see each other's presence or `agent_message` frames.
- **Shred Cache Leak (`room_canvas.py:85, 1082`):** `POST /shred` only calls `_cache_evict()` on the local worker; the other 3 workers retain shredded documents in `_CANVAS_CACHE` until LRU eviction!
- **Duplicate Background Loops (`server.py:170-217`, `review.py:1116-1128`):** 7 background loops spawn in **all 4 workers** (28 loops). `review_pending()` has no `FOR UPDATE SKIP LOCKED` or advisory lock — all 4 workers concurrently review the same submission and issue duplicate DeepInfra calls.
- **In-Memory Rate Limiters (`billing_routes.py:50-52`, `procedure_billing_routes.py:21,43`):** 4× looser than configured and reset on deploy.

---

## 4. POV 4 — Failure Modes, Resilience, Blast Radius & Backpressure

### 4.1 Single Points of Failure & Pool Exhaustion
1. **Rust SQLx Pools Incompatible with PgBouncer `-pooler` (`pg_rooms.rs:50-58`, `repo.rs:50-54`, `pg_bank.rs:29-33`):** None of the three Rust Postgres pools call `.statement_cache_capacity(0)` (unlike Python's `session.py:77-112`), and `PgStore` (`repo.rs`) has **no `acquire_timeout` and no `statement_timeout`**.
2. **DB Connection Held Across 30s External HTTP Calls (`creator_earnings.py:711-726`):** `sweep()` acquires a DB connection, takes a **session-level** `pg_try_advisory_lock(2350001)` (unsafe under PgBouncer transaction pooling!), and holds that DB connection open across sequential 30s RazorpayX HTTP calls in `settle()` and `pay()`.
3. **Aggregate Connection Pressure & 300s Command Timeout (`session.py:33`):** `DB_COMMAND_TIMEOUT_SECONDS=300s` allows a single stalled query to pin a pool slot for 5 minutes; total pool ceiling across services is `80+` connections against a single Neon primary.
4. **Unpooled Per-Call `httpx.AsyncClient`:** `harness_proxy.py:187`, `tool_routing/providers.py:56,101`, `creator_earnings.py:539`, and `studio_assistant.py:240,280` construct fresh clients per request instead of reusing a bounded pooled client like `room_canvas.py:57-64`.
5. **External SPOFs:** `ToolEmbedder` (`tool_routing/providers.py:22-74`) has no fallback if DeepInfra is down; `agent37` is the sole live sandbox host with specialized templates (`sandbox_providers.py:102-109`).

### 4.2 Retries, Jitter, Idempotency & Backpressure
- **Zero Jitter Retry Storms:** `htn-runtime-native/src/adapters/http.rs:197-232` (`1500 * (attempt+1)` ms, retries all `POST`s unconditionally) and `tool_routing/providers.py:60-74` (`2 * 2**attempt` s) have **zero jitter**.
- **Missing Order Idempotency:** `POST /v1/billing/orders` (`billing_routes.py:140-216`) accepts no client `Idempotency-Key` — double-clicks mint duplicate Razorpay orders. `room_runs.prepare()` (`room_runs.py:64-120`) has a non-transactional TOCTOU race that can create duplicate rooms for the same Way.
- **Shutdown Grace vs Step Duration Mismatch:** `HTN_SHUTDOWN_GRACE_MS` defaults to `10s` (`main.rs:148`), while model steps take up to `240s` (`http.rs:30`) — every `kell-kernel` deploy SIGKILLs in-flight LLM steps and forces re-execution after lease expiry.
- **No DLQ / Replay & Unbounded Queue:** `room_worker.rs:215-226` quarantines poison pills as `FAILED` with `POISON_PILL:` (good), but there is **no DLQ table, no operator replay endpoint, and no enqueue backpressure** on `POST /api/rooms`.
- **Unscheduled Billing Reconciliation & Idle Worker:** `billing_reconcile.py` is manual-only (missed Razorpay webhooks sit uncredited), while `kell-run-worker` (`railway.run-worker.json`) runs a dedicated Railway container just to poll an idle loop and reap Agent37 VMs every 300s.

---

## 5. POV 5 — Operability, Deployability, Schema Evolution & Trust Boundaries

### 5.1 Observability & Alerting
- **Broken Inbound Request-ID Correlation:** `room_canvas.py:387-405` mints a fresh `X-Request-ID` per kernel hop instead of propagating an inbound request ID from the edge.
- **Broken Structured Logging:** `backend/app/main.py:37-40` interpolates `%(message)s` unescaped into a JSON template (quotes/newlines break JSON parsing); `htn-server` uses raw `println!`/`eprintln!` instead of `tracing-subscriber` JSON logs.
- **Unbatched Rust OTLP Export (`htn-server/src/telemetry.rs:159-186`):** Spawns a detached `tokio::spawn` HTTP POST per individual span with no batching or concurrency bound.
- **Zero Automated Core SLO Alerting:** `.github/workflows/ops-alerts.yml` only monitors ingestion/retrieval. `scripts/slo_audit.py` (24h completion rate, `sandbox_leases`, `workspace_tree` coverage, orphan Agent37 VMs) is a manual CLI script.

### 5.2 Deployability & Schema Evolution
- **Concurrent Boot Migration Race (`backend/scripts/migrate.py:136-181`):** Both `Dockerfile.mcp-server:77` and `Dockerfile.api:41` run `migrate.py` on container boot **without a `pg_advisory_lock`** across 2+ replicas!
- **CI Never Executes Migrations (`.github/workflows/kernel-and-backend.yml:99`):** Spins up `postgres:16` in CI and only runs `migrate.py --dry-run`.
- **No Expand-and-Contract Guards:** `migrate.py` wraps every file in a single transaction with no `lock_timeout`, blocking `CREATE INDEX CONCURRENTLY` and risking table-lock outages on hot tables (`way_runs`, `rooms`).
- **Split DDL Ownership:** `htn-server/src/pg_rooms.rs:61-98` runs `ALTER TABLE` / `CREATE TABLE` at boot and swallows errors (`let _ =`).

### 5.3 Security & Trust Boundaries
- **Zero-Downtime Secret Rotation Broken on `kell-kernel` (`htn-server/src/lib.rs:694-703`, `routes.rs:1895-1905`):** Python gateway supports comma-separated `current,previous` in `HTN_INTERNAL_TOKEN` and `HTN_SUBJECT_SIGNING_KEY`, but Rust `tokens_match()` compares literal strings — rotating either secret causes an immediate outage. `harness_proxy.py:35-41` also supports only a single secret and falls back to `HTN_INTERNAL_TOKEN` / `SECRET_BOX_KEY`.
- **SSRF DNS-Rebinding TOCTOU in `harness_proxy.py:171, 187-188`:** Calls `await url_guard.check_endpoint(url)` and discards the returned pinned IPs before calling `httpx.AsyncClient().post(url)` instead of using `SafePinnedBackend`.
- **Opt-In RLS Gaps:** `TenantScope` / `tenant_transaction()` is strong where used, but newer services (`room_runs.py`, `procedure_billing.py`, `creator_earnings.py`, `room_canvas.py`) bypass it with direct `pool.fetch*` calls.
- **Unverified Knowledge Bearer (`htn-server/src/routes.rs:2930-2956`):** Parses `htn_live_<tenant>_<nonce>` without cryptographic verification, relying solely on network perimeter.

---

## 6. Slice 37 Proposed Changes (Phased for a 2-Founder Team)

> **Non-Goals (Explicitly Rejected):** Do **not** add Redis, Kafka, Temporal, or Kubernetes. Every fix below uses **Postgres + existing Railway services** so operational complexity goes *down*, not up.

### Phase 1 — P0 Stop-the-Bleed Correctness & Security (Est. 1–2 Days)

| ID | Change | Exact Files | Why |
| :--- | :--- | :--- | :--- |
| **37.1** | **Fix `studio_assistant.py` `rate_windows` SQL** (`window_start`, `hits` instead of `bucket`, `count`) & cap/remove `_MEM_WINDOWS` | `backend/app/services/studio_assistant.py` | Stops 3 wasted failing DB queries/request and enforces real 5/day quota across all 4 workers. |
| **37.2** | **Fix CAitL SSE per-frame amplification:** filter SSE lines for `step_suspended` / `run_completed` / `step_failed` events before calling `get_pending_question()` | `backend/app/services/room_agent_handoff.py:397-410` | Eliminates 1 DB + 1 kernel decrypt call per streamed LLM token. |
| **37.3** | **Fix `room_runs.start()` start-before-blob race:** pass `plan`, `step_inputs`, and `initial_blobs` (or `defer_wake=true` + `/api/rooms/{id}/wake` after blob upload) | `backend/app/services/room_runs.py`, `htn-kernel/crates/htn-server/src/routes.rs` | Eliminates Step 1 racing ahead of input blob uploads & `way_runs` back-patch. |
| **37.4** | **Fix `harness_proxy.py` DNS-rebinding TOCTOU & unpooled client:** use `url_guard.SafePinnedBackend` on a shared pooled `httpx.AsyncClient` | `backend/app/api/harness_proxy.py` | Closes SSRF DNS-rebinding window and eliminates per-call TCP/TLS churn. |
| **37.5** | **Add `pg_advisory_lock` to `migrate.py` + run real migrations in CI** (replace `--dry-run` with real execution against `postgres:16` + `lock_timeout = '5s'`) | `backend/scripts/migrate.py`, `.github/workflows/kernel-and-backend.yml` | Prevents 2-replica startup DDL crashes and catches broken SQL before merge. |
| **37.6** | **Add `.statement_cache_capacity(0)` + timeouts to all 3 Rust SQLx pools** (`PgRooms`, `PgStore`, `PgBank`) | `htn-kernel/crates/htn-server/src/{pg_rooms,repo,pg_bank}.rs` | Prevents PgBouncer prepared-statement crashes and unbounded `PgStore` hangs. |
| **37.7** | **Support `current,previous` secret rotation in `htn-server` & `harness_proxy.py`** | `htn-kernel/crates/htn-server/src/{lib,routes}.rs`, `backend/app/api/harness_proxy.py` | Enables zero-downtime rotation of `HTN_INTERNAL_TOKEN`, `HTN_SUBJECT_SIGNING_KEY`, and `KELL_HARNESS_TOKEN_SECRET`. |

### Phase 2 — P1 Multi-Worker State, Pool Isolation & Resilience (Est. 3–5 Days)

| ID | Change | Exact Files | Why |
| :--- | :--- | :--- | :--- |
| **37.8** | **Consolidate background loops onto `kell-run-worker` (1 replica) & stop spawning 7 loops in `kell-mcp` web workers**; add scheduled `billing_reconcile` (15m) and `FOR UPDATE SKIP LOCKED` in `review_pending()` | `backend/app/mcp_server/server.py`, `backend/app/execution/run_worker.py`, `backend/app/submissions/review.py` | Turns idle `kell-run-worker` into the dedicated singleton scheduler (zero duplicate DeepInfra review calls, automatic missed-webhook recovery). |
| **37.9** | **Release DB connection before RazorpayX HTTP calls in `creator_earnings.sweep()`** (use short transactional lock/claim → HTTP call → short transactional update) | `backend/app/services/creator_earnings.py` | Eliminates DB pool exhaustion and PgBouncer session-advisory-lock hazards. |
| **37.10** | **Move CAitL presence & idempotency to Postgres** (`room_agent_presence` + `idempotency_keys` with TTL cleanup) & bump `current_revision` on `POST /shred` so `_CANVAS_CACHE` invalidates across all 4 workers | `backend/app/services/room_agent_handoff.py`, `backend/app/api/room_canvas.py`, `backend/db/294_slice37_shared_state_indexes.sql` | Fixes 4-worker presence flapping, cross-worker idempotency misses, unbounded memory cache, and post-shred stale reads. |
| **37.11** | **Fix N+1 & unindexed `::text` casts:** replace `_fetch_descendant_children` BFS with `WITH RECURSIVE`; fix `id::text` casts to `$1::uuid`; add `CREATE INDEX CONCURRENTLY idx_rooms_way_run_id ON rooms(way_run_id)` | `backend/app/api/room_canvas.py`, `backend/app/api/internal_blobs.py`, `backend/app/services/room_runs.py`, `backend/db/294_slice37_shared_state_indexes.sql` | Eliminates full-table scans on hot room/blob/child lookups. |
| **37.12** | **Add decorrelated jitter to retries + `Idempotency-Key` on `POST /v1/billing/orders` + raise `HTN_SHUTDOWN_GRACE_MS` to `60_000`** | `htn-kernel/crates/htn-runtime-native/src/adapters/http.rs`, `backend/app/tool_routing/providers.py`, `backend/app/mcp_server/billing_routes.py`, `railway.kernel.json` | Prevents retry storms, duplicate Razorpay orders, and mid-LLM SIGKILLs on deploy. |
| **37.13** | **Add `POISON_PILL` DLQ / operator replay endpoint** (`POST /api/admin/runs/{id}/replay`) and enqueue queue-depth cap (`HTN_MAX_QUEUED_RUNS`) | `htn-kernel/crates/htn-server/src/{room_worker,routes}.rs` | Gives operators 1-click recovery for poisoned runs and protects worker pool under burst. |

### Phase 3 — P2 Operability, SLO Alerting & Future Multi-Replica Kernel (Est. 1–2 Weeks)

| ID | Change | Exact Files | Why |
| :--- | :--- | :--- | :--- |
| **37.14** | **Automate Core SLO Alerts in GitHub Actions** (wire `scripts/slo_audit.py` via HTTP health/metrics token into `ops-alerts.yml` every 15m: completion rate `< 95%`, orphan Agent37 VMs `> 3`, stale `billing_orders`, kernel `/healthz`) | `.github/workflows/ops-alerts.yml`, `scripts/slo_audit.py` | Moves from manual CLI checks to automated user-impacting SLO alerts. |
| **37.15** | **Structured Logging + Inbound `X-Request-ID` + Batched Rust OTLP** (`python-json-logger`/proper JSON formatter in `main.py`, `tracing-subscriber` JSON in `htn-server`, batch channel in `telemetry.rs`) | `backend/app/main.py`, `backend/app/api/room_canvas.py`, `htn-kernel/crates/htn-server/src/{main,telemetry}.rs` | Makes cross-service debugging deterministic without spawning unbounded OTLP tasks. |
| **37.16** | **Eliminate local SQLite on `kell-kernel`** (migrate remaining `registry_*` / `knowledge_*` tables to Neon Postgres and remove boot-time `ALTER TABLE` DDL from `pg_rooms.rs`) | `htn-kernel/crates/htn-server/src/{db,pg_rooms,lib}.rs` | Unblocks future `kell-kernel` HA (`numReplicas >= 2`) and enforces single-source-of-truth migrations via `backend/db/`. |

---

## 7. Verification & Acceptance Criteria (When Implemented)
1. **Concurrency & Multi-Worker Tests:** 2-process `migrate.py` boot race test (0 errors); `studio_assistant` quota enforced across 2 simulated workers via `rate_windows`; `POST /shred` returns 410/empty from a second worker's `_CANVAS_CACHE`.
2. **Chaos & Resilience Tests:** `harness_proxy` DNS-rebinding test fails closed; `creator_earnings.sweep()` releases DB connection before mocked 2s RazorpayX call; `room_agent_handoff` SSE emits 100 token frames with `<= 1` `get_pending_question()` DB/kernel call; `htn-server` accepts both `current` and `previous` tokens during rotation.
3. **CI Gate:** `.github/workflows/kernel-and-backend.yml` runs real `migrate.py` (not `--dry-run`) against fresh `postgres:16` on every PR.
