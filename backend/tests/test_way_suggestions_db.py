"""Improvement suggestions go to the Way's creator (db/237), against a real Postgres. Needs PURCHASE_GAPS_DSN."""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
import pytest_asyncio

asyncpg = pytest.importorskip("asyncpg")

from app.services import way_suggestions as ws  # noqa: E402

DSN = os.environ.get("PURCHASE_GAPS_DSN", "")
DB = Path(__file__).resolve().parents[1] / "db"
pytestmark = pytest.mark.skipif(not DSN.startswith("postgresql://") or "127.0.0.1" not in DSN,
                                reason="needs a loopback scratch database in PURCHASE_GAPS_DSN")


@pytest_asyncio.fixture
async def pool():
    p = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
    async with p.acquire() as c:
        await c.execute("DROP TABLE IF EXISTS way_suggestions, goal_submissions CASCADE")
        await c.execute("CREATE TABLE goal_submissions (id uuid PRIMARY KEY, goal_name text, owner_id text, status text)")
        await c.execute((DB / "237_way_suggestions.sql").read_text(encoding="utf-8"))
    yield p
    await p.close()


async def _way(pool, status="approved") -> str:
    wid = str(uuid.uuid4())
    await pool.execute("INSERT INTO goal_submissions VALUES ($1::uuid, 'Report Way', 'creator', $2)", wid, status)
    return wid


@pytest.mark.asyncio
async def test_a_suggestion_reaches_the_creator_only(pool):
    sent = []

    async def fake_send(pool_, way, text):
        sent.append((way["owner_id"], text))
        return True
    wid = await _way(pool)
    out = await ws.add(pool, submission_id=wid, author_user_id="buyer", body="Let me pick the citation style.", send=fake_send)
    assert out["sent"] and sent == [("creator", "Let me pick the citation style.")]
    assert await pool.fetchval("SELECT emailed_at IS NOT NULL FROM way_suggestions") is True
    with pytest.raises(LookupError):
        await ws.for_creator(pool, submission_id=wid, owner_id="buyer")
    got = await ws.for_creator(pool, submission_id=wid, owner_id="creator")
    assert [g["body"] for g in got] == ["Let me pick the citation style."] and got[0]["new"] is True
    assert (await ws.for_creator(pool, submission_id=wid, owner_id="creator"))[0]["new"] is False


@pytest.mark.asyncio
async def test_refusals(pool):
    async def no_send(*a):
        return False
    wid = await _way(pool)
    with pytest.raises(ws.SuggestionError):
        await ws.add(pool, submission_id=wid, author_user_id="b", body="short", send=no_send)
    with pytest.raises(ws.SuggestionError):
        await ws.add(pool, submission_id=wid, author_user_id="creator", body="Improve my own Way please", send=no_send)
    with pytest.raises(LookupError):
        await ws.add(pool, submission_id=await _way(pool, "pending"), author_user_id="b", body="A long enough idea", send=no_send)
    for _ in range(ws.DAILY_LIMIT):
        await ws.add(pool, submission_id=wid, author_user_id="b", body="A long enough idea", send=no_send)
    with pytest.raises(ws.SuggestionError):
        await ws.add(pool, submission_id=wid, author_user_id="b", body="A long enough idea", send=no_send)
