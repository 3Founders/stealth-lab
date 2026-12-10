"""Posting a credential wakes the run that was parked on it (S04 §3.5, exit test 8).

The pause is an S01 durable callback; the answer is the credential. This is the half that turns "saved" into
"resumed": the vault row is written, then the kernel's callback route is called for the runs that refused with
`TOOL_CREDENTIAL_MISSING`. The kernel route is the only thing that can move a suspended room.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.api import tools


class _Pool:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.queries: list[str] = []

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        self.queries.append(sql)
        return self.rows


class _Resp:
    def __init__(self, status: int = 200) -> None:
        self.status_code = status


def test_a_posted_credential_wakes_the_parked_run(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HTN_KERNEL_URL", "https://kell.test")
    monkeypatch.setenv("HTN_INTERNAL_TOKEN", "shared-secret")
    seen: list[tuple[str, Any, Any]] = []

    class _Client:
        def __init__(self, **_kw: Any) -> None:
            pass

        async def __aenter__(self) -> "_Client":
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def post(self, url: str, json: Any = None, headers: Any = None) -> _Resp:
            seen.append((url, json, headers))
            return _Resp(200)

    monkeypatch.setattr(tools.httpx, "AsyncClient", _Client)
    pool = _Pool([{"run_id": "run-abc", "coord": "2.1", "callback_id": "cred:reg-1:send_email"}])

    resumed = asyncio.run(tools._wake_paused_runs(pool, "owner-1", "reg-1"))

    assert resumed == 1
    url, body, headers = seen[0]
    assert url.endswith("/api/rooms/run-abc/steps/2.1/human-callback")
    assert body == {"callback_id": "cred:reg-1:send_email", "payload": {}}
    assert headers["X-HTN-Internal-Token"] == "shared-secret"
    assert headers["X-HTN-Subject"] == "owner-1"


def test_without_a_kernel_url_nothing_is_woken_and_nothing_is_queried(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("HTN_KERNEL_URL", raising=False)
    monkeypatch.delenv("HTN_INTERNAL_TOKEN", raising=False)
    pool = _Pool([])

    assert asyncio.run(tools._wake_paused_runs(pool, "owner-1", "reg-1")) == 0
    assert pool.queries == []


def test_an_already_answered_callback_is_not_woken(monkeypatch: pytest.MonkeyPatch):
    # The query filters `answered_at IS NULL` and `consumed_at IS NULL`; an answered row must never be replayed.
    monkeypatch.setenv("HTN_KERNEL_URL", "https://kell.test")
    monkeypatch.setenv("HTN_INTERNAL_TOKEN", "s")
    pool = _Pool([])

    assert asyncio.run(tools._wake_paused_runs(pool, "owner-1", "reg-1")) == 0
    assert "answered_at IS NULL" in pool.queries[0] and "consumed_at IS NULL" in pool.queries[0]
