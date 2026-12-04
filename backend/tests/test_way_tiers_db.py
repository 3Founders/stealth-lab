"""Tiers wired end to end (db/234) against a real Postgres: samples -> tiers -> quote -> purchase -> run limits.

Needs a loopback scratch database (PURCHASE_GAPS_DSN, e.g. postgresql://kel_owner@127.0.0.1:55432/purchase_gaps);
skipped without one. The purchase and tier tables come from the real migrations; procedures, way_runs and llm_spend
are built with only the columns these paths read.
"""
from __future__ import annotations

import base64
import json
import os
import uuid
from pathlib import Path

import pytest
import pytest_asyncio

asyncpg = pytest.importorskip("asyncpg")

from app.execution import way_runs  # noqa: E402
from app.services import procedure_billing as pb  # noqa: E402
from app.services import way_tiers  # noqa: E402

DSN = os.environ.get("PURCHASE_GAPS_DSN", "")
DB = Path(__file__).resolve().parents[1] / "db"
MIGRATIONS = ["216_procedure_licences.sql", "217_one_run_purchases.sql", "220_purchase_checkout_url.sql",
              "221_purchase_submission.sql", "223_multiple_paid_purchases.sql",
              "232_purchase_failures_and_refunds.sql", "234_way_price_tiers.sql"]

pytestmark = pytest.mark.skipif(not DSN.startswith("postgresql://") or "127.0.0.1" not in DSN,
                                reason="needs a loopback scratch database in PURCHASE_GAPS_DSN")

STEPS = [{"order": 1, "title": "Summarise the document", "kind": "prompt",
          "prompt": "Read the attached PDF document and summarise each page."}]


@pytest_asyncio.fixture
async def pool():
    p = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    async with p.acquire() as c:
        await c.execute("DROP TABLE IF EXISTS way_price_tiers, procedure_purchases, procedure_licences, way_runs, "
                        "llm_spend, goal_submissions, procedures CASCADE")
        await c.execute("""CREATE TABLE procedures (id uuid PRIMARY KEY, procedure_id uuid, version int DEFAULT 1,
                            name text DEFAULT 'W', goal text DEFAULT '', steps jsonb DEFAULT '[]',
                            availability text DEFAULT 'active', visibility text DEFAULT 'public', owner_id text,
                            t_invalid timestamptz, measured_runs int DEFAULT 0)""")
        await c.execute("CREATE TABLE goal_submissions (id uuid PRIMARY KEY, parent_procedure_id uuid, status text, "
                        "created_at timestamptz DEFAULT now())")
        await c.execute("""CREATE TABLE way_runs (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), procedure_row_id uuid
                            REFERENCES procedures (id), owner_id text, status text DEFAULT 'running',
                            cost_usd numeric(12, 6), additions jsonb DEFAULT '[]')""")
        await c.execute("CREATE TABLE llm_spend (id bigserial, estimated_cost numeric DEFAULT 0, run_id uuid)")
        for name in MIGRATIONS:
            await c.execute((DB / name).read_text(encoding="utf-8"))
    yield p
    await p.close()


async def _way(pool, *, price=15000) -> str:
    way = str(uuid.uuid4())
    await pool.execute("INSERT INTO procedures (id, procedure_id, price_paise, steps) VALUES ($1::uuid, $1::uuid, $2, "
                       "$3::jsonb)", way, price, json.dumps(STEPS))
    return way


async def _samples(pool, way: str, pts: list[tuple[float, float]]) -> None:
    fx = way_tiers.inr_per_usd()
    for size, rupees in pts:
        await pool.execute("INSERT INTO way_runs (procedure_row_id, owner_id, status, cost_usd, input_size) "
                           "VALUES ($1::uuid, 'x', 'done', $2, $3)", way, rupees / fx, size)


def _doc(words: int) -> dict:
    return {"name": "notes.md", "b64": base64.b64encode((" word" * words).encode()).decode()}


@pytest.mark.asyncio
async def test_the_measure_is_chosen_from_the_way_and_stored(pool):
    way = await _way(pool)
    assert await way_tiers.measure_for(pool, {"id": way, "name": "W", "goal": "", "steps": STEPS}) == "pages"
    assert await pool.fetchval("SELECT price_measure FROM procedures WHERE id = $1::uuid", way) == "pages"


@pytest.mark.asyncio
async def test_no_runs_is_one_tier_priced_on_the_estimate(pool):
    way = await _way(pool)
    out = await way_tiers.recompute(pool, way)
    assert len(out["tiers"]) == 1 and out["tiers"][0]["from_estimate"] and out["tiers"][0]["size_max"] is None
    assert out["tiers"][0]["price_paise"] >= 100
    assert out["tiers"][0]["cap_rupees"] is None, "an estimate alone is no basis for stopping a run"


@pytest.mark.asyncio
async def test_samples_split_into_tiers_and_quotes_follow_them(pool):
    way = await _way(pool)
    await _samples(pool, way, [(s, 4.0 + (s % 3)) for s in range(1, 21)] + [(s, 40.0 + (s % 5)) for s in range(80, 100)])
    out = await way_tiers.recompute(pool, way)
    assert len(out["tiers"]) == 2 and out["samples"] == 40
    small = await way_tiers.quote(pool, way, files=[_doc(800)])          # 2 pages
    big = await way_tiers.quote(pool, way, files=[_doc(400 * 90)])       # 90 pages
    assert small["tier"] == 0 and big["tier"] == 1 and big["price_paise"] > small["price_paise"] * 3
    assert small["limit_text"].startswith("up to") and len(small["hash"]) == 64


@pytest.mark.asyncio
async def test_a_purchase_is_priced_by_the_inputs_tier_and_records_its_limit(pool, monkeypatch):
    links = []

    async def fake_link(**kw):
        links.append(kw)
        return {"id": f"plink_{len(links)}", "short_url": f"https://rzp/{len(links)}", "order_id": None}

    cancelled = []

    async def fake_cancel(link_id):
        cancelled.append(link_id)
        return True
    monkeypatch.setattr(pb, "create_payment_link", fake_link)
    monkeypatch.setattr(pb, "_cancel_link", fake_cancel)
    way = await _way(pool)
    await _samples(pool, way, [(s, 4.0) for s in range(1, 21)] + [(s, 40.0) for s in range(80, 100)])
    tiers = (await way_tiers.recompute(pool, way))["tiers"]
    buyer = str(uuid.uuid4())

    first = await pb.create_purchase(pool, procedure_row_id=way, buyer_user_id=buyer)          # no inputs: smallest
    assert first["price_paise"] == tiers[0]["price_paise"] and first["tier"] == 0

    big = await pb.create_purchase(pool, procedure_row_id=way, buyer_user_id=buyer, inputs={"0.file1": _doc(400 * 90)})
    assert big["price_paise"] == tiers[1]["price_paise"] and big["tier"] == 1
    assert cancelled == ["plink_1"], "the smaller open checkout is cancelled before a new amount is offered"
    assert "any number of pages" in links[-1]["description"]
    row = await pool.fetchrow("SELECT amount_paise, tier, size_limit, input_size, input_hash, cap_rupees, status "
                              "FROM procedure_purchases WHERE id = $1::uuid", big["purchase_id"])
    assert row["tier"] == 1 and row["size_limit"] is None and float(row["input_size"]) == 90 and row["input_hash"]
    old = await pool.fetchval("SELECT status FROM procedure_purchases WHERE id = $1::uuid", first["purchase_id"])
    assert old == "expired"


@pytest.mark.asyncio
async def test_inputs_beyond_every_tier_are_refused_before_payment(pool, monkeypatch):
    way = await _way(pool)
    await pool.execute("INSERT INTO way_price_tiers (procedure_row_id, measure, tiers) VALUES ($1::uuid, 'pages', $2::jsonb)",
                       way, json.dumps([{"size_max": 10, "price_paise": 500, "cap_rupees": 5.0}]))
    with pytest.raises(pb.PurchaseError) as e:
        await pb.create_purchase(pool, procedure_row_id=way, buyer_user_id=str(uuid.uuid4()),
                                 inputs={"0.file1": _doc(400 * 30)})
    assert e.value.status_code == 413 and "up to 10 pages" in str(e.value)


@pytest.mark.asyncio
async def test_the_paid_limit_holds_for_additions_mid_run(pool):
    way = await _way(pool)
    await pool.execute("UPDATE procedures SET price_measure = 'pages' WHERE id = $1::uuid", way)
    run_id = await pool.fetchval("INSERT INTO way_runs (procedure_row_id, owner_id, input_size) VALUES ($1::uuid, 'b', 8) "
                                 "RETURNING id::text", way)
    await pool.execute(
        "INSERT INTO procedure_purchases (procedure_id, procedure_row_id, procedure_version, buyer_user_id, amount_paise, "
        "status, payment_ref, granted_at, used_by_run_id, size_limit) VALUES ($1::uuid, $1::uuid, 1, $2::uuid, 500, "
        "'paid', 'pay_x', now(), $3::uuid, 10)", way, str(uuid.uuid4()), run_id)
    run = {"id": run_id, "additions": []}
    assert await way_runs._check_tier_room(pool, run, {"text": "", "files": [_doc(400)]}) == 1
    with pytest.raises(way_runs.RunError) as e:
        await way_runs._check_tier_room(pool, run, {"text": "", "files": [_doc(400 * 5)]})
    assert "13 of the 10 pages" in str(e.value)


@pytest.mark.asyncio
async def test_a_run_past_its_cap_stops(pool):
    way = await _way(pool)
    run_id = await pool.fetchval("INSERT INTO way_runs (procedure_row_id, owner_id, cost_cap_rupees) "
                                 "VALUES ($1::uuid, 'b', 2.0) RETURNING id::text", way)
    run = {"id": run_id}
    cap = await way_runs._cost_cap(pool, run)
    assert cap == 2.0 and await way_runs._over_cap(pool, run, cap) == ""
    await pool.execute("INSERT INTO llm_spend (estimated_cost, run_id) VALUES ($1, $2::uuid)",
                       3.0 / way_tiers.inr_per_usd(), run_id)
    assert "kell stopped it" in await way_runs._over_cap(pool, run, cap)


@pytest.mark.asyncio
async def test_a_size_picked_before_inputs_sets_price_and_limit(pool, monkeypatch):
    async def fake_link(**kw):
        return {"id": "plink_t", "short_url": "https://rzp/t", "order_id": None}
    monkeypatch.setattr(pb, "create_payment_link", fake_link)
    way = await _way(pool)
    await _samples(pool, way, [(s, 4.0) for s in range(1, 21)] + [(s, 40.0) for s in range(80, 100)])
    tiers = (await way_tiers.recompute(pool, way))["tiers"]
    got = await pb.create_purchase(pool, procedure_row_id=way, buyer_user_id=str(uuid.uuid4()), tier=1)
    assert got["tier"] == 1 and got["price_paise"] == tiers[1]["price_paise"]
    with pytest.raises(pb.PurchaseError) as e:
        await pb.create_purchase(pool, procedure_row_id=way, buyer_user_id=str(uuid.uuid4()), tier=7)
    assert e.value.status_code == 400


@pytest.mark.asyncio
async def test_tiers_round_trip_through_the_servers_json_codec(pool):
    from app.db.session import _init_connection

    way = await _way(pool)
    await _samples(pool, way, [(s, 4.0) for s in range(1, 21)])
    codec = await asyncpg.create_pool(DSN, min_size=1, max_size=2, init=_init_connection)
    try:
        out = await way_tiers.recompute(codec, way)
        assert out["tiers"][0]["cap_rupees"] is not None
        stored = await pool.fetchval("SELECT jsonb_typeof(tiers) FROM way_price_tiers WHERE procedure_row_id = $1::uuid", way)
        assert stored == "array", "tiers are a JSON array, not a JSON string"
        assert (await way_tiers.quote(codec, way, files=[_doc(800)]))["tier"] == 0
    finally:
        await codec.close()


@pytest.mark.asyncio
async def test_no_purchase_sells_below_the_minimum(pool, monkeypatch):
    links = []

    async def fake_link(**kw):
        links.append(kw)
        return {"id": "plink_m", "short_url": "https://rzp/m", "order_id": None}
    monkeypatch.setattr(pb, "create_payment_link", fake_link)
    way = str(uuid.uuid4())
    await pool.execute("INSERT INTO procedures (id, procedure_id, price_paise) VALUES ($1::uuid, $1::uuid, 300)", way)
    await pool.execute("INSERT INTO way_price_tiers (procedure_row_id, measure, tiers) VALUES ($1::uuid, 'pages', "
                       "'[{\"size_max\": null, \"price_paise\": 300, \"desktop_price_paise\": 239}]'::jsonb)", way)
    got = await pb.create_purchase(pool, procedure_row_id=way, buyer_user_id=str(uuid.uuid4()))
    assert got["price_paise"] == 2900 and links[0]["amount_paise"] == 2900


@pytest.mark.asyncio
async def test_pages_show_what_checkout_charges(pool):
    """The NeurIPS Way showed Rs 1 on the catalogue while checkout charged Rs 29 (2026-12-04): one rule for both."""
    tiered = await _way(pool, price=100)
    await pool.execute("INSERT INTO way_price_tiers (procedure_row_id, measure, tiers) VALUES ($1::uuid, 'pages', "
                       "$2::text::jsonb)", tiered, json.dumps([{"size_max": None, "price_paise": 4900}]))
    plain = await _way(pool, price=100)
    items = [{"parent_procedure_id": tiered, "price_paise": 100}, {"parent_procedure_id": plain, "price_paise": 100},
             {"parent_procedure_id": plain, "price_paise": None}, {"parent_procedure_id": None, "price_paise": 0}]
    got = [i["price_paise"] for i in await way_tiers.shown_prices(pool, items)]
    assert got == [4900, 2900, None, 0]
