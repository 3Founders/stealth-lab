"""
HTTP side of rooms (``/v1/rooms/...``): what the kell website calls so rooms and chats follow a person across devices. Both this
and the MCP room tools (later) share one store, app/services/rooms.py; the tables are in db/157_rooms.sql.

Who may call: a signed-in person, proven by their Supabase WEBSITE-SESSION token, exactly as for /v1/delegate (``Gate`` is reused
from delegate_routes: it refuses MCP OAuth tokens and, with no identity provider configured, accepts only loopback as the single
local user). The subject scopes every row: a room you are not in is "no such room".

CORS: the same explicit origin allow-list as the delegate and chat routes (``allowed_origins``), never ``*``, never with
credentials. These routes also use PUT and PATCH, so they answer for those methods.

Live updates are Server-Sent Events. One asyncpg connection per worker runs ``LISTEN room_events`` and fans
each ``pg_notify`` out to the rooms' open streams, so an idle stream costs no queries and a new message
arrives in milliseconds instead of up to two seconds. ``rooms.append_events`` emits the notify in the same
statement that stores the event, so a wake-up cannot exist for a row that did not commit. When ``LISTEN``
cannot be established (a transaction pooler, a driver without ``add_listener``), the stream falls back to
the older 2 s read rather than failing. A browser's EventSource cannot send an Authorization header; the
site reads the stream with fetch().
"""
from __future__ import annotations

import asyncio
import json
import os
from typing import Any, AsyncIterator, Callable, Optional

from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from app.mcp_server.delegate_routes import Gate, allowed_origins
from app.services import rooms as rm
from app.services import room_runs as rr

#: How long an idle stream may go without a byte before it says `: keepalive`. Proxies close a silent
#: connection at 30-60 s; 20 s leaves room for one lost frame.
KEEPALIVE_SECONDS = 20.0
#: The fallback's read interval, used only when `LISTEN` is unavailable.
POLL_SECONDS = 2.0
#: Even with a listener, re-read this often. `LISTEN` is session state: behind a transaction pooler it can be
#: accepted and then never deliver (the backend that holds the subscription is not the one that notifies), and
#: that failure is silence — indistinguishable from a quiet room. One read a minute makes it slow, not broken.
SAFETY_SECONDS = 60.0
#: The notify channel. One name for every room: the payload carries the room, so a worker needs one listener.
ROOM_CHANNEL = "room_events"


def cors_headers(request: Request) -> dict[str, str]:
    origin = request.headers.get("origin", "")
    if origin and origin in allowed_origins():
        return {"Access-Control-Allow-Origin": origin, "Vary": "Origin",
                "Access-Control-Allow-Headers": "authorization, content-type",
                "Access-Control-Allow-Methods": "GET, POST, PUT, PATCH, DELETE, OPTIONS", "Access-Control-Max-Age": "600"}
    return {"Vary": "Origin"}


def _json(request: Request, body: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers={**cors_headers(request), "Cache-Control": "no-store"})


def _error(request: Request, message: str, status: int) -> JSONResponse:
    return _json(request, {"error": message}, status)


def _int(value: Optional[str], default: int = 0) -> int:
    try:
        return max(0, int(value)) if value not in (None, "") else default
    except ValueError as exc:
        raise rm.RoomError("that must be a whole number") from exc


def register(server: Any, gate: Gate, pool_getter: Callable[[], Any]) -> None:
    """Attach the routes to the MCP server's custom-route table (and the desktop sessions' routes, which share the gate)."""
    from app.mcp_server import desktop_routes

    desktop_routes.register(server, gate, pool_getter)

    async def body_of(request: Request) -> dict[str, Any]:
        try:
            data = await request.json()
        except Exception:  # noqa: BLE001
            raise rm.RoomError("the request body must be JSON")
        if not isinstance(data, dict):
            raise rm.RoomError("the request body must be a JSON object")
        return data

    def handler(fn: Callable[..., Any]):
        async def wrapped(request: Request) -> Response:
            if request.method == "OPTIONS":
                return Response(status_code=204, headers=cors_headers(request))
            subject, refusal = await gate.subject(request)
            if refusal is not None:
                return _error(request, refusal[0], refusal[1])
            pool = pool_getter()
            if pool is None:
                return _error(request, "the server is starting; retry shortly", 503)
            try:
                return await fn(request, pool, subject)
            except rm.RoomError as exc:
                return _error(request, str(exc), exc.status)
        wrapped.__name__ = fn.__name__
        return wrapped

    @server.custom_route("/v1/rooms", methods=["GET", "POST", "OPTIONS"], include_in_schema=False)
    @handler
    async def rooms(request: Request, pool: Any, subject: str) -> Response:
        if request.method == "GET":
            return _json(request, {"rooms": await rm.list_rooms(pool, subject)})
        data = await body_of(request)
        return _json(request, await rm.create_room(pool, subject, str(data.get("title", "")), data.get("id")), 201)

    @server.custom_route("/v1/rooms/join", methods=["POST", "OPTIONS"], include_in_schema=False)
    @handler
    async def join(request: Request, pool: Any, subject: str) -> Response:
        data = await body_of(request)
        return _json(request, await rm.redeem_invite(pool, subject, str(data.get("code", ""))))

    @server.custom_route("/v1/rooms/{room_id}", methods=["PATCH", "DELETE", "OPTIONS"], include_in_schema=False)
    @handler
    async def room_one(request: Request, pool: Any, subject: str) -> Response:
        rid = request.path_params["room_id"]
        if request.method == "DELETE":
            return _json(request, await rm.delete_room(pool, subject, rid))
        data = await body_of(request)
        # Two different labels, two different rules. `title` is the room's unique `#slug` and stays the
        # owner's operation; `display_name` is the name a person reads, and any member may set it.
        if "title" in data:
            return _json(request, await rm.rename_room(pool, subject, rid, str(data.get("title", ""))))
        if "display_name" in data:
            return _json(request, await rm.set_display_name(pool, subject, rid, data.get("display_name")))
        return _error(request, "send {title} to rename the room, or {display_name} to name the run", 400)

    @server.custom_route("/v1/rooms/{room_id}/members", methods=["GET", "OPTIONS"], include_in_schema=False)
    @handler
    async def members(request: Request, pool: Any, subject: str) -> Response:
        return _json(request, {"members": await rm.list_members(pool, subject, request.path_params["room_id"])})

    @server.custom_route("/v1/rooms/{room_id}/members/{who}", methods=["PATCH", "DELETE", "OPTIONS"], include_in_schema=False)
    @handler
    async def member_one(request: Request, pool: Any, subject: str) -> Response:
        if request.method == "PATCH":
            data = await body_of(request)
            return _json(request, await rm.set_member_role(pool, subject, request.path_params["room_id"], request.path_params["who"], str(data.get("role", ""))))
        return _json(request, await rm.remove_member(pool, subject, request.path_params["room_id"], request.path_params["who"]))

    @server.custom_route("/v1/rooms/{room_id}/invites", methods=["GET", "POST", "OPTIONS"], include_in_schema=False)
    @handler
    async def invites(request: Request, pool: Any, subject: str) -> Response:
        rid = request.path_params["room_id"]
        if request.method == "GET":
            return _json(request, {"invites": await rm.list_invites(pool, subject, rid)})
        data = await body_of(request)
        return _json(request, await rm.create_invite(pool, subject, rid, data.get("days", 7), data.get("max_uses", 20)), 201)

    @server.custom_route("/v1/rooms/{room_id}/invites/{invite_id}", methods=["DELETE", "OPTIONS"], include_in_schema=False)
    @handler
    async def invite_one(request: Request, pool: Any, subject: str) -> Response:
        return _json(request, await rm.revoke_invite(pool, subject, request.path_params["room_id"], request.path_params["invite_id"]))

    @server.custom_route("/v1/rooms/{room_id}/events", methods=["GET", "POST", "OPTIONS"], include_in_schema=False)
    @handler
    async def events(request: Request, pool: Any, subject: str) -> Response:
        rid = request.path_params["room_id"]
        if request.method == "GET":
            return _json(request, await rm.list_events(pool, subject, rid, _int(request.query_params.get("after")),
                                                       _int(request.query_params.get("limit"), 200)))
        data = await body_of(request)
        out = await rm.append_events(pool, subject, rid, data.get("events"))
        return _json(request, out, 201 if out["accepted"] else 200)

    @server.custom_route("/v1/rooms/{room_id}/read", methods=["PUT", "OPTIONS"], include_in_schema=False)
    @handler
    async def read(request: Request, pool: Any, subject: str) -> Response:
        data = await body_of(request)
        return _json(request, await rm.mark_read(pool, subject, request.path_params["room_id"], data.get("seq", -1)))

    @server.custom_route("/v1/rooms/{room_id}/stream", methods=["GET", "OPTIONS"], include_in_schema=False)
    @handler
    async def stream(request: Request, pool: Any, subject: str) -> Response:
        rid = request.path_params["room_id"]
        after = _int(request.query_params.get("after"))
        await rm.list_events(pool, subject, rid, after, 1)          # membership is checked before streaming starts
        return StreamingResponse(_stream(pool, subject, rid, after, _hub()), media_type="text/event-stream",
                                 headers={**cors_headers(request), "Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    # -- a Way running inside a room, as a presentation (docs/blinkit/presentation_rooms.md) ---------------------

    @server.custom_route("/v1/rooms/from-way", methods=["POST", "OPTIONS"], include_in_schema=False)
    @handler
    async def room_from_way(request: Request, pool: Any, subject: str) -> Response:
        """Create (or find) the room for a Way the person has paid for. Does NOT start the run."""
        data = await body_of(request)
        submission_id = str(data.get("submission_id") or "").strip()
        new_room = bool(data.get("new_room"))
        if not submission_id:
            return _error(request, "give the Way's submission id", 400)
        try:
            out = await rr.prepare(pool, owner_sub=subject, submission_id=submission_id, new_room=new_room)
        except rr.RoomRunError as exc:
            return _error(request, str(exc), exc.status_code)
        return _json(request, out)

    @server.custom_route("/v1/rooms/{room_id}/run", methods=["GET", "OPTIONS"], include_in_schema=False)
    @handler
    async def room_run(request: Request, pool: Any, subject: str) -> Response:
        """What the main pane shows: the inputs to ask for, or the steps already running.

        Membership first, like every other room route. Until 2026-12-10 this selected the room by id alone and
        answered with the run's plan, step records, inputs, outputs and price to any signed-in caller who knew or
        guessed the id. `_member_room` returns the row as well as refusing a non-member, so the Way comes from the
        same query that proves the caller may see it.
        """
        room = await rm._member_room(pool, subject, request.path_params["room_id"])
        # `set(...)`: an asyncpg Record's keys() is a one-shot iterator, and a database older than migration 239 has
        # no `way_submission_id` at all — treat that as "this room runs no Way" rather than a 500.
        way = room["way_submission_id"] if "way_submission_id" in set(room.keys()) else None
        if not way:
            return _json(request, {"state": "no_way", "run": None, "inputs": []})
        out = await rr.readiness(pool, room_id=str(room["id"]), submission_id=str(way), owner_id=subject)
        return _json(request, out)

    @server.custom_route("/v1/rooms/{room_id}/run/start", methods=["POST", "OPTIONS"], include_in_schema=False)
    @handler
    async def room_run_start(request: Request, pool: Any, subject: str) -> Response:
        """Begin the run with the person's inputs. The only place a room starts work."""
        data = await body_of(request)
        submission_id = str(data.get("submission_id") or "").strip()
        values = data.get("values") or {}
        if not submission_id:
            return _error(request, "give the Way's submission id", 400)
        if not isinstance(values, dict):
            return _error(request, "values must be an object of answers", 400)
        try:
            out = await rr.start(pool, room_id=str(request.path_params["room_id"]), submission_id=submission_id,
                                 supplied=values, owner_id=subject)
        except rr.RoomRunError as exc:
            # A refusal that names its own data (the hard input cap) answers with the STRUCTURED body,
            # exactly as the trial intake does: `{detail: {code, message, measured, size_limit, unit,
            # upgrade_tier}}`, so the pane can show "60 of 25 pages - next tier 100" instead of a
            # sentence it cannot act on.
            if exc.detail is not None:
                return _json(request, {"detail": exc.detail}, exc.status_code)
            return _error(request, str(exc), exc.status_code)
        except Exception as exc:  # noqa: BLE001 -- the licence gate's refusals are named, not generic 500s
            # way_runs.start raises ProcedureAlreadyUsed / ProcedureNotPurchased / ProcedureInUse when its gate
            # refuses. They are not RoomRunError, so without this a spent purchase answered 500 and the pane had
            # nothing to show. Translate by name so this file does not import the billing module's hierarchy.
            name = type(exc).__name__
            if name in ("ProcedureAlreadyUsed", "ProcedureNotPurchased", "ProcedureInUse"):
                return _error(request, str(exc), 402)
            raise
        return _json(request, out)

    @server.custom_route("/v1/rooms/{room_id}/run/retry-model", methods=["POST", "OPTIONS"], include_in_schema=False)
    @handler
    async def room_run_retry_model(request: Request, pool: Any, subject: str) -> Response:
        """Retry a failed model step in a fresh room with a user-selected model, keeping saved inputs."""
        data = await body_of(request)
        try:
            step = int(data.get("step") or 0)
        except (TypeError, ValueError):
            return _error(request, "step must be a number", 400)
        model = str(data.get("model") or "").strip()
        if not model:
            return _error(request, "choose a model to retry with", 400)
        try:
            out = await rr.retry_with_model(
                pool, room_id=str(request.path_params["room_id"]), owner_id=subject, step=step, model=model)
        except rr.RoomRunError as exc:
            return _error(request, str(exc), exc.status_code)
        return _json(request, out)

    @server.custom_route("/v1/rooms/{room_id}/run/restart", methods=["POST", "OPTIONS"], include_in_schema=False)
    @handler
    async def room_run_restart(request: Request, pool: Any, subject: str) -> Response:
        """Restart from a step with the person's edits, paying only for the steps that re-run."""
        data = await body_of(request)
        try:
            from_step = int(data.get("from_step") or 0)
        except (TypeError, ValueError):
            return _error(request, "from_step must be a number", 400)
        edits = data.get("edits") or {}
        if not isinstance(edits, dict):
            return _error(request, "edits must be an object of input changes", 400)
        try:
            out = await rr.restart(pool, room_id=str(request.path_params["room_id"]), from_step=from_step,
                                   edits=edits, owner_id=subject)
        except rr.RoomRunError as exc:
            return _error(request, str(exc), exc.status_code)
        return _json(request, out)


    @server.custom_route("/v1/rooms/{room_id}/run/resume", methods=["POST", "OPTIONS"], include_in_schema=False)
    @handler
    async def room_run_resume(request: Request, pool: Any, subject: str) -> Response:
        """Answer the human step the run is paused on, and continue from there.

        LangGraph's human-in-the-loop shape (researched 2026-11-23): the run stopped and emitted what it needs; the
        person answers; the run resumes at that step rather than replaying. Until this route existed the only way
        past a human step was the MCP `run_way(done=true)` tool, so a room could start a run and never continue it.
        """
        data = await body_of(request)
        note = data.get("note")
        if note is not None and not isinstance(note, str):
            return _error(request, "note must be text", 400)
        file_ids = data.get("file_ids") or []
        if not isinstance(file_ids, list):
            return _error(request, "file_ids must be a list of this room's upload ids", 400)
        seq = data.get("seq")
        if seq is not None and not isinstance(seq, int):
            return _error(request, "seq must be the number readiness gave as addition_seq", 400)
        raw_answers = data.get("answers")
        answers = raw_answers if isinstance(raw_answers, dict) else None
        try:
            out = await rr.resume(pool, room_id=str(request.path_params["room_id"]),
                                  note=(note or "").strip(), owner_id=subject, file_ids=file_ids,
                                  submission_seq=seq, answers=answers)
        except rr.RoomRunError as exc:
            return _error(request, str(exc), exc.status_code)
        return _json(request, out)

    @server.custom_route("/v1/rooms/{room_id}/run/continue", methods=["POST", "OPTIONS"], include_in_schema=False)
    @handler
    async def room_run_continue(request: Request, pool: Any, subject: str) -> Response:
        """Carry a FAILED run on from the step that did not produce, instead of starting the Way again from step 1.

        The steps that produced are kept, only the step that did not runs, and the run may be continued a capped
        number of times (room_runs.MAX_CONTINUES). 2026-12-08: a run that stopped on a sandbox error had to be
        thrown away and its step 1 done again, which was neither the person's work nor a new run.
        """
        try:
            out = await rr.continue_run(pool, room_id=str(request.path_params["room_id"]), owner_id=subject)
        except rr.RoomRunError as exc:
            return _error(request, str(exc), exc.status_code)
        return _json(request, out)

    @server.custom_route("/v1/rooms/{room_id}/run/retry", methods=["POST", "OPTIONS"], include_in_schema=False)
    @handler
    async def room_run_retry(request: Request, pool: Any, subject: str) -> Response:
        """Run one step again: only a step that PRODUCED, and only a capped number of times (db/245)."""
        data = await body_of(request)
        try:
            order = int(data.get("order") or 0)
        except (TypeError, ValueError):
            return _error(request, "order must be the step number", 400)
        try:
            out = await rr.retry_step(pool, room_id=str(request.path_params["room_id"]), order=order, owner_id=subject)
        except rr.RoomRunError as exc:
            return _error(request, str(exc), exc.status_code)
        return _json(request, out)

    @server.custom_route("/v1/rooms/{room_id}/run/add", methods=["POST", "OPTIONS"], include_in_schema=False)
    @handler
    async def room_run_add(request: Request, pool: Any, subject: str) -> Response:
        """{text, file_ids} -> added to the running run: every step that has not run yet reads it."""
        data = await body_of(request)
        text = data.get("text") or ""
        file_ids = data.get("file_ids") or []
        if not isinstance(text, str) or not isinstance(file_ids, list):
            return _error(request, "send {text, file_ids}", 400)
        try:
            out = await rr.add(pool, room_id=str(request.path_params["room_id"]), owner_id=subject,
                               text=text, file_ids=file_ids)
        except rr.RoomRunError as exc:
            return _error(request, str(exc), exc.status_code)
        return _json(request, out)


def _sse(event: str, data: Any) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n".encode("utf-8")


class RoomHub:
    """One `LISTEN room_events` connection per worker, fanned out to each open room stream.

    Why one: `LISTEN` is session state on a single connection, so a listener per stream would put a
    database connection behind every open browser tab. The payload is `<room_id>:<seq>`; the hub only
    wakes the right queues, and the stream re-reads the room, so a lost notification costs at most one
    poll interval and can never reorder or duplicate a message.
    """

    def __init__(self, dsn: Optional[str], *, connect: Optional[Callable[[str], Any]] = None) -> None:
        self._dsn = dsn
        self._connect = connect
        self._subs: dict[str, set[asyncio.Queue[int]]] = {}
        self._conn: Any = None
        self._task: Optional[asyncio.Task[None]] = None
        self._first = asyncio.Event()
        self._ready = False

    @property
    def available(self) -> bool:
        return self._ready

    def subscriber_count(self, room_id: str) -> int:
        return len(self._subs.get(room_id, ()))

    def subscribe(self, room_id: str) -> asyncio.Queue[int]:
        # Bounded: a browser that stops reading must not grow this queue without limit and OOM the
        # worker. A dropped wake-up costs one poll interval, never a message.
        q: asyncio.Queue[int] = asyncio.Queue(maxsize=100)
        self._subs.setdefault(room_id, set()).add(q)
        return q

    def unsubscribe(self, room_id: str, q: asyncio.Queue[int]) -> None:
        subs = self._subs.get(room_id)
        if not subs:
            return
        subs.discard(q)
        if not subs:
            self._subs.pop(room_id, None)

    def dispatch(self, payload: str) -> None:
        """`"<room>:<seq>"` -> every stream watching that room. Anything else is ignored, never raised:
        the channel is shared, and one malformed sender must not take the listener down for everyone."""
        room, sep, seq = (payload or "").partition(":")
        if not sep or not room or not seq.isdigit():
            return
        for q in list(self._subs.get(room, ())):
            try:
                q.put_nowait(int(seq))
            except asyncio.QueueFull:
                pass                     # a stream this far behind catches up on its next wake

    async def ensure_started(self, timeout: float = 1.0) -> bool:
        """Start the listener and say whether it is up. False means "poll instead", not "fail"."""
        if self._ready:
            return True
        if not self._dsn:
            return False
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run())
        try:
            await asyncio.wait_for(self._first.wait(), timeout)
        except asyncio.TimeoutError:
            return False
        return self._ready

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 -- shutdown must not raise
                pass
        conn, self._conn = self._conn, None
        self._ready = False
        if conn is not None:
            try:
                await conn.close()
            except Exception:  # noqa: BLE001
                pass

    async def _open(self) -> Any:
        if self._connect is not None:
            return await self._connect(self._dsn or "")
        import asyncpg

        return await asyncpg.connect(self._dsn or "")

    async def _run(self) -> None:
        while True:
            try:
                conn = await self._open()
                await conn.add_listener(ROOM_CHANNEL, self._on_notify)
                self._conn, self._ready = conn, True
                self._first.set()
                while True:
                    await conn.wait_for_notification()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 -- a dropped listener is reconnected; callers poll meanwhile
                self._ready = False
                self._first.set()
                await asyncio.sleep(2.0)

    def _on_notify(self, _conn: Any, _pid: int, _channel: str, payload: str) -> None:
        self.dispatch(payload)


def _listen_dsn() -> Optional[str]:
    """A DIRECT (session) DSN for LISTEN, preferring one over the pooled URL the app otherwise uses.

    A transaction pooler (PgBouncer, Supabase's :6543, a Neon pooled host) hands a different backend to
    each transaction, and LISTEN is session state, so a notification sent on one backend never reaches a
    listener holding another. `DATABASE_URL_DIRECT` is the session URL; when it is absent the pooled one
    is tried anyway, and the stream falls back to polling if the listener cannot be established.
    """
    for key in ("ROOM_LISTEN_DSN", "DIRECT_DATABASE_URL", "DATABASE_URL_DIRECT", "DATABASE_URL"):
        value = (os.environ.get(key) or "").strip()
        if value:
            return value
    return None


_HUB: Optional[RoomHub] = None


def _hub() -> RoomHub:
    """The worker's one hub, created on first use so importing this module does not open a connection."""
    global _HUB
    if _HUB is None:
        _HUB = RoomHub(_listen_dsn())
    return _HUB


async def shutdown_hub() -> None:
    """Close the worker's `LISTEN` connection. Called from the app lifespan; safe when nothing ever started.

    Without this the listener outlives the pool on a reload: the process exiting closes the socket anyway, so
    this is tidiness rather than correctness — but a listener holding a connection while the pool is closed is
    the kind of thing that only shows up as a stuck shutdown.
    """
    global _HUB
    hub, _HUB = _HUB, None
    if hub is not None:
        await hub.stop()


async def _stream(pool: Any, subject: str, room_id: str, after: int, hub: Optional[RoomHub] = None, *,
                  poll_seconds: float = POLL_SECONDS, keepalive: float = KEEPALIVE_SECONDS) -> AsyncIterator[bytes]:
    """Events after `after`, then new ones as they happen.

    Each `event` carries one stored event with its seq, so a client applies it by id and a replay after a
    reconnect never duplicates a message. The backlog is read once; after that, with a hub, the room is asked
    nothing until a notification arrives — except one safety read a minute, because a `LISTEN` that is
    accepted but never delivers would otherwise look exactly like a quiet room. A `: keepalive` every
    `keepalive` seconds keeps a proxy from closing an idle stream. Without a hub (no LISTEN available) it
    falls back to reading on a timer.
    """
    queue: Optional[asyncio.Queue[int]] = None
    if hub is not None:
        try:
            if await hub.ensure_started():
                # Subscribe BEFORE the first read: an event committed while the backlog is being drained
                # must be queued, or it would sit unseen until the next unrelated message.
                queue = hub.subscribe(room_id)
        except Exception:  # noqa: BLE001 -- a hub that cannot start means polling, not a broken room
            queue = None
    try:
        yield b": kell rooms stream\n\n"
        cursor = after
        while True:                                   # the backlog, once
            try:
                page = await rm.list_events(pool, subject, room_id, cursor, rm.MAX_PAGE)
            except rm.RoomError as exc:               # removed from the room, or it was deleted
                yield _sse("error", {"error": str(exc), "status": exc.status})
                return
            for e in page["events"]:
                yield _sse("event", e)
            cursor = page["next"]
            if not page["more"]:
                break
        idle = 0
        while True:                                   # live
            if queue is None:
                await asyncio.sleep(poll_seconds)
            else:
                try:
                    await asyncio.wait_for(queue.get(), timeout=keepalive)
                    idle = 0
                except asyncio.TimeoutError:
                    idle += 1
                    yield b": keepalive\n\n"
                    if idle * keepalive < SAFETY_SECONDS:
                        continue
                    # Enough quiet beats that a listener which accepts but never delivers would have hidden a
                    # message by now: read once, then go back to waiting.
            try:
                page = await rm.list_events(pool, subject, room_id, cursor, rm.MAX_PAGE)
            except rm.RoomError as exc:
                yield _sse("error", {"error": str(exc), "status": exc.status})
                return
            if page["events"]:
                for e in page["events"]:
                    yield _sse("event", e)
                idle = 0
            else:
                # A notify for a seq another stream already consumed: say something, so an idle
                # connection is never silent for longer than one interval.
                yield b": keepalive\n\n"
            cursor = page["next"]
    finally:
        if queue is not None and hub is not None:
            hub.unsubscribe(room_id, queue)
