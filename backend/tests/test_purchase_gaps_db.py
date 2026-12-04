"""The pay-per-run gaps (db/232) against a real Postgres: failure cap, refund owed, cancel after output.

Needs a loopback scratch database (PURCHASE_GAPS_DSN, e.g. postgresql://kel_owner@127.0.0.1:55432/purchase_gaps);
skipped without one. It builds only the purchase tables, from the real migrations, so the SQL is what prod runs.
"""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
import pytest_asyncio

asyncpg = pytest.importorskip("asyncpg")

from app.execution import way_runs  # noqa: E402
from app.services import procedure_billing as pb  # noqa: E402

DSN = os.environ.get("PURCHASE_GAPS_DSN", "")
DB = Path(__file__).resolve().parents[1] / "db"
MIGRATIONS = ["216_procedure_licences.sql", "217_one_run_purchases.sql", "220_purchase_checkout_url.sql",
              "221_purchase_submission.sql", "223_multiple_paid_purchases.sql",
              "232_purchase_failures_and_refunds.sql", "234_way_price_tiers.sql"]

pytestmark = pytest.mark.skipif(not DSN.startswith("postgresql://") or "127.0.0.1" not in DSN,
                                reason="needs a loopback scratch database in PURCHASE_GAPS_DSN")


@pytest_asyncio.fixture
async def pool():
    p = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
    async with p.acquire() as c:
        await c.execute("DROP TABLE IF EXISTS way_price_tiers, procedure_purchases, procedure_licences, way_runs, "
                        "procedures CASCADE")
        await c.execute("CREATE TABLE procedures (id uuid PRIMARY KEY, t_invalid timestamptz)")
        await c.execute("CREATE TABLE way_runs (id uuid PRIMARY KEY, procedure_row_id uuid, status text, cost_usd numeric)")
        for name in MIGRATIONS:
            await c.execute((DB / name).read_text(encoding="utf-8"))
    yield p
    await p.close()


async def _paid(pool, *, price=15000) -> tuple[str, str, str]:
    way, buyer = str(uuid.uuid4()), str(uuid.uuid4())
    await pool.execute("INSERT INTO procedures (id, price_paise) VALUES ($1::uuid, $2)", way, price)
    pid = await pool.fetchval(
        "INSERT INTO procedure_purchases (procedure_id, procedure_row_id, procedure_version, buyer_user_id, "
        "amount_paise, status, payment_ref, granted_at) VALUES ($1::uuid, $1::uuid, 1, $2::uuid, $3, 'paid', $4, now()) "
        "RETURNING id::text", way, buyer, price, f"pay_{uuid.uuid4().hex[:12]}")
    return way, buyer, pid


async def _bound_run(pool, way, buyer) -> str:
    purchase = await pb.check_entitlement(pool, procedure_row_id=way, buyer_user_id=buyer)
    run_id = str(uuid.uuid4())
    await pb.bind_purchase(pool, purchase_id=purchase["id"], run_id=run_id)
    return run_id


@pytest.mark.asyncio
async def test_first_failure_gives_the_purchase_back_for_a_retry(pool):
    way, buyer, pid = await _paid(pool)
    run = await _bound_run(pool, way, buyer)
    counted = await pb.fail_run(pool, run, reason="step 3 broke")
    assert counted == {"purchase_id": pid, "attempts": 1, "refund": False}
    assert await pb.purchase_status(pool, procedure_row_id=way, buyer_user_id=buyer) == "paid"
    assert (await pb.check_entitlement(pool, procedure_row_id=way, buyer_user_id=buyer))["id"] == pid


@pytest.mark.asyncio
async def test_second_failure_stops_retrying_and_owes_the_money_back(pool, monkeypatch):
    monkeypatch.delenv("WAY_AUTO_REFUND", raising=False)
    sent = []

    async def fake_notify(info):
        sent.append(info)
        return True
    monkeypatch.setattr(pb, "notify_refund_owed", fake_notify)
    way, buyer, pid = await _paid(pool)
    await pb.fail_run(pool, await _bound_run(pool, way, buyer), reason="first")
    second = await _bound_run(pool, way, buyer)
    counted = await pb.fail_run(pool, second, reason="second")
    assert counted["refund"] is True and counted["attempts"] == 2
    # It can never run again, and the buyer is told a refund is coming, not "you have a purchase".
    with pytest.raises(pb.ProcedureNotPurchased):
        await pb.check_entitlement(pool, procedure_row_id=way, buyer_user_id=buyer)
    assert await pb.purchase_status(pool, procedure_row_id=way, buyer_user_id=buyer) == "refund_pending"
    # Auto refunds are off: the team is emailed, nothing is sent to Razorpay, the row stays owed.
    assert await pb.request_refund(pool, pid) == "due"
    assert sent and sent[0]["id"] == pid and "second" in sent[0]["refund_reason"]
    # A repeat failure report for the same run does not count again.
    assert await pb.fail_run(pool, second, reason="again") is None


@pytest.mark.asyncio
async def test_auto_refund_asks_razorpay_once_and_the_webhook_finishes_it(pool, monkeypatch):
    monkeypatch.setenv("WAY_AUTO_REFUND", "on")
    calls = []

    async def fake_refund(payment_id, amount, *, notes, client=None):
        calls.append((payment_id, amount, notes))
        return {"id": "rfnd_test1"}
    monkeypatch.setattr(pb, "_razorpay_refund", fake_refund)
    way, buyer, pid = await _paid(pool, price=19900)
    for _ in range(pb.MAX_FAILED_ATTEMPTS):
        await pb.fail_run(pool, await _bound_run(pool, way, buyer), reason="x")
    assert await pb.request_refund(pool, pid) == "requested"
    assert await pb.request_refund(pool, pid) == "requested"          # a retry never refunds twice
    assert len(calls) == 1 and calls[0][1] == 19900
    row = await pool.fetchrow("SELECT refund_ref, payment_ref, status FROM procedure_purchases WHERE id = $1::uuid", pid)
    assert row["refund_ref"] == "rfnd_test1" and row["status"] == "paid"
    assert await pb.refund_by_payment(pool, payment_id=row["payment_ref"]) == pid
    done = await pool.fetchrow("SELECT status, refund_state FROM procedure_purchases WHERE id = $1::uuid", pid)
    assert (done["status"], done["refund_state"]) == ("refunded", "done")


@pytest.mark.asyncio
async def test_a_refused_refund_is_handed_to_a_person(pool, monkeypatch):
    monkeypatch.setenv("WAY_AUTO_REFUND", "on")
    sent = []

    async def boom(*a, **k):
        raise pb.PurchaseError("razorpay refused the refund: 400 bad", 502)

    async def fake_notify(info):
        sent.append(info)
        return True
    monkeypatch.setattr(pb, "_razorpay_refund", boom)
    monkeypatch.setattr(pb, "notify_refund_owed", fake_notify)
    way, buyer, pid = await _paid(pool)
    for _ in range(2):
        await pb.fail_run(pool, await _bound_run(pool, way, buyer), reason="x")
    assert await pb.request_refund(pool, pid) == "failed"
    assert sent[0]["refund_state"] == "failed" and "400" in sent[0]["error"]


@pytest.mark.asyncio
async def test_cancel_before_output_gives_it_back_and_after_output_uses_it(pool):
    way, buyer, pid = await _paid(pool)
    run = await _bound_run(pool, way, buyer)
    assert await pb.cancel_run(pool, run, produced_output=False) == "released"
    assert await pb.purchase_status(pool, procedure_row_id=way, buyer_user_id=buyer) == "paid"
    run = await _bound_run(pool, way, buyer)
    assert await pb.cancel_run(pool, run, produced_output=True) == "used"
    assert await pb.purchase_status(pool, procedure_row_id=way, buyer_user_id=buyer) == "used"
    reason = await pool.fetchval("SELECT consumed_reason FROM procedure_purchases WHERE id = $1::uuid", pid)
    assert reason == "cancelled_after_output"


@pytest.mark.asyncio
async def test_a_buyer_owed_a_refund_can_buy_again(pool, monkeypatch):
    monkeypatch.setattr(pb, "notify_refund_owed", lambda info: _true())
    way, buyer, pid = await _paid(pool)
    for _ in range(2):
        await pb.fail_run(pool, await _bound_run(pool, way, buyer), reason="x")
    active = await pool.fetchval(
        "SELECT count(*) FROM procedure_purchases WHERE procedure_row_id = $1::uuid AND buyer_user_id = $2::uuid "
        "AND status IN ('pending', 'paid') AND consumed_at IS NULL AND refund_state IS NULL", way, buyer)
    assert active == 0


async def _true():
    return True


def test_produced_output_means_a_file_or_half_the_steps():
    plan = [{"order": i} for i in range(1, 5)]
    out = lambda n: [{"order": i, "output": "x", "actor": "ai"} for i in range(1, n + 1)]  # noqa: E731
    assert way_runs.produced_output({"plan": plan, "outputs": out(1)}) is False
    assert way_runs.produced_output({"plan": plan, "outputs": out(2)}) is True
    with_file = out(1)
    with_file[0]["files"] = [{"name": "report.md", "object_key": "runs/x/report.md", "size": 3}]
    assert way_runs.produced_output({"plan": plan, "outputs": with_file}) is True


def _judged_run(run_id: str, verdict: str) -> dict:
    return {"id": run_id, "status": "done", "error": None,
            "outputs": [{"order": 1, "output": "x", "checks": {"passed": True, "retried": True,
                                                              "judge": {"verdict": verdict, "problems": ["invented figures"]}}}]}


@pytest.mark.asyncio
async def test_a_run_the_judge_still_fails_does_not_use_up_the_purchase(pool, monkeypatch):
    """Used up only on a pass (§4 step 8): a done run with a failed verdict counts a failed attempt, the second refunds."""
    monkeypatch.setenv("RUN_JUDGE", "revise")
    monkeypatch.delenv("WAY_AUTO_REFUND", raising=False)
    saved = []

    async def fake_save(pool_, run):
        saved.append(dict(run))

    async def fake_notify(info):
        return True
    monkeypatch.setattr(way_runs, "_save", fake_save)
    monkeypatch.setattr(pb, "notify_refund_owed", fake_notify)
    way, buyer, pid = await _paid(pool)

    first = _judged_run(await _bound_run(pool, way, buyer), "fail")
    await way_runs._settle_purchase(pool, first)
    row = await pool.fetchrow("SELECT consumed_at, failed_attempts, refund_state FROM procedure_purchases "
                              "WHERE id = $1::uuid", pid)
    assert row["consumed_at"] is None and row["failed_attempts"] == 1 and row["refund_state"] is None
    assert first["status"] == "done" and "run it again once at no charge" in first["error"]

    second = _judged_run(await _bound_run(pool, way, buyer), "fail")
    await way_runs._settle_purchase(pool, second)
    assert await pool.fetchval("SELECT refund_state FROM procedure_purchases WHERE id = $1::uuid", pid) == "due"
    assert "refunded" in second["error"] and len(saved) == 2


@pytest.mark.asyncio
async def test_shadow_judging_still_uses_up_a_done_run(pool, monkeypatch):
    monkeypatch.setenv("RUN_JUDGE", "shadow")
    way, buyer, pid = await _paid(pool)
    run = _judged_run(await _bound_run(pool, way, buyer), "fail")
    assert way_runs.quality_failures(run) == []
    await pb.consume_run(pool, run["id"])          # what the done path does first
    assert await pool.fetchval("SELECT consumed_at IS NOT NULL FROM procedure_purchases WHERE id = $1::uuid", pid)


def test_quality_failures_reads_judge_and_design(monkeypatch):
    monkeypatch.setenv("RUN_JUDGE", "revise")
    ok = _judged_run("r", "pass")
    assert way_runs.quality_failures(ok) == []
    ok["outputs"][0]["checks"]["judge"]["verdict"] = "unjudged"
    assert way_runs.quality_failures(ok) == []
    bad = {"outputs": [{"order": 2, "checks": {"design": {"verdict": "fail", "problems": ["text overflows"]}}}]}
    assert way_runs.quality_failures(bad) == ["step 2: text overflows"]

