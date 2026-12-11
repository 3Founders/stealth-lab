-- Parallel-branch step coordinates (e.g. `2a`, `2b`, `2a.1`) and declarative
-- sweep fan-out expressions (e.g. `$.queries`) on submitted Way steps.
-- Both columns are nullable so existing sequential Ways continue unchanged.

ALTER TABLE goal_submission_steps
    ADD COLUMN IF NOT EXISTS step_coord TEXT,
    ADD COLUMN IF NOT EXISTS sweep TEXT;
