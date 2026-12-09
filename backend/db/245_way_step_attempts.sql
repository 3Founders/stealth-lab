-- 245_way_step_attempts.sql
--
-- Next free number: 246.
--
-- A run says "done" when every step ran and "failed" when one did not, but the row kept no record of WHAT a
-- step produced, so nothing could tell a step that ran from one that was skipped, and nothing counted how many
-- times a step had been tried. The owner's rule (2026-12-08): a step is done only when it produced its output,
-- only such a step may be retried, and a retry is capped (2 for now).
--
-- What this adds:
--
--   way_runs.step_records   one entry per step attempt: {order, title, kind, via, state, attempt, started_at,
--                           finished_at, output_chars, output_sha256, files, error}. `via` says which engine ran
--                           it (sandbox | model | tool | human | session). `state` is started | produced | empty |
--                           failed — "produced" means the step produced an output, "empty" means it ran and
--                           produced nothing, which is a different fact from "did not run" (no record at all).
--                           The record is written BEFORE the step runs, so a crash leaves evidence of what was in
--                           flight (Temporal and Restate journal steps the same way), and again when it has an
--                           outcome. A run is only "done" when every step's record says produced.
--   way_runs.retries        {order: n} — how many times a step that produced has been re-run, so the cap is
--                           enforced on the server rather than in the page.
--   way_runs.continues      how many times a failed run has been continued (capped in room_runs.MAX_CONTINUES).
--   way_runs.addition_seq   the last addition accepted through `/run/resume` or `/run/add` (the client sends the
--                           number it was given). A repeated number is the same submission arriving twice, and is
--                           returned without storing it again — the double Continue that stored one PDF twice.
--
-- Additive and idempotent.

ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS step_records jsonb NOT NULL DEFAULT '[]';
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS retries jsonb NOT NULL DEFAULT '{}';
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS continues integer NOT NULL DEFAULT 0;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS addition_seq bigint NOT NULL DEFAULT 0;

COMMENT ON COLUMN way_runs.step_records IS
    'One entry per step attempt: state (started|produced|empty|failed), attempt, output_chars/sha256, files, error.
     Evidence that a step ran, separate from way_runs.status.';
COMMENT ON COLUMN way_runs.retries IS
    'How many times each step that produced has been re-run ({order: n}), capped per step in room_runs.';
COMMENT ON COLUMN way_runs.continues IS
    'How many times a failed run has been continued; capped so a Way that cannot finish is not retried forever.';
COMMENT ON COLUMN way_runs.addition_seq IS
    'The last addition accepted. A client resends the same number when a request is retried, and it is not stored twice.';
