-- 285_slice28_ranking_features_telemetry_and_graph.sql
--
-- Slice 28 Deliverables 2, 3, 4 & Optional Reason-Weighted PageRank Experiment:
--   1. `ranking_index_dirty`: coalescing dirty queue (same pattern as db/205).
--   2. `procedure_ranking_features`: authoritative public contract & reliability features
--      (strictly NO sealed prompts, private drafts, raw files, or credentials) + GIN tsvector.
--   3. `goal_directory_stats`: canonical goal-level qualified supply & independent demand.
--   4. `ranking_events`: idempotent impression/action/outcome telemetry with cohort separation.
--   5. `procedure_call_edges`: parent-version -> child-version call provenance for the optional
--      Reason-Weighted PageRank experiment (gated behind FEATURE_REASON_PAGERANK=0).
--
-- Additive and idempotent.

-- 1. Coalescing Indexing Dirty Queue ------------------------------------------

CREATE TABLE IF NOT EXISTS ranking_index_dirty (
    entity_type  TEXT NOT NULL CHECK (entity_type IN ('procedure', 'goal', 'post')),
    entity_id    UUID NOT NULL,
    reason       TEXT NOT NULL DEFAULT 'update',
    marked_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (entity_type, entity_id)
);

CREATE INDEX IF NOT EXISTS idx_ranking_index_dirty_marked
    ON ranking_index_dirty (marked_at ASC);

-- 2. Materialized Public Procedure Features (Sealed-Safe) ---------------------

CREATE TABLE IF NOT EXISTS procedure_ranking_features (
    procedure_id            UUID PRIMARY KEY,
    current_version_id      UUID,
    submission_id           UUID,
    goal_id                 UUID,
    owner_id                UUID,
    visibility              TEXT NOT NULL DEFAULT 'public',
    status                  TEXT NOT NULL DEFAULT 'active',
    completeness_state      TEXT NOT NULL DEFAULT 'complete'
                            CHECK (completeness_state IN ('complete', 'incomplete_save', 'withdrawn')),
    inputs_declared_empty   BOOLEAN NOT NULL DEFAULT FALSE,
    title                   TEXT NOT NULL DEFAULT '',
    description             TEXT NOT NULL DEFAULT '',
    declared_inputs_json    JSONB NOT NULL DEFAULT '[]'::jsonb,
    declared_outputs_json   JSONB NOT NULL DEFAULT '[]'::jsonb,
    step_types              TEXT[] NOT NULL DEFAULT ARRAY[]::TEXT[],
    has_human_checkpoint    BOOLEAN NOT NULL DEFAULT FALSE,
    has_sweep               BOOLEAN NOT NULL DEFAULT FALSE,
    max_sweep_bound         INTEGER,
    dependency_ids          UUID[] NOT NULL DEFAULT ARRAY[]::UUID[],
    -- Separate production vs benchmark terminal root outcomes
    prod_successes          INTEGER NOT NULL DEFAULT 0,
    prod_failures           INTEGER NOT NULL DEFAULT 0,
    prod_recovered          INTEGER NOT NULL DEFAULT 0,
    prod_assisted           INTEGER NOT NULL DEFAULT 0,
    prod_cancelled          INTEGER NOT NULL DEFAULT 0,
    prod_refunded           INTEGER NOT NULL DEFAULT 0,
    bench_successes         INTEGER NOT NULL DEFAULT 0,
    bench_failures          INTEGER NOT NULL DEFAULT 0,
    p50_duration_ms         INTEGER,
    buyer_price_paise       INTEGER NOT NULL DEFAULT 0,
    buyer_currency          TEXT NOT NULL DEFAULT 'INR',
    independent_quality     DOUBLE PRECISION,
    search_tsv              TSVECTOR,
    feature_version         INTEGER NOT NULL DEFAULT 1,
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_proc_rank_features_goal
    ON procedure_ranking_features (goal_id, status, completeness_state)
    WHERE visibility = 'public';

CREATE INDEX IF NOT EXISTS idx_proc_rank_features_tsv
    ON procedure_ranking_features USING GIN (search_tsv);

-- 3. Materialized Canonical Goal Directory Stats ------------------------------

CREATE TABLE IF NOT EXISTS goal_directory_stats (
    goal_id                 UUID PRIMARY KEY,
    canonical_name          TEXT NOT NULL DEFAULT '',
    short_description       TEXT NOT NULL DEFAULT '',
    required_inputs_json    JSONB NOT NULL DEFAULT '[]'::jsonb,
    mandatory_outputs_json  JSONB NOT NULL DEFAULT '[]'::jsonb,
    qualified_supply        INTEGER NOT NULL DEFAULT 0,
    independent_demand_30d  INTEGER NOT NULL DEFAULT 0,
    unresolved              BOOLEAN NOT NULL DEFAULT TRUE,
    search_tsv              TSVECTOR,
    feature_version         INTEGER NOT NULL DEFAULT 1,
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_goal_dir_stats_tsv
    ON goal_directory_stats USING GIN (search_tsv);

CREATE INDEX IF NOT EXISTS idx_goal_dir_stats_unresolved
    ON goal_directory_stats (unresolved, independent_demand_30d DESC);

-- 4. Idempotent Ranking & Discussion Telemetry --------------------------------

CREATE TABLE IF NOT EXISTS ranking_events (
    event_id          UUID PRIMARY KEY,
    request_id        UUID NOT NULL,
    surface           TEXT NOT NULL CHECK (surface IN (
                          'feed', 'directory', 'goal_procedures', 'solution_sidebar',
                          'studio_composition', 'thread_post', 'thread_procedure', 'thread_goal'
                      )),
    policy_version    TEXT NOT NULL DEFAULT 'v1',
    experiment_flag   TEXT,
    subject_type      TEXT NOT NULL,
    subject_id        UUID NOT NULL,
    position          SMALLINT,
    event_kind        TEXT NOT NULL CHECK (event_kind IN (
                          'impression', 'click', 'save', 'open_solution', 'start_run',
                          'insert_child', 'helpful_vote', 'hide', 'report',
                          'verified_completion', 'refund', 'contract_failure'
                      )),
    viewer_pseudo_id  TEXT NOT NULL,
    cohort            TEXT NOT NULL DEFAULT 'customer'
                      CHECK (cohort IN ('customer', 'test', 'benchmark')),
    propensity        DOUBLE PRECISION,
    metadata          JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_ranking_events_surface_time
    ON ranking_events (surface, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_ranking_events_subject
    ON ranking_events (subject_type, subject_id, event_kind, created_at DESC);

-- 5. Optional Reason-Weighted PageRank Edge Provenance ------------------------

CREATE TABLE IF NOT EXISTS procedure_call_edges (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    parent_version_id  UUID NOT NULL,
    child_version_id   UUID NOT NULL,
    call_state         TEXT NOT NULL CHECK (call_state IN ('declared', 'executed', 'confirmed_used')),
    purpose_text       TEXT,
    consumed_output    TEXT,
    creator_family_id  TEXT NOT NULL DEFAULT '',
    run_count          INTEGER NOT NULL DEFAULT 1 CHECK (run_count >= 1),
    embedding_version  TEXT,
    purpose_embedding  DOUBLE PRECISION[],
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (parent_version_id, child_version_id, call_state)
);

CREATE INDEX IF NOT EXISTS idx_proc_call_edges_parent
    ON procedure_call_edges (parent_version_id, call_state);

CREATE INDEX IF NOT EXISTS idx_proc_call_edges_child
    ON procedure_call_edges (child_version_id, call_state);
