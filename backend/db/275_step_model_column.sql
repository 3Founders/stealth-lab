-- 275_step_model_column.sql
--
-- Next free number: 276.
--
-- Persist step-level `model_name` (e.g. `hinoki/hinoki-1`, `custom:<listing_id>`, or `auto`)
-- and `harness` on `goal_submission_steps` so `[model][<model_target>][<harness>]` in
-- `procedure.md` round-trips cleanly into Studio, review, and `htn-kernel` compilation.

ALTER TABLE goal_submission_steps
    ADD COLUMN IF NOT EXISTS model_name text,
    ADD COLUMN IF NOT EXISTS harness text;
