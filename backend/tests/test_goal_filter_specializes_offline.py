"""S10 §3.4: goal_id catalogue filtering over SPECIALIZES, and the explicit `specializes` edge on submit."""
from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest

from app.submissions import intake, public_catalog, store

GOAL = str(uuid.uuid4())


@pytest.mark.asyncio
async def test_goal_id_filters_both_queries_with_a_bounded_cycle_safe_tree():
    pool = AsyncMock()
    pool.fetch.return_value = []
    await public_catalog.list_public(pool, q="refund", goal_id=GOAL.upper(), limit=12, offset=0)
    assert pool.fetch.await_count == 2
    for call in pool.fetch.await_args_list:
        sql, *args = call.args
        assert args == ["refund", 12, 0, GOAL]                       # canonical uuid text as $4, q still $1
        assert "WITH RECURSIVE down" in sql and "'SPECIALIZES'" in sql
        assert "down.depth < 5" in sql                               # bounded
        assert "UNION\n" in sql and "UNION ALL" not in sql          # set-union: a cycle cannot grow the set
        assert "achieves_goal_id IN" in sql
        assert "$1 = ''" in sql                                      # q stays composable
    assert "g.goal_id IN" in pool.fetch.await_args_list[0].args[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["", "nope", "123", None])
async def test_invalid_or_empty_goal_id_is_ignored(bad):
    pool = AsyncMock()
    pool.fetch.return_value = []
    await public_catalog.list_public(pool, goal_id=bad)
    for call in pool.fetch.await_args_list:
        assert len(call.args) == 4 and "RECURSIVE" not in call.args[0]


@pytest.mark.asyncio
async def test_goal_filter_returns_target_and_child_but_not_unrelated():
    """A tiny in-memory evaluation of the tree the CTE describes, fed through list_public."""
    parent, child, other, loop = (str(uuid.uuid4()) for _ in range(4))
    edges = [(child, parent), (parent, child)]            # includes a cycle
    ways = {"w-parent": parent, "w-child": child, "w-other": other}

    def tree(root):
        seen, frontier, depth = {root}, {root}, 0
        while frontier and depth < 5:
            frontier = {s for s, a in edges if a in frontier} - seen
            seen |= frontier
            depth += 1
        return seen

    async def fetch(sql, *args):
        if len(args) < 4:
            return []
        keep = tree(args[3])
        return [{"id": w, "created_at": None} for w, g in ways.items() if g in keep]

    pool = AsyncMock()
    pool.fetch.side_effect = fetch
    rows = await public_catalog.list_public(pool, goal_id=parent)
    assert {r["id"] for r in rows} == {"w-parent", "w-child"}


class _Pool:
    def __init__(self, cycle=False, parent_exists=True):
        self.cycle, self.parent_exists, self.writes = cycle, parent_exists, []

    async def fetchval(self, sql, *args):
        if "RECURSIVE" in sql:
            return 1 if self.cycle else None
        return args[0] if self.parent_exists else None

    async def execute(self, sql, *args):
        self.writes.append((sql, args))


@pytest.mark.asyncio
async def test_specializes_edge_is_upserted():
    child, parent = str(uuid.uuid4()), str(uuid.uuid4())
    pool = _Pool()
    assert await store.link_specializes(pool, child, parent, owner_id="u") == parent
    sql, args = pool.writes[0]
    assert "INTO goal_relations" in sql and "ON CONFLICT" in sql and "'SPECIALIZES'" in sql
    assert args == (child, parent)


@pytest.mark.asyncio
async def test_self_loop_and_cycle_are_refused():
    g = str(uuid.uuid4())
    pool = _Pool()
    assert await store.link_specializes(pool, g, g, owner_id="u") is None
    cyc = _Pool(cycle=True)
    assert await store.link_specializes(cyc, g, str(uuid.uuid4()), owner_id="u") is None
    assert not pool.writes and not cyc.writes


@pytest.mark.asyncio
async def test_submit_resolves_goal_then_persists_the_edge(monkeypatch):
    child, parent = str(uuid.uuid4()), str(uuid.uuid4())

    async def resolve(pool, name, *, owner_id, description=""):
        return {"id": child if name == "Pay vendor" else parent, "canonical_name": name, "home_shard_id": 0}, False, {}

    async def write_step_way(*a, **k):
        return {"goal_id": child, "created_goal": False, "procedure_row_id": str(uuid.uuid4()), "goal_match": {}}

    monkeypatch.setattr(store, "resolve_goal", resolve)
    monkeypatch.setattr(store, "write_step_way", write_step_way)

    class P(_Pool):
        async def fetchval(self, sql, *args):
            if "INSERT INTO goal_submissions" in sql:
                return str(uuid.uuid4())
            return await super().fetchval(sql, *args)

    pool = P()
    sub = intake.parse({"goal": "Pay vendor", "specializes": "Finance ops",
                        "steps": [{"description": "Open the portal"}]})
    assert sub.specializes == "Finance ops"
    await store.submit(pool, "owner", sub)
    edge = [w for w in pool.writes if "INTO goal_relations" in w[0]]
    assert edge and edge[0][1] == (child, parent)
