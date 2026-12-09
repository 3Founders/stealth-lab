"""The chat room stream: one LISTEN per worker, not one query every 2 seconds per client.

`_stream` used to poll `room_events` every 2 s for 50 s and then disconnect. That is a query per open
client every two seconds, forever, and a message can wait up to 2 s to appear. The contract now is:

  * `append_events` emits `pg_notify('room_events', '<room>:<seq>')` in the same statement that bumps
    `rooms.next_seq` and inserts the row, so a notify cannot exist for an event that did not commit;
  * one shared asyncpg connection per worker runs `LISTEN room_events` and fans out to per-room queues;
  * `_stream` replays the backlog once, then waits on its queue (no queries while idle), with a
    20 s `: keepalive` so a proxy does not close it;
  * when `LISTEN` cannot be established, the old poll is the fallback rather than an error.

Everything here is offline: the hub is driven with a fake connection, and `_stream` with a fake hub.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.mcp_server import room_routes as rr
from app.services import rooms as rm


# --------------------------------------------------------------------------- pg_notify in the write


class _AppendPool:
    """The three statements `append_events` makes for one new message, and nothing else."""

    def __init__(self) -> None:
        self.fetchrows: list[tuple[str, tuple[Any, ...]]] = []
        self.executes: list[tuple[str, tuple[Any, ...]]] = []

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        self.fetchrows.append((sql, args))
        if "JOIN room_members" in sql:                       # _member_room
            return {"id": "00000000-0000-0000-0000-00000000000a", "title": "#general", "mode": "open",
                    "next_seq": 3, "my_role": "owner", "display_name": None, "way_submission_id": None,
                    "created_at": None}
        if sql.startswith("SELECT room_id, seq FROM room_events"):
            return None                                      # not a retry: a genuinely new event
        if sql.startswith("WITH bump"):
            return {"seq": 4}
        raise AssertionError(f"unexpected fetchrow: {sql[:60]}")

    async def execute(self, sql: str, *args: Any) -> str:
        self.executes.append((sql, args))
        return "INSERT 0 1"


def _event(**over: Any) -> dict[str, Any]:
    ev = {"id": "11111111-1111-1111-1111-111111111111", "kind": "msg", "body": "hello",
          "sender_kind": "person", "handle": "@me", "lamport": 1, "depth": 0}
    ev.update(over)
    return ev


def test_append_emits_pg_notify_in_the_same_statement_that_inserts():
    pool = _AppendPool()
    out = asyncio.run(rm.append_events(pool, "sub-me", "00000000-0000-0000-0000-00000000000a", [_event()]))

    assert out["accepted"][0]["seq"] == 4
    insert = [sql for sql, _ in pool.fetchrows if sql.startswith("WITH bump")]
    assert len(insert) == 1, "the insert must stay one statement"
    sql = insert[0]
    assert "pg_notify('room_events'" in sql, "the notify must ride the insert's transaction"
    assert "ins.seq" in sql, "the payload carries the seq that was just assigned"
    assert "$1" in sql, "and the room id"
    # It is still the bump + insert it was: one statement, one implicit transaction.
    assert "UPDATE rooms SET next_seq = next_seq + 1" in sql
    assert "INSERT INTO room_events" in sql


# --------------------------------------------------------------------------- the hub


def test_dispatch_wakes_every_subscriber_of_that_room_and_no_other():
    hub = rr.RoomHub(None)
    first = hub.subscribe("room-a")
    second = hub.subscribe("room-a")
    elsewhere = hub.subscribe("room-b")

    hub.dispatch("room-a:7")

    assert first.get_nowait() == 7
    assert second.get_nowait() == 7
    assert elsewhere.empty(), "a room's events never wake another room"


@pytest.mark.parametrize("payload", ["", "room-a", "room-a:", ":5", "room-a:x", "room-a:5:6"])
def test_a_malformed_notification_is_ignored_not_raised(payload):
    hub = rr.RoomHub(None)
    q = hub.subscribe("room-a")

    hub.dispatch(payload)          # must not raise: a notify channel is shared with other writers

    assert q.empty()


def test_unsubscribe_stops_delivery_and_forgets_the_room():
    hub = rr.RoomHub(None)
    q = hub.subscribe("room-a")

    hub.unsubscribe("room-a", q)
    hub.dispatch("room-a:9")

    assert q.empty()
    assert hub.subscriber_count("room-a") == 0


def test_ensure_started_is_false_when_listen_cannot_connect():
    async def refused(_dsn: str) -> Any:
        raise OSError("LISTEN is not available here")

    async def scenario() -> tuple[bool, bool]:
        hub = rr.RoomHub("postgres://example/db", connect=refused)
        try:
            ok = await hub.ensure_started(timeout=0.5)
            return ok, hub.available
        finally:
            await hub.stop()

    ok, available = asyncio.run(scenario())
    assert ok is False and available is False, "no LISTEN means the caller polls, not that it fails"


def test_ensure_started_listens_and_delivers_to_subscribers():
    class _Conn:
        def __init__(self) -> None:
            self.channel: str | None = None
            self.callback: Any = None
            self.closed = False

        async def add_listener(self, channel: str, callback: Any) -> None:
            self.channel, self.callback = channel, callback

        async def wait_for_notification(self) -> Any:
            await asyncio.sleep(3600)      # idle until cancelled

        async def close(self) -> None:
            self.closed = True

    conn = _Conn()

    async def connect(_dsn: str) -> Any:
        return conn

    async def scenario() -> tuple[bool, int]:
        hub = rr.RoomHub("postgres://example/db", connect=connect)
        try:
            ok = await hub.ensure_started(timeout=1.0)
            q = hub.subscribe("room-a")
            assert conn.callback is not None
            conn.callback(conn, 42, "room_events", "room-a:4")
            return ok, q.get_nowait()
        finally:
            await hub.stop()

    ok, seq = asyncio.run(scenario())
    assert ok is True
    assert conn.channel == "room_events"
    assert seq == 4


def test_shutdown_hub_closes_the_listener_and_is_safe_when_none_started():
    class _Conn:
        def __init__(self) -> None:
            self.closed = False

        async def add_listener(self, _channel: str, _callback: Any) -> None:
            return None

        async def wait_for_notification(self) -> Any:
            await asyncio.sleep(3600)

        async def close(self) -> None:
            self.closed = True

    async def scenario() -> tuple[Any, bool, bool]:
        rr._HUB = None
        await rr.shutdown_hub()                    # nothing ever started: must not raise

        conn = _Conn()

        async def connect(_dsn: str) -> Any:
            return conn

        hub = rr.RoomHub("postgres://example/db", connect=connect)
        assert await hub.ensure_started(timeout=1.0) is True
        rr._HUB = hub
        await rr.shutdown_hub()
        return rr._HUB, hub.available, conn.closed

    leftover, available, closed = asyncio.run(scenario())
    assert leftover is None, "the module must not keep a hub it has closed"
    assert available is False and closed is True


# --------------------------------------------------------------------------- _stream


class _ReadyHub:
    """Duck-typed `RoomHub`: the stream only calls these three methods."""

    available = True

    def __init__(self) -> None:
        self.queue: asyncio.Queue[int] | None = None
        self.unsubscribed = False

    async def ensure_started(self, timeout: float = 1.0) -> bool:
        return True

    def subscribe(self, _room_id: str) -> asyncio.Queue[int]:
        self.queue = asyncio.Queue()
        return self.queue

    def unsubscribe(self, _room_id: str, _q: asyncio.Queue[int]) -> None:
        self.unsubscribed = True


def _patch_events(monkeypatch: pytest.MonkeyPatch, script: list[list[int]]) -> list[int]:
    """Each `list_events(after)` call consumes the next scripted page; `[]` once the script runs out."""
    calls: list[int] = []
    pages = [list(page) for page in script]

    async def list_events(_pool: Any, _sub: str, _rid: str, after: int, _limit: int) -> dict[str, Any]:
        calls.append(after)
        seqs = pages.pop(0) if pages else []
        return {"events": [{"seq": s, "kind": "msg", "body": f"m{s}"} for s in seqs],
                "next": seqs[-1] if seqs else after, "more": False}

    monkeypatch.setattr(rr.rm, "list_events", list_events)
    return calls


def test_stream_replays_the_backlog_once_then_waits_on_the_queue(monkeypatch):
    calls = _patch_events(monkeypatch, [[3]])

    async def scenario() -> tuple[list[bytes], list[int], bool]:
        hub = _ReadyHub()
        gen = rr._stream(None, "sub-me", "room-a", 0, hub, keepalive=0.01)
        preamble = await anext(gen)
        first = await anext(gen)                       # the backlog: seq 3
        hub.queue.put_nowait(4)                        # a notification for seq 4
        second = await asyncio.wait_for(anext(gen), 1.0)  # caught up: nothing stored, so a keepalive
        third = await asyncio.wait_for(anext(gen), 1.0)   # idle again
        await gen.aclose()
        return [preamble, first, second, third], calls, hub.unsubscribed

    chunks, calls, unsubscribed = asyncio.run(scenario())

    assert chunks[0] == b": kell rooms stream\n\n"
    assert b"event: event" in chunks[1] and b'"seq": 3' in chunks[1]
    assert chunks[2] == b": keepalive\n\n" and chunks[3] == b": keepalive\n\n"
    # 0 for the replay, then 3 only after the notify. The keepalives ask the database nothing.
    assert calls == [0, 3], f"no query while idle, got {calls}"
    assert unsubscribed is True, "the queue is released when the client goes away"


def test_a_notification_wakes_the_stream_without_waiting_for_a_poll(monkeypatch):
    calls = _patch_events(monkeypatch, [[], [8]])

    async def scenario() -> tuple[float, bytes]:
        hub = _ReadyHub()
        gen = rr._stream(None, "sub-me", "room-a", 0, hub, keepalive=30.0)
        await anext(gen)                               # preamble; subscription exists
        hub.queue.put_nowait(8)                        # arrives while the stream is idle
        started = asyncio.get_event_loop().time()
        chunk = await asyncio.wait_for(anext(gen), 1.0)
        elapsed = asyncio.get_event_loop().time() - started
        await gen.aclose()
        return elapsed, chunk

    elapsed, chunk = asyncio.run(scenario())
    assert elapsed < 0.5, "a notify must not wait for the poll interval"
    assert b'"seq": 8' in chunk


def test_without_listen_the_stream_falls_back_to_polling(monkeypatch):
    calls = _patch_events(monkeypatch, [])

    async def scenario() -> list[bytes]:
        gen = rr._stream(None, "sub-me", "room-a", 0, None, poll_seconds=0.001, keepalive=0.001)
        chunks = [await anext(gen)]                    # preamble
        for _ in range(3):
            chunks.append(await asyncio.wait_for(anext(gen), 1.0))
        await gen.aclose()
        return chunks

    chunks = asyncio.run(scenario())
    assert chunks[1:] == [b": keepalive\n\n"] * 3
    assert len(calls) >= 3, "the fallback still reads the room, just less often"


def test_a_listener_that_never_delivers_is_caught_by_a_safety_read(monkeypatch):
    """A `LISTEN` behind a transaction pooler can be accepted and never deliver. That must look slow, not silent."""
    calls = _patch_events(monkeypatch, [[], [7]])
    monkeypatch.setattr(rr, "SAFETY_SECONDS", 0.005)

    async def scenario() -> tuple[bytes, bytes]:
        hub = _ReadyHub()
        gen = rr._stream(None, "sub-me", "room-a", 0, hub, keepalive=0.01)
        await anext(gen)                                   # preamble
        beat = await asyncio.wait_for(anext(gen), 1.0)     # the keepalive, then a read because the beat is due
        found = await asyncio.wait_for(anext(gen), 1.0)
        await gen.aclose()
        return beat, found

    beat, found = asyncio.run(scenario())
    assert beat == b": keepalive\n\n"
    assert b'"seq": 7' in found, "the safety read is what surfaces a message the listener never announced"
    assert len(calls) >= 2


def test_a_removed_member_gets_an_error_frame_and_the_stream_ends(monkeypatch):
    async def denied(_pool: Any, _sub: str, _rid: str, _after: int, _limit: int) -> dict[str, Any]:
        raise rm.RoomError("no such room", 404)

    monkeypatch.setattr(rr.rm, "list_events", denied)

    async def scenario() -> bytes:
        gen = rr._stream(None, "sub-me", "room-a", 0, None)
        await anext(gen)
        chunk = await anext(gen)
        with pytest.raises(StopAsyncIteration):
            await anext(gen)
        return chunk

    chunk = asyncio.run(scenario())
    assert b"event: error" in chunk and b"404" in chunk
