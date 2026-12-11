"""Owner-only Local Desktop MCP Bridge (Slice 12.4).

Allows an authenticated user's Kell Desktop / CLI sidecar to poll and execute local `stdio` MCP
tool calls strictly for the owner's own runs. A local bridge call is NEVER shared with another
user (`owner_id` must match `principal.subject` on both poll and respond).
"""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class PendingLocalCall:
    call_id: str
    owner_id: str
    registration_id: str
    tool_name: str
    arguments: dict[str, Any]
    created_at: float = field(default_factory=time.monotonic)
    claimed_at: Optional[float] = None
    future: asyncio.Future = field(default_factory=lambda: asyncio.get_event_loop().create_future())


# Strictly scoped by owner_id -> {call_id: PendingLocalCall}
_PENDING: dict[str, dict[str, PendingLocalCall]] = {}
_TTL_SECONDS = 60.0


def _prune(owner_id: str) -> None:
    now = time.monotonic()
    bucket = _PENDING.get(owner_id)
    if not bucket:
        return
    expired = [cid for cid, item in bucket.items() if now - item.created_at > _TTL_SECONDS]
    for cid in expired:
        item = bucket.pop(cid, None)
        if item and not item.future.done():
            item.future.set_exception(TimeoutError("local desktop bridge timed out"))
    if not bucket:
        _PENDING.pop(owner_id, None)


async def dispatch(
    owner_id: str,
    *,
    registration_id: str,
    tool_name: str,
    arguments: dict[str, Any],
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    """Queue a call for `owner_id`'s local sidecar and await its response."""
    _prune(owner_id)
    cid = str(uuid.uuid4())
    loop = asyncio.get_running_loop()
    item = PendingLocalCall(
        call_id=cid,
        owner_id=owner_id,
        registration_id=registration_id,
        tool_name=tool_name,
        arguments=dict(arguments or {}),
        future=loop.create_future(),
    )
    _PENDING.setdefault(owner_id, {})[cid] = item
    try:
        return await asyncio.wait_for(item.future, timeout=max(5.0, min(timeout_s, 60.0)))
    finally:
        bucket = _PENDING.get(owner_id)
        if bucket:
            bucket.pop(cid, None)
            if not bucket:
                _PENDING.pop(owner_id, None)


def poll(owner_id: str, *, limit: int = 5) -> list[dict[str, Any]]:
    """Claim unclaimed pending local calls belonging strictly to `owner_id`."""
    _prune(owner_id)
    bucket = _PENDING.get(owner_id) or {}
    now = time.monotonic()
    out: list[dict[str, Any]] = []
    for item in bucket.values():
        if item.claimed_at is not None or item.future.done():
            continue
        item.claimed_at = now
        out.append({
            "call_id": item.call_id,
            "registration_id": item.registration_id,
            "tool": item.tool_name,
            "arguments": item.arguments,
        })
        if len(out) >= limit:
            break
    return out


def respond(owner_id: str, *, call_id: str, result: Any = None, error: Optional[str] = None) -> bool:
    """Deliver the local sidecar's result for a call owned strictly by `owner_id`."""
    _prune(owner_id)
    bucket = _PENDING.get(owner_id)
    if not bucket or call_id not in bucket:
        return False
    item = bucket[call_id]
    if item.owner_id != owner_id or item.future.done():
        return False
    if error:
        item.future.set_exception(RuntimeError(str(error)[:500]))
    else:
        item.future.set_result(result if isinstance(result, dict) else {"result": result})
    return True
