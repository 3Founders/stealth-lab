"""Naming a run: `display_name` is the person's label, `title` stays the `#slug`.

A Way's room is created with a slug title (`#create-a-research-report...`) and a human `display_name`
(`room_runs.prepare`). Nothing could change that name afterwards, so a person with three runs of the
same Way could not tell them apart (slice02spec §3.8 #4).

The rules this pins:

  * **any member may name the run**, not only the owner — a reviewer or an expert working in the room
    can label it too;
  * `rooms.title` is untouched by that call (it is the unique slug, and renaming it is the owner's
    separate, older operation);
  * the value is bounded and printable, and an empty value clears it rather than storing `""`;
  * a non-member gets the same 404 as a room that does not exist.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from app.mcp_server import room_routes as rr
from app.services import rooms as rm

RID = "00000000-0000-0000-0000-00000000000a"


def _row(**over: Any) -> dict[str, Any]:
    row = {"id": RID, "title": "#general", "mode": "open", "next_seq": 3, "my_role": "owner",
           "display_name": None, "way_submission_id": None, "created_at": None}
    row.update(over)
    return row


class _Pool:
    def __init__(self, role: str | None = "member") -> None:
        self.role = role
        self.statements: list[tuple[str, tuple[Any, ...]]] = []

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        self.statements.append((sql, args))
        if "JOIN room_members" in sql:                      # _member_room
            return None if self.role is None else _row(my_role=self.role)
        if sql.startswith("UPDATE rooms SET display_name"):
            return _row(display_name=args[1])
        if sql.startswith("UPDATE rooms SET title"):
            return _row(title=args[1])
        raise AssertionError(f"unexpected fetchrow: {sql[:70]}")


# --------------------------------------------------------------------------- validation


def test_a_name_is_trimmed_and_whitespace_collapsed():
    assert rm.normalize_display_name("  Biotech   Series A\nCheck — Q3 ") == "Biotech Series A Check — Q3"


def test_an_empty_name_clears_it_rather_than_storing_blank():
    assert rm.normalize_display_name("   ") is None
    assert rm.normalize_display_name("") is None
    assert rm.normalize_display_name(None) is None


def test_a_name_is_bounded():
    with pytest.raises(rm.RoomError) as too_long:
        rm.normalize_display_name("x" * (rm.DISPLAY_NAME_MAX + 1))
    assert too_long.value.status == 400
    assert str(rm.DISPLAY_NAME_MAX) in str(too_long.value)


def test_a_non_string_is_refused_not_coerced():
    with pytest.raises(rm.RoomError) as bad:
        rm.normalize_display_name({"name": "x"})
    assert bad.value.status == 400


def test_control_characters_are_removed():
    assert rm.normalize_display_name("Run\x00\x07 two") == "Run two"


# --------------------------------------------------------------------------- the write


def test_a_member_can_name_the_run_and_the_slug_is_not_touched():
    pool = _Pool(role="member")

    out = asyncio.run(rm.set_display_name(pool, "sub-reviewer", RID, "Biotech Series A Check — Q3"))

    updates = [sql for sql, _ in pool.statements if sql.startswith("UPDATE")]
    assert len(updates) == 1
    assert "SET display_name" in updates[0]
    assert "title" not in updates[0].lower().replace("display_name", ""), "the #slug is not part of this write"
    assert out["display_name"] == "Biotech Series A Check — Q3"
    assert out["title"] == "#general"


def test_a_non_member_cannot_name_it():
    pool = _Pool(role=None)

    with pytest.raises(rm.RoomError) as denied:
        asyncio.run(rm.set_display_name(pool, "sub-stranger", RID, "mine now"))

    assert denied.value.status == 404
    assert not [sql for sql, _ in pool.statements if sql.startswith("UPDATE")]


def test_an_invalid_name_is_refused_before_any_write():
    pool = _Pool()

    with pytest.raises(rm.RoomError):
        asyncio.run(rm.set_display_name(pool, "sub-member", RID, "x" * (rm.DISPLAY_NAME_MAX + 1)))

    assert not [sql for sql, _ in pool.statements if sql.startswith("UPDATE")]


# --------------------------------------------------------------------------- the route


class _FakeServer:
    def __init__(self) -> None:
        self.routes: list[Route] = []

    def custom_route(self, path: str, methods: list[str], include_in_schema: bool = False):
        def deco(fn: Any) -> Any:
            self.routes.append(Route(path, fn, methods=methods))
            return fn
        return deco


class _Gate:
    async def subject(self, request: Any) -> tuple[str | None, Any]:
        sub = request.headers.get("x-test-sub")
        return (sub, None) if sub else (None, ("sign in first", 401))


def _client(pool: _Pool) -> TestClient:
    srv = _FakeServer()
    rr.register(srv, _Gate(), lambda: pool)
    return TestClient(Starlette(routes=srv.routes))


def test_patch_accepts_display_name_from_a_member():
    pool = _Pool(role="member")
    c = _client(pool)

    res = c.patch(f"/v1/rooms/{RID}", json={"display_name": "Q3 check"}, headers={"x-test-sub": "sub-reviewer"})

    assert res.status_code == 200
    assert res.json()["display_name"] == "Q3 check"


def test_patch_still_renames_the_title_for_the_owner_only():
    member = _client(_Pool(role="member"))
    assert member.patch(f"/v1/rooms/{RID}", json={"title": "#new"}, headers={"x-test-sub": "sub-member"}).status_code == 403

    owner = _client(_Pool(role="owner"))
    assert owner.patch(f"/v1/rooms/{RID}", json={"title": "#new"}, headers={"x-test-sub": "sub-owner"}).status_code == 200


def test_patch_refuses_a_non_member_before_reading_the_body():
    c = _client(_Pool(role=None))
    res = c.patch(f"/v1/rooms/{RID}", json={"display_name": "x"}, headers={"x-test-sub": "sub-stranger"})
    assert res.status_code == 404
