"""Paid and long-running (`202 Accepted`) tool calls (docs/blinkit/slice10spec.md).

Two jobs live here, both deliberately outside the request that starts them:

  * the pre-call budget check, so a paid tool is refused with a typed 402 before the host is dialled;
  * the async job row, callback verification and poller, so a render that takes minutes parks the room
    instead of holding a 15 s socket.

The upstream is never trusted and never re-pointed: a poll URL must pass `url_guard`, and a webhook
must carry an HMAC over the exact body with the publisher's sealed secret.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import time
from typing import Any, Mapping, Optional

import httpx

from app.utils.ids import uuid7

log = logging.getLogger(__name__)

PAID_MODELS = ("per_call", "metered")
POLL_SECONDS = float(os.environ.get("TOOL_ASYNC_POLL_SECONDS", "5"))


def price_paise(registration: Mapping[str, Any]) -> int:
    try:
        return max(0, int(registration.get("unit_price_paise") or 0))
    except (TypeError, ValueError):
        return 0


async def budget_refusal(pool: Any, *, run_id: Optional[str], registration: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """None when the call fits, else a typed refusal for the bridge (`402 budget_exceeded`).

    A free tool is always allowed. A paid one is measured against the run's own cost cap, with what
    earlier tool calls already charged taken out; an uncapped run is allowed (the Way set no ceiling).
    """
    price = price_paise(registration)
    if str(registration.get("pricing_model") or "free") not in PAID_MODELS or price <= 0:
        return None
    if not run_id:
        return {"code": "budget_exceeded", "message": "a paid tool needs a run with a budget",
                "unit_price_paise": price, "remaining_paise": 0}
    try:
        cap_rupees = await pool.fetchval("SELECT cost_cap_rupees FROM way_runs WHERE id = $1::uuid",
                                         str(run_id))
        charged = await pool.fetchval(
            "SELECT COALESCE(SUM(unit_price_paise), 0) FROM tool_calls "
            " WHERE run_id = $1::uuid AND outcome = 'ok'", str(run_id))
    except Exception:  # noqa: BLE001 -- before 267 / an older row: charge nothing extra
        return None
    if cap_rupees is None:
        return None
    cap = int(float(cap_rupees) * 100)
    remaining = max(0, cap - int(charged or 0))
    if price > remaining:
        return {"code": "budget_exceeded",
                "message": f"this tool costs {price} paise but only {remaining} paise of the run's budget is left",
                "unit_price_paise": price, "remaining_paise": remaining}
    return None


def token_hash(token: Optional[str]) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest() if token else ""


def sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def signature_ok(secret: str, body: bytes, presented: Optional[str]) -> bool:
    if not presented:
        return False
    got = presented.split("=", 1)[-1].strip().lower()
    return hmac.compare_digest(got, sign(secret, body))


def sealed_secret(secret: str, *, owner_id: str, registration_id: str) -> str:
    from app.services import secret_box

    return secret_box.seal(secret, org_id=str(owner_id), connection_id=str(registration_id))


def open_secret(sealed: Optional[str], *, owner_id: str, registration_id: str) -> Optional[str]:
    if not sealed:
        return None
    from app.services import secret_box

    try:
        return secret_box.open_sealed(sealed, org_id=str(owner_id), connection_id=str(registration_id))
    except Exception:  # noqa: BLE001 -- an unreadable secret is a missing secret
        return None


async def create_job(pool: Any, *, tool_call_id: Optional[str], room_id: str, coord: Optional[str],
                     external_job_id: str, poll_url: Optional[str], poll_token: Optional[str],
                     timeout_sec: int) -> dict[str, Any]:
    """Insert (or revive) the one job for this (room, coord, upstream job id)."""
    expires = int(time.time()) + max(5, int(timeout_sec or 300))
    row = await pool.fetchrow(
        """INSERT INTO tool_async_jobs
               (id, tool_call_id, room_id, coord, external_job_id, poll_url, poll_token_hash,
                status, expires_at)
           VALUES ($1::uuid, $2::uuid, $3, $4, $5, $6, $7, 'pending', to_timestamp($8))
           ON CONFLICT (room_id, coord, external_job_id) DO UPDATE
             SET status = 'pending', error = '', updated_at = now()
           RETURNING id::text AS id, room_id, coord, external_job_id, status, expires_at""",
        str(uuid7()), tool_call_id, str(room_id), coord, str(external_job_id),
        poll_url, token_hash(poll_token), expires)
    return dict(row)


async def callback(pool: Any, *, job_id: str, result: Any = None, error: str = "",
                   outcome: str = "done") -> Optional[dict[str, Any]]:
    """Finish one job idempotently. A job already done does not change again."""
    row = await pool.fetchrow(
        """UPDATE tool_async_jobs
              SET status = $2, result_json = $3::jsonb, error = $4, updated_at = now()
            WHERE id = $1::uuid AND status IN ('pending', 'polling')
            RETURNING id::text AS id, room_id, coord, status""",
        str(job_id), outcome, json.dumps(result) if result is not None else None, (error or "")[:1000])
    if row is None:
        return None
    await pool.execute(
        "UPDATE tool_calls SET outcome = $2, code = $3 WHERE async_job_id = $1::uuid",
        str(job_id), "ok" if outcome == "done" else "failed",
        "" if outcome == "done" else "TOOL_ASYNC_FAILED")
    await deliver(pool, dict(row), result if outcome == "done" else {"error": error})
    return dict(row)


async def deliver(pool: Any, job: Mapping[str, Any], payload: Any) -> bool:
    """Wake the kernel with the finished result; a missing route is logged, never fatal."""
    from app.api import room_canvas

    room_id = str(job.get("room_id") or "")
    if not room_id:
        return False
    headers = {"Accept": "application/json", "X-Request-ID": str(uuid7())}
    token = room_canvas._internal_token()
    if token:
        headers["X-HTN-Internal-Token"] = token
    body = {"coord": job.get("coord"), "result": payload, "job_id": job.get("id")}
    from app.utils.tls import shared_ssl_context

    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=False,
                                     verify=shared_ssl_context()) as client:
            response = await client.post(
                f"{room_canvas._kernel()}/api/rooms/{room_id}/tool-callback", json=body, headers=headers)
        if response.status_code >= 300:
            log.warning("tool job %s: kernel tool-callback answered %s", job.get("id"), response.status_code)
        return response.status_code < 300
    except Exception:  # noqa: BLE001 -- the job is done; the wake is retried by the room's next read
        log.warning("tool job %s: could not reach the kernel", job.get("id"), exc_info=True)
        return False


async def poll_once(pool: Any, *, limit: int = 20) -> int:
    from app.providers import url_guard

    rows = await pool.fetch(
        """SELECT id::text AS id, poll_url, status, expires_at
             FROM tool_async_jobs
            WHERE status IN ('pending', 'polling')
            ORDER BY created_at ASC LIMIT $1""", int(limit))
    done = 0
    for row in rows or []:
        jid = str(row["id"])
        if row["expires_at"] and row["expires_at"].timestamp() <= time.time():
            await pool.execute(
                "UPDATE tool_async_jobs SET status = 'expired', error = 'the upstream job timed out', "
                "updated_at = now() WHERE id = $1::uuid AND status IN ('pending', 'polling')", jid)
            await pool.execute(
                "UPDATE tool_calls SET outcome = 'failed', code = 'TOOL_ASYNC_EXPIRED' "
                "WHERE async_job_id = $1::uuid", jid)
            done += 1
            continue
        url = str(row["poll_url"] or "")
        if not url:
            await pool.execute("UPDATE tool_async_jobs SET status = 'polling', updated_at = now() "
                               "WHERE id = $1::uuid", jid)
            continue
        try:
            await url_guard.check_endpoint(url)
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
                response = await client.get(url, headers={"accept": "application/json"})
        except Exception as exc:  # noqa: BLE001 -- one poll failure; the deadline still applies
            log.warning("tool job %s: poll failed (%s)", jid, exc.__class__.__name__)
            await pool.execute("UPDATE tool_async_jobs SET status = 'polling', updated_at = now() "
                               "WHERE id = $1::uuid", jid)
            continue
        if response.status_code >= 400:
            await pool.execute("UPDATE tool_async_jobs SET status = 'polling', updated_at = now() "
                               "WHERE id = $1::uuid", jid)
            continue
        body = response.json() if response.content else {}
        state = str(body.get("status") or "").lower() if isinstance(body, dict) else ""
        if state in ("failed", "error", "cancelled"):
            await callback(pool, job_id=jid, error=str(body.get("error") or state), outcome="failed")
            done += 1
        elif state in ("done", "completed", "succeeded", "ready") or (
                isinstance(body, dict) and body.get("result") is not None):
            await callback(pool, job_id=jid, result=body.get("result", body), outcome="done")
            done += 1
        else:
            await pool.execute("UPDATE tool_async_jobs SET status = 'polling', updated_at = now() "
                               "WHERE id = $1::uuid", jid)
    return done


async def poller_loop(pool: Any, stop: Optional[asyncio.Event] = None) -> None:
    """Poll open async jobs until cancelled. Started by the API/MCP lifespans, stopped with them."""
    while stop is None or not stop.is_set():
        try:
            await poll_once(pool)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- one bad job never stops the loop
            log.warning("async tool poller: pass failed", exc_info=True)
        try:
            await asyncio.wait_for((stop.wait() if stop else asyncio.sleep(POLL_SECONDS)), timeout=POLL_SECONDS)
        except asyncio.TimeoutError:
            pass
