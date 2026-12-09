"""Thumbnail suggestions are the creator's to accept, not anyone's to edit (way_thumbnail_suggestions.py)."""
from __future__ import annotations

import asyncio

import pytest

from app.services import way_thumbnail_suggestions as suggestions
from app.services import way_thumbnails as thumbs


WAY = {"id": "sub-1", "goal_name": "A Way", "owner_id": "owner-1", "status": "approved", "hidden_at": None}


class FakePool:
    def __init__(self, *, way=None, suggestion=None, recent=0, insert_id="s-1"):
        self.way = way
        self.suggestion = suggestion
        self.recent = recent
        self.insert_id = insert_id
        self.fetched: list[tuple[str, tuple]] = []
        self.fetchedvals: list[tuple[str, tuple]] = []
        self.executed: list[tuple[str, tuple]] = []

    async def fetchrow(self, sql, *args):
        self.fetched.append((sql, args))
        if "FROM goal_submissions" in sql:
            return self.way
        if "FROM way_thumbnail_suggestions s" in sql:
            return self.suggestion
        return None

    async def fetchval(self, sql, *args):
        self.fetchedvals.append((sql, args))
        if "count(*)" in sql:
            return self.recent
        if "INSERT INTO way_thumbnail_suggestions" in sql:
            return self.insert_id
        return None

    async def fetch(self, sql, *args):
        return []

    async def execute(self, sql, *args):
        self.executed.append((sql, args))


def _screen(decision="clear"):
    async def screen(_webp):
        return thumbs.Screen(decision, "test")
    return screen


def test_a_creator_cannot_suggest_a_thumbnail_to_themselves():
    pool = FakePool(way=WAY)
    with pytest.raises(suggestions.ThumbnailSuggestionError):
        asyncio.run(suggestions.add(
            pool, submission_id="sub-1", author_user_id="owner-1", data=b"x", send=lambda *a: None))


def test_only_the_owner_can_list_suggestions():
    pool = FakePool(way=WAY)
    with pytest.raises(LookupError):
        asyncio.run(suggestions.for_creator(pool, submission_id="sub-1", owner_id="someone-else"))


def test_only_the_owner_can_decide_a_suggestion():
    pool = FakePool(suggestion={
        "id": "s-1", "submission_id": "sub-1", "webp": b"x", "sha256": "a" * 64,
        "phash": 1, "status": "pending", "moderation": None, "owner_id": "owner-1",
    })
    with pytest.raises(LookupError):
        asyncio.run(suggestions.decide(pool, suggestion_id="s-1", owner_id="someone-else", accept=True))


def test_a_screened_suggestion_is_stored_pending(monkeypatch):
    pool = FakePool(way=WAY)
    monkeypatch.setattr(thumbs, "normalise", lambda data, strict=True: (b"webp", 123))
    monkeypatch.setattr(thumbs, "screen_image", _screen("clear"))

    async def send(_pool, _way, _text):
        return False

    out = asyncio.run(suggestions.add(
        pool, submission_id="sub-1", author_user_id="buyer-1", data=b"x", note="a better picture", send=send))

    assert out["status"] == "pending"
    assert any("INSERT INTO way_thumbnail_suggestions" in sql for sql, _ in pool.fetchedvals)


def test_accepting_copies_the_picture_into_the_ways_thumbnails(monkeypatch):
    pool = FakePool(suggestion={
        "id": "s-1", "submission_id": "sub-1", "webp": b"x", "sha256": "a" * 64,
        "phash": 1, "status": "pending", "moderation": None, "owner_id": "owner-1",
    })
    calls: list[str] = []

    async def record(_pool, submission_id, owner_id, status, **kw):
        calls.append(f"record:{submission_id}:{owner_id}:{status}:{kw.get('where')}")
        return "thumb-1"

    async def view(_pool, submission_id, owner=False):
        calls.append(f"view:{submission_id}:{owner}")
        return {"thumb_url": "/v1/ways/thumbnails/" + "a" * 64 + ".webp", "thumbnail": {"source": "custom"}}

    monkeypatch.setattr(thumbs, "_record_custom", record)
    monkeypatch.setattr(thumbs, "view", view)

    out = asyncio.run(suggestions.decide(pool, suggestion_id="s-1", owner_id="owner-1", accept=True))

    assert out["status"] == "accepted"
    assert out["thumb_url"].startswith("/v1/ways/thumbnails/")
    assert calls[0] == "record:sub-1:owner-1:ready:db"
    assert any("status = 'accepted'" in sql for sql, _ in pool.executed)
