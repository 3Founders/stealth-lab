-- Slice 24A: Durable Postgres-backed sandbox lease registry so warm Agent37 VMs
-- survive kell-mcp restarts without leaking or orphaning.
CREATE TABLE IF NOT EXISTS sandbox_leases (
    run_id       TEXT NOT NULL,
    zone         TEXT NOT NULL,
    template     TEXT NOT NULL,
    instance_id  TEXT NOT NULL,
    provider     TEXT NOT NULL DEFAULT 'agent37',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at   TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (run_id, zone, template)
);

CREATE INDEX IF NOT EXISTS idx_sandbox_leases_expires
    ON sandbox_leases (expires_at);
