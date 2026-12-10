-- 258_child_rooms_and_refutations.sql
--
-- Next free number: 261 (259 is S08's metrics view, 260 is S09's recommendations/ads).
-- S07: child rooms, refutations, the Postgres problem bank, and durable rollouts
-- (docs/blinkit/slice07spec.md 3.1). Additive and idempotent.

-- A child room already has a parent pointer (db/240 `parent_room_key`); it needs the step that
-- spawned it, so a restart can find the child for a coord instead of guessing.
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS parent_coord text;

CREATE UNIQUE INDEX IF NOT EXISTS uq_way_run_child
    ON way_runs (parent_room_key, parent_coord)
    WHERE parent_room_key IS NOT NULL AND parent_coord IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_way_runs_children
    ON way_runs (parent_room_key)
    WHERE parent_room_key IS NOT NULL;

-- The status vocabulary widens by one: a parent waiting on a child is neither running nor waiting on
-- a person. `waiting_session` is the caller's own model, not a child room.
ALTER TABLE way_runs DROP CONSTRAINT IF EXISTS way_runs_status_check;
ALTER TABLE way_runs ADD CONSTRAINT way_runs_status_check CHECK (status IN (
    'running', 'waiting_session', 'waiting_human', 'waiting_child',
    'done', 'failed', 'cancelled', 'queued', 'suspended', 'verified', 'rolled_back'
));

-- Why a step failed, as evidence a creator can replay: the assert that broke, the fields it read and
-- their values, and whether that read set was minimal. Append-only by intent: a refutation is a fact.
CREATE TABLE IF NOT EXISTS step_refutations (
    id            bigserial PRIMARY KEY,
    run_id        text NOT NULL,
    room_id       uuid,
    coord         text NOT NULL,
    code          text NOT NULL,
    outcome       text NOT NULL CHECK (outcome IN ('failed', 'unknown')),
    violated      text NOT NULL,
    read_set      jsonb NOT NULL DEFAULT '[]'::jsonb,
    values        jsonb NOT NULL DEFAULT '{}'::jsonb,
    minimal       boolean NOT NULL DEFAULT false,
    module_digest text,
    detail        text NOT NULL DEFAULT '',
    at            timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_step_refutations_run ON step_refutations (run_id, at DESC);
CREATE INDEX IF NOT EXISTS idx_step_refutations_room ON step_refutations (room_id);

-- Postgres mirror of the kernel's `problem_bank` (SQLite db.rs already has this shape) so Creator
-- Studio, cross-Way Goal scoreboards and mined regressions query Postgres beside `procedures`/`goals`.
CREATE TABLE IF NOT EXISTS problem_bank (
    problem_id               text PRIMARY KEY,
    tenant_id                text NOT NULL,
    goal_id                  uuid REFERENCES goals (id) ON DELETE SET NULL,
    goal_sha256              text,
    title                    text NOT NULL,
    summary                  text NOT NULL,
    difficulty_tier          text NOT NULL DEFAULT 'REGRESSION',
    source_bb_uri            text,
    fixture_workspace_bb_uri text,
    created_from_run_id      text,
    reference_proce_id       text,
    pinned_json              jsonb,
    attempt_count            integer NOT NULL DEFAULT 0,
    pass_count               integer NOT NULL DEFAULT 0,
    created_at               timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_problem_bank_goal ON problem_bank (goal_id, difficulty_tier);

-- Durable persistence for `clearinghouse.rs` (`shadow_replay` & the micro-canary weight) so a rollout
-- survives a kernel restart. The kernel reads it; the product writes it.
CREATE TABLE IF NOT EXISTS procedure_rollouts (
    procedure_row_id uuid PRIMARY KEY REFERENCES procedures (id) ON DELETE CASCADE,
    goal_id          uuid REFERENCES goals (id) ON DELETE SET NULL,
    stage            text NOT NULL DEFAULT 'stable',
    canary_pct       integer NOT NULL DEFAULT 100,
    shadow_report    jsonb,
    updated_at       timestamptz NOT NULL DEFAULT now()
);
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'procedure_rollouts_stage_check') THEN
        ALTER TABLE procedure_rollouts ADD CONSTRAINT procedure_rollouts_stage_check
            CHECK (stage IN ('shadow_replay', 'micro_canary', 'stable', 'rolled_back'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'procedure_rollouts_canary_check') THEN
        ALTER TABLE procedure_rollouts ADD CONSTRAINT procedure_rollouts_canary_check
            CHECK (canary_pct BETWEEN 0 AND 100);
    END IF;
END $$;
