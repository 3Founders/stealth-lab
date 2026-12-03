-- What the person adds to a run after it starts (owner, 2026-12-03: "user should be able to input things, at the start
-- as well as in the mid run ... we should automatically handle that"). One list per run, appended to and never
-- rewritten (app/execution/way_runs.py `add` / `report`):
--   attachment  a file (or text) given at the start for the whole run, not for one declared input
--   note        anything the person adds while it runs ("also cover X", a file they forgot)
--   answer      their answer to a question a step asked them (the step runs again with it)
--   given       files they attached when finishing a human step
-- Every step that has not run yet reads the whole list. Kept apart from `step_inputs` (frozen at start) and from
-- `outputs` (written by the executor), so a note sent while a step is running is never lost to that step's save.
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS additions jsonb NOT NULL DEFAULT '[]'::jsonb;
COMMENT ON COLUMN way_runs.additions IS
    'What the person added to the run after starting it: attachments, notes, answers to step questions, files. Append-only.';
