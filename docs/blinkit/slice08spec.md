# Slice S08 - Investor metrics, unit-economics dashboard & OTel observability

**Last edited:** 2026-12-10
**Status:** 🟡 **Backend, `db/259` & `/v1/admin/metrics` landed (`9597ef6a`). Remaining:** Rust OTLP export, `MarginsBoard.tsx` scorecard/alerts UI, and `§3A.2` cross-engine claim/status lock + `restart()` + wallet lock + payout/pool/shutdown fixes.**

> Source: [`docs/blinkit/metrics.md`](./metrics.md), reusing [`backend/app/services/way_margins.py`](../../backend/app/services/way_margins.py), [`backend/app/telemetry.py`](../../backend/app/telemetry.py), and [`MarginsBoard.tsx`](../../routing_kell_frontend/components/moderation/MarginsBoard.tsx).

## 1. Goal & Measurable Success Criteria

Give founders live **investor pitch metrics** (GMV, net take rate, inference gross margin, first-pass verified rate, Goal liquidity, NRR) and **daily operational unit-economics / safety alarms** without rebuilding a custom charting suite from scratch:

1. **Postgres views + existing `/moderation/margins` own financial truth:** Reuse `way_margins.py` and extend `/moderation/margins` (plus `/v1/admin/metrics`) to include kernel `room_settlements`, `model_attempts`, `tool_calls`, `step_refutations`, and `goals` conversion — gated strictly by `admin:ops` (`aal2` MFA).
2. **External OpenTelemetry viewer owns traces & tail latency:** Keep `backend/app/telemetry.py`'s division of labour (`DATABASE = what happened & exact ₹`, `TRACE = latency & step paths`). Wire `htn-server` to emit OTLP spans (`OTEL_EXPORTER_OTLP_ENDPOINT`) alongside FastAPI so **Arize Phoenix / Grafana Cloud** renders P50/P95/P99 heatmaps, child-room trace waterfalls, and Slack/PagerDuty alerts with zero custom chart UI.
3. **Closed-loop margin alarm:** Any published Way whose P95 compute/tool COGS crosses **80%** of its priced tier cap surfaces cleanly in both `/moderation/margins` and OTel/alert rules.

## 2. Non-Goals

- Do **not** build custom React time-series chart libraries, log search, or PagerDuty routing inside `routing_kell_frontend/` — export OTLP to Arize Phoenix / Grafana for deep traces & time-series graphs.
- Do **not** create a duplicate billing ledger or alter `way_pricing` / `room_settlements` math.
- Do **not** log PII, raw prompts, or `PRIVATE` blackboard fields inside OTel spans (keep `telemetry.py::_clean` rules in both Python and Rust).

## 3. Locked Boundary Contracts

### 3.1 Migration `backend/db/259_metrics_views_and_alerts.sql` (idempotent — **must apply after `258` `step_refutations`**)

SQL views over canonical tables (zero duplicated money columns; safe to recreate anytime):

```sql
-- Structured token counters on model_attempts (`reason` is plain text, never JSON).
ALTER TABLE model_attempts ADD COLUMN IF NOT EXISTS input_tokens  bigint;
ALTER TABLE model_attempts ADD COLUMN IF NOT EXISTS cached_tokens bigint;

-- Rollup per room + procedure version for unit economics and margin alarms.
CREATE OR REPLACE VIEW v_way_unit_economics AS
SELECT
    wr.id AS run_id,
    wr.procedure_row_id,
    p.achieves_goal_id AS goal_id,
    wr.status AS run_status,
    wr.started_at AS created_at,
    rs.gross_paise,
    rs.fee_paise,
    rs.creator_paise,
    rs.verifier_paise,
    rs.upstream_paise,
    rs.model_paise,
    rs.tool_paise,
    rs.reviewer_paise,
    rs.platform_paise,
    COALESCE(ma.model_cost_usd, 0)::numeric(12,6) AS model_cost_usd,
    COALESCE(ma.cached_tokens, 0)                  AS cached_tokens,
    COALESCE(ma.input_tokens, 0)                   AS input_tokens,
    COALESCE(tc.tool_cost_usd, 0)::numeric(12,6)   AS tool_cost_usd,
    COALESCE(sr.refutation_count, 0)               AS refutation_count
FROM way_runs wr
LEFT JOIN procedures p ON p.id = wr.procedure_row_id
LEFT JOIN room_settlements rs ON rs.room_id = wr.id
LEFT JOIN (
    SELECT run_id,
           SUM(cost_usd) AS model_cost_usd,
           SUM(COALESCE(cached_tokens, 0)) AS cached_tokens,
           SUM(COALESCE(input_tokens, 0))  AS input_tokens
    FROM model_attempts
    GROUP BY run_id
) ma ON ma.run_id = wr.id
LEFT JOIN (
    SELECT run_id, SUM(cost_usd) AS tool_cost_usd
    FROM tool_calls
    GROUP BY run_id
) tc ON tc.run_id = wr.id
LEFT JOIN (
    SELECT run_id, COUNT(*) AS refutation_count
    FROM step_refutations
    GROUP BY run_id
) sr ON sr.run_id = wr.id::text;
```

*(Also add SQL helper views/queries in `way_margins.py` for Goal search conversion & monthly NRR cohorts across `procedure_purchases` + `goals`.)*

### 3.2 Rollout & Rollback

- **Deploy order:** Apply `259_metrics_views_and_alerts.sql` first $\rightarrow$ deploy FastAPI (`admin_metrics` / updated `way_margins.py`) + Rust `htn-server` OTLP span export $\rightarrow$ deploy `routing_kell_frontend` `/moderation/margins`.
- **Rollback:** Views are strictly read-only (`DROP VIEW IF EXISTS ...`); `OTEL_EXPORTER_OTLP_ENDPOINT` unset turns tracing into a zero-cost no-op (`telemetry.py` fails closed/no-op cleanly).

### 3.3 HTTP / JSON Contract (`GET /v1/admin/metrics?days=30`)

Auth: `Depends(billing_admin)` (`admin:ops` scope + `aal2` MFA when enabled) — `401` unauthenticated, `403` missing scope/MFA.

```json
{
  "window_days": 30,
  "investor": {
    "verified_gmv_inr": 124500.0,
    "net_take_rate_pct": 28.4,
    "inference_gross_margin_pct": 68.2,
    "first_pass_verified_pct": 89.5,
    "goal_match_to_paid_pct": 31.0,
    "nrr_pct": 118.0
  },
  "operations": {
    "p50_run_ms": 18200,
    "p95_run_ms": 64000,
    "lease_lost_24h": 0,
    "sse_fallback_pct": 1.2,
    "input_tier_422_count": 14,
    "budget_exceeded_count": 1,
    "security_refusals": {"ssrf": 3, "manifest_drift": 1, "non_zdr": 2},
    "margin_alerts": [{"procedure_row_id": "...", "name": "...", "p95_cogs_pct": 84.0}]
  }
}
```

### 3.4 Failure Modes, Timeouts & Blast Radius Matrix

| Failure | Behaviour | User / Operator Effect |
|---|---|---|
| OTLP endpoint down / slow | Non-blocking background `BatchSpanProcessor` drops spans silently | **Zero** impact on Way execution, billing, or latency |
| `v_way_unit_economics` slow at scale | Query strictly bounded by `days` (`<= 90`) + `created_at` indexes on `way_runs` | `MarginsBoard` returns `503` timeout without locking OLTP checkout paths |
| Unpriced `AGENT37_USD_PER_HOUR` or unknown FX | Preserve existing `way_margins.py` honest flags (`sandbox_unpriced`, `fee_assumed`) | Numbers marked as partial rather than fabricated |

### 3.5 Observability, Retention & Alerts

- **Rust `htn-server` OTLP & End-to-End `traceparent` (`revision.md §3C`):** Inject `traceparent` + `X-Request-ID` in `room_canvas._kernel_call` and propagate them through `htn-server` back into `/v1/chat/completions`, `/v1/internal/tools/*`, and structured JSON logs (scrubbing secrets/PII). Export spans `room.claim`, `step.execute` (`coord`, `executor`, `model`, `cached_tokens`, `cost_usd`), `verify.gate`, `child_room.spawn` plus RED/USE metrics (rate, error class, p50/p95/p99 latency, queue depth, pool utilization) and per-host concurrency bulkheads on `internal_tools.py`. Keep 100% of error / `ROLLED_BACK` / `LeaseLost` traces via tail-based sampling (`telemetry.py`).
- **Default retention:** Raw `model_attempts` / `tool_calls` rolled into daily summary/views after 90 days; failed/pinned traces copied to `problem_bank` indefinitely.
- **Ledger Reconciliation, Settlement Atomicity & Cross-Engine Integrity (`revision.md §3.5`, `§3.9` & `§3A.2`):**
  - **Cross-Engine Ownership & State Machine Sync (`run_worker.py:77-80`, `way_runs.py:315,511-527`, `room_runs.py:456,1159-1246`):** Restrict Python `execution/run_worker.py` claims with `AND room_key IS NULL` so Python never steals Rust kernel rooms; add `'verified'` and `'rolled_back'` to Python's terminal status sets so `room_runs.start()` does not throw false `409`s on Rust-finished rooms; enforce `lease_epoch` fencing on Python `_save`; wrap `room_runs.restart()` in a single `WHERE status IN ('done','failed')` transaction and enqueue/trigger `_go_on()` so restarted runs do not strand.
  - **Atomic Settlement, Wallet Locks & Creator Payouts (`procedure_billing.py`, `wallet_refunds.py:98-119`, `creator_earnings.py:249-288`):** Wrap `procedure_billing.settle_run` (`room_settlements` + `creator_earnings` + `way_verifications`) inside one atomic `conn.transaction()`, fix `tool_usage` attribution (`tc.registration` -> `tool_registrations.owner_id`, proportional split across paid tools), and convert `wallet` webhook dedupe to atomic in-transaction `INSERT ... ON CONFLICT DO NOTHING RETURNING 1`. Hold `pg_advisory_xact_lock("wallet:...")` across both balance read *and* debit insert in `wallet_refunds.apply_refund` and `org_governance.reserve_call`; include RazorpayX `'created'` payouts in `creator_earnings.settle()` polling and extend `reverse_refunded` to claw back `'paid'` `'verifier'` and `'tool_usage'` rows.
  - **Background Lifecycles, Pools & Admin Observability (`db/session.py:88-96`, `shards.py:398,509`, `main.py`, `server.py`):** Explicitly `await` cancelled background tasks (`liveness.py`, `_CATALOG`, `_RUNNING`, `ShardPools.close`, `_VERTEX_HTTP_CLIENTS`) *before* `pool.close()`; route `ShardPools`, `step_checks.py:410`, `verification.py:237`, and `trials.py:131` through `db/session.create_pool` and detect PgBouncer transaction poolers beyond hostname `"-pooler"`; replace `way_margins.py:150`'s `100,000`-row in-memory Python sales loop with bounded SQL aggregation; add lease/TTL recovery to `ingestion_jobs.py:2656` and wire `submissions/review.py:557` (`review_pending()`) to a scheduler loop inside the single deployed entrypoint. Expose daily Razorpay settlement CSV mismatch count (`settlement_drift_count`), `projection_outbox` pending lag, and `RoomHub` SSE dropped-subscriber-frame count inside `GET /v1/admin/metrics` + `/moderation/margins` (`MarginsBoard.tsx`). Keep all Razorpay webhooks raw-body HMAC checked and financial postings immutable (`DEBIT`/`CREDIT`).
  - **Config, Key Rotation & CI Safety (`revision.md §3B`):** Support comma-separated dual keys (`current,previous`) on `HTN_SUBJECT_SIGNING_KEY` and `HTN_INTERNAL_TOKEN` (matching `SERVICE_TOKEN_KEYS`) so gateway/kernel secrets rotate with zero downtime; stop swallowing errors in `.github/workflows/ops-alerts.yml` (`|| true`); expand CI beyond `.github/workflows/site.yml`'s 4 room tests to run `cargo test` / `cargo clippy`, migration checksum/order checks, and billing/S06–S08 offline suites; and always deploy Railway from a clean git worktree so `.railwayignore` cannot ship local untracked `backend/db/*.sql` edits.
- **Alerts (Grafana / Phoenix webhook):** Page when any active Way has `p95_cogs_pct > 80%`, `lease_lost_24h > 5`, `settlement_drift_count > 0`, or `first_pass_verified_pct` drops >10 points WoW.

### 3.6 UI Wirestates (`/moderation/margins`)

Reuse [`MarginsBoard.tsx`](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/moderation/MarginsBoard.tsx) (`loading`, `signed-out`, `forbidden`, `error`, `ok`):
- **Investor & Ops Scorecard strip** at the top of `/moderation/margins` + highlight badge on rows exceeding **80% P95 COGS ceiling**, linking failing runs directly to `step_refutations` / external Phoenix trace link when `OTEL_TRACE_UI_URL` is configured.
- **Design & Motion:** Match `app/globals.css` + `app/moderation/moderation.css` tokens (`--paper`, `--ink`, `--surface`, `--rule`, `--yellow`, dark-mode parity) and [`docs/ios_animation.md`](../ios_animation.md) (`dg-fade` / `dg-rise` on `--dg-smooth`, `useSlideHighlight` on window-day tabs & expandable rows, `--dg-micro` on controls, `transform`/`opacity` only, honoring `prefers-reduced-motion`).

## 4. Allowed Files

- `backend/db/259_metrics_views_and_alerts.sql` *(new)*
- `backend/app/services/way_margins.py` (add `kernel` settlement/model/tool/refutation rollups + investor summary)
- `backend/app/api/admin_billing.py` or `backend/app/api/admin.py` (`GET /v1/admin/metrics`)
- `htn-kernel/crates/htn-server/src/telemetry.rs` *(new)* / `lib.rs` / `room_worker.rs` (non-blocking OTLP trace span propagation)
- `routing_kell_frontend/components/moderation/MarginsBoard.tsx` & `app/moderation/margins/page.tsx`
- `backend/tests/test_admin_metrics_offline.py` *(new)*

## 5. Exit Tests & Commands

1. **Investor & COGS math exactness:** Seed purchases, `room_settlements`, `model_attempts`, `tool_calls`, and a `step_refutations` row $\rightarrow$ `GET /v1/admin/metrics` returns exact `verified_gmv_inr`, `net_take_rate_pct`, `inference_gross_margin_pct`, `first_pass_verified_pct`, and triggers `margin_alerts` when P95 COGS exceeds 80%.
2. **Auth isolation:** Non-admin receives `403`; admin without `aal2` receives `403` when `ADMIN_REQUIRE_MFA=on`; missing auth receives `401`.
3. **Trace safety & zero blast radius:** Point `OTEL_EXPORTER_OTLP_ENDPOINT` to an unreachable local port $\rightarrow$ a Way completes normally with zero error and zero `PRIVATE` values inside exported span attributes.
4. **UI build & vitest:** `MarginsBoard` renders `loading`, `signed-out`, `forbidden`, `error`, and `ok` cleanly; `npx vitest run` & `npm run build` pass.

```powershell
cd backend; python -m pytest tests\test_admin_metrics*.py tests\test_way_margins*.py -q
cd ..\htn-kernel; cargo test -p htn-server; cargo clippy -- -D warnings
cd ..\routing_kell_frontend; npx vitest run; npx tsc --noEmit; npm run build
```
