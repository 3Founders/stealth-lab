"""What kell keeps per sale and per Way (app/services/way_margins.py) against a real Postgres.

Needs a loopback scratch database (PURCHASE_GAPS_DSN); skipped without one.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

import pytest
import pytest_asyncio

asyncpg = pytest.importorskip("asyncpg")

from app.services import way_margins as wm  # noqa: E402
from app.services import way_tiers  # noqa: E402

DSN = os.environ.get("PURCHASE_GAPS_DSN", "")
DB = Path(__file__).resolve().parents[1] / "db"
MIGRATIONS = ["216_procedure_licences.sql", "217_one_run_purchases.sql", "220_purchase_checkout_url.sql",
              "221_purchase_submission.sql", "223_multiple_paid_purchases.sql",
              "232_purchase_failures_and_refunds.sql", "234_way_price_tiers.sql", "235_creator_earnings.sql",
              "236_purchase_fees.sql"]

pytestmark = pytest.mark.skipif(not DSN.startswith("postgresql://") or "127.0.0.1" not in DSN,
                                reason="needs a loopback scratch database in PURCHASE_GAPS_DSN")


@pytest_asyncio.fixture
async def pool():
    p = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    async with p.acquire() as c:
        await c.execute("DROP TABLE IF EXISTS creator_earnings, creator_payouts, creator_payout_accounts, way_price_tiers, "
                        "procedure_purchases, procedure_licences, way_runs, llm_spend, tool_gateway_calls, "
                        "goal_submissions, procedures CASCADE")
        await c.execute("CREATE TABLE procedures (id uuid PRIMARY KEY, name text DEFAULT 'W', owner_id text, "
                        "t_invalid timestamptz)")
        await c.execute("CREATE TABLE goal_submissions (id uuid PRIMARY KEY, parent_procedure_id uuid, owner_id text, "
                        "status text, created_at timestamptz DEFAULT now())")
        await c.execute("""CREATE TABLE way_runs (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), procedure_row_id uuid,
                            owner_id text DEFAULT 'b', status text DEFAULT 'done', cost_usd numeric, sandbox jsonb,
                            started_at timestamptz DEFAULT now())""")
        await c.execute("CREATE TABLE llm_spend (id bigserial, operation text DEFAULT 'way_step', "
                        "estimated_cost numeric DEFAULT 0, run_id uuid)")
        await c.execute("CREATE TABLE tool_gateway_calls (id bigserial, run_id uuid, cost_usd numeric)")
        for name in MIGRATIONS:
            await c.execute((DB / name).read_text(encoding="utf-8"))
    yield p
    await p.close()


async def _way(pool, name="Report") -> str:
    way = str(uuid.uuid4())
    await pool.execute("INSERT INTO procedures (id, name, owner_id) VALUES ($1::uuid, $2, 'creator-1')", way, name)
    return way


async def _run(pool, way, *, usd=0.0, judge=0.0, tools=0.0, hours=0.0, status="done", purpose="live") -> str:
    now = int(time.time())
    box = {"provider": "agent37", "id": "i", "created_at": now - int(hours * 3600), "deleted": True,
           "deleted_at": now} if hours else None
    rid = await pool.fetchval("INSERT INTO way_runs (procedure_row_id, status, purpose, sandbox) "
                              "VALUES ($1::uuid, $2, $3, $4::jsonb) RETURNING id::text",
                              way, status, purpose, json.dumps(box) if box else None)
    await pool.execute("INSERT INTO llm_spend (run_id, estimated_cost) VALUES ($1::uuid, $2)", rid, usd)
    if judge:
        await pool.execute("INSERT INTO llm_spend (run_id, estimated_cost, operation) VALUES ($1::uuid, $2, 'judge')",
                           rid, judge)
    if tools:
        await pool.execute("INSERT INTO tool_gateway_calls (run_id, cost_usd) VALUES ($1::uuid, $2)", rid, tools)
    return rid


async def _sale(pool, way, run, *, price=15000, fee=None, refunded=False) -> str:
    return await pool.fetchval(
        "INSERT INTO procedure_purchases (procedure_id, procedure_row_id, procedure_version, buyer_user_id, amount_paise, "
        "status, payment_ref, granted_at, consumed_at, used_by_run_id, fee_paise) VALUES ($1::uuid, $1::uuid, 1, "
        "gen_random_uuid(), $2, $3, $4, now(), now(), $5::uuid, $6) RETURNING id::text",
        way, price, "refunded" if refunded else "paid", f"pay_{uuid.uuid4().hex[:10]}", run, fee)


@pytest.mark.asyncio
async def test_one_sale_follows_the_waterfall(pool, monkeypatch):
    monkeypatch.setenv("AGENT37_USD_PER_HOUR", "0.10")
    fx = way_tiers.inr_per_usd()
    way = await _way(pool)
    run = await _run(pool, way, usd=10 / fx, judge=1 / fx, tools=2 / fx, hours=0.5)
    pid = await _sale(pool, way, run, fee=354)
    await pool.execute("INSERT INTO creator_earnings (purchase_id, creator_user_id, gross_paise, amount_paise, "
                       "available_at) VALUES ($1::uuid, 'creator-1', 15000, 3089, now())", pid)
    [s] = await wm.sales(pool, procedure_row_id=way)
    assert s["price"] == 150 and s["gst"] == 22.88 and s["fee"] == 3.54 and s["creator"] == 30.89
    assert s["models"] == 10 and s["judges"] == 1 and s["tools"] == 2
    assert s["sandbox"] == round(0.5 * 0.10 * fx, 2)
    assert s["contribution"] == round(150 - 22.88 - 3.54 - 30.89 - 13 - s["sandbox"], 2)
    assert s["fee_assumed"] is False and s["sandbox_unpriced"] is False


@pytest.mark.asyncio
async def test_unknown_fee_and_sandbox_rate_are_flagged(pool, monkeypatch):
    monkeypatch.delenv("AGENT37_USD_PER_HOUR", raising=False)
    way = await _way(pool)
    run = await _run(pool, way, hours=1.0)
    await _sale(pool, way, run, price=2900)
    [s] = await wm.sales(pool, procedure_row_id=way)
    assert s["fee_assumed"] and s["fee"] == round(0.0236 * 29, 2)
    assert s["sandbox_unpriced"] and s["sandbox"] == 0


@pytest.mark.asyncio
async def test_a_way_counts_failed_runs_refunds_and_samples(pool):
    fx = way_tiers.inr_per_usd()
    good, bad = await _way(pool, "Good"), await _way(pool, "Loser")
    await _sale(pool, good, await _run(pool, good, usd=5 / fx), fee=100)
    await _sale(pool, bad, await _run(pool, bad, usd=40 / fx), price=2900, fee=70)
    await _run(pool, bad, usd=30 / fx, status="failed")                        # a retry kell paid for
    await _sale(pool, bad, await _run(pool, bad, usd=1 / fx), price=2900, fee=70, refunded=True)
    await _run(pool, bad, usd=8 / fx, purpose="sample")
    ways = await wm.by_way(pool)
    assert [w["name"] for w in ways] == ["Loser", "Good"], "worst first"
    loser = ways[0]
    assert loser["sales"] == 1 and loser["refunds"] == 1 and loser["failed_runs"] == 1 and loser["runs"] == 3
    assert loser["revenue"] == 29 and loser["models"] == 71 and loser["sample_cost"] == 8
    assert loser["contribution"] < 0 and loser["margin"] < 0
    assert ways[1]["margin"] > 0.5


@pytest.mark.asyncio
async def test_fees_are_read_back_from_razorpay(pool, monkeypatch):
    monkeypatch.setenv("RAZORPAY_KEY_ID", "rzp_test_x")
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", "s")
    way = await _way(pool)
    pid = await _sale(pool, way, await _run(pool, way))

    class R:
        status_code = 200

        def json(self):
            return {"id": "pay_x", "fee": 354, "tax": 54}

    class C:
        async def request(self, method, url, auth=None):
            assert method == "GET" and "/v1/payments/" in url
            return R()
    async with pool.acquire() as conn:
        assert await wm.fill_fees(conn, client=C()) == 1
        assert await wm.fill_fees(conn, client=C()) == 0
    row = await pool.fetchrow("SELECT fee_paise, fee_tax_paise FROM procedure_purchases WHERE id = $1::uuid", pid)
    assert (row["fee_paise"], row["fee_tax_paise"]) == (354, 54)


def test_sandbox_hours():
    now = time.time()
    assert round(wm.sandbox_hours({"created_at": now - 1800, "deleted": True, "deleted_at": now}), 2) == 0.5
    assert wm.sandbox_hours({"created_at": now - 60, "deleted": True}) == 0.0
    assert wm.sandbox_hours(None) == 0.0
