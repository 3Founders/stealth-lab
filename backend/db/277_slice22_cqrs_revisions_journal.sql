-- 277_slice22_cqrs_revisions_journal.sql
--
-- Slice 22: CQRS canonical room state (`room_state` with fillfactor=80 for HOT updates &
-- `lease_epoch` fencing), out-of-line full revision history (`room_revisions`), transactional
-- outbox (`room_events`), and sub-step durable journal (`room_step_journal`).

CREATE TABLE IF NOT EXISTS room_state (
    run_id            TEXT PRIMARY KEY,
    schema_version    INTEGER NOT NULL DEFAULT 2,
    current_revision  INTEGER NOT NULL DEFAULT 1,
    lease_epoch       BIGINT NOT NULL DEFAULT 0,
    status            TEXT NOT NULL,
    tree_hash         TEXT NOT NULL DEFAULT '',
    state_json        JSONB NOT NULL,
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
) WITH (fillfactor = 80);

CREATE TABLE IF NOT EXISTS room_revisions (
    run_id              TEXT NOT NULL,
    revision            INTEGER NOT NULL,
    schema_version      INTEGER NOT NULL DEFAULT 2,
    parent_revision     INTEGER,
    step_coord          TEXT,
    tree_hash           TEXT NOT NULL DEFAULT '',
    diff_json           JSONB,
    workspace_tree_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    fields_index_json   JSONB NOT NULL DEFAULT '[]'::jsonb,
    snapshot_json       JSONB NOT NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, revision)
);

CREATE TABLE IF NOT EXISTS room_kernel_events (
    global_seq      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id          TEXT NOT NULL,
    revision        INTEGER NOT NULL,
    lease_epoch     BIGINT NOT NULL DEFAULT 0,
    event_type      TEXT NOT NULL,
    schema_version  INTEGER NOT NULL DEFAULT 2,
    payload_json    JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_room_kernel_events_run ON room_kernel_events (run_id, global_seq);

CREATE TABLE IF NOT EXISTS room_step_journal (
    run_id          TEXT NOT NULL,
    step_coord      TEXT NOT NULL,
    attempt         INTEGER NOT NULL DEFAULT 1,
    sub_seq         INTEGER NOT NULL,
    lease_epoch     BIGINT NOT NULL DEFAULT 0,
    kind            TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    input_digest    TEXT NOT NULL DEFAULT '',
    tree_hash       TEXT NOT NULL DEFAULT '',
    payload_uri     TEXT NOT NULL DEFAULT '',
    payload_json    JSONB NOT NULL DEFAULT '{}'::jsonb,
    cost_inr        DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    status          TEXT NOT NULL DEFAULT 'committed',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, step_coord, attempt, sub_seq),
    UNIQUE (run_id, idempotency_key)
);
