"""Search and catalogue parity on the MCP origin (the /task UI), and the room-canvas pool.

`/task` reads MCP_ORIGIN. It needs the same `GET /v1/search` shape and a creator byline on the
public Ways it lists; otherwise the UI has to call a second origin with a second projection.
"""
from __future__ import annotations

import pytest

from app.mcp_server import rest_routes
from app.submissions import public_catalog


def test_the_mcp_origin_serves_the_same_search_route():
    from app.api import search as search_api

    # This FastAPI version stores included routers as wrappers with no .path, so assert on the
    # router that was included and on the dispatch predicate the mount uses.
    assert search_api.router.prefix == "/v1/search"
    assert rest_routes.is_user_path("/v1/search")
    assert rest_routes.is_user_path("/v1/search/recommend")
    assert rest_routes.is_user_path("/v1/search/anything")


class _Pool:
    def __init__(self, rows):
        self.rows = rows
        self.sql = ""
        self.args: tuple = ()

    async def fetch(self, sql, *args):
        self.sql, self.args = sql, args
        # The S05 published-document query is a second source; the fake answers it separately.
        return [] if "FROM procedures p" in sql else self.rows


@pytest.mark.asyncio
async def test_the_public_ways_route_carries_a_creator_byline(monkeypatch):
    from app.services import way_thumbnails, way_tiers

    async def no_prices(pool, rows, **kwargs):
        return rows

    monkeypatch.setattr(way_tiers, "shown_prices", no_prices)
    monkeypatch.setattr(way_thumbnails, "ensure_soon", lambda pool, ids: None)
    monkeypatch.setattr(way_thumbnails, "url_for", lambda sha, where: None)

    pool = _Pool([{
        "id": "s1", "owner_sub": "user:asha", "goal_name": "Make a deck", "description": "", "mode": "publish_way",
        "status": "approved", "created_at": None, "parent_procedure_id": "p1",
        "price_paise": 5000, "price_currency": "INR", "thumb_sha": None, "thumb_stored_in": None,
        "creator_name": "Asha", "creator_username": "asha", "steps": 3,
    }])
    ways = await public_catalog.list_public(pool, q="deck")
    assert "LEFT JOIN LATERAL" in pool.sql and "contributor_profiles" in pool.sql
    creator = ways[0]["creator"]
    assert creator["sub"] == "user:asha"
    assert creator["name"] == "Asha"
    assert creator["username"] == "asha"


@pytest.mark.asyncio
async def test_an_unclaimed_import_has_an_honest_null_byline(monkeypatch):
    from app.services import way_thumbnails, way_tiers

    async def no_prices(pool, rows, **kwargs):
        return rows

    monkeypatch.setattr(way_tiers, "shown_prices", no_prices)
    monkeypatch.setattr(way_thumbnails, "ensure_soon", lambda pool, ids: None)
    monkeypatch.setattr(way_thumbnails, "url_for", lambda sha, where: None)
    pool = _Pool([{"id": "s1", "owner_sub": None, "goal_name": "g", "description": "", "mode": "trial",
                   "status": "approved", "created_at": None, "parent_procedure_id": "p1",
                   "price_paise": None, "price_currency": None, "thumb_sha": None,
                   "thumb_stored_in": None, "creator_name": None, "creator_username": None,
                   "steps": 1}])
    ways = await public_catalog.list_public(pool)
    assert ways[0]["creator"] == {"sub": None, "name": None, "username": None}
