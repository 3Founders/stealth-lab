"""Bidirectional WebSocket for a room's live execution tree and human/agent messaging:
``/v1/rooms/{room_id}/run/ws``.

Why WebSockets here (instead of HTTP polling or one-way SSE):
- Both **humans** (in the browser) and **agents** (sub-agents, MCP clients, coding harnesses) can
  connect to the same room socket, see live nested Way step progress (`children_update`), see who
  else is present (`presence`), and exchange bidirectional `agent_message` / `steer` frames in
  real time.
- One shared server-side watcher task runs per active room (regardless of how many browser tabs
  or agents are connected) and pushes `children_update` diffs only when the nested tree changes.

Protocol (JSON frames):
- Client/Agent -> Server:
  1. First frame (within 10s): ``{"type": "auth", "token": "<bearer>", "role"?: "human"|"agent", "name"?: "..."}``
  2. ``{"type": "agent_message", "text": "...", "to"?: "all"|"<target>", "payload"?: {...}}``
  3. ``{"type": "refresh"}`` (request immediate children/refutations snapshot)
  4. ``{"type": "ping"}``
- Server -> Client/Agent:
  - ``{"type": "hello", "room_id": ..., "children": [...], "refutations": [...], "presence": [...], "messages": [...]}``
  - ``{"type": "children_update", "children": [...], "refutations": [...]}``
  - ``{"type": "agent_message", "id": ..., "from": ..., "role": ..., "to": ..., "text": ..., "payload": ..., "at": ...}``
  - ``{"type": "presence", "members": [{"name": ..., "role": ...}]}``
  - ``{"type": "pong"}`` / ``{"type": "error", "error": ...}``
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any, Callable

from starlette.requests import Request
from starlette.websockets import WebSocket, WebSocketDisconnect

from app.services.rooms import _Limiter

log = logging.getLogger(__name__)

PATH = re.compile(r"^/v1/rooms/([^/]+)/run/ws$")
MAX_MESSAGE = 128_000
MAX_SOCKETS_PER_PERSON = 16
IDLE_SECONDS = 90.0
MSG_LIMIT = _Limiter(120, 60.0)
MAX_RECENT_MESSAGES = 50


class _Conn:
    def __init__(self, ws: WebSocket, sub: str, name: str, role: str) -> None:
        self.ws = ws
        self.sub = sub
        self.name = name
        self.role = role


_ROOMS: dict[str, set[_Conn]] = {}
_RECENT: dict[str, deque[dict[str, Any]]] = {}
_WATCHERS: dict[str, asyncio.Task[Any]] = {}
_PER_PERSON: dict[str, int] = {}


async def _send(c: _Conn, msg: dict[str, Any]) -> None:
    try:
        await c.ws.send_text(json.dumps(msg, default=str))
    except Exception:  # noqa: BLE001
        log.debug("room run socket: send failed", exc_info=True)


async def broadcast_room(room_id: str, msg: dict[str, Any], *, exclude: _Conn | None = None) -> None:
    """Push a real-time frame to every human and agent connected to `room_id`."""
    conns = list(_ROOMS.get(room_id, ()))
    if not conns:
        return
    await asyncio.gather(*(_send(c, msg) for c in conns if c is not exclude), return_exceptions=True)


def _presence_frame(room_id: str) -> dict[str, Any]:
    seen: set[tuple[str, str]] = set()
    members: list[dict[str, str]] = []
    for c in _ROOMS.get(room_id, ()):
        key = (c.name, c.role)
        if key not in seen:
            seen.add(key)
            members.append({"name": c.name, "role": c.role})
    members.sort(key=lambda m: (m["role"], m["name"]))
    return {"type": "presence", "members": members}


async def _room_watcher(room_id: str, pool_getter: Callable[[], Any], subject: str) -> None:
    """Single shared watcher per active room: diffs nested children/steps and pushes over WS only on change."""
    from app.api.room_canvas import fetch_room_children_snapshot

    last_sig = ""
    try:
        while _ROOMS.get(room_id):
            pool = pool_getter()
            if pool is not None:
                try:
                    snap = await fetch_room_children_snapshot(pool, room_id, subject)
                    sig = json.dumps(snap, sort_keys=True, default=str)
                    if sig != last_sig:
                        last_sig = sig
                        await broadcast_room(
                            room_id,
                            {
                                "type": "children_update",
                                "children": snap.get("children") or [],
                                "refutations": snap.get("refutations") or [],
                            },
                        )
                    has_active_child = any(
                        str(c.get("status") or "").lower() in ("queued", "running", "suspended")
                        for c in (snap.get("children") or [])
                    )
                except Exception:  # noqa: BLE001
                    has_active_child = False
            else:
                has_active_child = False
            await asyncio.sleep(1.5 if has_active_child else 4.0)
    except asyncio.CancelledError:
        return
    finally:
        _WATCHERS.pop(room_id, None)


def _ensure_watcher(room_id: str, pool_getter: Callable[[], Any], subject: str) -> None:
    existing = _WATCHERS.get(room_id)
    if existing is None or existing.done():
        _WATCHERS[room_id] = asyncio.create_task(_room_watcher(room_id, pool_getter, subject))


async def _handle(
    scope: dict,
    receive: Any,
    send: Any,
    *,
    gate: Any,
    pool_getter: Callable[[], Any],
    room_id: str,
) -> None:
    ws = WebSocket(scope, receive, send)
    await ws.accept()
    conn: _Conn | None = None
    try:
        try:
            raw = await asyncio.wait_for(ws.receive_text(), timeout=10.0)
        except asyncio.TimeoutError:
            await ws.close(code=4401)
            return
        try:
            auth = json.loads(raw)
        except Exception:  # noqa: BLE001
            await ws.close(code=4401)
            return
        if not isinstance(auth, dict) or auth.get("type") != "auth" or not auth.get("token"):
            await ws.close(code=4401)
            return

        fake_scope = {
            **scope,
            "type": "http",
            "method": "GET",
            "headers": [
                *[(k, v) for k, v in scope.get("headers", ()) if k.lower() != b"authorization"],
                (b"authorization", f"Bearer {auth['token']}".encode("utf-8")),
            ],
        }
        subject, refusal = await gate.subject(Request(fake_scope))
        if refusal is not None or not subject:
            await ws.close(code=4401)
            return

        pool = pool_getter()
        if pool is None:
            await ws.close(code=4503)
            return

        if _PER_PERSON.get(subject, 0) >= MAX_SOCKETS_PER_PERSON:
            await ws.close(code=4429)
            return

        from app.api.room_canvas import fetch_room_children_snapshot

        try:
            snap = await fetch_room_children_snapshot(pool, room_id, subject)
        except Exception:  # noqa: BLE001
            await ws.close(code=4403)
            return

        role = "agent" if str(auth.get("role") or "").lower() == "agent" else "human"
        name = str(auth.get("name") or "").strip()[:80] or ("Agent" if role == "agent" else subject[:12])
        conn = _Conn(ws, subject, name, role)
        _ROOMS.setdefault(room_id, set()).add(conn)
        _PER_PERSON[subject] = _PER_PERSON.get(subject, 0) + 1
        _ensure_watcher(room_id, pool_getter, subject)

        recent = list(_RECENT.get(room_id, ()))
        await _send(
            conn,
            {
                "type": "hello",
                "room_id": room_id,
                "children": snap.get("children") or [],
                "refutations": snap.get("refutations") or [],
                "presence": _presence_frame(room_id)["members"],
                "messages": recent,
            },
        )
        await broadcast_room(room_id, _presence_frame(room_id), exclude=conn)

        while True:
            try:
                raw_msg = await asyncio.wait_for(ws.receive_text(), timeout=IDLE_SECONDS)
            except asyncio.TimeoutError:
                await _send(conn, {"type": "ping"})
                continue
            if len(raw_msg) > MAX_MESSAGE:
                await _send(conn, {"type": "error", "error": "message too large"})
                continue
            try:
                msg = json.loads(raw_msg)
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(msg, dict):
                continue
            mtype = str(msg.get("type") or "").lower()
            if mtype == "ping":
                await _send(conn, {"type": "pong"})
            elif mtype == "refresh":
                try:
                    fresh = await fetch_room_children_snapshot(pool, room_id, subject)
                    await _send(
                        conn,
                        {
                            "type": "children_update",
                            "children": fresh.get("children") or [],
                            "refutations": fresh.get("refutations") or [],
                        },
                    )
                except Exception:  # noqa: BLE001
                    pass
            elif mtype in ("agent_message", "steer"):
                if not MSG_LIMIT.allow(subject):
                    await _send(conn, {"type": "error", "error": "rate limit exceeded"})
                    continue
                text = str(msg.get("text") or msg.get("note") or "").strip()[:4000]
                payload = msg.get("payload") if isinstance(msg.get("payload"), dict) else None
                if not text and not payload:
                    continue
                event = {
                    "type": "agent_message",
                    "id": str(uuid.uuid4()),
                    "from": conn.name,
                    "role": conn.role,
                    "to": str(msg.get("to") or "all")[:80],
                    "text": text,
                    "payload": payload,
                    "at": datetime.now(timezone.utc).isoformat(),
                }
                ring = _RECENT.setdefault(room_id, deque(maxlen=MAX_RECENT_MESSAGES))
                ring.append(event)
                await broadcast_room(room_id, event)
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        log.debug("room run socket: error", exc_info=True)
    finally:
        if conn is not None:
            conns = _ROOMS.get(room_id)
            if conns is not None:
                conns.discard(conn)
                if not conns:
                    _ROOMS.pop(room_id, None)
                    watcher = _WATCHERS.pop(room_id, None)
                    if watcher is not None:
                        watcher.cancel()
                else:
                    await broadcast_room(room_id, _presence_frame(room_id))
            _PER_PERSON[conn.sub] = max(0, _PER_PERSON.get(conn.sub, 1) - 1)


class RunSocketGate:
    """ASGI wrapper: routes `/v1/rooms/{room_id}/run/ws` here and passes everything else through."""

    def __init__(self, app: Any, gate: Any, pool_getter: Callable[[], Any]) -> None:
        self._app = app
        self._gate = gate
        self._pool_getter = pool_getter

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") == "websocket":
            m = PATH.match(scope.get("path") or "")
            if m:
                await _handle(
                    scope,
                    receive,
                    send,
                    gate=self._gate,
                    pool_getter=self._pool_getter,
                    room_id=m.group(1),
                )
                return
        await self._app(scope, receive, send)
