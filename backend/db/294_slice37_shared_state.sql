-- Slice 37: Shared multi-worker state without Redis (Postgres-only for 2-founder team).
-- 1. UNLOGGED GCRA rate limiter (zero WAL overhead, no 2x boundary bursts)
-- 2. Stripe/Brandur state-machine idempotency_keys (for billing orders & CAitL resumes)
-- 3. Multi-worker CAitL room_agent_presence

CREATE UNLOGGED TABLE IF NOT EXISTS rate_limit_tat (
    key TEXT PRIMARY KEY,
    tat TIMESTAMPTZ NOT NULL
) WITH (
    autovacuum_vacuum_scale_factor = 0.05,
    autovacuum_vacuum_threshold = 50
);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    tenant_id       TEXT NOT NULL,
    idempotency_key TEXT NOT NULL CHECK (length(idempotency_key) BETWEEN 8 AND 255),
    request_hash    BYTEA NOT NULL,
    status          TEXT NOT NULL DEFAULT 'started'
                    CHECK (status IN ('started', 'completed')),
    recovery_point  TEXT NOT NULL DEFAULT 'started',
    response_code   INT,
    response_body   JSONB,
    locked_until    TIMESTAMPTZ NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_idempotency_keys_created_at
    ON idempotency_keys (created_at);

CREATE TABLE IF NOT EXISTS room_agent_presence (
    room_id      TEXT PRIMARY KEY,
    agent_client TEXT NOT NULL DEFAULT 'coding_agent',
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
