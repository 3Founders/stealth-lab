-- 267_commercial_and_async_tools.sql
--
-- Next free number: 268.
--
-- S10: paid tools whose upstream work is long-running (`202 Accepted`). Additive and idempotent.

ALTER TABLE tool_registrations
    ADD COLUMN IF NOT EXISTS execution_mode text NOT NULL DEFAULT 'sync',
    ADD COLUMN IF NOT EXISTS async_timeout_sec integer NOT NULL DEFAULT 300,
    ADD COLUMN IF NOT EXISTS webhook_secret_enc text;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'tool_registrations_execution_mode_check') THEN
        ALTER TABLE tool_registrations
            ADD CONSTRAINT tool_registrations_execution_mode_check
            CHECK (execution_mode IN ('sync', 'async_poll', 'async_webhook'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'tool_registrations_async_timeout_check') THEN
        ALTER TABLE tool_registrations
            ADD CONSTRAINT tool_registrations_async_timeout_check
            CHECK (async_timeout_sec BETWEEN 5 AND 3600);
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS tool_async_jobs (
    id               uuid PRIMARY KEY,
    tool_call_id     uuid,
    room_id          text NOT NULL,
    coord            text,
    external_job_id  text NOT NULL,
    poll_url         text,
    poll_token_hash  text,
    status           text NOT NULL DEFAULT 'pending'
                       CHECK (status IN ('pending', 'polling', 'done', 'failed', 'expired')),
    result_json      jsonb,
    error            text NOT NULL DEFAULT '',
    expires_at       timestamptz NOT NULL,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (room_id, coord, external_job_id)
);

CREATE INDEX IF NOT EXISTS idx_tool_async_jobs_open
    ON tool_async_jobs (status, expires_at)
    WHERE status IN ('pending', 'polling');

ALTER TABLE tool_calls
    ADD COLUMN IF NOT EXISTS async_job_id uuid REFERENCES tool_async_jobs (id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS unit_price_paise integer NOT NULL DEFAULT 0
        CHECK (unit_price_paise >= 0);

COMMENT ON TABLE tool_async_jobs IS
    'One long-running upstream tool call (S10): 202 Accepted, polled or webhook-completed, never a held socket.';
COMMENT ON COLUMN tool_registrations.webhook_secret_enc IS
    'The owner''s signing secret, sealed by secret_box under (owner, registration). Never returned.';
