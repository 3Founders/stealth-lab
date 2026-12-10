-- 263_shared_oauth_pending_and_rate_windows.sql
--
-- Next free number: 264.
--
-- S09 backend: `kell-mcp` runs two replicas, so state that decides whether a request is allowed must
-- not live in one process's memory.
--
--   * `oauth_pending_consents` replaces `tool_oauth._PENDING`: the PKCE verifier, resource and
--     redirect URI for one consent. `DELETE ... RETURNING` makes a state single-use across replicas.
--   * `rate_windows` replaces the per-process sliding windows in `chat_routes`: one row per
--     (key, fixed window), incremented atomically, so two replicas share one budget.
--
-- Additive and idempotent.

CREATE TABLE IF NOT EXISTS oauth_pending_consents (
    state            text PRIMARY KEY,
    owner_id         text NOT NULL,
    registration_id  uuid NOT NULL,
    verifier         text NOT NULL,
    resource         text NOT NULL DEFAULT '',
    scopes           text[] NOT NULL DEFAULT '{}',
    redirect_uri     text NOT NULL DEFAULT '',
    created_at       timestamptz NOT NULL DEFAULT now(),
    expires_at       timestamptz NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_oauth_pending_expiry ON oauth_pending_consents (expires_at);

COMMENT ON TABLE oauth_pending_consents IS
    'Short-lived OAuth authorization-code state (S09): single-use across replicas, pruned by expiry.';

CREATE TABLE IF NOT EXISTS rate_windows (
    key           text NOT NULL,
    window_start  timestamptz NOT NULL,
    hits          integer NOT NULL DEFAULT 0,
    PRIMARY KEY (key, window_start)
);

CREATE INDEX IF NOT EXISTS idx_rate_windows_start ON rate_windows (window_start);

COMMENT ON TABLE rate_windows IS
    'Fixed-window request counters shared by every replica (S09). One atomic upsert per request.';
