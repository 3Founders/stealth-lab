-- 273_slice14_creator_earnings_v2.sql
--
-- Next free number: 274.
-- Slice 14 (docs/blinkit/CreatorEarnings_slice14spec.md):
--   1. Model & harness/agent metering columns on model_attempts & tool_calls + harness_registrations
--   2. Compositional multi-actor columns & exact-paisa waterfall CHECK on room_settlements
--   3. Widened creator_earnings vocabulary & attribution metadata
--   4. Append-only double-entry ledger (ledger_journals + ledger_entries with immutability trigger)
--   5. Progressive tax/KYC profiles (India 194-O / 194-J + Global W-8BEN / W-9) & FY totals
--   6. Multi-rail creator_payout_accounts, creator_payouts v2 & non-withdrawable creator_credit_conversions
--
-- Additive and idempotent.

-- ---------------------------------------------------------------------------------------------
-- 1. Model & Harness/Agent metering columns for exact settlement attribution
-- ---------------------------------------------------------------------------------------------
ALTER TABLE model_attempts
    ADD COLUMN IF NOT EXISTS listing_id   uuid REFERENCES custom_model_listings (id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS tokens_in    integer NOT NULL DEFAULT 0 CHECK (tokens_in >= 0),
    ADD COLUMN IF NOT EXISTS tokens_out   integer NOT NULL DEFAULT 0 CHECK (tokens_out >= 0),
    ADD COLUMN IF NOT EXISTS cost_paise   integer NOT NULL DEFAULT 0 CHECK (cost_paise >= 0),
    ADD COLUMN IF NOT EXISTS harness      text NOT NULL DEFAULT 'none';

CREATE INDEX IF NOT EXISTS idx_model_attempts_run_creator
    ON model_attempts (run_id, listing_id)
    WHERE tier = 'creator' AND outcome = 'ok' AND listing_id IS NOT NULL;

ALTER TABLE tool_calls
    ADD COLUMN IF NOT EXISTS actor_kind      text NOT NULL DEFAULT 'tool',
    ADD COLUMN IF NOT EXISTS net_owner_paise integer NOT NULL DEFAULT 0 CHECK (net_owner_paise >= 0);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'tool_calls_actor_kind_check') THEN
        ALTER TABLE tool_calls
            ADD CONSTRAINT tool_calls_actor_kind_check
            CHECK (actor_kind IN ('tool', 'script', 'agent', 'harness'));
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS harness_registrations (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    slug               text NOT NULL UNIQUE,
    owner_id           text NOT NULL,
    display_name       text NOT NULL,
    runtime            text NOT NULL CHECK (runtime IN ('node', 'python', 'docker', 'a2a')),
    endpoint_or_pkg    text NOT NULL,
    pricing_model      text NOT NULL DEFAULT 'free' CHECK (pricing_model IN ('free', 'per_run', 'per_turn', 'byo_only')),
    unit_price_paise   integer NOT NULL DEFAULT 0 CHECK (unit_price_paise >= 0),
    visibility         text NOT NULL DEFAULT 'private' CHECK (visibility IN ('private', 'public')),
    status             text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------------------------
-- 2. Extend room_settlements for compositional multi-actor waterfall (100% backward-compatible)
-- ---------------------------------------------------------------------------------------------
ALTER TABLE room_settlements
    ADD COLUMN IF NOT EXISTS subway_paise          bigint NOT NULL DEFAULT 0 CHECK (subway_paise >= 0),
    ADD COLUMN IF NOT EXISTS model_creator_paise   bigint NOT NULL DEFAULT 0 CHECK (model_creator_paise >= 0),
    ADD COLUMN IF NOT EXISTS tool_creator_paise    bigint NOT NULL DEFAULT 0 CHECK (tool_creator_paise >= 0),
    ADD COLUMN IF NOT EXISTS harness_agent_paise   bigint NOT NULL DEFAULT 0 CHECK (harness_agent_paise >= 0),
    ADD COLUMN IF NOT EXISTS sandbox_paise         bigint NOT NULL DEFAULT 0 CHECK (sandbox_paise >= 0),
    ADD COLUMN IF NOT EXISTS referral_bonus_paise  bigint NOT NULL DEFAULT 0 CHECK (referral_bonus_paise >= 0),
    ADD COLUMN IF NOT EXISTS cogs_clamped          boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS fx_paise_per_usd      integer NOT NULL DEFAULT 9000;

ALTER TABLE room_settlements DROP CONSTRAINT IF EXISTS room_settlements_waterfall_check;
ALTER TABLE room_settlements ADD CONSTRAINT room_settlements_waterfall_check CHECK (
    fee_paise + creator_paise + subway_paise + verifier_paise + upstream_paise + referral_bonus_paise
    + model_paise + model_creator_paise + tool_paise + tool_creator_paise
    + harness_agent_paise + sandbox_paise + reviewer_paise + platform_paise = gross_paise
);

-- ---------------------------------------------------------------------------------------------
-- 3. Widen creator_earnings vocabulary & add source attribution metadata
-- ---------------------------------------------------------------------------------------------
ALTER TABLE creator_earnings DROP CONSTRAINT IF EXISTS creator_earnings_kind_check;
ALTER TABLE creator_earnings ADD CONSTRAINT creator_earnings_kind_check CHECK (kind IN (
    'sale', 'subway_usage', 'tool_usage', 'model_usage', 'harness_usage',
    'verifier', 'reviewer', 'upstream', 'referral_bonus', 'ad_share',
    'refund_debit', 'credit_conversion', 'tds_withholding'
));

ALTER TABLE creator_earnings
    ADD COLUMN IF NOT EXISTS source_entity_id   text,
    ADD COLUMN IF NOT EXISTS source_label       text NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS run_id             uuid,
    ADD COLUMN IF NOT EXISTS hold_reason        text NOT NULL DEFAULT 'standard_7d',
    ADD COLUMN IF NOT EXISTS tds_paise          integer NOT NULL DEFAULT 0 CHECK (tds_paise >= 0),
    ADD COLUMN IF NOT EXISTS conversion_id      uuid;

CREATE INDEX IF NOT EXISTS idx_creator_earnings_creator_kind
    ON creator_earnings (creator_user_id, kind, created_at DESC);

-- ---------------------------------------------------------------------------------------------
-- 4. Append-only Double-Entry Ledger (SUM(debit) == SUM(credit) per journal)
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ledger_journals (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    idempotency_key text NOT NULL UNIQUE,
    event_type      text NOT NULL,
    reference_id    text NOT NULL,
    currency        text NOT NULL DEFAULT 'INR',
    metadata        jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ledger_entries (
    id              bigserial PRIMARY KEY,
    journal_id      uuid NOT NULL REFERENCES ledger_journals (id) ON DELETE RESTRICT,
    account         text NOT NULL,
    direction       text NOT NULL CHECK (direction IN ('debit', 'credit')),
    amount_paise    bigint NOT NULL CHECK (amount_paise > 0),
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_ledger_entries_account ON ledger_entries (account, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ledger_entries_journal ON ledger_entries (journal_id);

CREATE OR REPLACE FUNCTION reject_ledger_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'ledger_entries is append-only; post a reversing journal instead';
END;
$$;

DROP TRIGGER IF EXISTS trg_ledger_entries_immutable ON ledger_entries;
CREATE TRIGGER trg_ledger_entries_immutable
    BEFORE UPDATE OR DELETE ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();

-- ---------------------------------------------------------------------------------------------
-- 5. Progressive Tax & KYC Profiles (India 194-O / 194-J + Global W-8BEN / W-9)
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS creator_tax_profiles (
    creator_user_id    text PRIMARY KEY,
    country_iso2       text NOT NULL DEFAULT 'IN',
    entity_type        text NOT NULL DEFAULT 'individual_huf'
        CHECK (entity_type IN ('individual_huf', 'company_llp_firm', 'foreign_individual', 'foreign_entity')),
    legal_name         text NOT NULL DEFAULT '',
    pan_enc            text,
    pan_last4          text,
    pan_verified       boolean NOT NULL DEFAULT false,
    gstin              text,
    tax_form_kind      text CHECK (tax_form_kind IN ('none', 'pan_194o', 'w8ben', 'w8bene', 'w9')),
    tax_form_signed_at timestamptz,
    kyc_status         text NOT NULL DEFAULT 'none'
        CHECK (kyc_status IN ('none', 'light_verified', 'full_verified', 'rejected')),
    tds_regime         text NOT NULL DEFAULT '194o'
        CHECK (tds_regime IN ('194o', '194j_tech', '194j_prof', '195_foreign', 'us_1099', 'exempt')),
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS creator_fy_tax_totals (
    creator_user_id  text NOT NULL,
    fy_label         text NOT NULL,
    gross_paise      bigint NOT NULL DEFAULT 0,
    tds_paise        bigint NOT NULL DEFAULT 0,
    updated_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (creator_user_id, fy_label)
);

-- ---------------------------------------------------------------------------------------------
-- 6. Multi-Rail Payout Accounts, Payouts v2 & Instant Closed-Loop Credit Conversions
-- ---------------------------------------------------------------------------------------------
ALTER TABLE creator_payout_accounts
    ADD COLUMN IF NOT EXISTS provider            text NOT NULL DEFAULT 'razorpayx',
    ADD COLUMN IF NOT EXISTS rail                text NOT NULL DEFAULT 'upi',
    ADD COLUMN IF NOT EXISTS currency            text NOT NULL DEFAULT 'INR',
    ADD COLUMN IF NOT EXISTS country_iso2        text NOT NULL DEFAULT 'IN',
    ADD COLUMN IF NOT EXISTS verification_status text NOT NULL DEFAULT 'unverified',
    ADD COLUMN IF NOT EXISTS verified_name       text NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS name_match_score    integer,
    ADD COLUMN IF NOT EXISTS cooldown_until      timestamptz,
    ADD COLUMN IF NOT EXISTS auto_payout_cadence text NOT NULL DEFAULT 'weekly';

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'creator_payout_accounts_provider_check') THEN
        ALTER TABLE creator_payout_accounts
            ADD CONSTRAINT creator_payout_accounts_provider_check
            CHECK (provider IN ('razorpayx', 'cashfree', 'razorpay_route', 'wise', 'dots', 'trolley', 'stripe_connect'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'creator_payout_accounts_rail_check') THEN
        ALTER TABLE creator_payout_accounts
            ADD CONSTRAINT creator_payout_accounts_rail_check
            CHECK (rail IN ('upi', 'imps', 'neft', 'ach', 'sepa', 'local_bank', 'paypal', 'usdc'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'creator_payout_accounts_verif_check') THEN
        ALTER TABLE creator_payout_accounts
            ADD CONSTRAINT creator_payout_accounts_verif_check
            CHECK (verification_status IN ('unverified', 'pending', 'verified', 'failed'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'creator_payout_accounts_cadence_check') THEN
        ALTER TABLE creator_payout_accounts
            ADD CONSTRAINT creator_payout_accounts_cadence_check
            CHECK (auto_payout_cadence IN ('weekly', 'monthly', 'manual'));
    END IF;
END $$;

ALTER TABLE creator_payouts
    ADD COLUMN IF NOT EXISTS provider            text NOT NULL DEFAULT 'razorpayx',
    ADD COLUMN IF NOT EXISTS rail                text NOT NULL DEFAULT 'upi',
    ADD COLUMN IF NOT EXISTS currency            text NOT NULL DEFAULT 'INR',
    ADD COLUMN IF NOT EXISTS gross_paise         integer,
    ADD COLUMN IF NOT EXISTS tds_paise           integer NOT NULL DEFAULT 0 CHECK (tds_paise >= 0),
    ADD COLUMN IF NOT EXISTS payout_fee_paise    integer NOT NULL DEFAULT 0 CHECK (payout_fee_paise >= 0),
    ADD COLUMN IF NOT EXISTS fx_rate             numeric(14, 6),
    ADD COLUMN IF NOT EXISTS provider_payout_id  text,
    ADD COLUMN IF NOT EXISTS trigger_mode        text NOT NULL DEFAULT 'auto_sweep',
    ADD COLUMN IF NOT EXISTS journal_id          uuid REFERENCES ledger_journals (id);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'creator_payouts_trigger_mode_check') THEN
        ALTER TABLE creator_payouts
            ADD CONSTRAINT creator_payouts_trigger_mode_check
            CHECK (trigger_mode IN ('auto_sweep', 'on_demand', 'account_close'));
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS creator_credit_conversions (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    creator_user_id    text NOT NULL,
    org_id             uuid,
    gross_paise        integer NOT NULL CHECK (gross_paise >= 1000),
    tds_paise          integer NOT NULL DEFAULT 0 CHECK (tds_paise >= 0),
    net_paise          integer NOT NULL CHECK (net_paise > 0),
    bonus_bps          integer NOT NULL DEFAULT 1000 CHECK (bonus_bps BETWEEN 0 AND 2500),
    credited_paise     integer NOT NULL CHECK (credited_paise >= net_paise),
    credited_usd       numeric(12, 6) NOT NULL,
    journal_id         uuid REFERENCES ledger_journals (id),
    non_withdrawable   boolean NOT NULL DEFAULT true CHECK (non_withdrawable = true),
    created_at         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_creator_credit_conv_user
    ON creator_credit_conversions (creator_user_id, created_at DESC);
