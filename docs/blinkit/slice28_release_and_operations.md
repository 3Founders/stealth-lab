# Slice 28 — Release, Operations & Rollback Guide

## 1. Implemented vs. Deferred Scope

| Component | Status | Location |
|---|---|---|
| **Identity & Discriminated Discussions** (`post`, `procedure`, `goal`, composite same-thread FK, monotonic depth trigger, tombstones, legacy quarantine) | Implemented & tested | `backend/db/284_slice28_posts_and_discussions.sql`, `backend/app/services/discussions.py`, `backend/app/api/discussions.py`, `routing_kell_frontend/components/feed/DiscriminatedThreadPanel.tsx` |
| **Shared Sealed-Safe Indexing & Lexical Fallback** | Implemented & tested | `backend/db/285_slice28_ranking_features_telemetry_and_graph.sql`, `backend/app/services/ranking_index.py` |
| **Four V1 Ranking Surfaces** (Feed, Goal Directory, Goal Procedures + Solution Sidebar with Beta 10th-pct reliability, Creator Studio Composition) | Implemented & tested | `backend/app/services/ranking_surfaces.py`, `backend/app/api/ranking.py` |
| **Idempotent Telemetry Ingestion** | Implemented & tested | `backend/app/services/ranking_telemetry.py`, `POST /v1/ranking/events` |
| **Optional Reason-Weighted PageRank (`docs/pagerank.tex` §2.1–2.2)** | Implemented behind disabled flag + 5-way ablation harness | `backend/app/services/reason_pagerank.py` |
| **Learned LTR / GenRec** | Deferred until offline & controlled online evals justify | N/A |

## 2. Feature Flags & Rollback Controls

| Env Var | Default | Purpose / Rollback |
|---|---|---|
| `FEATURE_SLICE28_DISCUSSIONS` | `1` | Set to `0` to immediately disable `/v1/discussions/*` routes (503) and fall back to legacy read paths. |
| `FEATURE_SLICE28_FEED` | `1` | Set to `0` to immediately disable `/v1/ranking/feed`. |
| `FEATURE_REASON_PAGERANK` | `0` | **Keep OFF** until 5-way offline ablation proves lift over `bm25_reasons` and `dense_reasons_only`. |

## 3. API Examples

- **List Procedure Discussion (shared by Goal row & Solution page):**
  `GET /v1/discussions/procedure/{procedure_id}/roots?sort=best&limit=20`
- **Post Goal Directory Comment (never attached to first ranked procedure):**
  `POST /v1/discussions/goal/{goal_id}/comments` with `{"body": "...", "idempotency_key": "..."}`
- **Ranked Procedures for a Goal (or Solution sidebar with `exclude_procedure_id`):**
  `GET /v1/ranking/goals/{goal_id}/procedures?preset=reliability&limit=20`
- **Creator Studio Child Suggestions:**
  `POST /v1/ranking/studio/suggest-children` with `{parent_procedure_id, draft_revision, step_intent, upstream_guaranteed_inputs, downstream_needed_outputs, sweep_fanout}`
- **Idempotent Visible Impression Event:**
  `POST /v1/ranking/events` with `{event_id, request_id, surface, subject_type, subject_id, event_kind: "impression", viewer_pseudo_id, position, cohort: "customer"}`

## 4. Cold-Start Behavior & Monitoring Guardrails

- **Cold start:** Empty feed/directory/procedure lists return honest empty states (`empty_qualified_state: true` when no full-coverage supply exists). Unknown reliability uses conservative $\mathrm{Beta}(1,1)$ 10th-percentile prior ($\approx 0.10$); unknown quality uses $0.50$. Missing embeddings/graph degrade automatically to Postgres `tsvector` lexical ranking.
- **Guardrails to monitor per surface:** hides, spam reports (never auto-suppressing), refunds, contract failures, p95 latency (<100 ms), empty-state rate, and top-creator concentration.

## 5. Staged Release & Rollback Procedure

1. Apply additive migrations `backend/db/284_slice28_posts_and_discussions.sql` and `backend/db/285_slice28_ranking_features_telemetry_and_graph.sql` (idempotent, zero table locks on existing tables).
2. Run idempotent backfill for legacy `way_comments` (unambiguous rated rows migrate once; ambiguous rows remain in `legacy_way_comments`) and verify reconciliation counts.
3. Enable in shadow mode per surface (`feed` → `directory` → `goal_procedures` → `studio_composition`), comparing against baseline on time-split fixtures.
4. Rollback: flip `FEATURE_SLICE28_DISCUSSIONS=0` / `FEATURE_SLICE28_FEED=0` / `FEATURE_REASON_PAGERANK=0`; no destructive schema rollback is required.
