"""The search spine's S09 hardening (docs/blinkit/revision.md 3.3).

Iterative HNSW scan on the vector leg, a projection enqueued at publish time, and Goal search that
prefers the indexed text/trigram legs before falling back to `ILIKE '%...%'`.
"""
from __future__ import annotations

import pytest

from app.services import domain_search, publication, retrieval_service


class _Conn:
    def __init__(self, rows, log):
        self.rows = rows
        self.log = log

    async def execute(self, sql, *args):
        self.log.append(sql)
        return "SET"

    async def fetch(self, sql, *args):
        self.log.append(sql)
        return self.rows

    def transaction(self):
        conn = self

        class _Txn:
            async def __aenter__(self):
                return None

            async def __aexit__(self, *exc):
                return False

        return _Txn()


class _Pool:
    def __init__(self, rows=None, *, supports_scan=True):
        self.rows = rows or []
        self.supports_scan = supports_scan
        self.log: list[str] = []

    def acquire(self):
        if not self.supports_scan:
            raise RuntimeError("no transactions here (an offline fake)")
        pool = self

        class _Acq:
            async def __aenter__(self):
                return _Conn(pool.rows, pool.log)

            async def __aexit__(self, *exc):
                return False

        return _Acq()

    async def fetch(self, sql, *args):
        self.log.append(sql)
        return self.rows


@pytest.mark.asyncio
async def test_the_vector_leg_enables_iterative_scan_inside_a_read_transaction():
    pool = _Pool(rows=[{"id": "a"}])
    rows = await retrieval_service._vector_rows(
        [(pool, "goal_search_index")], lambda t: "SELECT 1 FROM " + t, (), key=lambda r: r["id"], limit=5)
    assert rows == [{"id": "a"}]
    assert any("hnsw.iterative_scan" in sql for sql in pool.log), "strict_order keeps filtered recall"


@pytest.mark.asyncio
async def test_a_server_without_the_setting_still_answers():
    # No transaction support (a fake, or pgvector < 0.8): the query runs exactly as before.
    pool = _Pool(rows=[{"id": "b"}], supports_scan=False)
    rows = await retrieval_service._vector_rows(
        [(pool, "goal_search_index")], lambda t: "SELECT 1 FROM " + t, (), key=lambda r: r["id"], limit=5)
    assert rows == [{"id": "b"}]
    assert not any("hnsw.iterative_scan" in sql for sql in pool.log)


@pytest.mark.asyncio
async def test_publishing_enqueues_its_projection(monkeypatch):
    from app.services import goals as goals_service
    from app.services import search_projection

    enqueued: list[tuple[str, str]] = []

    async def enqueue(pool, object_type, object_id):
        enqueued.append((object_type, object_id))

    async def exact(pool, **kwargs):
        return {"decision": "exact", "goal": {"id": "g1"}, "candidates": []}

    monkeypatch.setattr(search_projection, "enqueue", enqueue)
    monkeypatch.setattr(goals_service, "resolve_or_create_goal", exact)

    class _P:
        async def fetchrow(self, sql, *args):
            return {"id": "row-1", "procedure_id": "proc-1", "version": 2}

        async def execute(self, sql, *args):
            return "OK"

    await publication.publish_document(_P(), body_md="# T\n## Steps\n1. [a][http][https://x]\n",
                                       owner_id="user:a", goal_name="Make a deck")
    assert ("procedure", "row-1") in enqueued
    assert ("goal", "g1") in enqueued


@pytest.mark.asyncio
async def test_goal_search_prefers_the_index_and_falls_back_to_ilike():
    calls: list[str] = []
    seen_args: list[tuple] = []

    class _P:
        def __init__(self, fail_first):
            self.fail_first = fail_first

        async def fetch(self, sql, *args):
            calls.append(sql)
            seen_args.append(args)
            if self.fail_first and "word_similarity(" in sql:
                raise RuntimeError("function word_similarity(text, unknown) does not exist")
            return [{"id": "g1", "canonical_name": "Make a deck", "aliases": [], "exact": True,
                     "alias": False, "procedure_count": 1, "sim": None}]

    out = await domain_search._search_goals(_P(fail_first=False), "Make a deck", limit=5)
    assert out and out[0]["score"] == 1.0
    assert "to_tsquery" in calls[0] and "word_similarity(" in calls[0]
    assert seen_args[0][3] == "make a deck", "$4 is the lower-cased query"

    calls.clear()
    out = await domain_search._search_goals(_P(fail_first=True), "Make a deck", limit=5)
    assert out and out[0]["score"] == 1.0
    assert len(calls) == 2 and "LIKE $2::text" in calls[1], "no pg_trgm: the token leg still answers"
