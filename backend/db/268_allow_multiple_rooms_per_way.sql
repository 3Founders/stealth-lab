-- Allow a buyer to open a fresh room for each run of the same Way so every run
-- lives as its own entry in the leftmost sidebar instead of overwriting prior runs.
DROP INDEX IF EXISTS rooms_owner_way_live;
CREATE INDEX IF NOT EXISTS idx_rooms_owner_way_live
    ON rooms (owner_sub, way_submission_id, created_at DESC)
    WHERE way_submission_id IS NOT NULL AND deleted_at IS NULL;
