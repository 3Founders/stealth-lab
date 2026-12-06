-- 238_execution_rooms.sql
--
-- Next free number: 239.
--
-- What this adds, and why nothing here is a new table.
--
-- 1. `procedures.body_md` / `goals.body_md` — the kernel's document format is Markdown, and these
--    two tables predate it. A row authored as a `.procedure.md` stores it verbatim here; a row that
--    was not is rendered from its columns by htn-server's repository (crates/htn-server/src/repo.rs),
--    which refuses rather than guesses when a step has no locator. Nullable and no backfill: an
--    existing row is untouched and keeps working through the renderer.
--
-- 2. `way_runs` gains the execution-room columns. `way_runs` IS the run table (db/206, db/226), so
--    patching it is the whole point — a second `execution_rooms` table would duplicate the one row
--    a buyer already paid for, and the licence/purchase binding in `way_runs.start` would have to
--    be re-implemented against it. The lease columns are the worker pool's
--    (crates/htn-server/src/room_worker.rs): a worker claims a row by writing `lease_owner` and
--    `lease_expires_at_ms`, renews while it works, and clears it when it parks or finishes. An
--    expired lease is claimable, which is the crash-recovery path.
--
-- 3. The status vocabulary widens. The existing values (running, waiting_session, waiting_human,
--    done, failed, cancelled) stay — a row written before this migration is still valid — and the
--    room lifecycle adds queued, suspended, verified, rolled_back. The CHECK is dropped and
--    re-added because Postgres cannot alter a constraint in place; the DROP is IF EXISTS so this
--    file is idempotent.
--
-- Additive and idempotent. Nothing is backfilled, nothing is dropped but the old CHECK.
--
-- The one thing this migration does NOT do is switch the product's launch endpoint to it. The
-- Rust worker's room store is SQLite today (crates/htn-server/src/db.rs); the columns here are the
-- same names and types so a Postgres room store is a mechanical addition, but it is not written
-- yet. Until it is, `room_runs.start()` keeps running inline — a `queued` row written now would be
-- drained by nothing, which is worse than a slower start. The migration is staged so the switch is
-- a code change, not another schema change.

ALTER TABLE procedures ADD COLUMN IF NOT EXISTS body_md text;
ALTER TABLE goals      ADD COLUMN IF NOT EXISTS body_md text;

COMMENT ON COLUMN procedures.body_md IS
    'The procedure as a .procedure.md document. NULL = render it from steps/parameter_schema.';
COMMENT ON COLUMN goals.body_md IS
    'The goal as a .goal.md document. NULL = render it from verification_requirement.';

-- ---------------------------------------------------------------- execution rooms

ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS room_workspace_html text;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS current_revision    integer NOT NULL DEFAULT 0;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS inputs_json         jsonb   NOT NULL DEFAULT '{}';
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS outputs_json        jsonb;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS escrow_locked_inr   numeric(14, 2) NOT NULL DEFAULT 0;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS escrow_spent_inr    numeric(14, 2) NOT NULL DEFAULT 0;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS lease_owner         text;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS lease_expires_at_ms bigint;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS next_wake_at_ms     bigint;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS attempt_count       integer NOT NULL DEFAULT 0;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS last_error          text;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS webhook_url         text;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS tenant_id           uuid;
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS parent_room_id      uuid;

COMMENT ON COLUMN way_runs.room_workspace_html IS
    'The latest workspace.html. The document is the state: a restart resumes from it, not from a replay.';
COMMENT ON COLUMN way_runs.lease_owner IS
    'The worker holding this room. NULL = nobody; an expired lease is claimable by the next worker.';
COMMENT ON COLUMN way_runs.next_wake_at_ms IS
    'When a parked room is due again. A room waiting on a poll or a person is released, not held.';
COMMENT ON COLUMN way_runs.outputs_json IS
    'Non-PRIVATE outputs, written at a terminal state. A PRIVATE field never leaves the room.';

ALTER TABLE way_runs DROP CONSTRAINT IF EXISTS way_runs_status_check;
ALTER TABLE way_runs ADD CONSTRAINT way_runs_status_check CHECK (status IN (
    'running', 'waiting_session', 'waiting_human', 'done', 'failed', 'cancelled',
    'queued', 'suspended', 'verified', 'rolled_back'
));

-- The claim query's own index: due rooms first, and only rooms (a run made outside a room keeps
-- room_id NULL and is never claimed by the pool).
CREATE INDEX IF NOT EXISTS idx_way_runs_due
    ON way_runs (status, next_wake_at_ms)
    WHERE room_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_way_runs_lease
    ON way_runs (lease_expires_at_ms)
    WHERE lease_owner IS NOT NULL;
