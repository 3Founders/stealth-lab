"""S09 multi-replica/shared-state items (docs/blinkit/revision.md 3B #4, 3C).

Offline: secret lists, the shared rate counter, the OAuth pending row, the aggregated margin query.
"""
from __future__ import annotations

import asyncio
import pathlib

import pytest

from app.api import internal_auth, room_canvas
from app.mcp_server import chat_routes


class _Pool:
    def __init__(self, *, value=None, rows=None):
        self.value = value
        self.rows = rows or []
        self.sql: list[str] = []

    async def fetchval(self, sql, *args):
        self.sql.append(sql)
        return self.value

    async def fetch(self, sql, *args):
        self.sql.append(sql)
        return self.rows

    async def fetchrow(self, sql, *args):
        self.sql.append(sql)
        return None


def test_internal_tokens_accept_current_and_previous(monkeypatch):
    monkeypatch.setenv("HTN_INTERNAL_TOKEN", "new-secret,old-secret")
    assert internal_auth.current_internal_token() == "new-secret"
    assert internal_auth.token_matches("new-secret")
    assert internal_auth.token_matches("old-secret")
    assert not internal_auth.token_matches("something-else")
    assert not internal_auth.token_matches(None)


def test_subject_signing_uses_the_current_key_only(monkeypatch):
    monkeypatch.setenv("HTN_SUBJECT_SIGNING_KEY", "current,previous")
    assert room_canvas.signing_keys() == ["current", "previous"]
    assert room_canvas._signing_key() == "current"
    token = room_canvas.subject_token("user:1", "t1")
    assert token and token.count(".") == 2


def test_the_rate_window_is_one_atomic_postgres_upsert():
    pool = _Pool(value=1)
    assert asyncio.run(chat_routes.allow_shared(pool, "chat:ip:1.2.3.4", 10)) is True
    assert "INSERT INTO rate_windows" in pool.sql[0]
    assert "ON CONFLICT (key, window_start) DO UPDATE" in pool.sql[0]

    over = _Pool(value=11)
    assert asyncio.run(chat_routes.allow_shared(over, "chat:ip:1.2.3.4", 10)) is False


def test_every_replica_reads_the_oauth_pending_row_from_postgres():
    src = pathlib.Path("app/services/tool_oauth.py").read_text(encoding="utf-8")
    assert "INSERT INTO oauth_pending_consents" in src
    assert "DELETE FROM oauth_pending_consents" in src
    assert "RETURNING owner_id" in src


def test_margin_sales_are_aggregated_in_sql_not_a_python_loop():
    from app.services import way_margins

    src = pathlib.Path("app/services/way_margins.py").read_text(encoding="utf-8")
    assert "limit=100000" not in src
    assert "GROUP BY pp.procedure_row_id" in src


def test_recommendations_carry_the_price_the_card_shows():
    from app.services import recommendations

    class _P:
        def __init__(self):
            self.sql = []

        async def fetch(self, sql, *args):
            self.sql.append(sql)
            return []

    pool = _P()
    asyncio.run(recommendations.for_room(pool, room={}, viewer_sub="u", limit=3))
    assert "p.price_paise" in pool.sql[0]
