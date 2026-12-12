"""Offline tests for recursive nested child/grandchild human steps and callbacks in room_canvas."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import room_canvas as rc


class _FakePool:
    def __init__(self, runs: dict[str, dict]):
        self.runs = runs

    async def fetch(self, query: str, *args):
        if "FROM way_runs" in query and "WHERE parent_room_key IN" in query:
            parents = set(args)
            return [r for r in self.runs.values() if r.get("parent_room_key") in parents]
        return []

    async def fetchrow(self, query: str, *args):
        if "SELECT parent_room_key FROM way_runs" in query:
            row = self.runs.get(args[0])
            return {"parent_room_key": row.get("parent_room_key")} if row else None
        return None


@pytest.mark.asyncio
async def test_fetch_descendant_children_recurses_to_grandchildren():
    pool = _FakePool({
        "child-1": {
            "run_id": "child-1",
            "room_key": "run-child-1",
            "status": "waiting_child",
            "parent_room_key": "run-root-1",
            "coord": "2",
        },
        "grand-1": {
            "run_id": "grand-1",
            "room_key": "run-grand-1",
            "status": "suspended",
            "parent_room_key": "run-child-1",
            "coord": "1",
        },
    })
    items = await rc._fetch_descendant_children(pool, "run-root-1")
    assert [i["run_id"] for i in items] == ["child-1", "grand-1"]
    assert items[0]["depth"] == 1
    assert items[0]["lineage"] == ["Step 2"]
    assert items[1]["depth"] == 2
    assert items[1]["lineage"] == ["Step 2", "Step 1"]


@pytest.mark.asyncio
async def test_is_descendant_run_allows_grandchild_and_blocks_foreign():
    pool = _FakePool({
        "child-1": {"parent_room_key": "run-root-1"},
        "grand-1": {"parent_room_key": "run-child-1"},
        "other-9": {"parent_room_key": "run-other-root"},
    })
    assert await rc._is_descendant_run(pool, "run-root-1", "child-1") is True
    assert await rc._is_descendant_run(pool, "run-root-1", "grand-1") is True
    assert await rc._is_descendant_run(pool, "run-root-1", "other-9") is False


@pytest.mark.asyncio
async def test_fetch_room_children_snapshot_enriches_nested_human_step():
    pool = _FakePool({
        "child-1": {
            "run_id": "child-1",
            "room_key": "run-child-1",
            "status": "suspended",
            "parent_room_key": "run-root-1",
            "coord": "2",
        },
    })
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "title": "Sub Approval Way",
        "steps": [
            {
                "coord": "1",
                "label": "Approve budget",
                "status": "SUSPENDED",
                "kind": "human",
                "is_human": True,
                "description": "Confirm budget cap before proceeding.",
                "callback_id": "cb-human-12345678",
            },
            {
                "coord": "2",
                "label": "Draft memo",
                "status": "PENDING",
                "kind": "model",
                "is_human": False,
            },
        ],
    }

    with patch.object(rc, "_room_for_caller", AsyncMock(return_value={"id": "room-1", "way_run_id": "run-root-1"})), \
         patch.object(rc, "_kernel_call", AsyncMock(return_value=fake_resp)):
        snap = await rc.fetch_room_children_snapshot(pool, "room-1", "user-1")

    assert len(snap["children"]) == 1
    steps = snap["children"][0]["steps"]
    assert steps[0]["is_human"] is True
    assert steps[0]["kind"] == "human"
    assert steps[0]["callback_id"] == "cb-human-12345678"
    assert steps[0]["description"] == "Confirm budget cap before proceeding."
    assert steps[1]["is_human"] is False
