"""Check the JSON `list_rooms` builds for the rows that exercise `_room_json`'s column guards."""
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
from app.services import rooms as rm


async def main() -> None:
    pool = await asyncpg.create_pool(os.environ["DATABASE_URL"], min_size=1, max_size=4)
    subs = await pool.fetch(
        "SELECT member_sub FROM room_members WHERE removed_at IS NULL "
        "GROUP BY member_sub ORDER BY count(*) DESC LIMIT 3")
    for s in subs:
        out = await rm.list_rooms(pool, s["member_sub"])
        kinds = {}
        for r in out:
            kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
        print(f"{s['member_sub']}: {len(out)} rooms, kinds={kinds}, "
              f"way_ids={sum(1 for r in out if r['way_id'])}, "
              f"with_last={sum(1 for r in out if r['last'])}")
    # What the database says those counts should be.
    print("db says:", await pool.fetchrow(
        "SELECT count(*) FILTER (WHERE way_submission_id IS NOT NULL) AS execution_rooms FROM rooms WHERE deleted_at IS NULL"))
    await pool.close()


asyncio.run(main())
