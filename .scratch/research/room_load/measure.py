"""Measure what opening a room actually costs, against the real database.

Each block prints the wall-clock time of the real service function, so the numbers
are the ones a browser waits for (minus network).

Run from the repo root:  python .scratch/research/room_load/measure.py
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "backend"))

for line in open(os.path.join(ROOT, "backend", ".env"), encoding="utf-8", errors="replace"):
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())
os.environ["DATABASE_URL"] = re.sub(r"[?&]sslmode=[^&]*", "", os.environ["DATABASE_URL"])

import asyncpg  # noqa: E402

from app.services import room_runs as rr  # noqa: E402
from app.services import rooms as rm  # noqa: E402
from app.execution import way_runs  # noqa: E402
from app.submissions import api as sub_api  # noqa: E402


def ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)


async def main() -> None:
    pool = await asyncpg.create_pool(
        os.environ["DATABASE_URL"], min_size=2, max_size=8, statement_cache_size=100
    )

    sub = await pool.fetchval(
        """SELECT member_sub FROM room_members
           WHERE removed_at IS NULL GROUP BY member_sub ORDER BY count(*) DESC LIMIT 1"""
    )
    rooms = await pool.fetchval(
        "SELECT count(*) FROM rooms r JOIN room_members m ON m.room_id=r.id "
        "WHERE m.member_sub=$1 AND m.removed_at IS NULL AND r.deleted_at IS NULL",
        sub,
    )
    print(f"busiest member: {sub}  rooms={rooms}\n")

    print("== opening the app: GET /v1/rooms ==")
    for _ in range(2):
        t = time.perf_counter()
        listed = await rm.list_rooms(pool, sub)
        print(f"  list_rooms (today, {len(listed)} rooms)          {ms(t):>6} ms")

    t = time.perf_counter()
    await pool.fetch(
        """SELECT r.*, m.role AS my_role, COALESCE(rd.last_read_seq, 0) AS last_read_seq,
                  (SELECT count(*) FROM room_events e WHERE e.room_id = r.id
                     AND e.seq > COALESCE(rd.last_read_seq, 0) AND e.sender_sub <> $1
                     AND e.kind IN ('msg','system')) AS unread,
                  (SELECT count(*) FROM room_members mm WHERE mm.room_id = r.id AND mm.removed_at IS NULL) AS members,
                  last.sender_handle, last.sender_kind, last.preview, last.created_at AS last_at
             FROM rooms r
             JOIN room_members m ON m.room_id = r.id AND m.member_sub = $1 AND m.removed_at IS NULL
             LEFT JOIN room_reads rd ON rd.room_id = r.id AND rd.member_sub = $1
             LEFT JOIN LATERAL (
                  SELECT sender_handle, sender_kind, left(body,140) AS preview, created_at
                    FROM room_events e2 WHERE e2.room_id = r.id AND e2.kind='msg'
                   ORDER BY e2.seq DESC LIMIT 1) last ON TRUE
            WHERE r.deleted_at IS NULL ORDER BY r.created_at""",
        sub,
    )
    print(f"  list_rooms (one query, LATERAL)                 {ms(t):>6} ms")

    print("\n== opening a room: GET /v1/rooms/{id}/run ==")
    row = await pool.fetchrow(
        """SELECT r.id::text AS room, r.way_submission_id::text AS way
             FROM rooms r JOIN room_members m ON m.room_id = r.id
            WHERE m.member_sub = $1 AND r.way_submission_id IS NOT NULL
              AND r.deleted_at IS NULL
            ORDER BY (SELECT count(*) FROM way_runs w WHERE w.room_id = r.id) DESC
            LIMIT 1""",
        sub,
    )
    if row:
        room_id, way = row["room"], row["way"]
        print(f"  room {room_id}  way {way}")
        for _ in range(2):
            t = time.perf_counter()
            out = await rr.readiness(pool, room_id=room_id, submission_id=way, owner_id=sub)
            print(f"  readiness (today)                               {ms(t):>6} ms  state={out['state']}")

        # same facts, one query
        t = time.perf_counter()
        await pool.fetchrow(
            """SELECT
                 (SELECT json_agg(json_build_object('step', s.step_order, 'title', s.title, 'inputs', s.inputs)
                                  ORDER BY s.step_order)
                    FROM goal_submission_steps s WHERE s.submission_id = $2::uuid) AS needed,
                 (SELECT row_to_json(w) FROM (
                     SELECT id::text AS id, status, next_step, owner_id, waiting, error, step_records,
                            retries, continues, addition_seq, plan, outputs, step_inputs
                       FROM way_runs WHERE room_id = $1::uuid
                      ORDER BY started_at DESC LIMIT 1) w) AS live,
                 (SELECT row_to_json(p) FROM (
                     SELECT g.parent_procedure_id::text AS parent, pr.price_paise AS price
                       FROM goal_submissions g
                       LEFT JOIN procedures pr ON pr.id = g.parent_procedure_id AND pr.t_invalid IS NULL
                      WHERE g.id = $2::uuid) p) AS price""",
            room_id,
            way,
        )
        print(f"  readiness (one query)                           {ms(t):>6} ms")

        live = await rr._live_run(pool, room_id)
        if live:
            for _ in range(2):
                t = time.perf_counter()
                run = await way_runs.get(pool, live["id"], owner_id=sub)
                print(f"  GET /v1/goals/runs/{live['id'][:8]}...            {ms(t):>6} ms  keys={len(run)}")

        for _ in range(2):
            t = time.perf_counter()
            await sub_api.step_costs(pool, way)
            print(f"  GET .../steps/cost                              {ms(t):>6} ms")

        t = time.perf_counter()
        await pool.fetchrow(
            "SELECT r.id, r.room_type, r.way_run_id, r.owner_sub FROM rooms r "
            "JOIN room_members m ON m.room_id=r.id WHERE r.id=$1::uuid AND m.member_sub=$2 "
            "AND m.removed_at IS NULL AND r.deleted_at IS NULL",
            room_id,
            sub,
        )
        print(f"  membership check (canvas gateway)               {ms(t):>6} ms")

    print("\n== a sync pass ==")
    t = time.perf_counter()
    await pool.fetch(
        """SELECT room_id, seq, id, sender_sub, sender_handle, sender_kind, body, created_at, lamport
             FROM room_events WHERE room_id = $1::uuid AND seq > 0 ORDER BY seq LIMIT 200""",
        row["room"] if row else None,
    )
    print(f"  one events page (200)                           {ms(t):>6} ms")

    await pool.close()


asyncio.run(main())
