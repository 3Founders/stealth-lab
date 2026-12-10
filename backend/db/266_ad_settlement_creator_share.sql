-- 266_ad_settlement_creator_share.sql
--
-- Next free number: 267.
--
-- S09 3.8B: monthly IVT reconciliation writes one proportional `ad_share` earning per creator per
-- Way per period. The period is the idempotency key, so a re-run updates the same row instead of
-- paying twice. Additive and idempotent.

ALTER TABLE creator_earnings
    ADD COLUMN IF NOT EXISTS ad_settlement_period date;

CREATE UNIQUE INDEX IF NOT EXISTS uq_creator_earnings_ad_share_period
    ON creator_earnings (ad_settlement_period, creator_user_id, procedure_row_id)
    WHERE kind = 'ad_share' AND ad_settlement_period IS NOT NULL;
