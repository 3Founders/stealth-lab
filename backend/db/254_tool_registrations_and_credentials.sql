-- 254_tool_registrations_and_credentials.sql
--
-- Next free number: 255.
--
-- Slice S04 (docs/blinkit/slice04spec.md §3.1 and §3.9). Four tables, all additive and idempotent.
--
-- This file is 252 + 253 combined. It was first written as `252_tool_registrations_and_credentials.sql`, but 252 was
-- already taken in production by `252_custom_model_listing_visibility.sql` (commit `685d1b78`), so the number was
-- reallocated before this file ever shipped. The follow-up `detail` column from the withdrawn 253 is included here,
-- so one file creates the complete schema on a fresh database and completes it on one that already has the tables.
--
-- Why this exists: a person registers a tool kell does not ship with, and a Way calls it from inside the Rust
-- kernel. That means a user-supplied URL is dialled with a credential attached, which is an SSRF primitive and a
-- confused-deputy risk. The tables are shaped so that neither is possible by construction:
--
--   tool_registrations      one row per (owner, url). `visibility='public'` is a wholesale tool whose credential
--                           stays sealed and platform-owned, so a buyer needs zero keys; `unit_price_paise` is what
--                           a call costs, exposed by discovery so a builder sees the price before calling.
--   tool_manifest_pins      the manifest the owner approved, one row per tool, hashed over the COMPLETE definition
--                           (name, description, inputSchema, outputSchema, annotations). A flipped readOnlyHint or
--                           destructiveHint changes what the model believes it may do, so a description-only hash
--                           is not pinning (OWASP MCP Security Cheat Sheet).
--   tool_credentials        a secret bound to ONE host. Not a provider, not a URL prefix: a host. A token minted
--                           for one MCP server is not sent to another (RFC 8707 audience binding), which is what
--                           `resource` records. `ciphertext` is `secret_box`; plaintext is never stored.
--   tool_calls              one row per attempt, refused or not. A refusal is an attempt too: "this Way calls tool
--                           X" is only a promise if the refusal to call X is visible. `provider_call_ledger` cannot
--                           hold these: its organization_id is NOT NULL and a person's run has no organisation.
--                           `detail` says *what would have made a refusal work* (the resource and scopes a missing
--                           credential needed), so the room can ask for exactly those.

CREATE TABLE IF NOT EXISTS tool_registrations (
    id                uuid PRIMARY KEY,
    owner_id          text NOT NULL,
    label             text NOT NULL,
    kind              text NOT NULL CHECK (kind IN ('remote_mcp', 'https')),
    url               text NOT NULL,
    visibility        text NOT NULL DEFAULT 'private' CHECK (visibility IN ('private', 'public')),
    pricing_model     text NOT NULL DEFAULT 'free' CHECK (pricing_model IN ('free', 'per_call', 'byo_only')),
    unit_price_paise  bigint NOT NULL DEFAULT 0 CHECK (unit_price_paise >= 0),
    manifest_sha256   text NOT NULL,           -- the manifest the owner approved
    approved_at       timestamptz,
    disabled_at       timestamptz,
    created_at        timestamptz NOT NULL DEFAULT now(),
    UNIQUE (owner_id, url)
);

CREATE TABLE IF NOT EXISTS tool_manifest_pins (
    registration_id   uuid NOT NULL REFERENCES tool_registrations (id) ON DELETE CASCADE,
    tool_name         text NOT NULL,
    -- sha256 over the complete definition: name, description, inputSchema, outputSchema, annotations.
    definition_sha256 text NOT NULL,
    pinned_at         timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (registration_id, tool_name)
);

CREATE TABLE IF NOT EXISTS tool_credentials (
    id                uuid PRIMARY KEY,
    owner_id          text NOT NULL,
    registration_id   uuid REFERENCES tool_registrations (id) ON DELETE CASCADE,
    -- The secret goes to this host and no other. Not a provider, not a URL prefix: a host.
    destination_host  text NOT NULL,
    kind              text NOT NULL DEFAULT 'header'
                      CHECK (kind IN ('header', 'oauth')),
    header_name       text NOT NULL DEFAULT 'Authorization',
    header_prefix     text NOT NULL DEFAULT 'Bearer ',
    ciphertext        bytea NOT NULL,          -- secret_box; plaintext never stored
    refresh_ciphertext bytea,                  -- OAuth refresh token, same sealing
    scope             text NOT NULL DEFAULT '',-- the granted OAuth scopes, space-separated
    resource          text NOT NULL DEFAULT '',-- RFC 8707 resource the token is bound to
    token_expires_at  timestamptz,
    key_hint          text NOT NULL DEFAULT '',-- last 4 chars, for recognition only
    created_at        timestamptz NOT NULL DEFAULT now(),
    revoked_at        timestamptz,
    UNIQUE (owner_id, registration_id, destination_host)
);

-- One row per call, refused or not. The kernel's calls are not org-governed, so they cannot use
-- provider_call_ledger (its organization_id is NOT NULL).
CREATE TABLE IF NOT EXISTS tool_calls (
    id            bigserial PRIMARY KEY,
    run_id        uuid,
    step_coord    text,
    registration  uuid,
    tool_name     text NOT NULL,
    outcome       text NOT NULL CHECK (outcome IN ('ok', 'refused', 'failed')),
    code          text NOT NULL DEFAULT '',    -- TOOL_UNREACHABLE | TOOL_DEFINITION_CHANGED | ...
    latency_ms    integer,
    cost_usd      numeric(12, 6),
    -- Why a refusal happened, when the code alone is not enough: the resource and scopes a missing credential
    -- would have needed, so the room can ask for exactly those. Never contains a secret.
    detail        jsonb,
    at            timestamptz NOT NULL DEFAULT now()
);

-- For a database that already has `tool_calls` from the withdrawn 252: `CREATE TABLE IF NOT EXISTS` above is a
-- no-op there, so the column is added explicitly. On a fresh database it already exists and this is a no-op.
ALTER TABLE tool_calls ADD COLUMN IF NOT EXISTS detail jsonb;

CREATE INDEX IF NOT EXISTS idx_tool_calls_run ON tool_calls (run_id, at);
CREATE INDEX IF NOT EXISTS idx_tool_registrations_public
    ON tool_registrations (visibility, approved_at) WHERE disabled_at IS NULL;

COMMENT ON COLUMN tool_credentials.destination_host IS
    'The one host this secret may be sent to. A leaked credential cannot be replayed against a host its owner '
    'never named.';
COMMENT ON COLUMN tool_credentials.resource IS
    'RFC 8707 resource indicator the token is bound to. A token minted for server A is not sent to server B.';
COMMENT ON COLUMN tool_calls.detail IS
    'Why a refusal happened when the code alone is not enough: the resource and scopes a missing credential would '
    'have needed. Never contains a secret.';
COMMENT ON TABLE tool_calls IS
    'One row per tool attempt, including refusals: a refused call is an attempt, not an absence.';
