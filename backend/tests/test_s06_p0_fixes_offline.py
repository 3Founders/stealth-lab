"""The P0 fixes from the b00af080 review: cache keys, deployed mounts, the job producer, SLA loop
and the single-call room open.
"""
from __future__ import annotations

import httpx
import pytest

from app.api import room_canvas
from app.mcp_server import rest_routes
from app.services import human_jobs


# ---------------------------------------------------------------- 1. /canvas vs /canvas/document

class _Pool:
    def __init__(self, revision="7"):
        self.revision = revision

    async def fetchval(self, sql, *args):
        return self.revision

    async def fetch(self, sql, *args):
        return []

    async def fetchrow(self, sql, *args):
        return None

    async def execute(self, sql, *args):
        return "OK"


@pytest.fixture(autouse=True)
def _clean_cache():
    room_canvas._CANVAS_CACHE.clear()
    yield
    room_canvas._CANVAS_CACHE.clear()


@pytest.mark.asyncio
async def test_html_and_json_at_one_revision_never_share_a_cache_slot(monkeypatch):
    served: list[str] = []

    async def kernel(method, path, *, accept="application/json", **kwargs):
        served.append(accept)
        body = b"<html>board</html>" if accept == "text/html" else b'{"steps": []}'
        media = "text/html" if accept == "text/html" else "application/json"
        return httpx.Response(200, content=body, headers={"content-type": media})

    monkeypatch.setattr(room_canvas, "_kernel_call", kernel)
    monkeypatch.setattr(human_jobs, "sync_run", lambda pool, run_id: _noop())

    html = await room_canvas._cached_document(_Pool(), "run-1", "/rooms/run-1", subject="u",
                                              tenant=None, accept="text/html")
    document = await room_canvas._cached_document(_Pool(), "run-1", "/api/rooms/run-1", subject="u",
                                                  tenant=None, accept="application/json")
    assert html.body == b"<html>board</html>"
    assert document.body == b'{"steps": []}'
    assert served == ["text/html", "application/json"], "each accept fetched its own document"


async def _noop():
    return 0


# ---------------------------------------------------------------- 2. deployed mounts

def test_the_deployed_service_serves_the_s05_and_s06_routes():
    assert rest_routes.is_user_path("/v1/review/jobs")
    assert rest_routes.is_user_path("/v1/review/verifications")
    assert rest_routes.is_user_path("/v1/admin/reviewers")
    assert rest_routes.is_user_path("/v1/procedures/p1/publish")
    assert rest_routes.is_user_path("/v1/contributors/by-username/asha/avatar")
    assert not rest_routes.is_user_path("/v1/rooms/r1/agent"), "the MCP's own room agent stays its own"
    assert not rest_routes.is_user_path("/way")
    assert not rest_routes.is_user_path("/docs")


def test_the_kernel_blob_gateway_is_mounted_internally():
    assert rest_routes.is_internal_path("/internal/blobs/room/digest")
    assert not rest_routes.is_user_path("/internal/blobs/room/digest")


# ---------------------------------------------------------------- 3. the producer

class _JobPool:
    def __init__(self):
        self.calls: list[tuple[str, tuple]] = []
        self.callback_rows: list[dict] = []

    async def fetchrow(self, sql, *args):
        self.calls.append((sql, args))
        return {"id": "job-1"}

    async def fetch(self, sql, *args):
        return self.callback_rows

    async def execute(self, sql, *args):
        return "OK"


@pytest.mark.asyncio
async def test_a_parked_step_opens_exactly_one_job_and_normalises_run_ids():
    pool = _JobPool()
    job_id = await human_jobs.open_job(
        pool, run_id="run-3f5c1a8e-0000-0000-0000-000000000001", coord="2.1",
        owner_id="user:buyer", room_id="run-3f5c1a8e-0000-0000-0000-000000000001",
        title="Check the invoice", brief="look at it")
    assert job_id == "job-1"
    sql, args = pool.calls[0]
    assert "ON CONFLICT (run_id, coord)" in sql
    # `run-<uuid>` is the kernel's spelling; human_jobs.run_id is a uuid column.
    assert args[1] == "3f5c1a8e-0000-0000-0000-000000000001"
    assert args[0] == "3f5c1a8e-0000-0000-0000-000000000001"


@pytest.mark.asyncio
async def test_a_job_that_cannot_be_written_never_fails_the_run():
    class _Bad(_JobPool):
        async def fetchrow(self, sql, *args):
            raise RuntimeError("no such table")

    assert await human_jobs.open_job(_Bad(), run_id="run-x", coord="1", owner_id="u") is None


@pytest.mark.asyncio
async def test_kernel_callbacks_without_a_job_become_jobs(monkeypatch):
    pool = _JobPool()
    pool.callback_rows = [{"coord": "1.2", "callback_id": "tok", "expires_at_ms": 1,
                           "procedure_row_id": "p1", "owner_id": "user:b", "room_id": "r1"}]
    made: list[dict] = []

    async def open_job(pool_arg, **kwargs):
        made.append(kwargs)
        return "job-1"

    monkeypatch.setattr(human_jobs, "open_job", open_job)
    assert await human_jobs.sync_run(pool, "run-3f5c1a8e-0000-0000-0000-000000000001") == 1
    assert made[0]["run_id"] == "3f5c1a8e-0000-0000-0000-000000000001"
    assert made[0]["coord"] == "1.2"


@pytest.mark.asyncio
async def test_the_maintenance_loop_sweeps_then_stops_on_cancel(monkeypatch):
    import asyncio

    calls: list[str] = []

    async def release(pool):
        calls.append("release")
        return 0

    async def escalate(pool):
        calls.append("escalate")
        return 0

    monkeypatch.setattr(human_jobs, "release", release)
    monkeypatch.setattr(human_jobs, "escalate", escalate)
    task = asyncio.create_task(human_jobs.maintenance_loop(None, every_seconds=3600))
    await asyncio.sleep(0.01)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    assert calls == ["release", "escalate"]
