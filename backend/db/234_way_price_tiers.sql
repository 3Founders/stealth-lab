-- 234: price a Way from its cost distribution, in size tiers (docs/blinkit/marketplace_pricing_and_quality.md §2-§4).
--
--   procedures.price_measure         the unit a Way's cost follows: words | pages | files | rows | items
--   way_price_tiers                  the tiers computed from the Way's samples (app/services/way_tiers.py)
--   way_runs.input_size / purpose    what each run was given, in the Way's unit; 'sample' marks kell's own sample runs
--   way_runs.cost_cap_rupees         the per-run spending cap of the tier the run was paid for
--   procedure_purchases.tier ...     what one purchase covers: its tier, the size limit, the measured size, the hash
--
-- Additive and idempotent. Nothing is priced by this migration: a Way with no tiers row keeps its single price.

ALTER TABLE procedures ADD COLUMN IF NOT EXISTS price_measure text
    CHECK (price_measure IS NULL OR price_measure IN ('words', 'pages', 'files', 'rows', 'items'));

CREATE TABLE IF NOT EXISTS way_price_tiers (
    procedure_row_id uuid PRIMARY KEY REFERENCES procedures (id) ON DELETE CASCADE,
    measure          text NOT NULL CHECK (measure IN ('words', 'pages', 'files', 'rows', 'items')),
    tiers            jsonb NOT NULL,          -- [{size_max, price_paise, desktop_price_paise, cap_rupees, n, mean, p95, p99, from_estimate}]
    samples          integer NOT NULL DEFAULT 0,
    sample_runs      integer NOT NULL DEFAULT 0,
    estimate_high    numeric(12, 4),          -- rupees: the cost-estimate ceiling used while samples are few
    computed_at      timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS input_size      numeric(14, 2);
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS purpose         text NOT NULL DEFAULT 'live';
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS cost_cap_rupees numeric(12, 4);
DO $$ BEGIN
    ALTER TABLE way_runs ADD CONSTRAINT way_runs_purpose_check CHECK (purpose IN ('live', 'sample'));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
CREATE INDEX IF NOT EXISTS idx_way_runs_priced ON way_runs (procedure_row_id)
    WHERE status = 'done' AND cost_usd IS NOT NULL;

ALTER TABLE procedure_purchases ADD COLUMN IF NOT EXISTS tier        integer;
ALTER TABLE procedure_purchases ADD COLUMN IF NOT EXISTS measure     text;
ALTER TABLE procedure_purchases ADD COLUMN IF NOT EXISTS size_limit  numeric(14, 2);   -- NULL: no upper bound
ALTER TABLE procedure_purchases ADD COLUMN IF NOT EXISTS input_size  numeric(14, 2);   -- measured at quote time, if given
ALTER TABLE procedure_purchases ADD COLUMN IF NOT EXISTS input_hash  text;
ALTER TABLE procedure_purchases ADD COLUMN IF NOT EXISTS cap_rupees  numeric(12, 4);
