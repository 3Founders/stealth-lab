"""Room-open latency wins: one pooled kernel client, and a revision-keyed document cache."""
from __future__ import annotations

import httpx
import pytest

from app.api import room_canvas


class _FakeClient:
    instances: list["_FakeClient"] = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False
        _FakeClient.instances.append(self)

    async def aclose(self):
        self.closed = True


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.setattr(room_canvas, "_KERNEL_CLIENT", None)
    room_canvas._CANVAS_CACHE.clear()
    _FakeClient.instances.clear()
    monkeypatch.setattr(room_canvas.httpx, "AsyncClient", _FakeClient)
    yield
    room_canvas._CANVAS_CACHE.clear()


@pytest.mark.asyncio
async def test_one_client_per_process_and_a_clean_close():
    first = room_canvas._client()
    second = room_canvas._client()
    assert first is second, "a canvas read must not open its own connection"
    assert len(_FakeClient.instances) == 1
    assert first.kwargs["timeout"] is not None
    await room_canvas.aclose_kernel_client()
    assert _FakeClient.instances[0].closed
    assert room_canvas._KERNEL_CLIENT is None
    await room_canvas.aclose_kernel_client()          # idempotent on shutdown


class _Pool:
    def __init__(self, revision):
        self.revision = revision

    async def fetchval(self, sql, *args):
        return self.revision


@pytest.mark.asyncio
async def test_a_document_is_read_once_per_revision(monkeypatch):
    calls = []

    async def kernel(method, path, **kwargs):
        calls.append(path)
        return httpx.Response(200, json={"revision": 3}, headers={"content-type": "application/json"})

    monkeypatch.setattr(room_canvas, "_kernel_call", kernel)
    pool = _Pool(3)
    first = await room_canvas._cached_document(pool, "run-1", "/api/rooms/run-1", subject="u", tenant=None)
    second = await room_canvas._cached_document(pool, "run-1", "/api/rooms/run-1", subject="u", tenant=None)
    assert first.body == second.body
    assert len(calls) == 1, "the second read at the same revision is served from the cache"


@pytest.mark.asyncio
async def test_a_new_revision_misses_the_cache(monkeypatch):
    calls = []

    async def kernel(method, path, **kwargs):
        calls.append(path)
        return httpx.Response(200, json={"revision": 4}, headers={"content-type": "application/json"})

    monkeypatch.setattr(room_canvas, "_kernel_call", kernel)
    await room_canvas._cached_document(_Pool(3), "run-1", "/api/rooms/run-1", subject="u", tenant=None)
    await room_canvas._cached_document(_Pool(4), "run-1", "/api/rooms/run-1", subject="u", tenant=None)
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_an_unknown_revision_is_never_cached(monkeypatch):
    calls = []

    async def kernel(method, path, **kwargs):
        calls.append(path)
        return httpx.Response(200, json={}, headers={"content-type": "application/json"})

    monkeypatch.setattr(room_canvas, "_kernel_call", kernel)
    pool = _Pool("")
    for _ in range(2):
        await room_canvas._cached_document(pool, "run-1", "/api/rooms/run-1", subject="u", tenant=None)
    assert len(calls) == 2, "no revision means no proof the bytes are still current"


def test_the_cache_is_bounded():
    for index in range(room_canvas._CANVAS_CACHE_MAX + 20):
        room_canvas._cache_put((f"run-{index}", "1"), b"x", "text/html")
    assert len(room_canvas._CANVAS_CACHE) == room_canvas._CANVAS_CACHE_MAX
