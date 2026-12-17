-- Persist explicit `- inputs: { child_key: $.parent_path, key2: "literal" }` mappings
-- on `[procedure]` / `[goal]` steps so `room_runs._kernel_document()` forwards exact bindings.
ALTER TABLE goal_submission_steps
  ADD COLUMN IF NOT EXISTS input_bindings JSONB;
