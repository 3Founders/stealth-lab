"""The room list and the member list are one query each, not one per row.

Opening a room starts with `GET /v1/rooms`, which the sync loop runs every few seconds. That list used to fetch
the rooms and then ask for the latest message of each room in turn — one round trip per room the caller owns
(measured 2026-12-10: 13 rooms = 14 sequential round trips). `list_members` did the same with `owner_label`, one
per person.

These tests pin the shape, not the database: a pool that records its calls proves the loop is gone, and that the
single query is mapped to the same JSON the loop produced.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from app.services import rooms as rm

NOW = datetime(2026, 12, 10, 9, 30, tzinfo=timezone.utc)


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _room_row(**over: Any) -> dict[str, Any]:
    row = {
        "id": "00000000-0000-0000-0000-00000000000a",
        "title": "#general",
        "mode": "chat",
        "my_role": "owner",
        "display_name": None,
        "way_submission_id": None,
        "created_at": NOW,
        "next_seq": 7,
        "last_read_seq": 3,
        "unread": 2,
        "members": 4,
        "last_handle": "@anuj",
        "last_kind": "person",
        "last_preview": "the last thing said",
        "last_at": NOW,
    }
    row.update(over)
    return row


class _ListPool:
    """A pool that records every statement. `fetchrow` must never be called by `list_rooms`."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.fetches: list[str] = []
        self.fetchrows: list[str] = []

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        self.fetches.append(sql)
        return self.rows

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        self.fetchrows.append(sql)
        return None


def test_list_rooms_asks_once_no_matter_how_many_rooms():
    rows = [_room_row(id=f"00000000-0000-0000-0000-00000000000{i}") for i in range(13)]
    pool = _ListPool(rows)

    out = _run(rm.list_rooms(pool, "sub-me"))

    assert len(pool.fetches) == 1, f"one query, got {len(pool.fetches)}"
    assert pool.fetchrows == [], "the latest message must come from the same query, not one per room"
    assert "LATERAL" in pool.fetches[0]
    assert len(out) == 13


def test_list_rooms_maps_the_joined_latest_message():
    pool = _ListPool([_room_row()])

    room = _run(rm.list_rooms(pool, "sub-me"))[0]

    assert room["last"] == {"handle": "@anuj", "kind": "person",
                            "preview": "the last thing said", "at": NOW.isoformat()}
    assert room["unread"] == 2 and room["members"] == 4 and room["last_read_seq"] == 3


def test_a_room_with_no_message_has_no_last_line():
    pool = _ListPool([_room_row(last_handle=None, last_kind=None, last_preview=None, last_at=None)])

    room = _run(rm.list_rooms(pool, "sub-me"))[0]

    assert room["last"] is None


class _MemberPool:
    """`_member_room` -> fetchrow; members -> fetch; names/profiles -> fetch."""

    def __init__(self, members: int, usernames: bool = True) -> None:
        self.members = members
        self.usernames = usernames
        self.fetchrows: list[str] = []
        self.fetches: list[str] = []

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        self.fetchrows.append(sql)
        return {"id": "00000000-0000-0000-0000-00000000000a", "my_role": "owner"}

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        self.fetches.append(sql)
        if "FROM room_members" in sql:
            return [{"member_sub": f"sub-{i}", "agent_id": None, "role": "member",
                     "added_at": NOW, "agent_name": None} for i in range(self.members)]
        if "contributor_profiles" in sql:
            return [{"sub": f"sub-{i}", "username": f"person{i}"} for i in range(self.members)] \
                if self.usernames else []
        if "FROM users" in sql:
            return [{"external_subject": s, "display_name": f"Person {s}"} for s in args[0]]
        return []


def test_list_members_costs_the_same_for_one_person_as_for_six():
    one = _MemberPool(1)
    six = _MemberPool(6)

    _run(rm.list_members(one, "sub-0", "00000000-0000-0000-0000-00000000000a"))
    _run(rm.list_members(six, "sub-0", "00000000-0000-0000-0000-00000000000a"))

    assert len(one.fetchrows) == len(six.fetchrows) == 1
    assert len(one.fetches) == len(six.fetches), (
        f"member count must not add queries: {len(one.fetches)} vs {len(six.fetches)}")
    assert len(six.fetches) <= 3


def test_list_members_still_names_every_person():
    pool = _MemberPool(3)

    out = _run(rm.list_members(pool, "sub-0", "00000000-0000-0000-0000-00000000000a"))

    assert [m["username"] for m in out] == ["person0", "person1", "person2"]


def test_owner_labels_falls_back_to_display_name_in_two_queries():
    pool = _MemberPool(3, usernames=False)

    labels = _run(rm.owner_labels(pool, ["sub-0", "sub-1", "sub-2"]))

    assert labels == {f"sub-{i}": f"person-sub-{i}" for i in range(3)}
    assert len(pool.fetches) == 2, "one profiles query, one names query — never one per person"


def test_owner_labels_is_handle_safe_and_never_empty():
    class _Names:
        async def fetch(self, sql: str, *a: Any, **k: Any) -> list[Any]:
            if "FROM users" in sql:
                return [{"external_subject": "Anuj Kell", "display_name": "Anuj Kell"}]
            return []

    labels = _run(rm.owner_labels(_Names(), ["Anuj Kell", "nobody"]))

    assert labels["Anuj Kell"] == "anuj-kell"       # lowercased, spaces become dashes
    assert labels["nobody"] == "agent"              # never an empty handle


# --------------------------------------------------------------------------- the "Built by" card


def test_a_way_room_carries_its_creator():
    pool = _ListPool([_room_row(creator_sub="sub-anuj", creator_name="Anuj Kell",
                                creator_username="anuj", creator_badge="approved")])

    room = _run(rm.list_rooms(pool, "sub-me"))[0]

    assert room["creator"] == {"sub": "sub-anuj", "name": "Anuj Kell",
                               "username": "anuj", "badge": "reviewed"}


def test_an_ordinary_room_has_no_creator():
    room = _run(rm.list_rooms(_ListPool([_room_row()]), "sub-me"))[0]

    assert "creator" not in room, "a chat room was not built by anyone"


def test_an_ai_approval_says_so_and_a_rejected_way_says_nothing():
    approved = _run(rm.list_rooms(_ListPool([_room_row(creator_sub="s", creator_badge="ai_approved")]), "sub-me"))[0]
    rejected = _run(rm.list_rooms(_ListPool([_room_row(creator_sub="s", creator_badge="rejected")]), "sub-me"))[0]

    assert approved["creator"]["badge"] == "ai_reviewed"
    assert rejected["creator"]["badge"] is None, "no badge is better than a claim the row cannot support"
