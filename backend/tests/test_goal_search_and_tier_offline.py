"""Goals as a searchable type, canonical Goal resolution, and the hard input cap
(docs/blinkit/slice05spec.md 3.5, 3.6, 3.8).
"""
from __future__ import annotations

from typing import Any

import pytest

from app.services import domain_search, goals, way_tiers


# ---------------------------------------------------------------- goal search

class _SearchPool:
    def __init__(self, rows):
        self.rows = rows
        self.sql = ""
        self.args: tuple[Any, ...] = ()

    async def fetch(self, sql, *args):
        self.sql, self.args = sql, args
        return self.rows


@pytest.mark.asyncio
async def test_goals_rank_exact_then_alias_then_fuzzy():
    pool = _SearchPool([
        {"id": "1", "canonical_name": "Make a presentation", "aliases": [], "exact": True, "alias": False,
         "procedure_count": 2},
        {"id": "2", "canonical_name": "Build a deck", "aliases": ["make a presentation"], "exact": False,
         "alias": True, "procedure_count": 1},
        {"id": "3", "canonical_name": "Presentation for a board", "aliases": [], "exact": False, "alias": False,
         "procedure_count": 4},
    ])
    out = await domain_search._search_goals(pool, "Make a presentation", limit=5)
    assert [g["score"] for g in out] == [1.0, 0.9, 0.5]
    assert out[0]["procedure_count"] == 2


@pytest.mark.asyncio
async def test_a_polysemous_alias_returns_candidates_and_expands_nothing():
    # Two goals carry the same alias; the search returns both rather than choosing one.
    pool = _SearchPool([
        {"id": "1", "canonical_name": "Fix a parser bug", "aliases": ["fix it"], "exact": False, "alias": True,
         "procedure_count": 0},
        {"id": "2", "canonical_name": "Fix a leak", "aliases": ["fix it"], "exact": False, "alias": True,
         "procedure_count": 0},
    ])
    out = await domain_search._search_goals(pool, "fix it", limit=5)
    assert len(out) == 2
    assert all(g["score"] == 0.9 for g in out)


def test_goal_is_searchable_but_not_in_the_default_group_set():
    assert "goal" in domain_search.VALID_OBJECT_TYPES
    assert "goal" not in domain_search.DEFAULT_OBJECT_TYPES
    assert domain_search._resolve_object_types(["goal"]) == ["goal"]
    assert domain_search._resolve_object_types(None) == list(domain_search.DEFAULT_OBJECT_TYPES)


@pytest.mark.asyncio
async def test_an_empty_query_is_not_a_goal_search():
    assert await domain_search._search_goals(_SearchPool([]), "   ", limit=5) == []


# ---------------------------------------------------------------- goal resolution

class _GoalPool:
    """Answers the three lookups `resolve_or_create_goal` makes, in order."""

    def __init__(self, *, exact=None, aliases=(), follow=None):
        self.exact = exact
        self.aliases = list(aliases)
        self.follow = follow or {}

    async def fetchrow(self, sql, *args):
        if "normalize_goal_name(canonical_name)" in sql:
            return self.exact
        if "FROM goals WHERE id" in sql:
            gid = args[0]
            if gid in self.follow:
                return {"id": gid, "canonical_name": "n", "aliases": [], "merged_into": self.follow[gid],
                        "body_md": None, "visibility": "public", "status": "candidate", "scope_type": "global"}
            return None
        return None

    async def fetch(self, sql, *args):
        if "unnest" in sql and "aliases" in sql:
            return [{"id": a} for a in self.aliases]
        return []


@pytest.mark.asyncio
async def test_an_exact_name_resolves_to_that_goal():
    pool = _GoalPool(exact={"id": "g1"}, follow={})
    pool.follow = {}
    # The survivor row is fetched by _follow_merge; give it one.
    async def fetchrow(sql, *args):
        if "normalize_goal_name(canonical_name)" in sql:
            return {"id": "g1"}
        return {"id": "g1", "canonical_name": "Make a presentation", "aliases": [], "merged_into": None,
                "body_md": None, "visibility": "public", "status": "candidate", "scope_type": "global"}
    pool.fetchrow = fetchrow
    out = await goals.resolve_or_create_goal(pool, canonical_name="Make a presentation", owner_id="user:a")
    assert out["decision"] == "exact"
    assert out["goal"]["id"] == "g1"


@pytest.mark.asyncio
async def test_a_unique_alias_resolves_and_a_shared_one_returns_candidates():
    async def exact_miss(sql, *args):
        if "normalize_goal_name(canonical_name)" in sql:
            return None
        return {"id": "g2", "canonical_name": "Build a deck", "aliases": ["make a presentation"],
                "merged_into": None, "body_md": None, "visibility": "public", "status": "candidate",
                "scope_type": "global"}

    unique = _GoalPool(aliases=["g2"])
    unique.fetchrow = exact_miss
    out = await goals.resolve_or_create_goal(unique, canonical_name="make a presentation", owner_id="user:a")
    assert out["decision"] == "alias" and out["goal"]["id"] == "g2"

    shared = _GoalPool(aliases=["g2", "g3"])

    async def rows(sql, *args):
        return [{"id": "g2", "canonical_name": "Build a deck"}, {"id": "g3", "canonical_name": "Make slides"}]

    shared.fetchrow = exact_miss
    shared.fetch = rows if False else shared.fetch
    original_fetch = shared.fetch

    async def fetch(sql, *args):
        if "ANY($1::uuid[])" in sql:
            return await rows(sql, *args)
        return await original_fetch(sql, *args)
    shared.fetch = fetch
    out = await goals.resolve_or_create_goal(shared, canonical_name="make a presentation", owner_id="user:a")
    assert out["decision"] == "ambiguous"
    assert len(out["candidates"]) == 2


# ---------------------------------------------------------------- hard input cap

class _TierPool:
    def __init__(self, quote):
        self.quote = quote

    async def fetchrow(self, sql, *args):
        return self.quote


@pytest.mark.asyncio
async def test_an_input_over_the_tier_refuses_with_the_exact_body(monkeypatch):
    async def fake_quote(pool, row_id, **kwargs):
        return {"refused": "too big", "size": 60, "measure": "pages", "limit": 25,
                "tiers": [{"limit_text": "up to 25 pages"}, {"limit_text": "up to 100 pages"}]}

    monkeypatch.setattr(way_tiers, "quote", fake_quote)
    with pytest.raises(way_tiers.InputExceedsTier) as caught:
        await way_tiers.enforce(_TierPool(None), "way", task="x")
    body = caught.value.as_json()
    assert body["code"] == "InputExceedsTier"
    assert body["measured"] == 60 and body["size_limit"] == 25 and body["unit"] == "pages"
    assert body["upgrade_tier"]["limit_text"] == "up to 100 pages"


@pytest.mark.asyncio
async def test_a_way_without_tiers_is_not_capped(monkeypatch):
    async def fake_quote(pool, row_id, **kwargs):
        return None

    monkeypatch.setattr(way_tiers, "quote", fake_quote)
    assert await way_tiers.enforce(_TierPool(None), "way") is None
