-- 251_user_provider_keys.sql
--
-- Next free number: 252.
--
-- Slice S03 (docs/blinkit/slice03spec.md §3.1). Three tables, all additive and idempotent.
--
-- Why this exists at all: `lib/byok/vault.ts` keeps a person's key in their browser and it never reaches kell -- the
-- right default for chat. A kernel run cannot use that key. The Rust worker makes the model call, on a machine the
-- browser is not on, so a run that needs a person's key needs it server-side for the length of the call. The honest
-- cost is that kell can decrypt it while a run is using it; the mitigations are `secret_box` at rest, `base_url`
-- binding a key to the one host its owner named, and never passing a key into a sandbox (the run token stays the only
-- credential a sandbox holds).
--
--   user_provider_keys   one row per (person, provider, label). The ciphertext is `secret_box` v1, whose associated data
--                        binds the row's owner and id, so a ciphertext copied onto another row fails to decrypt.
--                        `scope='way'` means the credential belongs to ONE procedure and may be used for runs of that
--                        procedure only -- a creator publishing a Way that needs their own account.
--   custom_model_listings  an OpenAI-compatible model a person has brought (model id, context, prices). A Way priced
--                        from an `unpriced` listing (both prices NULL) is refused at publish.
--   model_attempts       ONE row per provider attempt: what was asked for, what ran, and WHY this attempt happened.
--                        This is what makes `auto` and `pinned` recorded rather than implied, and what a Way's measured
--                        price can be audited against. `provider_call_ledger` cannot hold it: its organization_id is
--                        NOT NULL, and a person's own run has no organisation.

CREATE TABLE IF NOT EXISTS user_provider_keys (
    id                 uuid PRIMARY KEY,
    owner_id           text NOT NULL,                 -- user:<subject>
    provider           text NOT NULL,                 -- deepinfra | openai | anthropic | ...
    base_url           text NOT NULL,                 -- the only host this key may be sent to
    label              text NOT NULL DEFAULT '',
    scope              text NOT NULL DEFAULT 'runs'
                       CHECK (scope IN ('chat', 'runs', 'way')),
    way_row_id         uuid REFERENCES procedures (id) ON DELETE CASCADE,   -- set iff scope = 'way'
    per_run_cap_paise  bigint CHECK (per_run_cap_paise IS NULL OR per_run_cap_paise >= 0),
    ciphertext         text NOT NULL,                 -- secret_box; plaintext never stored
    key_hint           text NOT NULL DEFAULT '',      -- last 4 chars, for recognition only
    created_at         timestamptz NOT NULL DEFAULT now(),
    revoked_at         timestamptz,
    UNIQUE (owner_id, provider, label),
    CHECK (scope <> 'way' OR way_row_id IS NOT NULL),
    CHECK (scope = 'way' OR way_row_id IS NULL)
);

-- Every lookup the gateway makes is "this person's live keys, or this Way's live key".
CREATE INDEX IF NOT EXISTS idx_user_provider_keys_owner
    ON user_provider_keys (owner_id) WHERE revoked_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_user_provider_keys_way
    ON user_provider_keys (way_row_id) WHERE revoked_at IS NULL AND way_row_id IS NOT NULL;

COMMENT ON COLUMN user_provider_keys.base_url IS
    'The host this key may be sent to, and no other: a key presented for a different host is refused, not retried there.';
COMMENT ON COLUMN user_provider_keys.scope IS
    'runs: this person''s own runs and chat. way: runs of way_row_id only, never chat, never another Way.';

CREATE TABLE IF NOT EXISTS custom_model_listings (
    id               uuid PRIMARY KEY,
    owner_id         text NOT NULL,
    provider_key     uuid REFERENCES user_provider_keys (id) ON DELETE CASCADE,
    model            text NOT NULL,
    display_name     text NOT NULL DEFAULT '',
    context_tokens   integer,
    input_per_mtok   numeric(12, 6),
    output_per_mtok  numeric(12, 6),
    created_at       timestamptz NOT NULL DEFAULT now(),
    revoked_at       timestamptz,
    UNIQUE (owner_id, model)
);

COMMENT ON COLUMN custom_model_listings.input_per_mtok IS
    'NULL on both prices means `unpriced`: usable, marked as such, and a Way may not be priced from it.';

CREATE TABLE IF NOT EXISTS model_attempts (
    id          bigserial PRIMARY KEY,
    owner_id    text,                            -- whose run or chat call this was, when it is a person's
    run_id      uuid,
    step_coord  text,
    requested   text NOT NULL,                   -- a model id, or 'auto'
    mode        text NOT NULL CHECK (mode IN ('auto', 'pinned')),
    tier        text NOT NULL CHECK (tier IN ('platform', 'creator', 'byo')),
    connection  text NOT NULL,                   -- the registry connection_id actually tried
    provider    text NOT NULL,
    model       text NOT NULL,
    outcome     text NOT NULL CHECK (outcome IN ('ok', 'failed', 'refused')),
    reason      text NOT NULL DEFAULT '',        -- why THIS attempt happened ("primary 503", "the first choice")
    latency_ms  integer,
    cost_usd    numeric(12, 6),
    at          timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_model_attempts_run ON model_attempts (run_id, at);
CREATE INDEX IF NOT EXISTS idx_model_attempts_owner ON model_attempts (owner_id, at DESC);

COMMENT ON TABLE model_attempts IS
    'One row per provider attempt, written by app/providers/attempts.py. A refusal is an attempt too: "this Way runs on '
    'model X" is only a promise if the failure to run on X is visible.';
