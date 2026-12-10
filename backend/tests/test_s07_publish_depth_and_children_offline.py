"""S07 backend: publish-time depth/cycle refusal, child rooms and refutations, and the 258 shapes.

A run that fails at depth 6 has already spent money, so the static check at publish is the one that
matters (docs/blinkit/slice07spec.md 4). The tree the page draws comes from the product's own
`way_runs` and `step_refutations`, so it does not depend on the kernel being awake.
"""
from __future__ import annotations

import pathlib

import pytest

from app.services import publication


class _GraphPool:
    """A tiny published graph: strings of `procedure:<id>` links."""

    def __init__(self, bodies: dict[str, str]):
        self.bodies = bodies

    async def fetchrow(self, sql, *args):
        name = str(args[0])
        if name in self.bodies:
            return {"id": name, "body_md": self.bodies[name]}
        return None

    async def fetch(self, sql, *args):
        return []

    async def fetchval(self, sql, *args):
        return None

    async def execute(self, sql, *args):
        return "OK"


def _doc(*links: str) -> str:
    body = "# T\n## Steps\n1. [Call it][procedure][procedure:%s]\n" % (links[0] if links else "x")
    for link in links[1:]:
        body += f"2. [Again][procedure][procedure:{link}]\n"
    return body


@pytest.mark.asyncio
async def test_a_direct_cycle_is_refused_at_publish():
    pool = _GraphPool({"a": _doc("b"), "b": _doc("a")})
    problems = await publication.static_graph_problems(pool, _doc("a"), max_depth=5, row_id="a")
    assert problems and problems[0][2] == "CYCLE"


@pytest.mark.asyncio
async def test_an_over_deep_chain_is_refused_at_publish():
    bodies = {f"n{i}": _doc(f"n{i + 1}") for i in range(1, 8)}
    pool = _GraphPool(bodies)
    problems = await publication.static_graph_problems(pool, _doc("n1"), max_depth=3)
    assert problems and problems[0][2] == "TOO_DEEP"


@pytest.mark.asyncio
async def test_a_short_chain_with_an_unknown_link_is_allowed():
    pool = _GraphPool({"b": _doc("c")})
    assert await publication.static_graph_problems(pool, _doc("b"), max_depth=5) == []


@pytest.mark.asyncio
async def test_publish_refuses_before_writing_a_row():
    class _P(_GraphPool):
        def __init__(self):
            super().__init__({"a": _doc("b"), "b": _doc("a")})
            self.inserted = False

        async def fetchrow(self, sql, *args):
            if "INSERT INTO procedures" in sql:
                self.inserted = True
                return {"id": "row-1", "procedure_id": "p1", "version": 1}
            return await super().fetchrow(sql, *args)

    pool = _P()
    with pytest.raises(publication.DocumentRefused) as caught:
        await publication.publish_document(pool, body_md=_doc("a"), owner_id="user:a", source_row_id="a")
    assert caught.value.code == "CYCLE"
    assert pool.inserted is False


def test_the_258_migration_has_the_child_key_and_the_widened_status():
    sql = pathlib.Path("db/258_child_rooms_and_refutations.sql").read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS parent_coord" in sql
    assert "uq_way_run_child" in sql and "parent_room_key, parent_coord" in sql
    assert "waiting_child" in sql
    assert "CREATE TABLE IF NOT EXISTS step_refutations" in sql
    assert "CREATE TABLE IF NOT EXISTS problem_bank" in sql
    assert "CREATE TABLE IF NOT EXISTS procedure_rollouts" in sql
    assert "shadow_replay" in sql and "micro_canary" in sql


class _ChildrenPool:
    def __init__(self):
        self.sql: list[str] = []

    async def fetch(self, sql, *args):
        self.sql.append(sql)
        if "FROM way_runs" in sql:
            return [{"run_id": "child-1", "room_key": "run-child-1", "status": "done",
                     "coord": "2.1", "started_at": None, "updated_at": None, "last_error": None}]
        if "FROM step_refutations" in sql:
            return [{"id": 1, "run_id": "child-1", "coord": "2.1", "code": "ASSERT_FAILED",
                     "outcome": "failed", "violated": "$.rows > 0", "read_set": ["rows"],
                     "values": {"rows": 0}, "minimal": True, "module_digest": None,
                     "detail": "", "at": None}]
        return []


@pytest.mark.asyncio
async def test_children_and_refutations_come_from_the_product_tables(monkeypatch):
    from app.api import room_canvas

    async def room(pool, room_id, subject):
        return {"id": "r1", "way_run_id": "run-parent-1"}

    monkeypatch.setattr(room_canvas, "_room_for_caller", room)
    pool = _ChildrenPool()

    class _Req:
        app = type("A", (), {"state": type("S", (), {"pool": pool})()})()

    out = await room_canvas.room_children("r1", _Req(), type("P", (), {"subject": "u"})())
    assert out["children"][0]["run_id"] == "child-1"
    assert out["refutations"][0]["code"] == "ASSERT_FAILED"
    assert any("parent_room_key IN" in sql for sql in pool.sql)
    assert any("step_refutations" in sql for sql in pool.sql)


def test_the_259_migration_adds_the_columns_and_the_view():
    sql = pathlib.Path("db/259_metrics_views_and_alerts.sql").read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS input_tokens" in sql
    assert "ADD COLUMN IF NOT EXISTS cached_tokens" in sql
    assert "CREATE OR REPLACE VIEW v_way_unit_economics" in sql
    assert "sr.run_id = wr.id::text" in sql
