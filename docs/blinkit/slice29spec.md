# Slice 29 — Unified Semantic Composition & Bandit Recommendation Engine (Hybrid `pgvector` + `ts_rank`, Cross-Encoder Reranking, UCB1 Exploration, & Creator Studio / Room Rail Wiring)

> **Agents:** Read [`rules.md`](../../rules.md) before starting work and record implementation progress in [`progress.md`](../../progress.md).

**Status:** Specification  
**Date:** 2026-12-16  
**Builds on:** Slice 09 (`backend/app/services/recommendations.py` — UCB1 exploration + creator diversity), Slice 23 (`backend/app/submissions/step_library.py` & `backend/db/279_procedure_signatures.sql` — Hoogle/Loogle signature index), `backend/app/services/embeddings.py` (`Embedder` + `to_pgvector`), and `htn-kernel` recursive `[procedure]` execution with escrow slicing.  
**Scope:**
- `backend/db/282_procedure_signatures_embeddings_and_events.sql` (new)
- `backend/app/submissions/step_library.py` (upgrade to real hybrid retrieval + rerank + UCB1 + `/proc/` URLs)
- `backend/app/services/recommendations.py` (unify UCB1/diversity ranker + add public `output_types -> input_types` chaining)
- `backend/app/mcp_server/submission_routes.py` (wire `Embedder` + reuse telemetry endpoint)
- `routing_kell_frontend/lib/submissions-api.ts` (add reuse event logging + `/proc/` pinned refs)
- `routing_kell_frontend/components/studio/CreatorStudio.tsx` & `WayListingEditor.tsx` (1-click "Reuse verified service" cards)
- `routing_kell_frontend/components/chat/RoomRail.tsx` (surface "Chains from this run's outputs" badge)

---

## 1. Problem Statement & Audit of Current Gaps

Today, Kell has **two separate, half-connected matching/recommendation subsystems**:

1. **Upload-Time Step Matcher — Slice 23 (`step_library.py`):**
   - **No real semantic search:** What `step_library.py` labels `sem` is bag-of-words token cosine (`_cosine_counter`), not dense vector embeddings. Paraphrases (*"Audit codebase for SSRF & IDOR"* vs. *"Offensive security scan of GitHub repo"*) miss completely.
   - **Unused Postgres FTS:** `procedure_signatures.search_tsv` exists in `279_procedure_signatures.sql` but is never queried in `match_steps()`; lexical scoring falls back to title token Jaccard in Python over a hardcoded `LIMIT 300`.
   - **No precision reranker:** Generic verbs (*"Generate PDF report"*, *"Analyze competitors"*) combined with coarse `text -> pdf` types produce false positives.
   - **No cold-start exploration:** Wilson lower bound penalizes newly published verified services (`verified_runs = 0`), causing winner-take-all lock-in.
   - **Frontend not wired & stale URLs:** `submissions-api.ts` exposes `matchSteps()`, but no Creator Studio component calls it yet, and `step_library.py` still emits `/way/{sub_id}` instead of `/proc/{sub_id}`.

2. **Room Discovery Rail — Slice 09 (`recommendations.py`):**
   - Already implements **UCB1 cold-start exploration**, a **reserved exploration slot**, **per-creator diversity**, and **strict public-only privacy** (never inspects private blobs, fields, or chat messages).
   - However, candidate generation only filters by `goal_id` / `goal_hierarchy` + popularity — it ignores **type-directed composability** (which public services accept the `output_types` that the current procedure produces).

**Core Design Thesis:** Unify Slice 23 and Slice 09 into **one 4-stage Semantic + Type-Directed + Bandit Composition Engine** that powers both:
- **Authoring-time composition** (Creator Studio 1-click step reuse — opt-in, never silent auto-deduplication), and
- **Execution-time chaining** (Room Rail "Next service to run" — strictly public signals).

---

## 2. Literature Foundations

The architecture directly implements the consensus 2024–2026 literature on agent skill libraries and workflow composition:

1. **Voyager & Agent Workflow Memory (AWM, ICML 2025):** Reusable procedural skills/workflows must be retrieved by generalized task intent, not brittle exact strings.
2. **Retrieval ≠ Actionability (ToolRAG & Type-Directed Synthesis — Hoogle/Loogle/Prospector):** Dense cosine similarity retrieves topically similar items that fail to compose structurally. Constraining retrieval with **I/O type signatures** (`input_types -> output_types`) eliminates invalid compositions before reranking.
3. **Hybrid Retrieval + Cross-Encoder Reranking (Robertson & Zaragoza BM25 + Dense RRF + Nogueira & Cho):** Fusing sparse lexical (`ts_rank`) and dense vector (`pgvector`) rankings via scale-free **Reciprocal Rank Fusion ($k=60$)** maximizes recall; a joint **Cross-Encoder / fast-LLM reranker** over the top $K$ candidates maximizes precision.
4. **SkillComposer & SkillOps (2026):**
   - Separate **upload-time human-confirmed reuse** from **library-time maintenance**. Never silently overwrite an author's step with a fuzzy match; instead surface 1-click suggestions with pre-wired I/O bindings, and run a periodic background clustering job (`SkillOps`) to detect near-duplicate public procedures for curator/author consolidation.
5. **Contextual / Cold-Start Bandits (UCB1):** Newly verified L2/L3 primitives need an explicit exploration bonus and reserved slot so the Agentic Web compounds rather than ossifying around the first procedure uploaded.

---

## 3. Unified 4-Stage Architecture

```mermaid
flowchart LR
    Q["Query Context\n(Studio step intent + upstream types\nOR Room procedure public output_types)"]
    T1["Tier 1 Fast Path (exact?)\nExact locator digest / tool handle /\nnormalized title (<10ms)"]
    S1A["Stage 1A: Sparse FTS\nPostgres ts_rank(search_tsv)"]
    S1B["Stage 1B: Dense Vector\npgvector HNSW cosine\n(Embedder input_type='query')"]
    RRF["Reciprocal Rank Fusion\n(k = 60, top-40)"]
    S2["Stage 2: Type-Directed Filter\nio_compatibility + bipartite\nkey binding (Loogle)"]
    S3["Stage 3: Precision Reranker\nFast-LLM / Cross-Encoder\nfunctional equivalence (top-12 -> top-4)"]
    S4["Stage 4: Bandit + Quality Rank\nrecommendations.rank():\nWilson pass_rate + UCB1 cold-start\n+ 1-per-creator diversity"]
    OUT1["Creator Studio UI\n1-click [Reuse] pill\n-> /proc/<id>@<hash>"]
    OUT2["Room Rail UI\nNext composable service\n(public signals only)"]
    LOG["way_recommendation_events\n(shown / reused / started / dismissed)"]

    Q --> T1
    T1 -->|"exact hit"| S4
    Q --> S1A --> RRF
    Q --> S1B --> RRF
    RRF --> S2 --> S3 --> S4
    S4 --> OUT1 --> LOG
    S4 --> OUT2 --> LOG
    LOG -->|"bandit feedback"| S4
```

---

## 4. Component-by-Component Specification

### Component A — Schema & Embedding Index (`backend/db/282_procedure_signatures_embeddings_and_events.sql`)

Extend `procedure_signatures` (from `279_procedure_signatures.sql`) with dense vector search and creator attribution, and extend `way_recommendation_events` to capture step-reuse bandit feedback:

```sql
-- 282_procedure_signatures_embeddings_and_events.sql
-- Slice 29: Dense embeddings on procedure_signatures + unified bandit telemetry.

ALTER TABLE procedure_signatures
    ADD COLUMN IF NOT EXISTS embedding       VECTOR(1024),
    ADD COLUMN IF NOT EXISTS embedding_model TEXT,
    ADD COLUMN IF NOT EXISTS creator_user_id TEXT;

CREATE INDEX IF NOT EXISTS idx_proc_sig_embedding_hnsw
    ON procedure_signatures
    USING hnsw (embedding vector_cosine_ops)
    WHERE yanked_at IS NULL AND embedding IS NOT NULL;

ALTER TABLE way_recommendation_events
    ADD COLUMN IF NOT EXISTS surface TEXT NOT NULL DEFAULT 'room_rail';

-- Allow studio_step_reuse outcomes ('reused', 'dismissed') alongside room_rail ('shown', 'started').
CREATE INDEX IF NOT EXISTS idx_way_rec_events_surface_rec
    ON way_recommendation_events (surface, recommended_id, event_kind);
```

**Embedding provenance rule (matching `app/services/embeddings.py`):**
- On index/publish (`upsert_signature`), call `embedder.embed_one(doc_text, input_type="document")` and persist both `embedding` and `embedding_model`.
- On query (`match_steps`), call `embedder.embed_one(query_text, input_type="query")` and filter vector distance to rows where `embedding_model = $model` so vectors from mismatched embedding spaces are never compared.
- **Graceful degradation:** If `embedder` is unconfigured or times out (>800ms), fall back cleanly to `ts_rank(search_tsv)` + token cosine without failing the request.

---

### Component B — Upgraded 4-Stage Matcher (`backend/app/submissions/step_library.py`)

1. **Stage 1 (SQL Hybrid Retrieval — replaces `LIMIT 300` full scan):**
   - Run two indexed Postgres queries (or one CTE) over `procedure_signatures WHERE yanked_at IS NULL`:
     - **Sparse branch:** Top 40 by `ts_rank_cd(search_tsv, websearch_to_tsquery('english', $q))`.
     - **Dense branch:** Top 40 by `1 - (embedding <=> $vec::vector)` where `embedding_model = $model`.
     - **Tier-1 Exact branch:** Direct indexed lookup on `normalized_title = $norm`, `locator_digests && $locs`, or `tool_handles = $tools AND step_count = 1`.
   - Fuse Sparse + Dense ranks with **Reciprocal Rank Fusion ($k = 60$)**.
2. **Stage 2 (Type-Directed Filter & Bipartite Binding):**
   - Score `io_compatibility(query_in, query_out, cand_in, cand_out)` and compute `compute_io_bindings(available_inputs, step_outputs, cand_in_keys, cand_out_keys)`.
   - Reject candidates whose required `input_types` cannot be satisfied by the parent procedure's available upstream artifacts (unless `confidence == "exact"`).
3. **Stage 3 (Precision Reranker — Top-12 → Top-3):**
   - Skip for Tier-1 `exact` hits (`score = 1.0`).
   - For non-exact candidates passing Stage 2, run a single batched, low-latency fast-model / cross-encoder call (budget cap: <300ms, timeout-guarded) scoring each candidate `0.0..1.0` on **functional equivalence** (same goal, compatible inputs/outputs, no conflicting side effects).
   - Drop candidates below `MIN_EQUIVALENCE_SCORE = 0.65`.
4. **Stage 4 (Bandit & Reliability Ranking via `recommendations.rank()`):**
   - Join public impression/reuse counts from `way_recommendation_events WHERE surface = 'studio_step_reuse'`.
   - Pass surviving candidates through `recommendations.rank()` (UCB1 cold-start exploration for newly verified services with `< 20` impressions + 1-per-creator diversity cap) combined with Wilson lower bound on `pass_rate` / `verified_runs`.
5. **Canonical URLs:**
   - Replace `/way/{sub_id}` with `/proc/{sub_id}` and pinned refs `/proc/{sub_id}@{proc_id[:8]}` across all responses.

---

### Component C — Room Rail Type-Directed Chaining (`backend/app/services/recommendations.py`)

Upgrade `for_room()` while preserving its **strict privacy invariant** (never reads private blobs, field values, or chat messages):
1. Read only the **public** procedure's `procedure_signatures.output_types` for the room's `procedure_id`.
2. In addition to `goal_hierarchy` candidates, retrieve public verified procedures whose `input_types` overlap the current procedure's `output_types` (e.g., an *Offensive Security Audit* emitting `findings_json` + `pdf` recommends *Code-Backed SIG-Lite Completer* which accepts `findings_json`).
3. Rank the merged candidate pool with the existing `rank()` (UCB1 + reserved exploration slot + 1-per-creator diversity) and tag type-chained cards with `"chain_reason": "Accepts <type> from this run"`.

---

### Component D — Creator Studio 1-Click Reuse UI (`routing_kell_frontend`)

1. **Debounced Live Matching (`CreatorStudio.tsx` & `WayListingEditor.tsx`):**
   - Whenever an author uploads/pastes a `procedure.md` or edits step titles/prompts (debounced 900ms), call `submissionsApi.matchSteps({ title, description, steps, exclude_submission_id })` non-blockingly.
   - Never block upload or auto-rewrite steps silently.
2. **Inline Per-Step Reuse Pill:**
   - On any step with a match (`exact`, `strong`, or `exploration_slot`), render a compact banner inside the step card:
     - Service title, verified badge, pass rate (`94% across 38 runs`), price, match reason, and preview of auto-mapped `inputs:` / `outputs:`.
     - Actions: **`Reuse this service`** (1-click rewrite), **`Preview`** (opens `/proc/{sub_id}` in new tab), and **`Keep mine`** (dismisses and logs `dismissed`).
3. **1-Click Rewrite in `studio-markdown.ts`:**
   - Clicking **`Reuse this service`** rewrites step `N` cleanly into:
     ```markdown
     N. [Original Step Title][procedure][https://kell.org.in/proc/<sub_id>@<hash>]
        - inputs: <auto-mapped parent keys>
        - outputs: <auto-mapped output keys>
     ```
   - Logs `{ surface: "studio_step_reuse", recommended_id, event_kind: "reused" }` to `POST /v1/goals/submissions/reuse-events` (and logs `shown` once per displayed suggestion).

---

### Component E — Library-Time `SkillOps` Deduplication Audit (Background Job)

Separate from upload-time suggestions, run a periodic offline job (`python -m app.submissions.step_library --audit-duplicates`):
1. Pairwise-compare active `procedure_signatures` via HNSW nearest neighbors (`cosine >= 0.92` AND `io_compatibility >= 0.85`).
2. Emit a curated cluster report (`duplicate_clusters` JSON / admin review queue) showing canonical winner (highest Wilson lower bound + verified runs) vs. redundant clones.
3. Never auto-delete; use **yank-not-delete** (`yanked_at = now()`) so existing pinned parents (`@<hash>`) keep running cleanly while new uploads stop matching deprecated clones.

---

## 5. Invariants & Constraints

1. **No Silent Auto-Deduplication:** An uploaded step is *never* silently replaced by another author's procedure without explicit author confirmation.
2. **Strict Privacy on Room Rail:** `recommendations.for_room()` may read *only* public `procedures`, `procedure_signatures`, `goal_hierarchy`, and `way_recommendation_events`. Private run inputs, blackboard fields, and blobs are strictly off-limits.
3. **Latency Budget:**
   - `POST /v1/goals/submissions/match-steps` p95 ≤ 600ms (with 300ms timeout guard on the Stage-3 reranker and 800ms timeout on embedding).
   - `GET /v1/rooms/{id}/recommendations` p95 ≤ 150ms (no LLM calls on the room rail).
4. **Zero-Downtime Backward Compatibility:** If `embedding` is `NULL` (pre-backfill) or `Embedder` is unavailable, Stage 1 transparently degrades to `ts_rank` + token cosine.
5. **Canonical `/proc/` URLs:** All newly emitted reuse references and pinned links use `/proc/{submission_id}` (never legacy `/way/`).

---

## 6. Verification & Acceptance Criteria

1. **Backend Unit Tests (`backend/tests/test_slice29_composition_engine.py`):**
   - Paraphrase recall: dense vector branch retrieves *"Offensive security scan of GitHub repo"* for query *"Audit codebase for SSRF & IDOR"* even with near-zero word overlap.
   - Precision gating: Stage-2 type filter rejects incompatible `input_types`; Stage-3 reranker drops generic-word false positives.
   - Cold-start exploration: a newly verified service (`shown = 0, verified_runs = 0`) wins the reserved UCB1 exploration slot over an established service with 100 impressions.
   - Creator diversity: at most 1 suggestion per creator per step unless catalog fallback activates.
   - Privacy invariant: `for_room()` produces identical output regardless of private run payload.
2. **Frontend Tests (`routing_kell_frontend`):**
   - `studio-markdown.ts` 1-click rewrite preserves step coordinate, updates target to `https://kell.org.in/proc/<id>@<hash>`, and writes auto-mapped `inputs:` / `outputs:`.
   - `CreatorStudio` renders reuse pill on mock `matchSteps` response, fires `shown` / `reused` / `dismissed` events, and passes `npx tsc --noEmit`.
3. **Backfill & Live Smoke:**
   - Run `python -m app.submissions.step_library --backfill` to populate `embedding` and `creator_user_id` for all active public procedures, then verify live `POST /v1/goals/submissions/match-steps` latency and accuracy against 5 real procedures.

---

## 7. Component-by-Component Market & Technical Research (2025–2026 Benchmarks & Upgrades)

The following research audit validates each component against 2025–2026 production benchmarks and market precedents, and records the **concrete architectural upgrades** to adopt during implementation.

### Component A — Hybrid Retrieval (`pgvector` HNSW + BM25 vs. `ts_rank` + RRF vs. RSF)
- **Technical findings:**
  - 2025–2026 PostgreSQL hybrid search benchmarks (ParadeDB, TigerData, RuBQ suites) expose the **"Naïve Hybrid Trap"**: native Postgres `ts_rank` lacks global corpus IDF and frequently *underperforms* pure vector search on entity/tool-heavy queries.
  - Pairing `pgvector` HNSW with **true BM25** (`pg_search` / ParadeDB or `pg_textsearch`) consistently beats both pure vector and `ts_rank` hybrid (2–15ms p99 in-Postgres, zero Elasticsearch sync stack).
  - **RRF ($k=60$) beats Convex Combination / Relative Score Fusion (RSF):** cosine distances and BM25 scores live on incompatible scales; RSF weights break whenever document lengths or embedding models shift, whereas rank-based RRF is scale-free and robust out of the box.
- **Concrete upgrade for Slice 29:**
  - Keep **RRF ($k=60$)** as the fusion rule.
  - Use **true BM25** for the sparse leg: `pg_search` when available, or a lightweight corpus-IDF BM25 scorer over `procedure_signatures` materialized document frequencies on standard Railway Postgres (rather than relying on bare `ts_rank`).

### Component B — Precision Reranker (Cross-Encoder vs. LLM Judge & ScaleMCP)
- **Technical findings:**
  - In **ScaleMCP** and 2025–2026 tool-retrieval benchmarks, generative LLM-as-a-reranker hits **1,000–4,000ms** latency and plateaus on NDCG@10, making it unusable for interactive authoring or multi-turn agent loops.
  - Purpose-built cross-encoders deliver **+10–14% NDCG lift in 50–150ms**:
    - **Voyage `rerank-2` / `rerank-2-lite`:** 16K–32K context, ~50–120ms API latency, **same provider already wired in `app/services/embeddings.py`**.
    - **Cohere `rerank-v3.5`:** 32K context, well-calibrated `[0, 1]` scores, 100+ languages.
    - **`bge-reranker-v2-m3` (Apache 2.0):** 20–80ms self-hosted on GPU — ideal for Tier-3 BYOC / air-gapped enterprise deployments.
- **Concrete upgrade for Slice 29:**
  - Replace the generic "fast-LLM reranker" in Stage 3 with **Voyage `rerank-2-lite`** (primary cloud path, ~80ms, zero new vendor credentials) and support **`bge-reranker-v2-m3`** for self-hosted/BYOC deployments.

### Component C — Bandit Ranking & Cold-Start (Thompson Sampling vs. UCB1 + Position Bias)
- **Market & technical findings (DoorDash, Etsy, LinkedIn):**
  - **UCB1 degrades under delayed feedback:** In marketplaces where conversion/reuse happens minutes or hours after an impression, deterministic UCB1 repeatedly serves the same top arm between updates because $N_i$ hasn't incremented yet.
  - **Beta-Bernoulli Thompson Sampling** (sampling from `Beta(alpha, beta)` per candidate) injects continuous soft exploration under delayed feedback and consistently outperforms deterministic UCB1 in production marketplace feeds (DoorDash, Etsy).
  - **Informed priors beat flat `Beta(1, 1)`:** Initializing priors from public metadata (`verified`, `pass_rate`, `io_compatibility`) prevents noisy junk from stealing cold-start traffic while still giving newly verified primitives fair exposure.
  - **Position bias creates runaway lock-in:** Logging `position` in `way_recommendation_events` and weighting updates via **Inverse Propensity Scoring (IPS)** (`1 / P(examine | position)`) prevents slot-0 bias from masquerading as intrinsic quality.
- **Concrete upgrade for Slice 29:**
  - Upgrade `recommendations.rank()` from deterministic UCB1 to **Beta-Bernoulli Thompson Sampling with metadata-informed priors** (`alpha_0, beta_0` seeded by `verified` & Wilson `pass_rate`), keep the **1-per-creator diversity cap** and **reserved cold-start slot**, and record `position` on every `shown` event for IPS debiasing.

### Component D — Creator Studio Reuse UX (Market Precedents & Beating Banner Blindness)
- **Market findings (GitHub Actions, Terraform Registry, Zapier Templates, Smithery / MCP Registries):**
  - Developers suffer severe **banner blindness** toward top-of-page promotional carousels and drop off in hub-and-spoke web marketplaces due to context switching.
  - High-adoption developer reuse (>30% accept rates) follows 4 rules:
    1. **Inline, zero-context-switch discovery** directly inside the step editor (not a separate browse tab).
    2. **Zero-config Time-to-First-Success (TTFS):** 1-click accept must auto-wire `inputs:`/`outputs:` and pin `@<hash>` so the author never hand-maps keys.
    3. **Hard engineering trust signals inline:** Verified badge, rolling pass rate, p50 latency, exact escrow price, and IFC/security posture — never marketing copy.
    4. **Strict anti-spam cap:** Show at most **1 primary suggestion** (expandable to 2) only when score ≥ threshold; never show low-confidence banners on every step or authors train themselves to ignore the entire surface.

### Component E — Library-Time `SkillOps` Governance (Avoiding SkillsMP / npm Bloat)
- **Market & technical findings (crates.io, npm, SkillsMP, SkillOps 2026):**
  - Uncurated 2025–2026 AI skill directories (`SkillsMP`, GitHub-scraped `SKILL.md` catalogs) bloated into millions of redundant, unmaintained, and prompt-injection-prone skills — destroying trust.
  - **crates.io's `yank-not-delete`** prevents `left-pad`-style ecosystem breakages: pinned parents (`@<hash>`) keep running, while new uploads and `match_steps` never resolve to yanked versions.
  - **SkillOps (2026)** adds continuous **automated health diagnostics** alongside near-duplicate clustering: a skill whose rolling pass rate or endpoint health degrades is automatically demoted from retrieval before authors accidentally compose a broken dependency.
- **Concrete upgrade for Slice 29:**
  - Pair HNSW near-duplicate clustering (`cosine >= 0.92` AND `io_compatibility >= 0.85`) with an automated **rolling health gate** (auto-demote from `match_steps` when 30-day `pass_rate < 0.75` or endpoint probe fails) and `yanked_at` immutable pinning.
