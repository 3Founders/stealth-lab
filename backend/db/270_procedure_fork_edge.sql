-- 270_procedure_fork_edge.sql
--
-- Distinct procedure-to-procedure FORKED_FROM lineage edge.
-- SPECIALIZES belongs on Goals (goal_relations); forking a Way creates a FORKED_FROM edge
-- between procedures/submissions without mutating the Goal hierarchy. Additive and idempotent.

ALTER TABLE goal_submissions
    ADD COLUMN IF NOT EXISTS forked_from_id uuid REFERENCES goal_submissions (id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_goal_submissions_forked_from
    ON goal_submissions (forked_from_id)
    WHERE forked_from_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS procedure_relations (
    source_submission_id uuid NOT NULL REFERENCES goal_submissions (id) ON DELETE CASCADE,
    relation_type        text NOT NULL CHECK (relation_type IN ('FORKED_FROM')),
    target_submission_id uuid NOT NULL REFERENCES goal_submissions (id) ON DELETE CASCADE,
    created_by           text NOT NULL DEFAULT '',
    created_at           timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source_submission_id, relation_type, target_submission_id),
    CHECK (source_submission_id <> target_submission_id)
);

CREATE INDEX IF NOT EXISTS idx_procedure_relations_target
    ON procedure_relations (target_submission_id, relation_type);
