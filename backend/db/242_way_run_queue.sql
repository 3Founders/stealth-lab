-- 242: the run queue's claim index (app/execution/run_worker.py).
--
-- 238 added the queue columns and a partial index for ROOM runs. The worker also claims a queued run
-- started without a room (an MCP run_way with no session callback), so the queue index must not require
-- room_id. The expired-lease side already has idx_way_runs_lease (238).
--
-- Additive and idempotent. Next free number: 243.

CREATE INDEX IF NOT EXISTS idx_way_runs_queued
    ON way_runs (next_wake_at_ms)
    WHERE status = 'queued';
