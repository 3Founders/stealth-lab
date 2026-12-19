# Kell End-to-End Weighted State-Machine Audit: Token & Sandbox Cost Map

**Scope:** Full `Author/Submit → Intake → Review → Catalog → Use (HTN Kernel → Sandbox → LLM Gateway)` pipeline across:
- `routing_kell_frontend/`
- `backend/app/` (`submissions/`, `services/`, `api/`, `providers/`)
- `htn-kernel/` (`htn-core/src/engine.rs`, `htn-runtime-native/src/native_hal.rs`, `htn-server/src/room_worker.rs`, `pg_rooms.rs`)

---

## 1. Why This Is Weighted State-Machine (WFSM) Analysis

Every Kell procedure moves through a deterministic lifecycle of states, where each transition $s \to s'$ carries a resource weight vector:

$$W(s \to s') = \langle \text{LLM calls},\; \text{Tokens}_{\text{in/out}},\; \text{Embed/Rerank},\; \text{VM boots},\; \text{VM-sec},\; \text{DB/HTTP ops} \rangle$$

```mermaid
flowchart LR
    A["1. Studio Typing<br/>(SubmitWay.tsx)"] -->|"600ms debounce:<br/>(1+N) embed + (1+N) Voyage rerank"| B["2. POST /submissions<br/>(intake.py -> store.py)"]
    B -->|"resolve_goal per step:<br/>up to 18*(N+1) JEV LLM calls"| C["3. AI Review<br/>(review.py)"]
    C -->|"check_step + 1 ai_review<br/>(max_tokens=1500 risk)"| D["4. Publish & Settle<br/>(place_goal + BG tasks)"]
    D -->|"up to 60*(N+1) JEV calls<br/>+ N step_checks + thumb<br/>+ 2x sample_runs (unbounded!)"| E["5. Catalog & View<br/>(public_catalog / api.py)"]
    E -->|"POST /rooms/from-way<br/>-> room_runs.start()"| F["6. Kernel Compile<br/>(_kernel_document)"]
    F -->|"O(K^2) context + 8 PNGs<br/>forwarded to EVERY step"| G["7. HTN Engine Loop<br/>(engine.rs -> native_hal.rs)"]
    G -->|"Direct Model / Tool /<br/>Python / Pi Harness / HITL"| H["8. Sandbox & Proxy<br/>(sandbox_providers + harness_proxy)"]
    H -->|"Double inputs + 12-25 turns<br/>no cache + snapshot/step"| I["9. Settle / Rollback<br/>(teardown on terminal only)"]
```

Applying formal state-machine diagnostics exposes **five structural failure classes**:
1. **Spurious transitions on high-frequency states** (typing debounces, page views, idle 50ms worker polls).
2. **Quadratic state-accumulation ($O(K^2)$)** (every downstream step inheriting every upstream input, output, and vision image).
3. **Boundary-crossing duplication** (hydrating before pruning, sending `prompt` + `stdin` twice, 3x sweep outputs, re-uploading unchanged `/work` trees).
4. **Non-convergent / double-spend retry loops** (`ai_review` 1500-token truncation loop, `pi` → `kell-loop` turn-0 restart).
5. **Unclosed resource leases on intermediate states** (VMs left alive across 72h `SUSPENDED` HITL pauses, `WAITING_CHILD`, inline sub-Ways, and `FlySprites`).

---

## 2. Stage-by-Stage Function-by-Function Audit

### Stage 1 — Studio Authoring & Typing (`routing_kell_frontend/`)
| Function (`file:line`) | Trigger | Calls / Weight | Waste / Fix |
|---|---|---|---|
| `SubmitWay.tsx:310-354` → `step_library.py:929-1108` | 600ms typing debounce | `(1 + N_auto)` embeddings + `(1 + N_auto)` Voyage `rerank-2-lite` + `N` `reuse-events` POSTs **per keystroke pause** | Switch live typing to BM25/trigram-only; run dense+rerank only on blur or explicit button click. |
| `SubmitWay.tsx:285-291` | 500ms typing debounce | `POST /v1/goals/submissions/preview` (0 LLM) | Computes `mode_of` (`fully_human`/`human_ai`/`fully_ai`) — compute locally in TS. |
| `CreatorStudio.tsx:811-858` | Submit queued files | Sequential `api.submit()` + redundant `api.saveInputs()` per step | `intake.parse` → `store.submit` already saves inputs; remove duplicate N-request loop. |
| `StudioAssistantDrawer.tsx:400-448` → `studio_assistant.py:336-409` | User click (5/day cap) | Up to 2 LLM calls (`max_tokens=2048`, `procedure_md[:24k]` + `goal_md[:8k]`) | Already user-gated & rate-limited. |

### Stage 2 — Submission, Goal Matching & Review (`backend/app/submissions/`)
| Function (`file:line`) | Trigger | Calls / Weight | Waste / Fix |
|---|---|---|---|
| `store.py:83,118,229-246` → `matching.py:93-125,178-200` | Every `POST /submissions` | `1` embed + **up to `6 × 3 = 18` JEV LLM calls PER GOAL AND PER STEP** (10-step Way = up to **198 JEV calls**) | Add cosine/trigram cutoff; skip 3-way vote on low-score candidates; don't run full JEV dedup on trivial step-level goals synchronously. |
| `review.py:680,734-757` (`ai_review`) | Every submission | `1` LLM call (`DeepSeek-V4.1-Flash` → `GLM-5.3-Flash`, up to 4 attempts) with unbounded step prompts + `script_source[:20k]` per script, **`max_tokens=1500`** | **Infinite retry bug:** on >15-step Ways, `max_tokens=1500` truncates JSON verdicts → `missing` raises `RuntimeError` → `review_loop` retries every 60s forever! Scale `max_tokens` with step count and cap per-step prompt excerpt. |
| `review.py:780` → `matching.py:132-175` (`place_goal`) | Every newly created goal on approval | **Up to `20 × 3 = 60` JEV LLM calls PER CREATED GOAL** (10-step Way = up to **660 JEV calls**) | Defer `place_goal()` to async background reconciler; skip for step-level child goals. |
| `step_checks.py:309-367` (`draft_soon`) | Every approval (BG) | `1` sequential LLM call (`max_tokens=600`) **per automated step** | Batch all automated steps of a Way into 1 JSON call; skip steps that already have explicit `- check:`. |
| `way_thumbnails.py:172-480,640-642` | Approval **AND public page view** (`api.py:765`, `public_catalog.py:277`) | `1` text LLM (`art_direction`) + `1` image-gen (`gpt-image-1`/FLUX) + `1` moderation/Gemini Vision call | Stop triggering on read paths; use deterministic `fallback_art()` instead of an extra text LLM call. |
| `review.py:996` & `api.py:218,784` → `auto_price.ensure_soon()` | Every approval + unpriced GET | **BYPASSES `KELL_AUTO_SAMPLE_RUNS=0`!** Launches `sample_runs.run()` (2 full headless runs, up to 16 `person_reply` LLM calls, ₹300–₹5,000 cap) | Gate `ensure_soon()` itself behind `_auto_sample_runs_enabled()` (currently only `sweep_unpriced()` checks it!). |
| `feed_projection.py:430` | Every submission approval | `refresh_output_previews(pool)` with `procedure_row_id=None` → full-table `UPDATE` | Pass `parent_procedure_id` to scope to 1 row. |

### Stage 3 — Run Compilation (`backend/app/services/room_runs.py`)
| Function (`file:line`) | Calls / Weight | Waste / Fix |
|---|---|---|
| `_start_on_kernel()` (`:1344-1530`) | Extracts up to 24k chars/file, renders up to 8 PNG pages (150 DPI), auto-hydrates GitHub URLs (+18k chars) | Note: `way_tiers.enforce()` (`:659-665`) is dead code below `if _use_kernel(): return ...`. |
| **`_kernel_document()` (`:910-912, 1239-1275`)** | **#1 TOKEN MULTIPLIER IN THE ENTIRE SYSTEM:** Injects EVERY `buyer_input` + EVERY prior `step_*` output + ALL 8 `{k}_pages` PNG vision attachments into **EVERY downstream `[model]` step**! | **Quadratic $O(K^2)$ token burn + repeated vision billing.** Only bind/interpolate variables actually referenced by the step (or declared via `input_bindings`/`reads`), and attach `{k}_pages` only to the extraction/vision step(s). |

### Stage 4 — HTN Kernel Execution (`htn-kernel/`)
| Function (`file:line`) | Calls / Weight | Waste / Fix |
|---|---|---|
| `native_hal.rs:1340-1342` (`run_model`) | Calls `hydrate_claim_checks` **BEFORE** `prune_chat_wire_body` | Every >16 KiB `$bb_claim` blob is fetched & decrypted **TWICE** (once for the raw key immediately thrown away, once inside `messages`). Swap order! |
| `native_hal.rs:1149-1158` (`run_sweep`) | Emits `items` (JSON array) + `body` (stringified copy of `items`) + `text` (markdown concat) | **3x output duplication** before blackboard spilling. Drop duplicate `body`. |
| `native_hal.rs:1771-1821` (`sync_workspace_checkout`) | Base64-encodes & POSTs **every** file ≤4 MiB in `__htn_workspace_files` on **every** sandboxed step *before* checking `target_tree_hash` | O(steps × workspace_bytes) wire bloat. Send `{target_tree_hash, manifest}` first; upload only missing digests. |
| `native_hal.rs:2159-2217` (`run_harness_agent`) | Sends `agent_prompt` AND `stdin: hydrated_inputs` (which includes `messages` + `__htn_*`) | Strip `messages` & `__htn_*` from `stdin`. |
| `native_hal.rs:2476-2481` (`run_tool_bridge`) | Forwards raw `invocation.inputs` (leaking `__htn_*` metadata, not hydrating `$bb_claim`) | Strip `__htn_*` keys before MCP tool dispatch. |
| `room_worker.rs:561-574` & `native_hal.rs:2773-3009` | `teardown_run_sandboxes` ONLY called on terminal states (`Verified/Failed/RolledBack`) | **VM LEAK:** Never tears down VMs on `SUSPENDED` (72h HITL pause), `WAITING_CHILD`, inline `run_child_text`, or early `run_room` error returns! |
| `pg_rooms.rs:797-860` (`claim_due`) | 4 workers × 50ms poll × 2 SQL `UPDATE`s (including full `way_run_callbacks` TTL sweep) | **80 SQL write queries/sec on a completely idle cluster!** Move TTL sweep to a 10s singleton timer; raise idle `poll_ms` to 500–1000ms (local wake is already instant via `state.wake`). |
| `engine.rs:1795-1796` (`compose_chat_body`) | Defaults `max_tokens = 16_384` | Over-reserves budget & worst-case streaming settlement; use step-appropriate defaults (e.g., `4096` unless overridden). |

### Stage 5 — Sandbox Runtime, Agent Harnesses & LLM Gateway (`backend/app/`)
| Function (`file:line`) | Calls / Weight | Waste / Fix |
|---|---|---|
| `agent_harnesses.py:402, 628` | Appends `"\n\nStep inputs (JSON):\n" + STDIN_DATA[:24000]` onto already-interpolated `prompt` | **2x input token duplication on every single turn** (~6k wasted tokens × 12–25 turns = 72k–150k tokens/step!). |
| `agent_harnesses.py:347-397, 472` (`kell-loop`) | Zero history compaction across 12–25 turns; keeps 14k–18k char tool outputs + raw `reasoning_content` verbatim forever; `max_tokens=8192` hardcoded | Strip `reasoning_content` from `messages`; compact tool outputs older than 2–3 turns to ~500-char summary + file path. |
| `agent_harnesses.py:631, 659, 764` (`pi` → `kell-loop`) | `pi` invoked without `--max-turns`; if exit != 0 or output < 120 chars, **restarts from turn 0 in `kell-loop`**; embeds `effective_prompt` twice in script | Pass `--max-turns`; do not restart from scratch in `kell-loop` if `pi` already executed tool turns. |
| `harness_proxy.py:359-501` + `providers/chat.py:57` | Zero `prompt_cache_key` / `cache_control`; `harness_proxy` opens a fresh `httpx.AsyncClient` per turn and bypasses `parse_usage` / budget ledger | Allowlist `prompt_cache_key` in `chat.py:_PASSTHROUGH`, inject `prompt_cache_key=f"{run_id}:{step_coord}"` in `harness_proxy`, reuse pooled `http_client()`. |
| `sandbox_providers.py:711-714` (`reconcile_orphan_sandboxes`) | **ENV VAR BUG:** reads `AGENT37_API_KEY` (no `AGENT37_KEY` fallback) and `AGENT37_API_BASE` / `www.agent37.com/api` (mismatches `AGENT37_API_URL` / `api.agent37.com` at `:640,:852`) | Unify env var helper so orphan GC always hits the exact same host/key as `WarmSandboxPool`. |
| `sandbox_providers.py:1058-1070, 827-837` | Runs 32 MB `_SNAPSHOT_PACK_PY` on **every** `code==0` warm step; `_write_chunked` sends 170–500 sequential HTTP POSTs when blobs are base64-inlined | Only pack `/work` snapshot on VM eviction/provider-switch/HITL-pause; skip base64 hydration when `WARM_POOL` `tree_hash` already matches. |
| `sandbox_providers.py:698-702, 1473` (`FlySprites`) | `FlySprites` skips deletion when `run_id` is set, but `teardown_run()` only cleans `WARM_POOL` (Agent37) | Add `FlySprites` teardown to `teardown_run()`. |

---

## 3. Ranked Priority Roadmap (Highest ROI First)

| Priority | Target | Expected Savings | Effort |
|---|---|---|---|
| **P0-1** | Fix `room_runs.py:_kernel_document()` $O(K^2)$ prompt + 8-PNG vision snowballing | **60–85% input token reduction** on multi-step & PDF Ways | Medium |
| **P0-2** | Remove 2x `STDIN_DATA[:24000]` duplication + strip `reasoning_content` + compact old tool outputs in `agent_harnesses.py`, plus `prompt_cache_key` in `harness_proxy.py`/`chat.py` | **50–75% token reduction** on every Pi / `kell-loop` step | Small–Med |
| **P0-3** | Gate `auto_price.ensure_soon()` behind `KELL_AUTO_SAMPLE_RUNS=1` + stop 600ms typing `match-steps` dense/rerank + throttle `matching.py` JEV fan-out | **80–95% reduction** in hidden authoring/approval LLM & VM burn | Small–Med |
| **P0-4** | Teardown sandboxes on HITL `SUSPENDED` / `WAITING_CHILD` / inline child + fix `reconcile_orphan_sandboxes` env vars + skip per-step `_SNAPSHOT_PACK_PY` on warm VMs | **50–70% reduction** in idle VM-seconds & per-step staging latency | Small–Med |
| **P1-5** | Swap `prune_chat_wire_body` before `hydrate_claim_checks` + drop 3x `run_sweep` copy + O(1) Merkle `sync_workspace_checkout` + fix `pg_rooms.rs` 80/sec idle SQL polls | Major DB, memory, and wire-transfer savings in `htn-kernel` | Medium |
| **P1-6** | Fix `ai_review()` `max_tokens=1500` truncation loop + batch `step_checks.draft_soon()` into 1 call | Eliminates infinite 60s review retry burn & N-1 draft LLM calls | Small |
