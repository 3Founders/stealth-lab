"""Slice 28 — Unit tests for asyncpg Postgres adapters (isolated fake pool, zero live DB writes)."""
import asyncio
import uuid

from app.services import ranking_pg
from app.services.discussions_pg import PostgresDiscussionStore


class _FakePool:
    def __init__(self):
        self.calls: list[tuple[str, str, tuple]] = []

    async def fetchrow(self, sql: str, *args):
        self.calls.append(("fetchrow", sql, args))
        if "FROM goals" in sql:
            return {"id": str(args[0])}
        if "FROM goal_directory_stats" in sql:
            return {"goal_id": str(args[0]), "canonical_name": "Audit", "mandatory_outputs_json": ["audit_md"]}
        if "INSERT INTO discussion_threads" in sql:
            return {"id": str(uuid.uuid4()), "subject_type": args[0], "subject_id": args[1], "visibility": args[2], "locked": False}
        if "INSERT INTO discussion_comments" in sql:
            return {
                "id": args[0],
                "thread_id": args[1],
                "parent_id": args[2],
                "root_id": args[3],
                "depth": args[4],
                "procedure_version_id": args[5],
                "verified_run": False,
                "author_user_id": args[6],
                "author_name": args[7],
                "body": args[8],
                "moderation_state": "active",
                "created_at": "2026-12-16T08:00:00+00:00",
            }
        return None

    async def fetch(self, sql: str, *args):
        self.calls.append(("fetch", sql, args))
        return []

    async def fetchval(self, sql: str, *args):
        self.calls.append(("fetchval", sql, args))
        if "INSERT INTO ranking_events" in sql:
            return str(args[0])
        return None

    async def execute(self, sql: str, *args):
        self.calls.append(("execute", sql, args))
        return "OK"


def test_postgres_discussion_store_create_goal_comment_parameterized():
    pool = _FakePool()
    store = PostgresDiscussionStore(pool)
    gid = str(uuid.uuid4())
    uid = str(uuid.uuid4())
    out = asyncio.run(
        store.create_comment(
            subject_type="goal",
            subject_id=gid,
            author_user_id=uid,
            body="Benchmark requirement for this canonical goal",
            idempotency_key="pg-idem-1",
        )
    )
    assert out["subject_type"] == "goal"
    assert out["subject_id"] == gid
    assert out["depth"] == 0
    assert any("INSERT INTO discussion_comments" in sql for _, sql, _ in pool.calls)


def test_ranking_pg_event_ingest_and_sealed_feature_upsert():
    pool = _FakePool()
    ev_id = str(uuid.uuid4())
    req_id = str(uuid.uuid4())
    sub_id = str(uuid.uuid4())
    res = asyncio.run(
        ranking_pg.ingest_ranking_event_pg(
            pool,
            {
                "event_id": ev_id,
                "request_id": req_id,
                "surface": "goal_procedures",
                "subject_type": "procedure",
                "subject_id": sub_id,
                "event_kind": "impression",
                "viewer_pseudo_id": "v-1",
            },
        )
    )
    assert res == {"recorded": True, "duplicate": False, "event_id": ev_id}

    md = (
        "# Sealed Audit\nPublic desc.\nInputs: repo_url\n## Steps\n"
        "1. [Run][model][auto]\n   - prompt: PRIVATE_PROMPT_DO_NOT_INDEX\n   - outputs: audit_md\n"
    )
    feat = asyncio.run(
        ranking_pg.upsert_procedure_features_pg(
            pool,
            procedure_id=sub_id,
            version_id=str(uuid.uuid4()),
            goal_id=str(uuid.uuid4()),
            markdown=md,
            visibility="public",
            persisted_inputs=[{"name": "repo_url"}],
        )
    )
    assert feat["indexable_public"] is True
    # Confirm sealed prompt never reached any SQL parameter
    for _, _, args in pool.calls:
        assert "PRIVATE_PROMPT_DO_NOT_INDEX" not in str(args)
