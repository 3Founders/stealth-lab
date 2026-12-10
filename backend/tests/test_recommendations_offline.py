"""Discovery cards (docs/blinkit/slice09spec.md): the rules that keep a suggestion honest."""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.api import recommendations as rec_api
from app.services import ads as ads_service
from app.services import recommendations as recs


class _Pool:
    """Answers `fetch` with a canned list and records every statement it saw."""

    def __init__(self, rows=None, *, delay: float = 0.0):
        self.rows = rows or []
        self.delay = delay
        self.sql: list[str] = []

    async def fetch(self, sql, *args):
        self.sql.append(sql)
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.rows

    async def fetchrow(self, sql, *args):
        self.sql.append(sql)
        return None

    async def execute(self, sql, *args):
        self.sql.append(sql)
        return "OK"


def _way(pid, creator, *, shown=0, started=0, verified=True):
    return {"id": pid, "name": f"Way {pid}", "display_name": None, "goal": "g",
            "creator_user_id": creator, "verification_state": "verified" if verified else "candidate",
            "verified": verified, "shown": shown, "started": started}


# ---------------------------------------------------------------- ranking rules

def test_at_most_one_card_per_creator():
    rows = [_way("1", "user:a", shown=100, started=50), _way("2", "user:a", shown=90, started=45),
            _way("3", "user:b", shown=10, started=5)]
    picked = recs.rank(rows, limit=6, exploration=0)
    creators = [p["creator_user_id"] for p in picked]
    assert creators.count("user:a") == 1
    assert len(picked) == 2


def test_quality_per_impression_beats_lifetime_popularity():
    # 2/1000 is worse than 5/20 even though the first has far more runs.
    rows = [_way("popular", "user:a", shown=1000, started=2),
            _way("good", "user:b", shown=20, started=5)]
    picked = recs.rank(rows, limit=2, exploration=0)
    assert picked[0]["id"] == "good"


def test_one_exploration_slot_goes_to_a_cold_start_verified_way():
    rows = [_way("big", "user:a", shown=500, started=100, verified=False),
            _way("cold", "user:b", shown=1, started=0, verified=True)]
    picked = recs.rank(rows, limit=3, exploration=1)
    flags = {p["id"]: p["exploration_slot"] for p in picked}
    assert flags["cold"] is True
    assert flags["big"] is False
    assert [p["position"] for p in picked] == list(range(len(picked)))


def test_an_unverified_way_is_never_the_exploration_pick():
    picked = recs.rank([_way("x", "user:a", verified=False)], limit=3, exploration=1)
    assert all(p["exploration_slot"] is False for p in picked)


# ---------------------------------------------------------------- no private data

@pytest.mark.asyncio
async def test_the_query_never_touches_private_signals(monkeypatch):
    async def chips(pool, subs):
        return {}

    monkeypatch.setattr(recs, "creator_chips", chips)
    pool = _Pool([_way("1", "user:a")])
    await recs.for_room(pool, room={"way_run_id": "run-1", "room_type": "chat"}, viewer_sub="user:me",
                        ads_enabled=False)
    sql = " ".join(pool.sql).lower()
    for forbidden in ("room_blobs", "messages", "fields", "chat_messages"):
        assert forbidden not in sql, f"{forbidden} is private and must never rank a card"


# ---------------------------------------------------------------- sponsored gating

@pytest.mark.asyncio
async def test_a_paid_room_shows_no_sponsored_card(monkeypatch):
    monkeypatch.setattr(ads_service, "ads_enabled", lambda: True)

    async def card(pool, **kwargs):
        return {"id": "ad-1"}

    monkeypatch.setattr(ads_service, "served_card", card)
    out = await recs.for_room(_Pool([_way("1", "a")]), room={"purchase_id": "p1", "room_type": "chat"},
                              viewer_sub="me", ads_enabled=True)
    assert out["sponsored"] is None


@pytest.mark.asyncio
async def test_ads_off_means_no_card_even_in_a_free_room(monkeypatch):
    monkeypatch.setattr(ads_service, "ads_enabled", lambda: False)
    out = await recs.for_room(_Pool([_way("1", "a")]), room={"room_type": "chat"}, viewer_sub="me",
                              ads_enabled=False)
    assert out["sponsored"] is None


@pytest.mark.asyncio
async def test_a_free_room_may_show_one_sponsored_card(monkeypatch):
    monkeypatch.setattr(ads_service, "ads_enabled", lambda: True)

    async def card(pool, **kwargs):
        return {"id": "ad-1"}

    monkeypatch.setattr(ads_service, "served_card", card)
    out = await recs.for_room(_Pool([]), room={"room_type": "chat"}, viewer_sub="me", ads_enabled=True)
    assert out["sponsored"] == {"id": "ad-1"}


# ---------------------------------------------------------------- the 500 ms budget

@pytest.mark.asyncio
async def test_a_slow_recommendation_set_degrades_to_empty(monkeypatch):
    from app.api import room_canvas

    async def room(*args, **kwargs):
        return {"id": "r1", "room_type": "chat"}

    async def slow(*args, **kwargs):
        await asyncio.sleep(2)

    monkeypatch.setattr(room_canvas, "_room_for_caller", room)
    monkeypatch.setattr(rec_api.recs, "for_room", slow)
    started = asyncio.get_event_loop().time()
    out = await rec_api.room_recommendations(
        "r1", request=None, pool=_Pool(), principal=type("P", (), {"subject": "me", "tenant_id": None,
                                                                   "ad_free": False})(), limit=6)
    assert out == {"items": [], "sponsored": None}
    assert asyncio.get_event_loop().time() - started < 1.5, "the budget is real, not advisory"


# ---------------------------------------------------------------- events

@pytest.mark.asyncio
async def test_a_shown_event_is_recorded_with_its_slot():
    pool = _Pool()
    await recs.record_event(pool, event_kind="shown", viewer_sub="me", recommended_id="w1",
                            position=3, exploration_slot=True)
    assert "way_recommendation_events" in pool.sql[0]
