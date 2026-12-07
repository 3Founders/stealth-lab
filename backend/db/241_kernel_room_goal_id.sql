-- 241_kernel_room_goal_id.sql
--
-- Next free number: 242.
--
-- One column 240 missed. `RoomRow.goal_id` (crates/htn-server/src/db.rs) is the goal contract a
-- room was launched against, and the kernel carries it on the row; `way_runs` had no column for it,
-- so `PgRooms::insert` failed with `column "goal_id" of relation "way_runs" does not exist`.
--
-- Text, not uuid, for the same reason as `procedure_id` in 240: the kernel's id is whatever the
-- caller supplied, and a room must not fail to start because the gateway sent a non-uuid string.
--
-- Additive and idempotent.

ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS goal_id text;

COMMENT ON COLUMN way_runs.goal_id IS
    'The goal contract the room was launched against, as the caller supplied it.';
