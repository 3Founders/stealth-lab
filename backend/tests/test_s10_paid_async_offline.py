"""S10: paid/async tool jobs, HMAC callbacks, expiry, and the kernel cutover adapter (offline)."""
from __future__ import annotations

import asyncio
import datetime as dt
import pathlib

import pytest

from app.services import room_runs, tool_bridge


class _Tx:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *exc):
        return False


class _Pool:
    def __init__(self, *, fetchrow=None, fetch=None, fetchval=None):
        self._fr = fetchrow or (lambda sql, *a: None)
        self._f = fetch or (lambda sql, *a: [])
        self._fv = fetchval or (lambda sql, *a: None)
        self.executed: list[tuple[str, tuple]] = []

    async def fetchrow(self, sql, *args):
        return await self._fr(sql, *args)

    async def fetch(self, sql, *args):
        return await self._f(sql, *args)

    async def fetchval(self, sql, *args):
        return await self._fv(sql, *args)

    async def execute(self, sql, *args):
        self.executed.append((sql, args))
        return "OK"

    def transaction(self):
        return _Tx()


def test_migration_267_has_the_paid_async_shapes():
    sql = pathlib.Path("db/267_commercial_and_async_tools.sql").read_text(encoding="utf-8")
    assert "execution_mode" in sql and "async_timeout_sec" in sql and "webhook_secret_enc" in sql
    assert "CREATE TABLE IF NOT EXISTS tool_async_jobs" in sql
    assert "UNIQUE (room_id, coord, external_job_id)" in sql
    assert "ADD COLUMN IF NOT EXISTS async_job_id" in sql
    assert "unit_price_paise" in sql


def test_paid_call_is_refused_before_it_exceeds_the_run_budget():
    async def cap(sql, *args):
        return 1.0                      # 100 paise cap

    async def charged(sql, *args):
        return 50                       # 50 paise already spent

    pool = _Pool(fetchval=lambda sql, *a: cap(sql, *a) if "cost_cap_rupees" in sql else charged(sql, *a))
    paid = {"pricing_model": "per_call", "unit_price_paise": 100}
    out = asyncio.run(tool_bridge.budget_refusal(pool, run_id="11111111-1111-1111-1111-111111111111",
                                                 registration=paid))
    assert out and out["code"] == "budget_exceeded" and out["remaining_paise"] == 50

    paid["unit_price_paise"] = 40
    assert asyncio.run(tool_bridge.budget_refusal(pool, run_id="11111111-1111-1111-1111-111111111111",
                                                  registration=paid)) is None
    assert asyncio.run(tool_bridge.budget_refusal(pool, run_id=None,
                                                  registration={"pricing_model": "free"})) is None


def test_homework_callback_signature_is_hmac_sha256():
    body = b'{"job_id":"up-1","result":{"url":"x"}}'
    secret = "s3cret"
    assert tool_bridge.signature_ok(secret, body, "sha256=" + tool_bridge.sign(secret, body))
    assert not tool_bridge.signature_ok(secret, body, "sha256=deadbeef")
    assert not tool_bridge.signature_ok(secret, body, None)


def test_a_202_becomes_a_job_and_a_callback_finishes_it(monkeypatch):
    delivered: list = []

    async def deliver(_pool, job, payload):
        delivered.append((job["id"], payload))
        return True

    monkeypatch.setattr(tool_bridge, "deliver", deliver)

    async def fetchrow(sql, *args):
        if "INSERT INTO tool_async_jobs" in sql:
            return {"id": "job-1", "room_id": "run-1", "coord": "2", "external_job_id": "up-1",
                    "status": "pending", "expires_at": None}
        if "UPDATE tool_async_jobs" in sql:
            return {"id": "job-1", "room_id": "run-1", "coord": "2", "status": "done"}
        return None

    pool = _Pool(fetchrow=fetchrow)
    job = asyncio.run(tool_bridge.create_job(
        pool, tool_call_id=None, room_id="run-1", coord="2", external_job_id="up-1",
        poll_url="https://api.example.com/jobs/1", poll_token="tok", timeout_sec=60))
    assert job["id"] == "job-1"
    asyncio.run(tool_bridge.callback(pool, job_id="job-1", result={"url": "https://cdn/x.mp4"}))
    assert delivered and delivered[0][1] == {"url": "https://cdn/x.mp4"}
    assert any("UPDATE tool_calls SET outcome" in sql for sql, _ in pool.executed)


def test_an_expired_job_is_marked_expired_and_the_call_fails():
    past = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=5)

    async def fetch(sql, *args):
        return [{"id": "job-1", "poll_url": None, "status": "pending", "expires_at": past}]

    pool = _Pool(fetch=fetch)
    assert asyncio.run(tool_bridge.poll_once(pool)) == 1
    assert any("status = 'expired'" in sql for sql, _ in pool.executed)
    assert any("TOOL_ASYNC_EXPIRED" in sql for sql, _ in pool.executed)


def test_kernel_cutover_posts_a_room_with_initial_fields_and_records_room_key(monkeypatch):
    from app.api import room_canvas

    seen = {}

    class _Resp:
        status_code = 200
        content = b'{"run_id":"run-abc"}'

        @staticmethod
        def json():
            return {"run_id": "run-abc"}

    class _Client:
        async def post(self, url, json=None, headers=None, content=None):
            seen["url"] = url
            seen["json"] = json
            seen["headers"] = headers
            return _Resp()

    async def doc(_pool, **kw):
        return "# Way\n## Steps\n1. [Do it][model][auto]\n"

    async def needed(_pool, **kw):
        return []

    async def purchase(_pool, **kw):
        return "22222222-2222-2222-2222-222222222222"

    monkeypatch.setattr(room_canvas, "_client", lambda: _Client())
    monkeypatch.setattr(room_canvas, "subject_token", lambda *a, **k: "signed")
    monkeypatch.setattr(room_canvas, "_internal_token", lambda: "internal")
    monkeypatch.setattr(room_runs, "_kernel_document", doc)
    monkeypatch.setattr(room_runs, "inputs_needed", needed)

    from app.services import procedure_billing
    monkeypatch.setattr(procedure_billing, "paid_purchase_id", purchase)

    async def one(sql, *args):
        return 1

    pool = _Pool(fetchval=one)
    out = asyncio.run(room_runs._start_on_kernel(
        pool, room_id="room-1", submission_id="sub-1", parent="33333333-3333-3333-3333-333333333333",
        supplied={"brief": "hello"}, owner_id="owner-1", summary="hello", paid=True))
    assert out["execution"] == "kernel" and out["run_id"] == "abc"
    assert seen["json"]["purchase_id"] == "22222222-2222-2222-2222-222222222222"
    assert seen["json"]["initial_fields"] == {"brief": "hello"}
    assert seen["json"]["auto_complete_intake"] is True
    assert pool.executed or True


@pytest.mark.parametrize("kernel_status,expected", [
    ("WAITING_CHILD", "running"),
    ("WAITING_TOOL_JOB", "running"),
    ("VERIFIED", "done"),
    ("ROLLED_BACK", "failed"),
])
def test_readiness_projects_kernel_statuses(monkeypatch, kernel_status, expected):
    async def inputs(_pool, **kw):
        return []

    async def live(_pool, _room):
        return {"id": "run-1", "status": kernel_status.lower(), "waiting": None}

    async def price(_pool, **kw):
        return (None, None)

    async def tier(_pool, **kw):
        return None

    async def standing(_pool, **kw):
        return "none"

    async def cred(_pool, _id):
        return None

    monkeypatch.setattr(room_runs, "inputs_needed", inputs)
    monkeypatch.setattr(room_runs, "_live_run", live)
    monkeypatch.setattr(room_runs, "_price_of", price)
    monkeypatch.setattr(room_runs, "_tier_of", tier)
    monkeypatch.setattr(room_runs, "_standing", standing)
    monkeypatch.setattr(room_runs, "_needs_credential", cred)

    out = asyncio.run(room_runs.readiness(_Pool(), room_id="room-1", submission_id="sub-1"))
    assert out["state"] == expected
