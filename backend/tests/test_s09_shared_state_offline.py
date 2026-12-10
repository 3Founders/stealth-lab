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


def test_the_rate_guard_matches_the_three_expensive_prefixes():
    from app.middleware.rate_guard import SharedRateLimitMiddleware

    rules = list(SharedRateLimitMiddleware(None)._rules)
    match = {name: fn for name, fn, _ in rules}
    assert match["import"]("/v1/import/github")
    assert match["tools"]("/v1/tools/prefs")
    assert match["run_start"]("/v1/rooms/abc/run/start")
    assert not match["run_start"]("/v1/rooms/abc/run")
    assert not match["tools"]("/v1/roomtools")


def test_the_rate_guard_answers_429_before_the_route():
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Route
    from starlette.testclient import TestClient

    from app.middleware.rate_guard import SharedRateLimitMiddleware

    class _Over:
        async def fetchval(self, sql, *args):
            return 999

    async def hit(_request):
        return JSONResponse({"ok": True})

    app = Starlette(routes=[Route("/v1/tools/prefs", hit, methods=["POST"])])
    app.add_middleware(SharedRateLimitMiddleware, pool_getter=lambda _r: _Over())
    with TestClient(app) as client:
        assert client.post("/v1/tools/prefs").status_code == 429


def test_migration_264_rekeys_blobs_by_tenant():
    sql = pathlib.Path("db/264_way_run_blobs_tenant_pk.sql").read_text(encoding="utf-8")
    assert "PRIMARY KEY (room_key, digest)" in sql
    assert "DROP CONSTRAINT way_run_blobs_pkey" in sql


def test_dev_probes_refuse_production_without_an_explicit_flag(monkeypatch):
    from app.db.safety import production_writes_refused

    assert production_writes_refused("probe", env="production")
    monkeypatch.setenv("ALLOW_PRODUCTION_WRITES", "1")
    assert not production_writes_refused("probe", env="production")
    assert not production_writes_refused("probe", env="local")


def test_buyer_assigned_human_steps_never_enter_the_review_queue():
    from app.services import human_jobs

    assert human_jobs.buyer_assigned({"assignee": "buyer"})
    assert human_jobs.buyer_assigned({"url": "human:quiz/lesson-1"})
    assert human_jobs.buyer_assigned({"locator": "human:self"})
    assert not human_jobs.buyer_assigned({"url": "human:review"})
    assert not human_jobs.buyer_assigned({"url": "https://example.com", "assignee": "expert"})


def test_simple_markdown_step_headings_become_model_steps_and_keep_attributes():
    from app.services import publication

    out = publication.normalize_simple_markdown(
        "# Study\n## Goal\nPass the quiz\n### 2. Answer the practice questions\n- prompt: Explain your answer\n- locator: bb:sha256/abc\n")
    assert "2. [Answer the practice questions][model]" in out
    assert "- prompt: Explain your answer" in out
    assert "- locator: bb:sha256/abc" in out
    assert "## Steps" in out
