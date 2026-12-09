-- 250_lease_epoch_and_durable_callbacks.sql
--
-- Next free number: 256.
--
-- Slice S01 (docs/blinkit/slice01spec.md). Three changes, all additive and idempotent.
--
-- 1. `way_runs.lease_epoch` — the fencing token.
--
--    `lease_owner` says *who* holds the room; `lease_expires_at_ms` says *until when*. Neither can
--    stop the one failure that matters: a worker that was paused (GC, hypervisor migration, a
--    debugger, SIGSTOP) longer than its lease, waking up and writing over the worker that took the
--    room. A timestamp cannot be the token because two clocks disagree; the epoch is a monotonic
--    integer incremented by every claim, and every write a worker makes carries it:
--
--        UPDATE way_runs SET ... WHERE id = $1 AND lease_owner = $2 AND lease_epoch = $3
--
--    A zero-row update is `LeaseLost`, and the worker stops at its next checkpoint instead of
--    finishing a run somebody else already owns. Default 0 so an existing row is fenced at epoch 0
--    rather than NULL (NULL would make every predicate silently false).
--
-- 2. `way_run_callbacks` gains what a restart needs.
--
--    The table already had `(run_id, coord, payload, at_ms)`, which is enough for a live process and
--    not enough for a restarted one: the callback token lived in `AppState.issued`, an in-memory
--    map, so after a restart the server could not tell a valid answer from a forged one and answered
--    409 to the person who had just been asked a question.
--
--    Two markers, not one, because "answered" and "applied" are different facts and a crash can fall
--    between them:
--
--      payload = '' AND answered_at IS NULL   -> the step is suspended and nobody has answered
--      payload <> '' AND answered_at NOT NULL -> a person answered; the worker has not applied it
--      consumed_at NOT NULL                   -> the worker applied it exactly once
--
--    The route writes `answered_at` (a second POST for the same coord finds it set and answers 409).
--    The worker writes `consumed_at` after the document is persisted, so a crash before that re-runs
--    an already-applied answer, which the engine refuses because the step is no longer suspended.
--    That is at-least-once delivery with an idempotent effect, which is the only honest guarantee.
--
-- 3. `room_blobs` — authorization for content-addressed bytes.
--
--    Blobs are deduplicated by SHA-256: two rooms uploading the same PDF share one `raw_objects` row.
--    That makes the digest an *address*, never a capability. Knowing a SHA-256 must not grant a read,
--    so the bytes (`raw_objects` + object storage) and the permission (`room_blobs`) are separate
--    tables, and every read checks a row here before returning bytes or issuing a presigned URL.
--
--    `way_run_blobs` (db/240) stays as the sealed-bytea store for a standalone kernel with no
--    Postgres and no object storage. It is not used by the hosted deployment.

ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS lease_epoch bigint NOT NULL DEFAULT 0;

COMMENT ON COLUMN way_runs.lease_epoch IS
    'Monotonic fencing token. Incremented on every claim; every worker write predicates on it.';

-- A claim reads the due row by lease, so the index that already exists on the expiry is enough;
-- this one covers the epoch predicate's column without a heap fetch on the hot write path.
CREATE INDEX IF NOT EXISTS idx_way_runs_lease_epoch
    ON way_runs (id, lease_epoch)
    WHERE lease_owner IS NOT NULL;

ALTER TABLE way_run_callbacks ADD COLUMN IF NOT EXISTS callback_id  text;
ALTER TABLE way_run_callbacks ADD COLUMN IF NOT EXISTS expires_at_ms bigint;
ALTER TABLE way_run_callbacks ADD COLUMN IF NOT EXISTS answered_at  timestamptz;
ALTER TABLE way_run_callbacks ADD COLUMN IF NOT EXISTS consumed_at  timestamptz;

COMMENT ON COLUMN way_run_callbacks.callback_id IS
    'The token the kernel suspended with. The only thing that makes an answer valid after a restart.';
COMMENT ON COLUMN way_run_callbacks.answered_at IS
    'A person answered. Set once; a second answer for the same coord is refused.';
COMMENT ON COLUMN way_run_callbacks.consumed_at IS
    'The worker applied the answer. Set after the document is persisted, so a crash replays safely.';

CREATE INDEX IF NOT EXISTS idx_way_run_callbacks_pending
    ON way_run_callbacks (run_id)
    WHERE consumed_at IS NULL AND payload <> '';

CREATE TABLE IF NOT EXISTS room_blobs (
    room_key      text NOT NULL,
    sha256        text NOT NULL,
    display_name  text NOT NULL DEFAULT '',
    content_type  text NOT NULL DEFAULT 'application/octet-stream',
    size_bytes    bigint NOT NULL CHECK (size_bytes >= 0),
    created_by    text NOT NULL DEFAULT '',
    created_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (room_key, sha256)
);

COMMENT ON TABLE room_blobs IS
    'Who may read a content-addressed blob. The digest is an address, not a capability.';

CREATE INDEX IF NOT EXISTS idx_room_blobs_sha ON room_blobs (sha256);
