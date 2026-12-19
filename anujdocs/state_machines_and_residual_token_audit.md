# Kell Complete State-Machine Inventory & Post-Slice-33 Residual Token Audit

**Audit Baseline:** Post-Slice-33 (`58bf383f`, `kell-mcp` `4ac41b82`, `kell-kernel` `7a3d6b58`)  
**Live Production Telemetry (`llm_spend`):**
- **Last 3 hours (idle, post-Slice-33):** **`0` LLM calls, `0` background `way_runs`, `0` stuck `reviewing` submissions.**
- **Last 24 hours (prior active window):** `386` `judge` calls (`972,905` input tokens across `gemini-3.1-flash-lite` + `GLM-5.3-Flash`, `$0.229`) across just `4` submissions (~96 judge calls/submission).

---

## 1. Complete Inventory of All 16 State Machines in Kell

| # | State Machine | Storage / File | States (Terminal in **bold**) | Driver & Interval | Fires LLM / Embed / Sandbox? |
|---|---|---|---|---|---|
| 1 | **Goal Submission & Step Review** | `goal_submissions.status`, `goal_submission_steps.status` (`submissions/review.py`, `store.py`, `matching.py`) | `reviewing` → `needs_changes` \| **`ai_approved`** \| **`approved`**; steps: `reviewing` → `ai_approved`/`approved`/`rejected` | Sync on submit + `review_loop()` (`60s` poll, `server.py:176`) | **YES — HIGH.** Embed + JEV `match_goal`, `ai_review`, `place_goal` (60 JEV calls), unbounded 60s retry on stuck `reviewing`. |
| 2 | **Drafted Step Checks** | `way_step_checks.rules[*].state` (`execution/step_checks.py`) | `shadow` → **`active`** (`held≥5`) \| **`retired`** (`broke≥2`) | Fire-and-forget `draft_soon()` on approval (`review.py:990`) | **YES — MEDIUM.** `N` sequential LLM calls (1 per automated step). |
| 3 | **Way Thumbnails** | `way_thumbnails.status` (`services/way_thumbnails.py`) | `pending` → `ready` \| `held` \| **`rejected`** \| **`failed`** \| **`retired`** | Fire-and-forget `ensure_soon()` on approval (`review.py:987`) | **YES — MEDIUM.** 1 text LLM (`art_direction`) + 1 image-gen + 1 moderation/paid Gemini Vision fallback (up to 3 retries/day). |
| 4 | **Auto-Pricing** | `procedures.price_paise` / `priced_by` (`services/auto_price.py`) | `unpriced` → `provisional_estimate` → **`measured`** \| **`operator_override`** | Approval + `_auto_price_sweep_loop()` (`30m`, advisory lock `714001`) | **NO** by default (`KELL_AUTO_SAMPLE_RUNS=0`; `$0` `price_from_estimate()`). |
| 5 | **Sample-Run Driver** | `way_runs.status` (`services/sample_runs.py`) | `queued` → `running` ↔ `waiting_human` (≤8) → **`done`** \| **`failed`** \| **`cancelled`** | Opt-in CLI / `KELL_AUTO_SAMPLE_RUNS=1` (`5s`/`15s` poll) | **OFF** by default (when on: `generate` + `person_reply` + full Way run). |
| 6 | **HTN Kernel Room & Step Engine** | `way_runs` + `workspace.html` (`htn-core/engine.rs`, `htn-server/room_worker.rs`) | `QUEUED` → `RUNNING` ↔ `SUSPENDED` / `WAITING_CHILD` → `READY_FOR_COMMIT` → **`VERIFIED`** \| **`ROLLED_BACK`** \| **`FAILED`** | 4 Tokio workers (`500ms` fallback poll + `state.wake` + 10s TTL sweep) | **YES — CORE.** Model / Tool / Python / Pi Harness / Sub-Way execution. |
| 7 | **Distributed Ingestion Queue** | `ingestion_jobs.status` (`ingestion/worker.py`, `queue.py`, `ingestion_jobs.py`) | `pending` → `processing` → **`done`** \| `retryable_failed` \| **`failed`** | `Worker._lane()` (`5s` poll, 4 lanes, 5 attempts) + `_maintenance_loop()` (`300s`) | **YES — HIGH (if worker running).** LLM + Embed + `reconcile_goals` + `enqueue_missing_goal_placements`! |
| 8 | **Goal Identity & Relations** | `goals.status`, `goal_relations.status` (`services/identity_resolution.py`) | Goals: `candidate`/`active` → **`merged`**; Relations: `proposed` → `accepted` \| `rejected` | Inline on creation + `reconcile_goals()` (`300s` in ingestion worker) | **YES.** `judge_identity_batch` + retries every 5m if `reconciled_at IS NULL`. |
| 9 | **Search Projection Outbox** | `projection_outbox.status` (`services/search_projection.py`) | `pending` → **`applied`** \| **`failed`** (after 5 attempts) | `start_background_drain()` (`5s` poll, `server.py:166`) | **NO** (pure SQL + `to_tsvector`). |
| 10 | **Human Review Queue & SLA** | `human_jobs.status`, `tier` (`services/human_jobs.py`) | `open` ↔ `claimed` (20m lease) → **`answered`**; tier `low`→`normal`→`high` | `maintenance_loop()` (`60s` poll, `server.py:172`) | **NO** (pure Postgres + kernel HTTP callback). |
| 11 | **Async Tool Bridge Poller** | `tool_async_jobs.status` (`services/tool_bridge.py`) | `pending` → `polling` → **`done`** \| **`failed`** \| **`expired`** | `poller_loop()` (`5s` poll, `server.py:180`) | **NO** (HTTP poll + kernel callback). |
| 12 | **Purchase & Refund Billing** | `procedure_purchases.status`, `refund_state` (`services/procedure_billing.py`) | `pending` → `paid` (entitlement: `unconsumed`↔`in_use`→`consumed`) \| **`expired`** \| **`failed`** \| **`refunded`** | Event-driven (webhooks / checkout / run hooks) | **NO** (Razorpay + Resend). |
| 13 | **Creator Earnings & Payouts** | `creator_earnings.status`, `creator_payouts.status` (`services/creator_earnings.py`) | `held` (7d) → `payable` → `in_payout` → **`paid`** \| **`reversed`** | `creator_earnings.start()` (`15m` sweep, advisory lock `2350001`) | **NO** (RazorpayX). |
| 14 | **MCP Tool Liveness & Lifecycle** | `tool_liveness.status` (`tool_routing/liveness.py`, `lifecycle.py`) | `live` \| `auth` \| `dead` | `run_daily()` (`1h` check, `server.py:279`) | **NO** (HTTP probes only). |
| 15 | **Sandbox Warm Pool & Orphan GC** | `WARM_POOL`, `sandbox_leases` (`services/sandbox_providers.py`) | `creating` → `running` → `sleeping` → **`deleted`** | `start_orphan_reconciler()` (`300s`, advisory lock `714002`) | **NO** (Agent37 / FlySprites API only). |
| 16 | **Frontend UI FSMs** | `SubmitWay.tsx`, `CreatorStudio.tsx`, `WayRunPanel.tsx` | `SubmitWay`: `new`/`list`/`one`; `WayRunPanel`: `needs_inputs`→`ready`→`running`↔`waiting_human`→**`done`/`failed`/`cancelled`** | `SubmitWay`: `1.5s` debounce `match-steps` (BM25-only), `4s` review poll; `WayRunPanel`: SSE + `3s` fallback + WS | **NO** autonomous LLM loops (all LLM triggers are explicit user clicks: Submit, Refine, Rewrite, Assistant). |

---

## 2. Residual Token Leaks STILL Active Post-Slice-33

### A. Review & Ingestion Pipeline (5 Active Leaks)
1. **Up to `159` synchronous JEV LLM calls per 10-step Way (`store.py:83-230`, `matching.py:93-210`, `review.py:944`):**
   - On **submit**: `store.submit()` calls `match_goal()` 11 times (parent + 10 steps) × up to 3 candidates × **3-way `vote()`** = **up to `99` JEV calls** (+ `11` embeddings).
   - On **approval**: `_write_parent()` calls `place_goal()` with `PLACE_CANDIDATES = 20` × `VotingJEV` (3-way `vote()`) = **up to `60` JEV calls** (+ `second_opinion()` LLM calls for confidence `< 0.7`).
2. **`reconciled_at = NULL` trap silently undoes Slice 33's `skip_placement=True` (`review.py:792`, `ingestion/worker.py:301-309`, `identity_resolution.py:209-234`):**
   - `_publish_goal()` sets `reconciled_at = NULL` on **all 11 goals** (including the 10 step goals). Whenever `ingestion/worker.py` runs its 5-min maintenance loop, `enqueue_missing_goal_placements()` sees no `ingestion_jobs` row for those 10 step goals and **re-enqueues 20-candidate `goal_abstraction_placement` jobs for all 10 step goals**, plus `reconcile_goals()` runs batch JEV on them!
3. **`review_loop()` has NO max-attempt cap or backoff (`review.py:1068-1117`):**
   - If `ai_review()` raises `RuntimeError` (e.g., malformed JSON or missing step verdict), `goal_submissions.status` stays `reviewing` and `review_loop()` retries every **60s** (`up to 4 LLM calls/min = 240 calls/hour` per stuck submission indefinitely).
4. **`step_checks.draft_soon()` STILL runs `N` sequential LLM calls per Way (`step_checks.py:309-387`):**
   - Not yet batched into 1 JSON call or folded into `ai_review()`. A 10-step automated Way fires **10 separate LLM calls** (~15k–20k input + up to 6k output tokens) on every approval.
5. **`way_thumbnails.py` runs 1 text LLM + paid Gemini Vision fallback on every approval (`way_thumbnails.py:172-194, 430-480, 613-667`):**
   - Every published Way fires `art_direction()` (text LLM, ~3k chars input) + `draw()` (image gen) + `screen_image()` (falls back to paid Gemini Vision 1280×720 WebP when `OPENAI_API_KEY` is absent; up to 3 retries/day).

### B. Execution Pipeline (4 Active Leaks)
6. **`room_runs.py:_kernel_document()` STILL dumps 42 KB of `buyer_inputs` into EVERY downstream step + O(K²) on non-`[model]` steps (`room_runs.py:1147-1238, 1280-1288`):**
   - Every `[model]` step still unconditionally receives all `buyer_inputs` — including `24,000`-char PDF text + `18,000`-char hydrated GitHub repo = **~105k redundant input tokens** across a 10-step Way.
   - `[python]`, `[tool]`, `[agent]`, and unmapped `[procedure]` steps still dump ALL `visible_prior` (Slice 33 only scoped `[model]`).
   - `wants_vision` keywords (`"page"`, `"pdf"`, `"figure"`, `"chart"`) falsely re-attach 8 PNGs (~8k–12k vision tokens) to any downstream text step whose prompt says *"write a 5-page PDF"*.
7. **`htn-core/src/engine.rs` STILL defaults `max_tokens = 16_384` + unbounded `context_group` + `- locator:` silent sandbox upgrade (`engine.rs:918-922, 943-1012, 1795-1796`):**
   - `compose_chat_body()` still inserts `max_tokens = 16_384` on every `[model]` step (even tiny classifiers).
   - `context_group` / `remember_turn()` grows $O(K^2)$ up to the 160 KiB (~40k token) budget with no masking.
   - Any `[model]` step with `- locator:` and no explicit `- harness: none` is silently upgraded to a **20-turn `pi` sandbox agent**.
8. **`agent_harnesses.py` & `native_hal.rs:2237, 2287` — `pi` has no observation masking, `write_file` args unmasked, 20-turn OOM full-restart:**
   - `pi` CLI runs up to `128k` context with zero observation masking; `kell-loop` masks `role == "tool"` messages but never masks massive `write_file` `tool_calls.arguments` in assistant messages.
   - `native_hal.rs:2237` hardcodes `max_turns: 20` and (`:2287-2300`) retries the **entire 20-turn agent from turn 0** on 502/503/504/137/143 (up to 40 turns billed).
   - `run_agent()` still embeds `effective_prompt` twice in `script` when `resolved == "pi"`, and `run_agent_sweep()` / `run_sweep()` have no upper cap on `items.len()`.
9. **`native_hal.rs:run_model()` can bill up to `5` full-prompt 200-OK calls for a single `[model]` step (`native_hal.rs:1426-1709`):**
   - `1 initial + 1 empty-content retry + 2 length continuations (re-sending full 160 KiB prompt each time) + 1 faithfulness self-repair = up to 5 billed calls` (~200k input + ~80k output tokens on worst-case step).
