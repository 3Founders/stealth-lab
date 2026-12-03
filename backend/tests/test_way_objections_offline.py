"""Objections (app/services/way_objections.py): filing, the automatic re-check and hide rules, the review queue."""
from __future__ import annotations

import asyncio
import io
from typing import Any

import pytest
from PIL import Image

from app.services import way_objections as o
from app.services import way_thumbnails as t


class FakePool:
    def __init__(self, *, open_reporters: int = 1, per_day: int = 0, thumb: dict | None = None,
                 inserted: bool = True, hidden: bool = False):
        self.open_reporters, self.per_day, self.inserted, self.hidden = open_reporters, per_day, inserted, hidden
        self.thumb = thumb if thumb is not None else {"id": "th1", "source": "generated", "sha256": "a" * 64,
                                                     "stored_in": "db", "art": None}
        self.inserts: list[tuple] = []
        self.writes: list[tuple[str, tuple]] = []

    async def fetchrow(self, sql: str, *args: Any):
        if "FROM goal_submissions WHERE id = $1::uuid" in sql and "hidden_at" in sql:
            return {"id": args[0], "goal_name": "A Way", "description": "Does a thing.", "status": "ai_approved",
                    "owner_id": "author", "hidden_at": "2026-12-03" if self.hidden else None}
        if "FROM way_thumbnails" in sql and "status = 'ready'" in sql:
            return self.thumb
        if "FROM way_objections WHERE id = $1::uuid" in sql:
            return {"id": args[0], "sid": "s1", "target": "thumbnail", "tid": "th1"}
        return None

    async def fetch(self, sql: str, *args: Any):
        if "FROM goal_submission_steps" in sql:
            return [{"step_order": 1, "kind": "automated", "title": "Do it", "description": None, "prompt": "Do it well"}]
        if "UPDATE way_objections" in sql:
            self.writes.append((sql, args))
            return [{"id": "o1"}, {"id": "o2"}]
        return []

    async def fetchval(self, sql: str, *args: Any):
        if "INSERT INTO way_objections" in sql:
            self.inserts.append(args)
            return "obj1" if self.inserted else None
        if "count(*) FROM way_objections WHERE reporter" in sql:
            return self.per_day
        if "count(DISTINCT reporter)" in sql:
            return self.open_reporters
        if "SELECT webp FROM way_thumbnails WHERE sha256" in sql:
            return b"WEBPBYTES"
        return None

    async def execute(self, sql: str, *args: Any):
        self.writes.append((sql, args))
        return "OK"

    def wrote(self, fragment: str) -> bool:
        return any(fragment in sql for sql, _ in self.writes)


async def _quiet(_pool, _info):
    return True


def _img_screen(decision: str):
    async def fn(_data):
        return t.Screen(decision, "fake", ["sexual"] if decision != "clear" else [])
    return fn


def _text_screen(allowed: bool):
    class V:
        def as_dict(self):
            return {"allowed": allowed, "categories": [] if allowed else ["nsfw"], "reason": "x"}

    async def fn(_sub):
        return V()
    return fn


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (2400, 1350), (30, 90, 160)).save(buf, "PNG")
    return buf.getvalue()


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------------------------------------------ validation

def test_the_standard_categories_are_offered():
    keys = [c["key"] for c in o.categories()]
    for k in ("sexual", "child_safety", "violence", "hate", "harassment", "self_harm", "illegal", "malicious",
              "scam", "misleading", "ip", "privacy", "other"):
        assert k in keys


@pytest.mark.parametrize("kw,msg", [
    ({"target": "page", "category": "sexual"}, "Way or to its thumbnail"),
    ({"target": "way", "category": "rude"}, "from the list"),
    ({"target": "way", "category": "other", "description": "bad"}, "a sentence"),
])
def test_bad_objections_are_refused_plainly(kw, msg):
    with pytest.raises(o.ObjectionError, match=msg):
        run(o.file(FakePool(), "u1", "s1", notify=_quiet, **kw))


def test_signed_out_and_rate_limited_are_refused():
    with pytest.raises(o.ObjectionError, match="sign in"):
        run(o.file(FakePool(), "", "s1", target="way", category="scam", notify=_quiet))
    with pytest.raises(o.ObjectionError, match="many objections"):
        run(o.file(FakePool(per_day=o.PER_DAY), "u1", "s1", target="way", category="scam", notify=_quiet))


def test_a_repeat_objection_changes_nothing():
    out = run(o.file(FakePool(inserted=False), "u1", "s1", target="way", category="scam", notify=_quiet))
    assert out["id"] is None and "already" in out["note"]


# -------------------------------------------------------------------------------------------------- the thumbnail

def test_a_serious_thumbnail_objection_the_screen_agrees_with_hides_it_at_once():
    pool = FakePool()
    out = run(o.file(pool, "u1", "s1", target="thumbnail", category="sexual", image_screen=_img_screen("reject"),
                     notify=_quiet))
    assert out["hidden"] and out["status"] == "upheld"
    assert pool.wrote("UPDATE way_thumbnails SET status = 'held'")


def test_one_objection_the_screen_disagrees_with_waits_for_review():
    pool = FakePool(open_reporters=1)
    out = run(o.file(pool, "u1", "s1", target="thumbnail", category="sexual", image_screen=_img_screen("clear"),
                     notify=_quiet))
    assert not out["hidden"] and out["status"] == "open"
    assert not pool.wrote("UPDATE way_thumbnails SET status = 'held'")


def test_enough_people_hide_a_thumbnail_pending_review():
    pool = FakePool(open_reporters=o.HIDE_THUMBNAIL_AFTER)
    out = run(o.file(pool, "u2", "s1", target="thumbnail", category="ip", notify=_quiet))
    assert out["hidden"] and out["status"] == "open"


def test_child_safety_hides_at_once_whatever_the_screen_says():
    pool = FakePool(open_reporters=1)
    out = run(o.file(pool, "u1", "s1", target="thumbnail", category="child_safety",
                     image_screen=_img_screen("clear"), notify=_quiet))
    assert out["hidden"]


def test_no_thumbnail_nothing_to_object_to():
    pool = FakePool()
    pool.thumb = None

    async def none(*_a, **_k):
        return None
    import app.services.way_thumbnails as wt
    orig = wt.active
    wt.active = none
    try:
        with pytest.raises(o.ObjectionError, match="no thumbnail"):
            run(o.file(pool, "u1", "s1", target="thumbnail", category="sexual", notify=_quiet))
    finally:
        wt.active = orig


# ------------------------------------------------------------------------------------------------------ the Way

def test_a_serious_way_objection_the_content_screen_agrees_with_hides_the_way():
    pool = FakePool()
    out = run(o.file(pool, "u1", "s1", target="way", category="malicious", text_screen=_text_screen(False),
                     notify=_quiet))
    assert out["hidden"] and out["status"] == "upheld"
    assert pool.wrote("UPDATE goal_submissions SET hidden_at = now()")


def test_a_way_is_hidden_only_after_enough_people():
    pool = FakePool(open_reporters=o.HIDE_WAY_AFTER - 1)
    assert not run(o.file(pool, "u1", "s1", target="way", category="misleading", notify=_quiet))["hidden"]
    pool = FakePool(open_reporters=o.HIDE_WAY_AFTER)
    assert run(o.file(pool, "u1", "s1", target="way", category="misleading", notify=_quiet))["hidden"]


# ----------------------------------------------------------------------------------------------- the screenshot

def test_a_screenshot_is_reencoded_kept_private_and_not_cropped(monkeypatch):
    monkeypatch.delenv("OBJECTION_STORAGE", raising=False)
    from app.services import object_storage
    monkeypatch.setattr(object_storage, "get_store", lambda: None)
    pool = FakePool()
    run(o.file(pool, "u1", "s1", target="way", category="scam", description="asks for card numbers",
               screenshot=_png(), notify=_quiet))
    args = pool.inserts[-1]
    webp, locator, sha = args[6], args[7], args[8]
    assert locator is None and sha and webp[:4] == b"RIFF"
    img = Image.open(io.BytesIO(webp))
    assert img.size == (1920, 1080)                     # resized to 1920 wide, the 16:9 shape kept, nothing cut


def test_a_screenshot_that_is_not_an_image_is_refused():
    with pytest.raises(o.ObjectionError, match="PNG, JPEG or WebP"):
        run(o.file(FakePool(), "u1", "s1", target="way", category="scam", screenshot=b"<html>", notify=_quiet))


# ---------------------------------------------------------------------------------------------- the team's side

def test_the_team_is_told_and_a_failed_email_never_loses_the_objection():
    seen = []

    async def note(_pool, info):
        seen.append(info)
        raise RuntimeError("mail down")
    out = run(o.file(FakePool(), "u1", "s1", target="way", category="scam", description="x", notify=note))
    assert out["id"] == "obj1" and seen[0]["category"] == "scam" and seen[0]["target"] == "way"


def test_moderators_are_only_who_is_named(monkeypatch):
    monkeypatch.delenv("KELL_MODERATORS", raising=False)
    assert not run(o.is_moderator(FakePool(), "u1"))
    monkeypatch.setenv("KELL_MODERATORS", "u1, someone@example.com")
    assert run(o.is_moderator(FakePool(), "u1"))
    assert not run(o.is_moderator(FakePool(), "u2"))


def test_upholding_a_thumbnail_objection_removes_it_and_dismissing_restores_it():
    pool = FakePool()
    out = run(o.decide(pool, "obj1", uphold=True, actor="mod", note="explicit"))
    assert out == {"id": "obj1", "status": "upheld", "decided": 2}
    assert pool.wrote("UPDATE way_thumbnails SET status = 'rejected'")
    pool = FakePool()
    run(o.decide(pool, "obj1", uphold=False, actor="mod"))
    assert pool.wrote("UPDATE way_thumbnails SET status = 'ready'")
