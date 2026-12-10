"""S09 3.8 leftovers: the single-URL tool probe and the monthly IVT close (offline)."""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.api import tools as tools_api
from app.services import ads


class _Tx:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *exc):
        return False


class _Conn:
    def __init__(self, locked: bool = False):
        self.locked = locked
        self.executed: list[tuple[str, tuple]] = []

    async def fetchrow(self, sql, *args):
        if "INSERT INTO ad_settlement_periods" in sql:
            if self.locked:
                return None
            return {"period_month": "2026-11-01", "status": "accruing", "gross_paise": 0,
                    "ivt_filtered_events": 0, "creator_pool_paise": 0}
        if "FROM ad_settlement_periods" in sql:
            return {"period_month": "2026-11-01", "status": "locked" if self.locked else "reconciling",
                    "gross_paise": 1000, "ivt_filtered_events": 2, "creator_pool_paise": 550}
        return None

    async def fetch(self, sql, *args):
        if "count(*) FILTER (WHERE NOT valid)" in sql:
            return [{"ivt": 2, "gross": 1000, "targeted": 1000}]
        if "sum(v.charge_paise)" in sql:
            return [{"creator_user_id": "creator-1",
                     "procedure_row_id": "11111111-1111-1111-1111-111111111111",
                     "gross_paise": 1000}]
        return []

    async def execute(self, sql, *args):
        self.executed.append((sql, args))
        return "OK"

    def transaction(self):
        return _Tx()


class _Acquire:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *exc):
        return False


class _Pool:
    def __init__(self, locked: bool = False):
        self.conn = _Conn(locked)

    def acquire(self):
        return _Acquire(self.conn)


def test_reconcile_strips_ivt_and_pays_the_verified_creator(monkeypatch):
    monkeypatch.setenv("ADS_CREATOR_SHARE_PCT", "55")
    pool = _Pool()
    out = asyncio.run(ads.reconcile_settlement_period(pool, "2026-11"))
    assert out["status"] == "locked" and out["already_closed"] is False
    assert out["ivt_filtered_events"] == 2
    assert out["creator_pool_paise"] == 550
    assert out["creators"] == 1
    insert = next(sql for sql, _ in pool.conn.executed if "kind = 'ad_share'" in sql or "'ad_share'" in sql)
    assert "ON CONFLICT (ad_settlement_period, creator_user_id, procedure_row_id)" in insert


def test_reconcile_is_idempotent_after_lock():
    pool = _Pool(locked=True)
    out = asyncio.run(ads.reconcile_settlement_period(pool, "2026-11"))
    assert out["already_closed"] is True
    assert pool.conn.executed == [], "a locked month writes nothing"


def test_probe_reads_a_remote_mcp_manifest(monkeypatch):
    from app.providers import url_guard
    from app.services import tool_registry

    async def ok(*_a, **_kw):
        return None

    async def manifest(_url, _kind, **_kw):
        return [{"name": "search"}, {"name": "fetch"}]

    monkeypatch.setattr(url_guard, "check_endpoint", ok)
    monkeypatch.setattr(tool_registry, "fetch_manifest", manifest)

    out = asyncio.run(tools_api.probe_tool(
        tools_api.ProbeBody(url="https://mcp.example.com/mcp"),
        principal=type("P", (), {"subject": "user-1"})()))
    assert out["kind"] == "remote_mcp"
    assert out["tools_count"] == 2
    assert out["name"] == "search"


def test_probe_refuses_a_non_https_url():
    with pytest.raises(Exception):
        asyncio.run(tools_api.probe_tool(tools_api.ProbeBody(url="http://insecure.example"),
                                         principal=type("P", (), {"subject": "u"})()))
