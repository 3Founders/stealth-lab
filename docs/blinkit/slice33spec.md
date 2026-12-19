# Slice 33 — End-to-End Token, Sandbox & State-Machine Cost Optimization

> **Agents:** Read [`rules.md`](../../rules.md) before starting work and record spec status in [`progress.md`](../../progress.md).

## 1. Goal & Problem Statement

A full Weighted Finite-State Machine (WFSM) audit of Kell's `Author/Submit → Intake → Review → Catalog → Use (HTN Kernel → Sandbox → LLM Gateway)` pipeline ([`anujdocs/pipeline_token_sandbox_state_machine.md`](../../anujdocs/pipeline_token_sandbox_state_machine.md)) revealed that **most token spend, embedding/rerank spend, sandbox VM-seconds, and idle DB write load are driven by structural duplication and unclosed lifecycle leases**, rather than actual user work:

1. **$O(K^2)$ context & vision snowballing:** `room_runs.py:_kernel_document()` injects every buyer input, every prior step's full output, and all 8 rendered PDF PNGs (`{k}_pages`) into every downstream `[model]` step.
2. **2x input duplication & uncompacted multi-turn agent loops:** `agent_harnesses.py` appends `STDIN_DATA[:24000]` onto already-interpolated prompts, keeps 14–18 KB tool outputs + raw `reasoning_content` verbatim across 12–25 turns, restarts `pi` from turn 0 in `kell-loop` on failure, and sends zero prompt-caching keys.
3. **Hidden authoring & approval call storms:** `SubmitWay.tsx` fires `(1 + N_auto)` embeddings + Voyage reranks on every 600ms keystroke pause; `matching.py` fires up to **858 JEV LLM calls** on a single 10-step Way submission + approval; `review.py:996` and `api.py:218,784` bypass `KELL_AUTO_SAMPLE_RUNS=0` to launch 2 full sample runs; and `ai_review()` has a fixed `max_tokens=1500` that can trigger an infinite 60s retry loop on >15-step Ways.
4. **Sandbox leaks on non-terminal states & per-step wire bloat:** `htn-kernel` never tears down sandboxes on 72h `SUSPENDED` HITL pauses, `WAITING_CHILD`, inline `run_child_text`, or early `run_room` errors; `reconcile_orphan_sandboxes()` checks the wrong Agent37 env var (`AGENT37_API_BASE` vs `AGENT37_API_URL`); `FlySprites` has no teardown hook; `Agent37` packs a 32 MB `/work` snapshot after every `code==0` warm step; and `sync_workspace_checkout` base64-uploads every workspace file before checking `target_tree_hash`.
5. **Kernel double-hydration, 3x sweep copy & 80 idle SQL writes/sec:** `native_hal.rs` hydrates `$bb_claim` blobs before `prune_chat_wire_body`, duplicates `run_sweep` output 3x (`items` + `body` + `text`), and runs 80 SQL `UPDATE`s/sec across 4 idle room workers (`pg_rooms.rs:797-860`).

**Slice 33** systematically eliminates these six classes of waste across `/routing_kell_frontend`, `/backend`, and `/htn-kernel` while **strictly preserving** hardware microVM isolation for untrusted/networked/Pi/LaTeX execution, `KELL_RUN_TOKEN` fail-closed allowlists, and HTN escrow rollback guarantees.

---

## 2. Literature & Industry Best Practices

- **Weighted State-Machine & Dataflow Cost Modeling:** Every transition $s \to s'$ carries a weight vector $\langle \text{LLM calls}, \text{Tokens}_{\text{in/out}}, \text{Embed/Rerank}, \text{VM boots}, \text{VM-sec}, \text{DB ops} \rangle$. Optimization targets spurious transitions (typing/read/idle loops), $O(K^2)$ fan-in, boundary duplication, non-convergent retry loops, and unclosed resource leases.
- **KV-Cache Prefix Stability & Context Compaction (Anthropic / OpenAI / Manus patterns):** Keep static system prompts + tool schemas + initial task at the prefix, pass `prompt_cache_key` per `(run_id, step_coord)`, never prepend dynamic locators ahead of cached prefixes, strip chain-of-thought (`reasoning_content`) from re-sent history, and compact tool outputs older than 2–3 turns to short summaries + file paths.
- **Tiered Agent Sandboxing & Lifecycle Hygiene:** Keep hardware-isolated microVMs (Agent37 / Modal / Fly Sprites) for untrusted code, package installs, and shell harnesses; route strict `deny-all` stdlib Python to Tier-0 + content-addressed `StepResultCache`; tear down or hibernate VMs immediately on HITL `SUSPENDED` / `WAITING_CHILD` pauses instead of paying idle RAM across multi-hour waits.
- **LLM Gateway Circuit Breakers:** Maintain one unified provider registry (`app.providers.service` / `chat.py`); treat `HTTP 402 Payment Required` as an immediate billing circuit-breaker trip (zero retries on the exhausted key, instant cross-provider failover), and honor `Retry-After` + jitter on `429` without tripping healthy pools.
- **Multi-Replica Singleton Coordination:** Guard periodic background loops with non-blocking `pg_try_advisory_lock(lock_id)` so horizontal scaling never duplicates sweeps or external API calls.

---

## 3. Repository Audit & Already-Landed Baseline

Already completed and deployed on `main` (prior to Slice 33 workstreams below):
- `b4c7874b`: VM right-sizing (`1 vCPU / 2 GB` for `agent37-base`), `WARM_LEASE_TTL_S=900`, `kell-harness` → plain-Python VM reuse, Tier-0 pure-Python fast path (`KELL_SANDBOX_TIER0_ENABLED=1`), `StepResultCache` (`KELL_SANDBOX_STEP_CACHE=1`), `FlySprites` adapter, `start_orphan_reconciler(pool)`.
- `1874a55f`: Respect Agent37 `idle_timeout_seconds >= 300` API floor.
- `d9878879`: Disabled boot-time `sample_runs` backfill in `auto_price.sweep_unpriced()`, defaulted legacy `run_sandbox.enabled()` to `off`, unified `harness_proxy.py` `/v1/chat/completions` onto governed provider registry with immediate `402` billing circuit-breaker failover to Z.AI, and added `pg_try_advisory_lock` to `_auto_price_sweep_loop` (`714001`) and `reconcile_orphan_sandboxes` (`714002`).

---

## 4. Slice 33 Workstreams (Ordered by ROI)

### Workstream P0-1 — Eliminate $O(K^2)$ Context & Vision Snowballing (`backend/app/services/room_runs.py`)
- **Target:** `room_runs.py:_kernel_document()` (`:910-912`, `:1239-1275`) and `_start_on_kernel()` (`:659-665`, `:1411-1463`).
- **Changes:**
  1. **Scoped step bindings:** Only interpolate and bind `buyer_inputs` and `prior_outputs` (`step_*`) that are actually referenced in the step's prompt/inputs/bindings (or fall back to immediate upstream dependencies `depends_on` when no explicit references exist), rather than dumping all $1..k-1$ outputs into step $k$.
  2. **Scoped vision attachments:** Attach rendered PDF PNGs (`{k}_pages`, up to 8 images) ONLY to steps that explicitly reference the uploaded file or are the first extraction/vision step — never forward 8 PNGs to every downstream text synthesis step.
  3. **Restore `way_tiers.enforce()` input cap** on the kernel path (currently unreachable dead code at `:659-665` below `if _use_kernel(): return ...`).
- **Invariant:** No step loses access to any variable it explicitly references (`{{var}}`, `input_bindings`, or `reads:`).

### Workstream P0-2 — Agent Harness 2x Deduplication, History Compaction & Prompt Caching (`backend/app/services/agent_harnesses.py`, `backend/app/api/harness_proxy.py`, `backend/app/providers/chat.py`)
- **Target:** `agent_harnesses.py:347-520, 628-670, 755-777`; `harness_proxy.py:359-501`; `providers/chat.py:53, 57`.
- **Changes:**
  1. **Remove 2x input duplication (`:402`, `:628`):** Do NOT append `"\n\nStep inputs (JSON):\n" + STDIN_DATA[:24000]` to `prompt` when the keys are already interpolated into `prompt` (only append unreferenced non-`__htn_*` keys, capped cleanly).
  2. **Compact multi-turn `kell-loop` history (`:347-397`, `:472`):**
     - Strip `reasoning_content` from assistant `msg` before appending to `messages`.
     - Compact tool outputs older than 2–3 turns to a ≤500-char head/tail preview + `/tmp` spill file pointer so the model can re-read if needed without paying 14–18 KB/turn for 20 turns.
  3. **Bound `pi` CLI & stop turn-0 double-spend (`:631`, `:659`, `:764`):**
     - Pass explicit `--max-turns` to `pi` CLI.
     - Do NOT restart the full task from turn 0 in `kell-loop` if `pi` already executed tool turns (only fall back to `kell-loop` when `pi` binary is missing / fails before turn 1).
     - Stop embedding `effective_prompt` twice in the generated launcher script (`:764`).
  4. **Enable prompt caching & pooled HTTP (`harness_proxy.py`, `chat.py`):**
     - Allowlist `prompt_cache_key` in `chat.py:_PASSTHROUGH` (`:57`) and inject `prompt_cache_key=f"{run_id}:{step_coord}"` in `harness_proxy.py`.
     - Reuse a shared pooled `httpx.AsyncClient` in `harness_proxy.py` (eliminate per-turn TCP+TLS handshakes) and record `parse_usage()` telemetry.
     - Lower `DEFAULT_MAX_TOKENS` in `chat.py:53` (and `engine.rs:1795`) from `16384` to `4096` (or step-declared override) to eliminate 4x budget over-reservation.

### Workstream P0-3 — Throttle Authoring, Goal-Matching & Approval Call Storms (`routing_kell_frontend/`, `backend/app/submissions/`, `backend/app/services/auto_price.py`)
- **Target:** `SubmitWay.tsx:285-354`; `CreatorStudio.tsx:832-838`; `matching.py:93-200`; `review.py:680,734-780,996`; `auto_price.py:395-418`; `step_checks.py:309-367`; `way_thumbnails.py`; `feed_projection.py:430`.
- **Changes:**
  1. **Gate `auto_price.ensure_soon()` itself behind `_auto_sample_runs_enabled()`** (`auto_price.py:395`): Currently `review.py:996`, `api.py:218`, and `api.py:784` bypass `KELL_AUTO_SAMPLE_RUNS=0` and launch 2 full sample runs (up to ₹5,000 cap).
  2. **Stop typing-triggered dense embeddings + Voyage reranks (`SubmitWay.tsx:310-354`, `step_library.py:929-1108`):** Use BM25/trigram-only during 600ms typing debounces; run dense embeddings + Voyage `rerank-2-lite` only on blur or explicit button click.
  3. **Compute `preview` mode locally (`SubmitWay.tsx:285-291`)** and remove the redundant `api.saveInputs()` loop in `CreatorStudio.tsx:832-838`.
  4. **Throttle `matching.py` JEV fan-out (up to 858 JEV calls per 10-step Way):**
     - Add cosine/trigram similarity thresholds before invoking 3-way `VotingJEV`.
     - Skip synchronous `place_goal()` (60 JEV calls/goal) for step-level child goals during approval; move hierarchy placement to an async background reconciler.
  5. **Fix `ai_review()` `max_tokens=1500` infinite retry bug (`review.py:680, 734-762`):** Scale `max_tokens` with `len(steps)` (e.g., `min(8192, max(1500, 200 * len(steps)))`) and cap per-step prompt text sent to the reviewer so >15-step Ways never truncate JSON and loop every 60s.
  6. **Batch `step_checks.draft_soon()` (`step_checks.py:328-361`):** Replace $N$ sequential LLM calls with 1 batched JSON call per Way, skipping steps that already declare `- check:`.
  7. **Stop thumbnail generation on read paths (`api.py:765`, `public_catalog.py:277`)** and scope `feed_projection.sync_for_submission:430` to `refresh_output_previews(pool, parent_procedure_id)`.

### Workstream P0-4 — Sandbox Lifecycle Closure & Per-Step Snapshot Pruning (`htn-kernel/`, `backend/app/services/sandbox_providers.py`)
- **Target:** `room_worker.rs:215-409, 462-507, 561-574`; `native_hal.rs:2773-3009`; `sandbox_providers.py:698-715, 827-837, 1058-1070, 1473`; `agent_harnesses.py:80-187`.
- **Changes:**
  1. **Teardown VMs on non-terminal pauses & leaks:**
     - Call `state.hal.teardown_run_sandboxes(&run_id)` when parking in `SUSPENDED` (72h HITL pause) or `WAITING_CHILD` (`room_worker.rs:462-507`), on early `run_room` failure returns (`:215-409`), and on exit from inline `run_child_text` (`native_hal.rs:2998`).
     - Add `FlySprites` cleanup to `teardown_run()` (`sandbox_providers.py:698-702`).
  2. **Fix `reconcile_orphan_sandboxes()` env-var mismatch (`sandbox_providers.py:711-714`):** Use the same `_env("AGENT37_API_KEY", "AGENT37_KEY")` and `_env("AGENT37_API_URL", "AGENT37_API_BASE") or "https://api.agent37.com"` helpers used by `WarmSandboxPool`.
  3. **Skip unconditional 32 MB `_SNAPSHOT_PACK_PY` on healthy warm VMs (`sandbox_providers.py:1058-1070`):** Only pack `/work` snapshots when a VM is being evicted/recycled, transitioning providers/zones, or entering `SUSPENDED` pause.
  4. **Skip base64 workspace hydration when warm VM matches `tree_hash` (`agent_harnesses.py:80-187`):** Eliminates 170–500 sequential `_write_chunked()` HTTP POSTs per step.

### Workstream P1-5 — `htn-kernel` Wire Pruning, Merkle Checkout & Idle DB Load (`htn-kernel/`)
- **Target:** `native_hal.rs:1149-1158, 1340-1382, 1771-1821, 2159-2217, 2476-2481`; `pg_rooms.rs:797-860`; `room_worker.rs:71-82, 154-160`; `engine.rs:1279-1282`; `runner.rs:913-917`.
- **Changes:**
  1. **Prune before hydrate in `run_model` (`native_hal.rs:1340-1342`):** Run `prune_chat_wire_body` before `hydrate_claim_checks` (or hydrate only `messages` + image keys) so >16 KiB blobs are fetched/decrypted once instead of twice.
  2. **Eliminate 3x `run_sweep` output duplication (`native_hal.rs:1149-1158`):** Remove duplicate stringified `body` copy of `items`.
  3. **True O(1) Merkle `sync_workspace_checkout` (`native_hal.rs:1771-1821`):** Send `{run_id, network, target_tree_hash, manifest}` first; only upload missing blob digests.
  4. **Strip `messages` & `__htn_*` from `run_harness_agent` `stdin` (`:2211`) and `__htn_*` from `run_tool_bridge` `arguments` (`:2478`).**
  5. **Decouple TTL sweep from `claim_due` & relax idle worker poll (`pg_rooms.rs:812-827`, `room_worker.rs:71-82`):** Move `way_run_callbacks` TTL expiry `UPDATE` to a single 10s background task and raise idle `poll_ms` from `50ms` to `500ms–1000ms` (local wakeups remain instant via `state.wake.notified()`), cutting idle DB writes by ~99%.
  6. **Scoped `assert:` clone (`engine.rs:1279-1282`) & pass `room_id` into `spill_large_fields` (`runner.rs:913-917`).**

---

## 5. Non-Negotiable Guardrails (What Must NOT Be Weakened)

- **MicroVM isolation stays intact** for all `public_only`, package-install, shell, Pi, and LaTeX steps (Tier-0 in-process execution remains strictly `deny-all` stdlib-only).
- **`KELL_RUN_TOKEN` HMAC verification & fail-closed `allowed_model_listings` / `allowed_tool_registrations`** remain enforced on every proxied call.
- **HTN escrow settlement & rollback** semantics remain unchanged.

---

## 6. Expected Impact & Verification Criteria

| Metric | Before Slice 33 | Target After Slice 33 |
|---|---|---|
| Multi-step `[model]` input tokens (10–16 step Way) | $O(K^2)$ + 8 PNGs/step | **−60% to −85%** (scoped bindings + vision on extraction step only) |
| Pi / `kell-loop` step tokens (12–25 turns) | 2x input + uncompacted 18 KB tools + `reasoning_content` + 0% cache | **−50% to −75%** (1x input + compaction + `prompt_cache_key`) |
| Authoring + approval hidden LLM/embed calls (10-step Way) | Up to 858 JEV + typing embeds/reranks + 2 full sample runs | **−80% to −95%** |
| Idle VM-seconds & per-step Agent37 HTTP overhead | VMs alive across 72h HITL; 32 MB snapshot/step; 170+ chunked POSTs | **0 VMs on HITL pause**, **0 snapshots on healthy warm steps**, O(1) checkout |
| Idle `htn-kernel` Postgres write load | ~80 `UPDATE`s/sec (4 workers × 50ms × 2) | **<1 `UPDATE`/sec** when idle |

### Acceptance Tests
1. **Backend unit tests (`pytest`):**
   - `_kernel_document()` binds only referenced inputs/prior outputs and attaches `{k}_pages` only to vision/extraction steps.
   - `agent_harnesses.py` does not duplicate `prompt` inputs in `STDIN_DATA`, strips `reasoning_content`, compacts tool outputs older than 2 turns, and passes `--max-turns` to `pi`.
   - `harness_proxy.py` injects `prompt_cache_key` and fails over immediately on `402`.
   - `auto_price.ensure_soon()` respects `KELL_AUTO_SAMPLE_RUNS=0`; `ai_review()` scales `max_tokens` for >15-step Ways; `reconcile_orphan_sandboxes()` honors `AGENT37_API_URL` and `AGENT37_KEY`.
2. **Kernel unit tests (`cargo test`):**
   - `run_model` hydrates each `$bb_claim` digest at most once.
   - `run_sweep` omits duplicate `body`; `run_tool_bridge` strips `__htn_*` keys.
   - `room_worker` invokes `teardown_run_sandboxes` on `SUSPENDED` HITL park and inline `run_child_text` exit.
3. **Live E2E verification:**
   - Re-run **Any Subject College exam prep** (16 steps) and **Rigorous Research Pipeline** (14 steps + Step 7 HITL pause) on live Railway `kell-mcp` + `kell-kernel`, confirming:
     - `0` Agent37 VMs alive during Step 7 HITL pause and post-run.
     - Measurable drop in total `llm_spend` input tokens and wall-clock latency vs. pre-Slice 33 baselines.

---

## 7. Extreme SOTA Optimization Playbook (2025–2026 Frontier Research)

Beyond the immediate P0/P1 fixes above, below are the **frontier SOTA techniques** researched for each workstream to push Kell's token, latency, and sandbox efficiency to the theoretical floor:

### 7.1 P0-1 Extreme: Selective Page Routing + Edge-Specific Prompt Compression (`LLMLingua-2`)
| Technique | Mechanism & Evidence | How to Apply in Kell | Expected Extreme Gain |
|---|---|---|---|
| **Selective PDF Page Routing + Dynamic Resolution** | Tiered document parsing: fast text extractor (`PyMuPDF`) scores per-page text density & image/table bounding boxes; clean text pages stay 100% text, and **only** visually dense pages (charts, complex tables, scans) are rendered to PNG/VLM (or indexed with ColPali/ColQwen late-interaction patches) at content-adaptive DPI. | Upgrade `room_runs.py:_needs_pdf_vision_fallback()` from document-level to **per-page selective routing** (skip clean text pages; render complex pages at 110–150 DPI dynamically) and attach `{k}_pages` strictly to vision/extraction steps. | **−60% to −80%** VLM image tokens on mixed PDFs. |
| **Edge-Specific Prompt Compression (`LLMLingua-2`)** | Microsoft Research's distilled bidirectional token classifier (`XLM-RoBERTa-large` / `mBERT`) strips redundant prose tokens **2x–6x** at 3x–6x lower latency than perplexity compressors, while preserving JSON/code syntax via `force_tokens=['\n', '{', '}', '[', ']', ':', '"']`. | Add an optional pre-model edge compressor in `room_runs.py` / `native_hal.rs` for unstructured RAG/GitHub/PDF prose >8 KiB (never applied to JSON schemas, code diffs, or tool outputs). | **2x–4x** additional token cut on long prose inputs without accuracy loss. |
| **Strict DAG Variable Slicing** | Modern DAG orchestrators pass only exact upstream variable slices (`reads:` / `depends_on`), preventing "context rot" (30–60pt multi-hop accuracy drop before context limit). | Replace linear `prior_outputs` accumulation in `_kernel_document()` with exact dependency-graph slicing. | Eliminates $O(K^2)$ growth → $O(K)$ linear scaling. |

### 7.2 P0-2 Extreme: Observation Masking, Radix KV-Caching & Deferred/Code-Mode Tools
| Technique | Mechanism & Evidence | How to Apply in Kell | Expected Extreme Gain |
|---|---|---|---|
| **NeurIPS "Complexity Trap" Observation Masking** | NeurIPS research (*The Complexity Trap*) proved simple **observation masking** (replacing old bulky tool outputs with compact pointers) matches or beats LLM summarization on SWE-bench at **$0 extra LLM cost** while keeping exact error traces and avoiding KV-cache invalidation. | In `agent_harnesses.py:build_kell_loop_script()`, mask tool outputs older than 2–3 turns to a ≤500-char head/tail + `/tmp/turn_N.log` file pointer, and strip `reasoning_content` from all past assistant messages. | **−50% to −70%** cumulative tokens on 12–25 turn trajectories; **$0** summarizer cost. |
| **Prefix-Frozen Radix KV-Caching (`prompt_cache_key` + `prompt_cache_options`)** | DeepInfra natively supports `prompt_cache_key` + `prompt_cache_options: {"ttl": "5m"|"1h"}`; Z.AI GLM-5 supports implicit session context caching (`prompt_tokens_details.cached_tokens`); OpenAI/SGLang RadixAttention give **50%–90% input discounts**. | Keep system prompt + tool schemas + initial task strictly immutable at token 0; **append** (never prepend!) dynamic locators (`native_hal.rs:1350`) and progressive disclosure at the tail; pass `prompt_cache_key=f"{run_id}:{step_coord}"` + `prompt_cache_options={"ttl": "5m"}` in `harness_proxy.py` and `chat.py`. | **50%–90%** discount on cached multi-turn prefixes + lower TTFT. |
| **Anthropic "Tool Search Tool" (Deferred Tool Loading)** | Instead of injecting 30–100+ MCP JSON tool schemas upfront, expose 1 lightweight BM25 `tool_search` tool + core tools; dynamically expand ≤5 matched tool schemas on demand (Anthropic reported **−85%** tool tokens and **+25–39%** tool-selection accuracy). | In `harness_proxy.py` (`/mcp` `tools/list`), when `len(allowed_tools) > 10`, expose a `kell__tool_search` meta-tool and load matched tool schemas lazily. | **−85%** MCP schema overhead on tool-heavy Ways. |
| **Cloudflare "Code Mode" (Programmatic Tool Execution)** | Replace sequential N-turn tool loops with 2 tools (`search()` + `execute()`) where the LLM writes a single short script calling typed SDK wrappers in a sandbox (**−99%** schema overhead, 1 LLM turn instead of 15). | For Ways chaining multiple proxied MCP tools inside a Pi/sandbox step, generate a tiny typed Python helper module (`kell_tools.py`) in `/work` so the agent loops/filters in Python instead of burning 10 LLM round-trips. | **−80% to −99%** tool-loop turns & schema tokens. |
| **Subagent Context Isolation** | Offload messy exploratory searches/debugging to disposable subagents so dead-end tool logs never pollute the parent step's KV cache. | Already native to Kell's `[procedure]` sub-Ways — ensure sub-Ways return only distilled `outputs_json`, never raw trajectory logs. | Prevents context rot across multi-stage Ways. |

### 7.3 P0-3 Extreme: 4-Stage Cascading Retrieval (Eliminating LLM Judges)
| Technique | Mechanism & Evidence | How to Apply in Kell | Expected Extreme Gain |
|---|---|---|---|
| **BM25 + Matryoshka (256d) → ColBERT (MaxSim) → Adaptive Thresholds** | Multi-stage cascade: (1) BM25 + truncated 256d Matryoshka vectors retrieve top 100 in ~20ms; (2) full-dim Matryoshka prunes to top 30 in ~5ms; (3) ColBERT late-interaction (`MaxSim`) scores token-level matches in ~20ms; (4) **early-exit thresholds ($\tau_{\text{high}}, \tau_{\text{low}}$)** accept clear matches and reject clear non-matches at **0 LLM calls**. | Replace unconditional 3-way `VotingJEV` in `matching.py` (`resolve_goal` & `place_goal`) with a cascading threshold gate: invoke 1-shot JEV **only** when similarity lands in the narrow ambiguous band ($\tau_{\text{low}} < s < \tau_{\text{high}}$). | **−90% to −98%** JEV LLM calls on submission & approval (<80ms latency). |
| **Zero-RPC / Zero-Embed Live Typing** | Local lexical/trigram matching while typing; dense + cross-encoder strictly on blur or explicit action. | `SubmitWay.tsx`: compute `preview` locally, use BM25/trigram for `match-steps` while typing. | **−95%** Studio embedding & Voyage rerank spend. |

### 7.4 P0-4 Extreme: 3-Tier Sandbox Pyramid (Wasmtime + Firecracker UFFD + CoW OverlayFS)
| Technique | Mechanism & Evidence | How to Apply in Kell | Expected Extreme Gain |
|---|---|---|---|
| **Wasmtime Component Model (WIT / Pyodide) for Tier-0.5** | Sub-millisecond (`<1ms`) cold starts, deny-by-default capability isolation, linear memory sandbox, 1000x packing density vs. microVMs. | Expand Kell's Tier-0 pure-Python fast path to a **Wasmtime / Pyodide** worker for untrusted `deny-all` Python/JS data transforms that need non-stdlib pure-Python packages (`pydantic`, `jsonschema`, `numpy`) without booting a Linux VM. | **<1ms** cold start, **~$0** compute for 40–60% of script steps. |
| **Firecracker + UFFD (`userfaultfd`) Lazy Snapshots + EROFS/OverlayFS CoW** | Pre-warmed base microVMs frozen via CRIU/Firecracker snapshots and restored lazily via Linux `userfaultfd` demand-paging achieve **20–50ms cold starts**; read-only `EROFS` base + ephemeral `tmpfs` OverlayFS cuts host RAM pressure by **~75%**. | Adopt `FlySprites` / Firecracker-UFFD pause-resume as primary provider for stateful coding steps, hibernating to **$0 idle RAM** immediately on HITL `SUSPENDED` / `WAITING_CHILD` / LLM-only tails. | **−70% to −90%** idle VM RAM billing + **20–50ms** resume. |
| **VM-less In-Process `kell-loop` for Web/MCP-Only Steps** | Steps that only call `web_search`, `web_fetch`, and proxied MCP tools (zero bash/filesystem) don't need a 2 vCPU / 4 GB Linux VM sitting idle across 12–25 LLM turns. | Route tool-only `[model]` harness steps to an in-process async `kell-loop` controller on `kell-mcp` (still enforcing `KELL_RUN_TOKEN` & `url_guard`). | **100% VM elimination** for research/web-only agent steps. |

### 7.5 P1-5 Extreme: Zero-Poll Postgres `LISTEN/NOTIFY` + Merkle `zstd` Delta Sync
| Technique | Mechanism & Evidence | How to Apply in Kell | Expected Extreme Gain |
|---|---|---|---|
| **Postgres `LISTEN/NOTIFY` + `FOR UPDATE SKIP LOCKED` + Separate Reaper** | Industry pattern (River, Graphile Worker RS): Postgres `AFTER INSERT/UPDATE` trigger fires `NOTIFY htn_room_due`; sleeping Rust `sqlx::PgListener` wakes in **<2ms** and claims via `SKIP LOCKED`, backed by a 5–10s safety poll, a separate 10s lease/TTL reaper, and tuned `autovacuum` on `way_runs`. | Replace 4×50ms polling in `htn-server/src/room_worker.rs` + `pg_rooms.rs` with `PgListener` + 5s fallback poll + dedicated 10s `way_run_callbacks` TTL reaper. | **−99%** idle DB write load (`80/s` → `<0.2/s`) + faster wakeups. |
| **Content-Addressed Merkle Tree + `zstd` Binary Delta Sync** | Compare root Merkle hash first (O(1) no-op on match); compute minimal diff against baseline and stream only missing SHA-256 chunks compressed with `zstd` (fast decompression). | Upgrade `native_hal.rs:sync_workspace_checkout` + `sandbox_providers.py` to hash-first handshake + `zstd`-compressed delta payloads instead of full base64 uploads on every step. | **−90% to −99%** workspace transfer bytes & HTTP POSTs (170+ → 1–2). |
| **Zero-Copy Rust Wire Pruning (`serde_json::RawValue`)** | Prune unneeded blackboard fields *before* hydrating `$bb_claim` blobs and avoid cloning full `doc.fields` maps during `assert:` evaluation. | Swap `prune_chat_wire_body` before `hydrate_claim_checks` (`native_hal.rs:1340`) and scope `assert:` `merged` map to `projection::reads_of(assert)`. | **−50%** blob fetches/decrypts & lower Rust heap allocations. |

