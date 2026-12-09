"""The SSE proxy (docs/blinkit/slice02spec.md §3.3, §5 test 5).

`GET /v1/rooms/{id}/events` is the one route `_kernel_call` cannot serve: a stream outlives the 30 s read timeout, and
`_forward` reads the whole body. The two things that must hold before any byte is streamed are the ones tested here —
a non-member gets `404` and the kernel is never called, and the caller's `Last-Event-ID` reaches the kernel verbatim
(that is what makes a reconnect a resume rather than a replay from the beginning).
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import room_canvas
from app.services.auth_context import AuthContext


class _Pool:
    def __init__(self, member: bool) -> None:
        self.member = member

    async def fetchrow(self, _sql: str, *_args: Any) -> Any:
        if not self.member:
            return None                              # the same answer for "no such room" and "not yours"
        return {"id": "room-1", "room_type": "execution", "way_run_id": "run-1", "owner_sub": "me",
                "source_github_url": None, "source_commit_sha": None, "source_spdx": None}

    async def fetchval(self, *_args: Any, **_kwargs: Any) -> Any:
        return 1


def _app(pool: Any, principal: AuthContext | None) -> FastAPI:
    app = FastAPI()
    app.include_router(room_canvas.router)
    app.state.pool = pool
    from app.api.deps import require_authenticated_user

    if principal is not None:
        app.dependency_overrides[require_authenticated_user] = lambda: principal
    return app


def _principal() -> AuthContext:
    return AuthContext(user_id="u-me", subject="me")


def test_a_non_member_gets_404_and_the_kernel_is_never_called(monkeypatch):
    called = []

    async def boom(*_a: Any, **_k: Any):
        called.append(1)
        raise AssertionError("the kernel must not be called for a non-member")

    monkeypatch.setattr(room_canvas.httpx, "AsyncClient", boom)
    client = TestClient(_app(_Pool(member=False), _principal()))
    res = client.get("/v1/rooms/00000000-0000-0000-0000-000000000001/events")
    assert res.status_code == 404
    assert not called


def test_without_a_session_the_route_is_401(monkeypatch):
    called = []

    async def boom(*_a: Any, **_k: Any):
        called.append(1)
        raise AssertionError("the kernel must not be called without a caller")

    monkeypatch.setattr(room_canvas.httpx, "AsyncClient", boom)
    client = TestClient(_app(_Pool(member=True), None))
    res = client.get("/v1/rooms/00000000-0000-0000-0000-000000000001/events")
    assert res.status_code in (401, 403)
    assert not called


def test_the_cursor_and_the_caller_reach_the_kernel_verbatim(monkeypatch):
    """`Last-Event-ID` is forwarded as it arrived, and so is the identity: the kernel's ACL is a second line."""
    seen: dict[str, Any] = {}

    class _Upstream:
        status_code = 200

        async def aiter_bytes(self):
            yield b"id: 7\nevent: revision_updated\ndata: {}\n\n"

        async def aclose(self) -> None:
            return None

    class _Client:
        def __init__(self, *_a: Any, **_k: Any) -> None:
            pass

        def build_request(self, method: str, url: str, headers: dict[str, str]):
            seen.update({"method": method, "url": url, "headers": headers})
            return (method, url, headers)

        async def send(self, _request: Any, stream: bool = False):
            assert stream, "the proxy must stream, not read the body into memory"
            return _Upstream()

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(room_canvas.httpx, "AsyncClient", _Client)
    client = TestClient(_app(_Pool(member=True), _principal()))
    with client.stream("GET", "/v1/rooms/00000000-0000-0000-0000-000000000001/events",
                       headers={"last-event-id": "5"}) as res:
        assert res.status_code == 200
        assert res.headers["content-type"].startswith("text/event-stream")
        assert res.headers["x-accel-buffering"] == "no", "a proxy that buffers shows nothing until the run ends"
        body = b"".join(res.iter_bytes())
    assert seen["headers"]["Last-Event-ID"] == "5"
    assert seen["headers"]["X-HTN-Subject"] == "me"
    assert seen["url"].endswith("/rooms/run-1/events")
    assert b"id: 7" in body and b"event: revision_updated" in body, "the kernel's own frames are relayed unchanged"
