"""Prove the single-query room list returns exactly what the loop returns."""
import asyncio
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "backend"))
for line in open(os.path.join(ROOT, "backend", ".env"), encoding="utf-8", errors="replace"):
    if line.startswith("DATABASE_URL="):
        os.environ["DATABASE_URL"] = line.split("=", 1)[1].strip()
os.environ["DATABASE_URL"] = re.sub(r"[?&]sslmode=[^&]*", "", os.environ["DATABASE_URL"])

import asyncpg


async def main() -> None:
    pool = await asyncpg.create_pool(os.environ["DATABASE_URL"], min_size=1, max_size=4)
    sub = await pool.fetchval(
        "SELECT member_sub FROM room_members WHERE removed_at IS NULL "
        "GROUP BY member_sub ORDER BY count(*) DESC LIMIT 1")
    rooms = await pool.fetch(
        "SELECT r.id FROM rooms r JOIN room_members m ON m.room_id = r.id "
        "WHERE m.member_sub = $1 AND m.removed_at IS NULL AND r.deleted_at IS NULL "
        "ORDER BY r.created_at", sub)

    old = {}
    for r in rooms:
        last = await pool.fetchrow(
            "SELECT sender_handle, sender_kind, left(body,140) AS preview, created_at "
            "FROM room_events WHERE room_id = $1 AND kind = 'msg' ORDER BY seq DESC LIMIT 1",
            r["id"])
        old[r["id"]] = None if last is None else (
            last["sender_handle"], last["sender_kind"], last["preview"], last["created_at"])

    rows = await pool.fetch(
        """SELECT r.id, last.sender_handle, last.sender_kind, last.preview,
                  last.created_at AS last_at
             FROM rooms r
             JOIN room_members m ON m.room_id = r.id AND m.member_sub = $1 AND m.removed_at IS NULL
             LEFT JOIN LATERAL (
                  SELECT sender_handle, sender_kind, left(body,140) AS preview, created_at
                    FROM room_events e2
                   WHERE e2.room_id = r.id AND e2.kind = 'msg'
                   ORDER BY e2.seq DESC LIMIT 1) last ON TRUE
            WHERE r.deleted_at IS NULL ORDER BY r.created_at""", sub)

    bad = 0
    for row in rows:
        new = None if row["sender_handle"] is None else (
            row["sender_handle"], row["sender_kind"], row["preview"], row["last_at"])
        if new != old[row["id"]]:
            bad += 1
            print("MISMATCH", row["id"], old[row["id"]], new)
    print(f"rooms compared: {len(rows)}  mismatches: {bad}")
    await pool.close()


asyncio.run(main())
