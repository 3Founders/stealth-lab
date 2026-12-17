"""Slice 30 unit tests: Singleflight + soft-SWR cache, keyset pagination, batch social overlay, boot-import check."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from app.services import way_social
from app.submissions import feed_projection, public_catalog


@pytest.mark.asyncio
async def test_singleflight_coalesces_concurrent_misses():
    public_catalog.invalidate_cache()
    calls = 0

    async def slow_loader() -> list[dict]:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return [{"id": "way-1", "goal_name": "Audit repo"}]

    key = ("", "", 12, 0, "")
    results = await asyncio.gather(*[public_catalog.singleflight_cached(key, slow_loader) for _ in range(25)])
    assert calls == 1
    assert len(results) == 25
    assert all(r[0]["id"] == "way-1" for r in results)


@pytest.mark.asyncio
async def test_singleflight_soft_swr_serves_stale_and_refreshes_once():
    public_catalog.invalidate_cache()
    version = 0

    async def loader() -> list[dict]:
        nonlocal version
        version += 1
        await asyncio.sleep(0.02)
        return [{"id": f"v{version}"}]

    key = ("swr", "", 12, 0, "")
    first = await public_catalog.singleflight_cached(key, loader, fresh_ttl_s=0.03, stale_ttl_s=5.0)
    assert first[0]["id"] == "v1"

    await asyncio.sleep(0.05)
    # Soft-expired: returns stale v1 immediately while spawning 1 background refresh
    stale_pair = await asyncio.gather(
        public_catalog.singleflight_cached(key, loader, fresh_ttl_s=0.03, stale_ttl_s=5.0),
        public_catalog.singleflight_cached(key, loader, fresh_ttl_s=0.03, stale_ttl_s=5.0),
    )
    assert stale_pair[0][0]["id"] == "v1"
    assert stale_pair[1][0]["id"] == "v1"

    await asyncio.sleep(0.06)
    fresh = await public_catalog.singleflight_cached(key, loader, fresh_ttl_s=5.0, stale_ttl_s=10.0)
    assert fresh[0]["id"] == "v2"
    assert version == 2


def test_keyset_cursor_roundtrip_and_query_builder():
    now = datetime(2026, 12, 17, 15, 0, 0, tzinfo=timezone.utc)
    cur = feed_projection.encode_keyset_cursor(now, "way-abc")
    decoded = feed_projection.decode_keyset_cursor(cur)
    assert decoded is not None
    dt, cid = decoded
    assert dt == now
    assert cid == "way-abc"
    assert feed_projection.decode_keyset_cursor("not-valid-base64!!!") is None

    sql, args = feed_projection.build_feed_cards_query(term="security", limit=12, offset=24, cursor=cur)
    assert "(created_at, id) <" in sql
    assert "OFFSET" not in sql  # keyset cursor supersedes OFFSET
    assert "search_tsv @@ websearch_to_tsquery" in sql
    assert args[0] == now
    assert args[1] == "way-abc"


@pytest.mark.asyncio
async def test_batch_viewer_state_single_query_overlay():
    id1, id2 = str(uuid4()), str(uuid4())
    viewer = str(uuid4())
    queries: list[str] = []

    class FakePool:
        async def execute(self, *_a, **_kw):
            return "OK"

        async def fetch(self, sql, *args):
            queries.append(sql)
            return [{"sid": id1, "kind": "like"}, {"sid": id2, "kind": "save"}]

    # Bypass DDL ensure_tables for isolated unit test
    orig_ensure = way_social.ensure_tables
    way_social.ensure_tables = lambda _p: asyncio.sleep(0)  # type: ignore[assignment]
    try:
        res = await way_social.batch_viewer_state(FakePool(), [id1, id2], viewer_user_id=viewer)
    finally:
        way_social.ensure_tables = orig_ensure

    assert len(queries) == 1
    assert res[id1]["liked"] is True and res[id1]["saved"] is False
    assert res[id2]["saved"] is True and res[id2]["liked"] is False


def test_mcp_server_boot_import_smoke():
    """Guard against ImportError boot-loops like the rest_routes incident."""
    from app.mcp_server import rest_routes

    assert rest_routes.is_user_path("/v1/ranking/feed") is True
    assert rest_routes.is_user_path("/v1/adapters/slack/commands") is True


@pytest.mark.asyncio
async def test_empty_projection_table_falls_back_for_goal_and_search():
    """Regression: an empty (unbackfilled) `public_feed_cards` table must return None for goal_id & search queries."""
    class EmptyProjectionPool:
        async def fetch(self, _sql, *_args):
            return []

        async def fetchval(self, _sql, *_args):
            return None

    res_goal = await feed_projection.query_public_feed_cards(
        EmptyProjectionPool(), goal_id="01a1ee8b-b954-7236-aff4-960feec95ecb", limit=20
    )
    res_search = await feed_projection.query_public_feed_cards(
        EmptyProjectionPool(), term="neurips", limit=20
    )
    assert res_goal is None
    assert res_search is None
