-- 262_ad_fundings.sql
--
-- Next free number: 263.
--
-- S09 revision 3A.2: `POST /v1/ads/campaigns/{id}/fund` used to add a client-supplied `amount_paise`
-- to the budget with no payment behind it. The service now verifies a captured Razorpay payment first;
-- this table is the idempotency key for that booking, so a retried request funds once and a payment id
-- cannot be replayed across campaigns.
--
-- Additive and idempotent.

CREATE TABLE IF NOT EXISTS ad_fundings (
    payment_ref  text PRIMARY KEY,
    campaign_id  uuid NOT NULL REFERENCES ad_campaigns (id) ON DELETE CASCADE,
    amount_paise bigint NOT NULL CHECK (amount_paise > 0),
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_ad_fundings_campaign ON ad_fundings (campaign_id, created_at DESC);

COMMENT ON TABLE ad_fundings IS
    'One row per captured payment booked against an ad campaign (S09). Unique payment_ref makes a retried fund a no-op.';
