-- no-transaction
-- Slice 37.11: Non-blocking concurrent indexes for hot room/blob/child lookups.
-- Executed outside BEGIN/COMMIT via migrate.py's `-- no-transaction` support.

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_rooms_way_run_id
    ON rooms (way_run_id)
    WHERE way_run_id IS NOT NULL;

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_way_runs_parent_room_key
    ON way_runs (parent_room_key)
    WHERE parent_room_key IS NOT NULL;
