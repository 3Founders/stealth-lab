-- 269_tool_and_model_auth_urls.sql
--
-- Next free number: 271 (268 and 270 shipped before this file; 269 was left for S10 3.6).
--
-- Slice S10 (docs/blinkit/slice10spec.md 3.6): the same two-URL shape for a tool and for a model.
--
--   * `url` / `base_url` is where the credential is SENT: the resource that spends it.
--   * `auth_url` is where a human is SENT to create or copy that credential.
--
-- They are separate because they are different trust decisions, and they are constrained to the same registrable
-- domain (app/services/url_guard.py::check_auth_url) so a registration cannot point its "get a key here" link at a
-- phishing page on another domain.
--
-- Everything here is additive and idempotent. `destination_host` is denormalised from `base_url` at write time so a
-- credential-reuse lookup by host is an index scan rather than a URL parse per row.

ALTER TABLE tool_registrations ADD COLUMN IF NOT EXISTS auth_url text;

ALTER TABLE user_provider_keys ADD COLUMN IF NOT EXISTS auth_url text;
ALTER TABLE user_provider_keys ADD COLUMN IF NOT EXISTS destination_host text;
ALTER TABLE user_provider_keys ADD COLUMN IF NOT EXISTS daily_spend_cap_paise bigint;

-- A daily cap is a spend ceiling, not a balance: negative would mean "unlimited" in a way no reader expects.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'user_provider_keys_daily_cap_nonnegative'
    ) THEN
        ALTER TABLE user_provider_keys
            ADD CONSTRAINT user_provider_keys_daily_cap_nonnegative
            CHECK (daily_spend_cap_paise IS NULL OR daily_spend_cap_paise >= 0);
    END IF;
END $$;

COMMENT ON COLUMN tool_registrations.auth_url IS
    'Where a human gets this tool''s credential. Display-only, never dialled; must share a registrable domain with url.';
COMMENT ON COLUMN user_provider_keys.auth_url IS
    'Where a human gets this model key. Display-only, never dialled; must share a registrable domain with base_url.';
COMMENT ON COLUMN user_provider_keys.destination_host IS
    'Lowercased host of base_url. A key bound here may be reused for another connection to the same host.';
COMMENT ON COLUMN user_provider_keys.daily_spend_cap_paise IS
    'Optional ceiling on this key''s spend per UTC day, in paise. NULL means the per-run cap is the only ceiling.';

-- Credential reuse by host. `tool_credentials.destination_host` exists from 254; the guard keeps this file runnable
-- on a database that predates that table (the MCP image starts before migrations run).
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
         WHERE table_name = 'tool_credentials' AND column_name = 'destination_host'
    ) THEN
        EXECUTE 'CREATE INDEX IF NOT EXISTS idx_tool_credentials_owner_host '
                'ON tool_credentials (owner_id, destination_host) WHERE revoked_at IS NULL';
    END IF;
END $$;

-- The same lookup for model keys. Both columns exist by the ALTERs above, so this needs no guard.
CREATE INDEX IF NOT EXISTS idx_user_provider_keys_owner_host
    ON user_provider_keys (owner_id, destination_host) WHERE revoked_at IS NULL;
