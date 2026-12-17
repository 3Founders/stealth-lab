-- Persist author-declared `- check:` assertion expressions on submission steps
-- so `room_runs._kernel_document()` emits them directly into the compiled HTN procedure.
ALTER TABLE goal_submission_steps
  ADD COLUMN IF NOT EXISTS check_expr TEXT;
