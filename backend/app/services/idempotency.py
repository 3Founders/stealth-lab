"""Stripe/Brandur state-machine Idempotency-Key store backed by Postgres (`idempotency_keys`).

Slice 37.10 / 37.12:
- Scoped per `(tenant_id, idempotency_key)` to prevent cross-tenant collisions.
- Stores SHA-256 `request_hash` to reject parameter mismatches with HTTP 400.
- Returns `in_flight` (HTTP 409) while another worker holds an active `locked_until` lease.
- Takes over crashed workers automatically once `locked_until <= now()`.
- Replays deterministic completed responses (2xx / 4xx) and releases keys on transient 5xx.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Literal, Optional


@dataclass(frozen=True)
class ClaimResult:
    state: Literal["claimed", "replay", "in_flight", "mismatch"]
    response_code: Optional[int] = None
    response_body: Optional[Any] = None
    recovery_point: str = "started"


def hash_request(payload: Any) -> bytes:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).digest()


async def claim(
    pool: Any,
    *,
    tenant_id: str,
    key: str,
    payload: Any,
    lease_sec: int = 30,
) -> ClaimResult:
    """Atomically claim an idempotency key or return replay / in_flight / mismatch."""
    req_hash = hash_request(payload)
    # 1. Try fresh insert.
    inserted = await pool.fetchrow(
        """
        INSERT INTO idempotency_keys (tenant_id, idempotency_key, request_hash, status, recovery_point, locked_until)
        VALUES ($1, $2, $3, 'started', 'started', now() + make_interval(secs => $4))
        ON CONFLICT (tenant_id, idempotency_key) DO NOTHING
        RETURNING recovery_point
        """,
        str(tenant_id),
        str(key),
        req_hash,
        int(lease_sec),
    )
    if inserted is not None:
        return ClaimResult(state="claimed", recovery_point=str(inserted["recovery_point"]))

    # 2. Key already exists — inspect state & hash.
    row = await pool.fetchrow(
        """
        SELECT request_hash, status, recovery_point, response_code, response_body,
               (locked_until > now()) AS is_locked
          FROM idempotency_keys
         WHERE tenant_id = $1 AND idempotency_key = $2
        """,
        str(tenant_id),
        str(key),
    )
    if row is None:
        return ClaimResult(state="claimed", recovery_point="started")

    if bytes(row["request_hash"]) != req_hash:
        return ClaimResult(state="mismatch")

    if row["status"] == "completed":
        return ClaimResult(
            state="replay",
            response_code=int(row["response_code"] or 200),
            response_body=row["response_body"],
            recovery_point=str(row["recovery_point"] or "finished"),
        )

    if row["is_locked"]:
        return ClaimResult(state="in_flight", recovery_point=str(row["recovery_point"] or "started"))

    # 3. Lease expired (crashed worker) — atomically take over.
    taken = await pool.fetchrow(
        """
        UPDATE idempotency_keys
           SET locked_until = now() + make_interval(secs => $3)
         WHERE tenant_id = $1 AND idempotency_key = $2
           AND status = 'started' AND locked_until <= now()
        RETURNING recovery_point
        """,
        str(tenant_id),
        str(key),
        int(lease_sec),
    )
    if taken is None:
        return ClaimResult(state="in_flight")
    return ClaimResult(state="claimed", recovery_point=str(taken["recovery_point"] or "started"))


async def complete(
    pool: Any,
    *,
    tenant_id: str,
    key: str,
    response_code: int,
    response_body: Any,
) -> None:
    await pool.execute(
        """
        UPDATE idempotency_keys
           SET status = 'completed',
               recovery_point = 'finished',
               response_code = $3,
               response_body = $4::jsonb
         WHERE tenant_id = $1 AND idempotency_key = $2
        """,
        str(tenant_id),
        str(key),
        int(response_code),
        json.dumps(response_body, default=str),
    )


async def release_on_transient(pool: Any, *, tenant_id: str, key: str) -> None:
    """Delete an unfinished key after a transient 5xx so the client can safely retry."""
    await pool.execute(
        """
        DELETE FROM idempotency_keys
         WHERE tenant_id = $1 AND idempotency_key = $2 AND status = 'started'
        """,
        str(tenant_id),
        str(key),
    )


async def purge_expired(pool: Any, *, retention_hours: int = 72) -> int:
    res = await pool.execute(
        "DELETE FROM idempotency_keys WHERE status = 'completed' AND created_at < now() - make_interval(hours => $1)",
        int(retention_hours),
    )
    try:
        return int(str(res).split()[-1])
    except Exception:
        return 0
