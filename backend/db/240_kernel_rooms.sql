-- 240_kernel_rooms.sql
--
-- Next free number: 241.
--
-- 238 staged the room columns on `way_runs` and said, in its own comment, that "a Postgres room
-- store is a mechanical addition, but it is not written yet". This is the rest of it: the columns
-- and side tables `crates/htn-server/src/pg_rooms.rs` writes, and nothing else.
--
-- 1. `procedure_row_id` stops being NOT NULL. A trial's procedure lives in `trial_documents`, not
--    in `procedures` — publishing is what moves it into the catalogue (db/239). A kernel room
--    started from a trial therefore has no `procedures` row to point at, and inventing one would
--    put an unpublished, unverified document into the table every buyer searches. The foreign key
--    stays; only the requirement to have a parent goes. Existing rows are unaffected.
--
-- 2. The columns the kernel's own row has and 238 did not add: the document it was started from
--    (`procedure_text`, `goal_text`), the ids its clearinghouse routed it with (`procedure_id`,
--    `goal_uri` — text, because the kernel's registry id is not this table's uuid), whether it is a
--    hybrid run, and the kernel's own room / tenant / parent identity.
--
--    `room_key` holds the kernel's room id verbatim, because a kernel room id is a string
--    (`run-<uuid>`) and `rooms.way_run_id` points at it. `room_id` holds the same value when it
--    parses as a uuid, so the product's existing index and joins keep working for a trial — which
--    is the case that matters. The same split applies to `tenant_key`/`tenant_id`: a kernel tenant
--    is whatever the gateway says, not necessarily a uuid.
--
-- 3. The room's three side tables. They move with the room because they *are* room state: a
--    pending human answer and a sealed blob must survive the restart the room itself survives.
--    Leaving them in the kernel's SQLite file while rooms live here would mean a restart loses
--    answers and blobs the room is still waiting on.
--
-- Additive and idempotent. Nothing is backfilled; an existing `way_runs` row is untouched.

ALTER TABLE way_runs ALTER COLUMN procedure_row_id DROP NOT NULL;

ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS procedure_text  text;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS goal_text       text;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS procedure_id    text;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS goal_uri        text;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS kernel_hybrid   boolean NOT NULL DEFAULT false;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS room_key        text;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS parent_room_key text;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS tenant_key      text;

COMMENT ON COLUMN way_runs.procedure_text IS
    'The .procedure.md the room was started from. The document is the state; a restart resumes from room_workspace_html.';
COMMENT ON COLUMN way_runs.room_key IS
    'The kernel room id, verbatim (rooms.way_run_id points here). room_id holds the same value when it is a uuid.';
COMMENT ON COLUMN way_runs.kernel_hybrid IS
    'The room was routed to a challenger mid-run (the clearinghouse''s hybrid path), not started on it.';

-- The claim query's own index. 238's `idx_way_runs_due` is predicated on `room_id IS NOT NULL`,
-- which is the trial case; this one covers every kernel room, including the ones whose id is not
-- a uuid.
CREATE INDEX IF NOT EXISTS idx_way_runs_room_key_due
    ON way_runs (status, next_wake_at_ms)
    WHERE room_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_way_runs_room_key
    ON way_runs (room_key)
    WHERE room_key IS NOT NULL;

-- ---------------------------------------------------------------- room ACL
--
-- The same three roles the kernel enforces (crates/htn-server/src/db.rs, RoomRole): a viewer may
-- read, a reviewer may also answer a person's step, and only the owner may edit a field.
CREATE TABLE IF NOT EXISTS way_run_acl (
    room_key    text NOT NULL,
    subject     text NOT NULL,
    role        text NOT NULL CHECK (role IN ('owner', 'reviewer', 'viewer')),
    granted_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (room_key, subject)
);

COMMENT ON TABLE way_run_acl IS
    'Who may see or act on a kernel room. Written by the kernel; read by it before every canvas call.';

-- ---------------------------------------------------------------- pending answers
--
-- A person's answer, or a device's result, that arrived while no worker was running. A row rather
-- than a channel message, so it survives until a worker claims the room and consumes it exactly
-- once.
CREATE TABLE IF NOT EXISTS way_run_callbacks (
    run_id      text NOT NULL,
    coord       text NOT NULL,
    payload     text NOT NULL,
    at_ms       bigint NOT NULL,
    PRIMARY KEY (run_id, coord)
);

COMMENT ON TABLE way_run_callbacks IS
    'Answers waiting for a room. Consumed once by the worker that claims it, never replayed.';

-- ---------------------------------------------------------------- sealed blobs
--
-- Ciphertext only: the key is never stored (HTN_BLOB_KEY, or a hash of the callback secret), so a
-- dump of this table is not a dump of the data. `room_key` is 'knowledge' for a knowledge-source
-- blob, which is owned by a tenant rather than a room.
CREATE TABLE IF NOT EXISTS way_run_blobs (
    digest          text PRIMARY KEY,
    room_key        text NOT NULL,
    ciphertext      bytea NOT NULL,
    content_type    text NOT NULL DEFAULT 'application/octet-stream',
    created_at_ms   bigint NOT NULL
);

CREATE INDEX IF NOT EXISTS way_run_blobs_room
    ON way_run_blobs (room_key);

COMMENT ON TABLE way_run_blobs IS
    'Sealed room blobs (bb://sha256/<digest>). Ciphertext only; the key is never stored here.';
