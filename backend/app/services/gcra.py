"""Lock-free Postgres GCRA (Generic Cell Rate Algorithm) rate limiter on an UNLOGGED table.

Slice 37.1 / 37.10: Replaces fixed-window `rate_windows` upserts for high-QPS limiters:
- Smooth sliding rate (eliminates 2x fixed-window boundary bursts)
- UNLOGGED storage skips WAL flushes on Neon Postgres
- Single atomic CTE safe across all 4 kell-mcp uvicorn workers with zero Redis
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class GcraDecision:
    allowed: bool
    retry_after_sec: int = 0


_GCRA_SQL = """
WITH params AS (
    SELECT
        $1::text AS k,
        make_interval(secs => $2::double precision) AS emission,
        make_interval(secs => $3::double precision) AS burst_offset,
        clock_timestamp() AS now_ts
),
cur AS (
    SELECT
        p.k, p.emission, p.burst_offset, p.now_ts,
        GREATEST(COALESCE((SELECT tat FROM rate_limit_tat WHERE key = p.k), p.now_ts), p.now_ts) AS base_tat
    FROM params p
),
calc AS (
    SELECT
        k, now_ts,
        base_tat + emission AS new_tat,
        now_ts + burst_offset AS max_tat
    FROM cur
),
upd AS (
    UPDATE rate_limit_tat
       SET tat = (SELECT new_tat FROM calc)
     WHERE key = (SELECT k FROM calc)
       AND (SELECT new_tat FROM calc) <= (SELECT max_tat FROM calc)
    RETURNING tat
),
ins AS (
    INSERT INTO rate_limit_tat (key, tat)
    SELECT k, new_tat FROM calc
     WHERE NOT EXISTS (SELECT 1 FROM upd)
       AND new_tat <= max_tat
    ON CONFLICT (key) DO UPDATE
       SET tat = EXCLUDED.tat
     WHERE rate_limit_tat.tat <= (SELECT max_tat FROM calc) - (SELECT emission FROM params)
    RETURNING tat
)
SELECT
    (EXISTS (SELECT 1 FROM upd) OR EXISTS (SELECT 1 FROM ins)) AS allowed,
    GREATEST(
        1,
        CEIL(EXTRACT(EPOCH FROM ((SELECT new_tat FROM calc) - (SELECT max_tat FROM calc))))::int
    ) AS retry_after
"""


async def consume(
    pool: Any,
    *,
    key: str,
    limit: int,
    window_sec: int,
    burst: int | None = None,
) -> GcraDecision:
    """Atomically test & consume 1 unit under GCRA for `(limit / window_sec)` with optional burst."""
    if pool is None or limit <= 0 or window_sec <= 0:
        return GcraDecision(allowed=True, retry_after_sec=0)
    emission_sec = float(window_sec) / float(limit)
    burst_count = max(1, int(burst if burst is not None else limit))
    burst_offset_sec = emission_sec * float(burst_count)
    row = await pool.fetchrow(_GCRA_SQL, str(key), emission_sec, burst_offset_sec)
    if not row:
        return GcraDecision(allowed=True, retry_after_sec=0)
    allowed = bool(row["allowed"])
    retry = 0 if allowed else max(1, int(row["retry_after"] or 1))
    return GcraDecision(allowed=allowed, retry_after_sec=retry)


async def prune_stale(pool: Any, *, older_than_hours: int = 24) -> int:
    """Delete expired GCRA keys to keep the UNLOGGED table compact."""
    res = await pool.execute(
        "DELETE FROM rate_limit_tat WHERE tat < clock_timestamp() - make_interval(hours => $1)",
        int(older_than_hours),
    )
    try:
        return int(str(res).split()[-1])
    except Exception:
        return 0
