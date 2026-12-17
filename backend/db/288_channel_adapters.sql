-- 286_channel_adapters.sql
--
-- Unified Channel Adapters (Slack, GitHub PR, Coding-Agent SSE/MCP, Linear/Jira/Email):
--   1. `channel_bindings`: maps an external thread/PR/issue to a Kell execution room & run.
--   2. `channel_events_outbox`: durable cursor-ordered event log (`step.suspended`,
--      `run.verified`, `run.rolled_back`) powering both webhook delivery and Coding-Agent SSE
--      with `after_seq` cursor replay (zero missed wakeups across reconnects).
--
-- Additive and idempotent.

CREATE TABLE IF NOT EXISTS channel_bindings (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    channel_type          TEXT NOT NULL CHECK (channel_type IN (
                              'slack', 'github', 'coding_agent', 'linear', 'jira', 'email'
                          )),
    external_thread_key   TEXT NOT NULL,
    room_id               UUID NOT NULL,
    run_id                UUID,
    owner_id              UUID NOT NULL,
    delivery_target_json  JSONB NOT NULL DEFAULT '{}'::jsonb,
    active                BOOLEAN NOT NULL DEFAULT TRUE,
    scope                 TEXT NOT NULL DEFAULT 'private',
    source                TEXT NOT NULL DEFAULT 'channel_adapter',
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (channel_type, external_thread_key)
);

CREATE INDEX IF NOT EXISTS idx_channel_bindings_room
    ON channel_bindings (room_id)
    WHERE active = TRUE;

CREATE TABLE IF NOT EXISTS channel_events_outbox (
    seq            BIGSERIAL PRIMARY KEY,
    event_id       UUID NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    channel_type   TEXT NOT NULL CHECK (channel_type IN (
                       'slack', 'github', 'coding_agent', 'linear', 'jira', 'email'
                   )),
    room_id        UUID NOT NULL,
    run_id         UUID,
    step_coord     TEXT,
    event_kind     TEXT NOT NULL CHECK (event_kind IN (
                       'step.suspended', 'step.escalated', 'run.verified', 'run.rolled_back'
                   )),
    payload_json   JSONB NOT NULL DEFAULT '{}'::jsonb,
    delivered_at   TIMESTAMPTZ,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_channel_events_room_seq
    ON channel_events_outbox (room_id, seq ASC);

CREATE INDEX IF NOT EXISTS idx_channel_events_undelivered
    ON channel_events_outbox (channel_type, seq ASC)
    WHERE delivered_at IS NULL;
