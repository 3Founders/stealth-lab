-- 246_way_run_inputs_retry.sql
--
-- Next free number: 247.
--
-- Two things a room's Start needed to be safe to repeat:
--
--   way_runs.input_digest   a digest of the answers a Start was given (room_runs._inputs_digest). A Start arriving
--                           twice with the same answers (a double click, a retried request, a browser that lost the
--                           response) hands back the run it already made instead of piling up runs — so a step that
--                           did not run is tried again with the SAME inputs, once.
--   way_runs.inputs_retries how many times a run with the same answers has been started in this room (capped in
--                           room_runs, like continues and per-step retries), so an identical Start is not a loop.
--
-- Additive and idempotent.

ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS input_digest text;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS inputs_retries integer NOT NULL DEFAULT 0;

CREATE INDEX IF NOT EXISTS idx_way_runs_input_digest
    ON way_runs (room_id, input_digest) WHERE input_digest IS NOT NULL;

COMMENT ON COLUMN way_runs.input_digest IS
    'sha256 of the answers a Start was given (declared keys only, a file by sha256). A repeated Start with the same
     answers is answered with the run already made from them.';
COMMENT ON COLUMN way_runs.inputs_retries IS
    'How many times a run with the same answers has been started in this room; capped so an identical Start is not a
     loop.';
