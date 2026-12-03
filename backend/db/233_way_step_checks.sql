-- 233: per-step "done when" rules (app/execution/step_checks.py, docs/blinkit/marketplace_pricing_and_quality.md §5.1).
--
-- Keyed by the step's own one-step Way (procedures.id of the version), NOT stored inside procedures.steps: a published
-- Way's steps are frozen, and rules must be addable to Ways that already exist (the backfill) and change state as
-- runs accumulate. A rule is {id, type, value, state: shadow|active|retired, held, broke}: a drafted rule starts in
-- shadow (recorded, never enforced) and is enforced only after it held on successful runs. Built-in checks (not empty,
-- not a refusal, no placeholders, declared files made) are code and need no row.
--
-- Additive and idempotent. Next free number: 234.

CREATE TABLE IF NOT EXISTS way_step_checks (
    procedure_row_id uuid PRIMARY KEY,
    rules            jsonb NOT NULL DEFAULT '[]'::jsonb,
    drafted_by       text NOT NULL DEFAULT 'model' CHECK (drafted_by IN ('model', 'author', 'operator')),
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);
