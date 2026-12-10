-- 255_purchase_room_and_published_document.sql
--
-- Next free number: 256. (253 was taken by the tool-credentials work before it was renumbered to
-- 254; 252 is S03's listing visibility. 255 is this slice's by the founder's ruling.)
--
-- S05: one price, one room, one settlement, one published document, one canonical Goal.
-- Additive and idempotent throughout, so it is safe on a live database that already has rows.

-- ---------------------------------------------------------------------------------------------
-- 1. The document is part of the product. A buyer runs the bytes that were priced.
-- ---------------------------------------------------------------------------------------------
ALTER TABLE procedures        ADD COLUMN IF NOT EXISTS content_sha256 text;
ALTER TABLE procedures        ADD COLUMN IF NOT EXISTS author_source  jsonb;
ALTER TABLE goals             ADD COLUMN IF NOT EXISTS content_sha256 text;
ALTER TABLE trial_documents   ADD COLUMN IF NOT EXISTS author_source  jsonb;

COMMENT ON COLUMN procedures.content_sha256 IS
    'sha256 of body_md as published. A published version is immutable: an edit is version + 1 with a different hash.';
COMMENT ON COLUMN procedures.author_source IS
    'The Simple Markdown / Guided Studio card tree the document was authored from, so it can be re-edited without losing structure.';

-- Indexed child-Goal edges extracted on publish: "notify parent Ways when a sub-Goal upgrades"
-- becomes a lookup instead of a scan of every body_md.
CREATE TABLE IF NOT EXISTS procedure_goal_deps (
    procedure_row_id uuid NOT NULL REFERENCES procedures (id) ON DELETE CASCADE,
    goal_id          uuid NOT NULL REFERENCES goals (id) ON DELETE CASCADE,
    step_coord       text NOT NULL,
    PRIMARY KEY (procedure_row_id, goal_id, step_coord)
);
CREATE INDEX IF NOT EXISTS idx_proc_goal_deps_goal ON procedure_goal_deps (goal_id);

-- ---------------------------------------------------------------------------------------------
-- 2. One purchase, one room. The database is the idempotency key, not a follow-up SELECT.
-- ---------------------------------------------------------------------------------------------
ALTER TABLE way_runs           ADD COLUMN IF NOT EXISTS purchase_id uuid;
CREATE UNIQUE INDEX IF NOT EXISTS uq_way_run_purchase
    ON way_runs (purchase_id) WHERE purchase_id IS NOT NULL;

ALTER TABLE procedure_purchases ADD COLUMN IF NOT EXISTS room_id uuid;
CREATE UNIQUE INDEX IF NOT EXISTS uq_purchase_room
    ON procedure_purchases (room_id) WHERE room_id IS NOT NULL;

-- ---------------------------------------------------------------------------------------------
-- 3. Settlement, keyed by the room it settles. A retry updates nothing and inserts nothing.
--
-- The CHECK is the invariant a retry or a rounding bug would otherwise violate silently. It names
-- EVERY column, so the seven-way waterfall must balance exactly:
--
--   fee + creator + verifier + upstream + model + tool + reviewer + platform = gross
--
-- and the supply pool cannot exceed 25% of net receipts (gross - fee), which is what stops an
-- external or self-verifier from diluting platform margin (way_pricing.Terms.creator).
-- `upstream_paise` is deducted INSIDE the creator's share (deterministic precedence: a parent repo
-- royalty is paid out of the creator's cut, never added on top), so the pool bound below is the
-- outer limit and `upstream <= creator + verifier` is the inner one.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS room_settlements (
    room_id         uuid PRIMARY KEY,
    purchase_id     uuid NOT NULL,
    gross_paise     bigint NOT NULL CHECK (gross_paise >= 0),
    fee_paise       bigint NOT NULL CHECK (fee_paise >= 0),
    creator_paise   bigint NOT NULL CHECK (creator_paise >= 0),
    verifier_paise  bigint NOT NULL DEFAULT 0 CHECK (verifier_paise >= 0),
    upstream_paise  bigint NOT NULL DEFAULT 0 CHECK (upstream_paise >= 0),
    model_paise     bigint NOT NULL DEFAULT 0 CHECK (model_paise >= 0),
    tool_paise      bigint NOT NULL DEFAULT 0 CHECK (tool_paise >= 0),
    reviewer_paise  bigint NOT NULL DEFAULT 0 CHECK (reviewer_paise >= 0),
    platform_paise  bigint NOT NULL CHECK (platform_paise >= 0),
    settled_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT room_settlements_waterfall_check CHECK (
        fee_paise + creator_paise + verifier_paise + upstream_paise + model_paise + tool_paise
        + reviewer_paise + platform_paise = gross_paise),
    CONSTRAINT room_settlements_supply_pool_check CHECK (
        creator_paise + verifier_paise + upstream_paise <= ((gross_paise - fee_paise) * 25) / 100),
    CONSTRAINT room_settlements_upstream_inside_check CHECK (
        upstream_paise <= creator_paise + verifier_paise)
);
CREATE INDEX IF NOT EXISTS idx_room_settlements_purchase ON room_settlements (purchase_id);

COMMENT ON TABLE room_settlements IS
    'The authoritative money ledger. The kernel registry_settlements is derived from it (same room_id).';

-- ---------------------------------------------------------------------------------------------
-- 4. Verification Market (S05 3.9): self-verification is harmless because the supply share stays
--    inside 25% of net receipts and vests only on future verified buyer runs.
-- ---------------------------------------------------------------------------------------------
ALTER TABLE procedures ADD COLUMN IF NOT EXISTS verification_tier text NOT NULL DEFAULT 'verified';
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'procedures_verification_tier_check') THEN
        ALTER TABLE procedures
            ADD CONSTRAINT procedures_verification_tier_check
            CHECK (verification_tier IN ('unverified', 'verified'));
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS way_verifications (
    id                  uuid PRIMARY KEY,
    procedure_row_id    uuid NOT NULL REFERENCES procedures (id) ON DELETE CASCADE,
    verifier_user_id    text NOT NULL,
    run_id              uuid NOT NULL,
    measured_cost_paise bigint NOT NULL CHECK (measured_cost_paise >= 0),
    payout_cap_paise    bigint NOT NULL CHECK (payout_cap_paise >= 0),
    earned_paise        bigint NOT NULL DEFAULT 0,
    created_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (procedure_row_id, verifier_user_id)
);
CREATE INDEX IF NOT EXISTS idx_way_verifications_run ON way_verifications (run_id);

-- ---------------------------------------------------------------------------------------------
-- 5. Goal search: alias lookup is a lookup, not a scan.
-- ---------------------------------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS idx_goals_aliases ON goals USING gin (aliases);
-- There is no `goals.normalized_name` column: db/131 dropped it and keys uniqueness on the SQL
-- function `normalize_goal_name(canonical_name)` (idx_goals_global_name_key / _local_name_key,
-- which already exist). Goal search therefore matches on that expression, never on a new column,
-- so the dedup index and the resolver cannot disagree.

-- ---------------------------------------------------------------------------------------------
-- 6. creator_earnings: it is the shared ledger of five slices, so its vocabulary and its nullability
--    are widened here once rather than rung by rung.
--    'sale' + 'refund_debit' (S05) · 'reviewer' (S06) · 'verifier' (S05 3.9) · 'tool_usage' (S04/S05)
--    · 'ad_share' (S08). A row with no purchase (a tool or a review) carries purchase_id NULL.
-- ---------------------------------------------------------------------------------------------
ALTER TABLE creator_earnings ALTER COLUMN purchase_id DROP NOT NULL;
ALTER TABLE creator_earnings DROP CONSTRAINT IF EXISTS creator_earnings_kind_check;
ALTER TABLE creator_earnings
    ADD CONSTRAINT creator_earnings_kind_check
    CHECK (kind IN ('sale', 'refund_debit', 'reviewer', 'verifier', 'tool_usage', 'ad_share'));

COMMENT ON COLUMN creator_earnings.purchase_id IS
    'The purchase this accrual belongs to, when there is one. NULL for tool usage, reviewer and verifier payouts.';
