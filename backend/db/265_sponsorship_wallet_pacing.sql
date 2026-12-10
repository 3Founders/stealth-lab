-- 265_sponsorship_wallet_pacing.sql
--
-- Next free number: 266.
--
-- S09 3.8A: a prepaid advertiser balance, a monthly settlement close, and the pacing/frequency
-- columns the campaign UI exposes. Additive and idempotent.
--
-- Money in and out is append-only (`advertiser_wallet_ledger`), like every other ledger here: a
-- correction is a new posting, never an edit.

CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE IF NOT EXISTS advertiser_wallets (
    advertiser_sub  text PRIMARY KEY,
    balance_paise   bigint NOT NULL DEFAULT 0 CHECK (balance_paise >= 0),
    escrowed_paise  bigint NOT NULL DEFAULT 0 CHECK (escrowed_paise >= 0),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS advertiser_wallet_ledger (
    id               bigserial PRIMARY KEY,
    advertiser_sub   text NOT NULL REFERENCES advertiser_wallets (advertiser_sub) ON DELETE CASCADE,
    direction        text NOT NULL CHECK (direction IN ('DEBIT', 'CREDIT')),
    amount_paise     bigint NOT NULL CHECK (amount_paise > 0),
    reason           text NOT NULL DEFAULT '',
    idempotency_key  text NOT NULL,
    created_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_advertiser_wallet_ledger_sub
    ON advertiser_wallet_ledger (advertiser_sub, created_at DESC);

CREATE TABLE IF NOT EXISTS ad_settlement_periods (
    period_month        date PRIMARY KEY,
    status              text NOT NULL DEFAULT 'accruing'
                          CHECK (status IN ('accruing', 'reconciling', 'locked', 'paid')),
    gross_paise         bigint NOT NULL DEFAULT 0,
    ivt_filtered_events bigint NOT NULL DEFAULT 0,
    creator_pool_paise  bigint NOT NULL DEFAULT 0,
    locked_at           timestamptz,
    updated_at          timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE ad_campaigns
    ADD COLUMN IF NOT EXISTS pacing_mode text NOT NULL DEFAULT 'even'
        CHECK (pacing_mode IN ('even', 'asap')),
    ADD COLUMN IF NOT EXISTS hourly_cap_paise bigint,
    ADD COLUMN IF NOT EXISTS frequency_cap_per_24h integer NOT NULL DEFAULT 3,
    ADD COLUMN IF NOT EXISTS creative_headline text,
    ADD COLUMN IF NOT EXISTS creative_body text,
    ADD COLUMN IF NOT EXISTS creative_cta text,
    ADD COLUMN IF NOT EXISTS creative_image_sha256 text,
    ADD COLUMN IF NOT EXISTS starts_at timestamptz,
    ADD COLUMN IF NOT EXISTS ends_at timestamptz,
    ADD COLUMN IF NOT EXISTS rejection_reason text;

CREATE INDEX IF NOT EXISTS idx_ad_campaigns_active
    ON ad_campaigns (status, starts_at, ends_at);

COMMENT ON TABLE advertiser_wallets IS
    'Prepaid advertiser balance (S09 3.8A). Every movement has an append-only ledger row.';
COMMENT ON TABLE ad_settlement_periods IS
    'Monthly sponsorship close: estimated while accruing, then reconciled/locked/paid.';
