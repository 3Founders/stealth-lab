# Slice 25 — Launch Volume, Multi-Tenant Concurrency, & Reliability Testing

> **Agents:** Read [`rules.md`](../../rules.md) before starting work and record spec status in [`progress.md`](../../progress.md).

## 1. Goal & Launch Scope

Kell is launching for real customer workloads where **volume** (dozens to hundreds of concurrent buyer runs across 10–30 step Ways — scaling later to 1,000-step procedures) is the primary source of production failures.

Single-run correctness is no longer enough. Under concurrent customer traffic, failures stem from:
1. **Noisy-neighbor starvation** in a global FIFO worker queue.
2. **Postgres write amplification & connection pool exhaustion** (`db_pool_max_size = 10`).
3. **Upstream provider quota walls** (GitHub 60 req/hr unauthenticated, Agent37 container concurrency, DeepInfra/OpenRouter/Exa `429`s).
4. **Lease expiry storms & silent resource leaks** (warm sandboxes, in-memory maps, SSE streams).
5. **Unverified tool/procedure contracts & runner/worker drift** slipping into deploys.

This spec breaks the solution into **7 discrete components**, compares how leading startups and companies solve each one, and proposes the concrete architecture + acceptance criteria for Kell.

*(Builds on Slice 24A–24F already deployed: durable `sandbox_leases` in `sandbox_providers.py`, `/out` → `workspace_tree`, `harness_proxy.py` per-provider rolling circuit breaker, `scripts/deploy_railway.py`, and `scripts/slo_audit.py`.)*

---

## 2. Component-by-Component Benchmark & Proposal

---

### Component 1 — Multi-Tenant Fair Queueing & Concurrency Admission (`htn-kernel` Room Pool)

#### Kell's Current Baseline & Bottleneck
- `htn-kernel/crates/htn-server/src/room_worker.rs:49-82` runs a global FIFO `claim_due()` loop (`lease_ms = 15_000`, `poll_ms = 50`, `max_transitions = 256`).
- **Failure under volume:** One tenant submitting 50 bulk runs fills every worker slot and starves every other paying customer (head-of-line blocking). There is no per-tenant active-room cap or priority lane for interactive/paid rooms vs. background sample runs.

#### How Comparable Startups Solve It
- **Inngest:** Native declarative per-tenant concurrency keys (`concurrency: [{ key: "event.data.tenantId", limit: 5 }]`) backed by **Virtual Tenant Partitioning** and Deficit Round-Robin (DRR) scheduling — excess runs for Tenant A park durably while Tenant B's runs execute immediately.
- **Trigger.dev:** Named concurrency-limited queues separating heavy/background jobs from latency-sensitive customer runs, with durable backpressure at ingestion.
- **Temporal:** Per-worker slot caps (`MaxConcurrentWorkflowTaskExecutionSize`) and partitioned Task Queues per workload class.

#### Proposal for Kell
1. **Fair-Share `claim_due()` (`pg_rooms.rs` & `db.rs`):**
   - Partition runnable rooms by `tenant_key` (or `owner_id`) and priority lane (`paid_customer > free_interactive > sample_pricing`).
   - Enforce a configurable per-tenant active-room cap (`HTN_MAX_ACTIVE_ROOMS_PER_TENANT`, default `5`, overrideable per tier) directly inside the `claim_due` SQL query (`WHERE (SELECT count(*) FROM way_runs a WHERE a.owner_id = w.owner_id AND a.lease_owner IS NOT NULL) < $tenant_cap`) combined with `ORDER BY priority DESC, last_tenant_claim_at ASC` (weighted fair queueing).
2. **Yield-on-Throttle Instead of Blocking Worker Slots:**
   - When a step hits upstream `429` / quota saturation, park the room with `next_wake_at_ms = now + jittered_backoff` and release the worker slot immediately (Inngest/Restate pattern) instead of sleeping inside the worker task.
3. **Adaptive Lease & Heartbeat Tuning:**
   - Raise default `lease_ms` from `15_000` to `45_000` (heartbeat every `15_000` ms) so GC/IO spikes under high volume don't cause false `LeaseLost` storms.

---

### Component 2 — Postgres CQRS Parity, Connection Isolation, & Write-Amplification Control

#### Kell's Current Baseline & Bottleneck
- `backend/app/config.py:152-153`: `db_pool_max_size = 10` per `kell-mcp` process.
- `htn-kernel/crates/htn-server/src/room_worker.rs:1365-1390`: Every step transition rewrites full `workspace_html` + `outputs_json` on `way_runs`; Slice 22 CQRS (`room_state` with `fillfactor=80`, `room_revisions`, `room_kernel_events`) is currently implemented on SQLite `Db` (`db.rs`), **not** on the `RoomStore` trait for Postgres (`pg_rooms.rs`).
- **Failure under volume:** 100 concurrent 20-step runs = ~2,000 large row rewrites/min → Postgres MVCC dead-tuple bloat + SSE/UI reads contending with worker writes on the same 10-connection pool.

#### How Comparable Startups Solve It
- **Temporal & Restate:** Separate append-only history/journal writes from hot mutable execution state, and isolate read/UI queries from worker write pools.
- **Neon / Supabase high-volume apps:** Route all app traffic through PgBouncer/Neon `-pooler` in transaction mode, split read vs. worker pools, and keep hot rows compact via Claim-Check pointers so HOT (Heap-Only Tuple) updates succeed without index churn.

#### Proposal for Kell
1. **Promote Slice 22 CQRS to `RoomStore` Trait (`pg_rooms.rs`):**
   - Implement `save_cqrs_state`, `load_cqrs_state`, `load_revision`, and `record_step_journal` on `PgRooms` targeting the already-migrated `room_state` (`fillfactor=80`), `room_revisions`, `room_kernel_events`, and `room_step_journal` tables (`277_slice22_cqrs_revisions_journal.sql`).
2. **Dedicated Pool Split (`kell-mcp`):**
   - Split `kell-mcp` DB access into an **API/SSE read pool** (bounded, short statement timeout `5s`) and a **worker/execution write pool** (tuned for Neon `-pooler`), preventing 200 open browser tabs from starving step commits.
3. **Claim-Check Spill Verification:**
   - Ensure `spill_large_fields()` (>16 KiB → `room_blobs` `$bb_claim`) keeps `room_state` rows under 32 KiB even on 1,000-step procedures (O(1) per-step write cost instead of O(N²)).

---

### Component 3 — Sandbox Concurrency Semaphore, Provider Failover, & Zero-Leak Pooling

#### Kell's Current Baseline & Bottleneck
- `backend/app/services/sandbox_providers.py:148-320`: `WARM_POOL` holds 1 Agent37 container per `(run_id, zone, template)` with `WARM_LEASE_TTL_S = 1800` and durable `sandbox_leases` (`Slice 24A`).
- **Failure under volume:** No global or per-tenant concurrency semaphore on sandbox creation, and no automatic provider failover (`agent37` → `e2b` / `modal` / `daytona`) when Agent37 returns `429` or `503` during bursts.

#### How Comparable Startups Solve It
- **E2B:** Pre-warmed Firecracker microVM snapshot pools (~150–700ms resume) with strict per-org concurrency quotas and automatic pause-to-snapshot when idle.
- **Modal:** Scale-to-zero gVisor container pools with burst concurrency caps and queue-based admission.
- **Daytona:** Persistent workspace container forks with fast teardown and host-saturation admission gates.

#### Proposal for Kell
1. **Bounded Sandbox Admission Gate (`sandbox_providers.py`):**
   - Add a configurable global concurrency semaphore (`KELL_SANDBOX_MAX_CONCURRENT`, default `40`) and per-tenant semaphore (`KELL_SANDBOX_PER_TENANT`, default `6`) with bounded wait (`30s`) returning a structured retryable `429 SANDBOX_CAPACITY` (which causes `room_worker` to yield and wake after jittered backoff instead of failing the run).
2. **Automatic Multi-Provider Failover Chain:**
   - On Agent37 `429`/`503`/create-timeout, automatically fall over to the next configured provider (`agent37` → `e2b` → `modal` → `daytona`) for stateless `/exec` steps and fresh zone leases.
3. **Background Lease Reaper & Leak Gauge:**
   - Run `reap_expired()` on a 60s background task inside `kell-mcp` (not only opportunistically on `acquire`) and expose `kell_sandbox_active_leases` metric; enforce a hard test invariant that active leases return to `0` after every burst.

---

### Component 4 — Upstream LLM & Tool Gateway Backpressure, Circuit Breakers, & Shared Rate Limits

#### Kell's Current Baseline & Bottleneck
- `backend/app/tool_routing/gateway.py:43-44, 72, 431-445`: `USER_PER_HOUR = 60`, `SERVER_PER_MIN = 120`, `FAILURE_TTL_S = 900`, and `FAILING` dict are all **in-memory per process** (reset on restart, uncoordinated across replicas).
- `backend/app/services/github_fetch.py`: Uses `GITHUB_TOKEN` if set; without a dedicated GitHub App / token pool on `kell-mcp`, GitHub's 60 req/hr unauthenticated cap breaks `kell/github` (`fetch_github_repo`) under concurrent *Presentation Deck Maker* runs.

#### How Comparable Startups Solve It
- **OpenRouter:** Automatic provider-level failover for the same model on `429`/`5xx`, plus cross-model fallback chains based on live health, latency, and throughput.
- **Portkey:** Configurable retry budgets with exponential backoff + jitter, 3-state circuit breakers (`Closed` → `Open` → `Half-Open`), virtual keys, and multi-provider load balancing.
- **Helicone:** Proxy-level retry headers (`Helicone-Retry-Enabled`) + semantic/exact response caching to eliminate redundant upstream calls under burst traffic.

#### Proposal for Kell
1. **3-State Circuit Breaker + Jittered Retry (`native_hal.rs` & `gateway.py`):**
   - Replace flat 15-minute `FAILING[server]` bans with a proper **Closed / Open / Half-Open** circuit breaker (trips after 5 consecutive `5xx`/timeouts in 30s; probes 1 request after 60s cool-down).
   - Add exponential backoff with full jitter (`1s → 2s → 4s`, max 3 attempts) on `429`/`502`/`503`/`504`, honoring upstream `Retry-After` headers.
2. **Shared Rate-Limit & Credential Hygiene:**
   - Configure a dedicated `GITHUB_TOKEN` (or GitHub App installation token: 5,000 req/hr) on `kell-mcp` and `kell-run-worker` for `kell/github`.
   - Add short-TTL read-only response caching (e.g., 5-minute TTL keyed by `(server, tool, sha256(args))`) for idempotent read-only tools (`fetch_github_repo`, `exa/web_search_exa`, `keenable/search_web_pages`) so 20 concurrent users hitting the same repo/URL only make 1 upstream call.
3. **LLM Model-Family Fallback Chain:**
   - When the primary LLM provider returns `429`/overloaded after retries, route to the next healthy provider hosting the same model family before failing the step.

---

### Component 5 — Zero-Cost Tool & Procedure Contract Gate (CI + Publish-Time)

#### Kell's Current Baseline & Bottleneck
- Broken tool locators (`tool:kell/fetch_github_repo: no server named`, `https://mcp.deepwiki.com/mcp::ask_question: no server named`) and missing author examples were only discovered 5–20 minutes into live sample runs — or after customers hit `"No example run output yet"`.

#### How Comparable Startups Solve It
- **MCP Inspector / MCPJam / Braintrust:** Treat tool schemas and server availability as strict CI contracts (`tools/list` schema-drift checks), blocking merges or publishes before any LLM tokens are spent.

#### Proposal for Kell
1. **`backend/tests/test_way_contracts.py` (CI + Pre-Deploy Gate, `<2s`, \$0):**
   - Parses every procedure in `docs/blinkit/procedures/` (and an optional `--live-db` mode over all active public Ways) and asserts:
     - Every `[tool]` / `tool:` locator resolves via `tool_candidates()` to an **available** `gateway.BUILTIN`, `tool_providers` adapter, or approved `tool_cards` entry, and the named tool exists in its schema.
     - Every `- locator:` script URL passes `url_guard` and returns HTTP 200 on `HEAD` (in `--live-network` mode).
     - Every required `- inputs:` field has a non-empty author example.
2. **Publish-Time Hard Gate (`review.py`):**
   - Run the exact same tool-resolution check during `review.py` so no Way with an unresolvable tool can ever be `approved` / `ai_approved`.

---

### Component 6 — Mocked-Upstream Concurrency Load, Soak, & Chaos Harness

#### Kell's Current Baseline & Bottleneck
- All current tests are single-run unit/acceptance tests (`73` Rust + Python unit tests). Zero automated tests currently simulate 50–200 concurrent runs, mid-run worker kills, or 200→1,000-step write scaling.

#### How Comparable Startups Solve It
- **Temporal ("rabbit" stress suites) & n8n (`k6`/`Locust` queue tests):** Hammer workflow creation + step completion under high concurrency to measure DB IOPS, event-loop lag, and connection pool saturation.
- **Antithesis & FoundationDB (DST):** Run the orchestrator against a deterministic fault-injecting simulator that kills workers mid-step, injects `429`/`503`/latency spikes, and verifies business invariants (zero lost outputs, zero duplicate side-effects) with exact seed replay.
- **Agent VCR (Record-and-Replay):** Replay captured LLM/MCP/sandbox JSON-RPC cassettes in CI at \$0 cost and <5s latency.

#### Proposal for Kell
Build `tests/load/` with 3 runnable profiles (zero real LLM spend):
1. **Mocked-Upstream Fault-Injecting Stub (`tests/load/mock_upstream.py`):**
   - Fast `aiohttp`/`FastAPI` server implementing OpenAI chat completions, MCP `tools/list` + `tools/call`, and Agent37 `/exec` + `/workspace/*` with configurable latency distributions (e.g., 100–500ms), `2%` HTTP `429` (`Retry-After: 1`), `1%` HTTP `503`, and >16 KiB payload generation.
2. **Profile 1 — Launch Volume Burst (`50 → 200` concurrent 20-step runs):**
   - Asserts:
     - `100%` completion rate (zero stuck `running`/`queued` runs).
     - `p95` kernel + DB transition overhead `< 250ms`.
     - Zero `LeaseLost` storms; `WARM_POOL.active_count() == 0` and DB active connections return to baseline within 30s of drain.
     - Per-tenant fairness: Tenant B (2 runs) finishes in `< 2x` solo latency even while Tenant A submits 50 bulk runs simultaneously.
3. **Profile 2 — Chaos-Under-Load (`SIGKILL` worker mid-burst):**
   - Kills `kell-kernel` mid-flight during 50 concurrent runs and restarts it; asserts `100%` recovery, `0` duplicate `commit: true` deliveries (verified by `Idempotency-Key` counter on the mock server), and `0` leaked sandboxes.
4. **Profile 3 — Runner vs. RoomWorker Differential Parity (`htn-server/tests/runner_worker_parity.rs`) + 200-Step Scale Benchmark:**
   - Runs identical multi-step Ways (with >16 KiB fields, `/out/` PDFs, `ToolJobPending`, `Private` + `Untrusted` data) through both `runner.rs` and `room_worker.rs` asserting byte-equivalent state/blobs/redaction, plus a 200-step (scalable to 1,000-step) Claim-Check benchmark verifying O(1) `room_state` size.

---

### Component 7 — Post-Deploy Synthetic Canaries & Public-Catalog Invariant Monitor

#### Kell's Current Baseline & Bottleneck
- After a Railway deploy, there is no automated check verifying that live `kell-mcp` + `kell-kernel` + Agent37 + tool gateway still work end-to-end or that every public Way still renders example outputs and prices.

#### How Comparable Startups Solve It
- **LangSmith / Braintrust / Datadog Synthetics:** Run lightweight scheduled "golden trajectory" synthetic canaries after every deploy and every N hours, alerting or halting rollouts if task success, deliverable presence, or safety invariants drop.

#### Proposal for Kell
1. **3-Step Canary Way (`scripts/canary_probe.py`):**
   - Runs post-deploy and every 6 hours against production:
     1. `[model]` step (verifies LLM gateway + auth).
     2. `[tool]` step (`kell/github` + `exa`, verifies built-in + external MCP gateway).
     3. `[python]` step writing a >16 KiB `/out/canary.pdf` (verifies Agent37 + `/out` artifact sealing + Claim-Check hydration).
2. **Public Catalog Invariant Check:**
   - Queries every active public Way via `GET /v1/goals/submissions/<id>` and asserts:
     - `price_paise IS NOT NULL` (zero Ways stuck in `"Measuring…"`).
     - `sample_outcome.outputs.length > 0` (zero Ways showing `"No example run output yet"`).
     - Zero unresolved tool locators.

---

## 3. Recommended Phased Rollout

| Phase | Components | Effort | Risk Eliminated |
|---|---|---|---|
| **Phase 1 (Pre-Launch Must-Have)** | **C5** (Contract Gate) + **C4** (`GITHUB_TOKEN` + 3-state circuit breaker + read-tool cache) + **C7** (Post-deploy Canary & Public-Way Probe) | ~1 day | Stops broken tools, GitHub 60/hr exhaustion, and empty example outputs immediately. |
| **Phase 2 (Launch Concurrency)** | **C1** (Fair-share `claim_due` + per-tenant cap + 45s lease) + **C3** (Sandbox semaphore + provider failover + 60s reaper) + **C6** (Mocked-upstream 100-run load & chaos harness) | ~2 days | Prevents noisy-neighbor starvation, Agent37 bursts, and worker crash regressions under customer volume. |
| **Phase 3 (Scale to 1,000 Steps)** | **C2** (`PgRooms` Slice 22 CQRS + read/write pool split) + **C6 Profile 3** (200→1,000-step O(1) benchmark + Runner/Worker parity test) | ~2 days | Eliminates Postgres MVCC bloat and guarantees O(1) step writes up to 1,000-step Ways. |
