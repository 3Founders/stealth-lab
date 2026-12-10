"""Shared fixed-window rate counters (migration 263's `rate_windows`).

One atomic upsert per request, shared by every replica. A database error allows the request: the
gateway must not turn a metrics-table hiccup into a 429. Callers that cannot reach Postgres at all
fall back to their own in-process window.
"""
from __future__ import annotations

from typing import Any


async def allow(pool: Any, key: str, limit: int, *, seconds: float = 60.0) -> bool:
    if pool is None:
        return True
    try:
        hits = await pool.fetchval(
            """INSERT INTO rate_windows (key, window_start, hits)
               VALUES ($1, to_timestamp(floor(extract(epoch FROM now()) / $2) * $2), 1)
               ON CONFLICT (key, window_start) DO UPDATE SET hits = rate_windows.hits + 1
               RETURNING hits""", str(key), float(seconds))
        return int(hits or 0) <= int(limit)
    except Exception:  # noqa: BLE001 -- before 263, or a transient DB error: do not deny traffic
        return True
