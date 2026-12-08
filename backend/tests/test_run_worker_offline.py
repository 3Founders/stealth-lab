"""The Way run worker: the queue contract, the lease, and the failure path (app/execution/run_worker.py).

No database: a fake pool records the SQL. The point is the rules that decide whether a run is lost,
run twice, or left leased forever.
"""
from __future__ import annotations

import asyncio

from app.execution import run_worker, way_runs


class FakePool:
    def __init__(self, *, row=None):
        self.row = row
        self.fetched: list[tuple[str, tuple]] = []
        self.executed: list[tuple[str, tuple]] = []

    async def fetchrow(self, sql, *args):
        self.fetched.append((sql, args))
        return self.row

    async def execute(self, sql, *args):
        self.executed.append((sql, args))
        return "UPDATE 1"


def _run(**over):
    run = {
        "id": "run-1", "way_id": "way-1", "status": "running", "mode": "headless",
        "plan": [], "next_step": 1, "outputs": [], "waiting": None, "error": None,
        "input": "", "additions": [],
    }
    run.update(over)
    return run


# --- claiming ---------------------------------------------------------------------------------------------

def test_claim_takes_a_queued_row_and_leases_it():
    pool = FakePool(row={"id": "run-1"})
    rid = asyncio.run(run_worker.claim(pool, "worker-1", lease_seconds=60))
    assert rid == "run-1"
    sql, args = pool.fetched[0]
    assert "status = 'queued'" in sql
    assert "lease_expires_at_ms < $1" in sql, "a worker that died must be recoverable"
    assert "FOR UPDATE SKIP LOCKED" in sql, "replicas must not claim the same row"
    assert args[1] == "worker-1"
    assert args[2] > args[0], "the lease is in the future"


def test_claim_returns_none_when_nothing_is_due():
    pool = FakePool(row=None)
    assert asyncio.run(run_worker.claim(pool, "worker-1")) is None


def test_claim_skips_a_live_lease():
    """Only `queued` or an EXPIRED running lease is claimable; the SQL must say so."""
    pool = FakePool(row=None)
    asyncio.run(run_worker.claim(pool, "worker-1"))
    sql, _ = pool.fetched[0]
    assert "lease_expires_at_ms IS NOT NULL" in sql
    assert "lease_expires_at_ms < $1" in sql


# --- advancing --------------------------------------------------------------------------------------------

def test_run_one_advances_and_releases_the_lease(monkeypatch):
    pool = FakePool()
    calls: dict[str, bool] = {}

    async def load(_pool, _rid, _owner):
        return _run()

    async def advance(_pool, run):
        calls["advanced"] = True
        run["status"] = "done"
        return {"run_id": "run-1", "status": "done"}

    async def settle(_pool, _run):
        calls["settled"] = True

    monkeypatch.setattr(way_runs, "_load", load)
    monkeypatch.setattr(way_runs, "advance", advance)
    monkeypatch.setattr(way_runs, "_settle_purchase", settle)

    out = asyncio.run(run_worker.run_one(pool, "run-1", "worker-1"))

    assert out == {"run_id": "run-1", "status": "done"}
    assert calls == {"advanced": True, "settled": True}
    assert any("lease_owner = NULL" in sql for sql, _ in pool.executed), \
        "a finished run must not stay leased"


def test_run_one_records_a_failure_and_still_releases_the_lease(monkeypatch):
    pool = FakePool()
    saved: list[dict] = []

    async def load(_pool, _rid, _owner):
        return _run()

    async def advance(_pool, _run):
        raise RuntimeError("the sandbox died")

    async def save(_pool, run):
        saved.append(dict(run))

    async def settle(_pool, _run):
        pass

    monkeypatch.setattr(way_runs, "_load", load)
    monkeypatch.setattr(way_runs, "advance", advance)
    monkeypatch.setattr(way_runs, "_save", save)
    monkeypatch.setattr(way_runs, "_settle_purchase", settle)

    out = asyncio.run(run_worker.run_one(pool, "run-1", "worker-1"))

    assert out is None
    assert saved and saved[-1]["status"] == "failed"
    assert "the sandbox died" in saved[-1]["error"]
    assert any("lease_owner = NULL" in sql for sql, _ in pool.executed), \
        "a failed run must not stay leased either"


# --- enqueue ----------------------------------------------------------------------------------------------

def test_enqueue_marks_the_row_queued_for_the_worker():
    pool = FakePool()
    run = _run()
    out = asyncio.run(way_runs._enqueue(pool, run))
    assert out["status"] == "queued"
    sql, args = pool.executed[0]
    assert "status = 'queued'" in sql
    assert "next_wake_at_ms" in sql
    assert "lease_owner = NULL" in sql
    assert args[0] == "run-1"
