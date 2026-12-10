-- 261_reviewer_payout_and_refund_debit_keys.sql
--
-- Next free number: 262.
--
-- S06/S08 closure (docs/blinkit/slice06spec.md 3.6, docs/blinkit/revision.md 3A.2). Two ledgers were
-- keyed too loosely for the writes that landed after them:
--
--   1. `creator_earnings` had `UNIQUE (purchase_id, kind)` from db/235. `human_jobs._pay_reviewer`
--      writes a 'reviewer' row with `purchase_id = NULL`, and Postgres treats every NULL as distinct,
--      so a retry after a crash between the answer UPDATE and the payout INSERT credited the reviewer
--      twice. The job is the natural key: a partial unique index on `job_id` for `kind = 'reviewer'`.
--
--   2. A refund now claws back a PAID verifier share and a PAID tool wholesale cut, not only a paid
--      sale. A refund debit is per (purchase, creator): the old two-column key allowed exactly one
--      debit per purchase and would have silently dropped the others. Widen the key to include the
--      creator; every writer's `ON CONFLICT` target moves with it.
--
-- Additive and idempotent. Nothing reads an existing row.

-- ---------------------------------------------------------------------------------------------
-- 1. The reviewer payout's natural key.
-- ---------------------------------------------------------------------------------------------
ALTER TABLE creator_earnings ADD COLUMN IF NOT EXISTS job_id uuid REFERENCES human_jobs (id) ON DELETE SET NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_creator_earnings_reviewer_job
    ON creator_earnings (job_id)
    WHERE kind = 'reviewer' AND job_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_creator_earnings_job
    ON creator_earnings (job_id)
    WHERE job_id IS NOT NULL;

-- ---------------------------------------------------------------------------------------------
-- 2. One earning per (purchase, kind, creator). The old two-column constraint is replaced by an
--    index with the same shape plus the creator, so refund debits can be written per person.
-- ---------------------------------------------------------------------------------------------
ALTER TABLE creator_earnings DROP CONSTRAINT IF EXISTS creator_earnings_purchase_id_kind_key;

CREATE UNIQUE INDEX IF NOT EXISTS uq_creator_earnings_purchase_kind_creator
    ON creator_earnings (purchase_id, kind, creator_user_id);

COMMENT ON INDEX uq_creator_earnings_purchase_kind_creator IS
    'One accrual per (purchase, kind, creator): a refund needs a debit row per creator, not one per purchase.';
