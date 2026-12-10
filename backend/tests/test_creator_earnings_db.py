"""Creator earnings and payouts (db/235) against a real Postgres, with RazorpayX faked.

Needs a loopback scratch database (PURCHASE_GAPS_DSN, e.g. postgresql://kel_owner@127.0.0.1:55432/purchase_gaps);
skipped without one.
"""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
import pytest_asyncio

asyncpg = pytest.importorskip("asyncpg")

from app.services import creator_earnings as ce  # noqa: E402

DSN = os.environ.get("PURCHASE_GAPS_DSN", "")
DB = Path(__file__).resolve().parents[1] / "db"
MIGRATIONS = ["216_procedure_licences.sql", "217_one_run_purchases.sql", "220_purchase_checkout_url.sql",
              "221_purchase_submission.sql", "223_multiple_paid_purchases.sql",
              "232_purchase_failures_and_refunds.sql", "234_way_price_tiers.sql", "235_creator_earnings.sql",
              "261_reviewer_payout_and_refund_debit_keys.sql"]

pytestmark = pytest.mark.skipif(not DSN.startswith("postgresql://") or "127.0.0.1" not in DSN,
                                reason="needs a loopback scratch database in PURCHASE_GAPS_DSN")

CREATOR = "creator-1"


@pytest_asyncio.fixture
async def pool():
    p = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    async with p.acquire() as c:
        await c.execute("DROP TABLE IF EXISTS creator_earnings, creator_payouts, creator_payout_accounts, "
                        "way_price_tiers, procedure_purchases, procedure_licences, goal_submissions, procedures CASCADE")
        await c.execute("CREATE TABLE procedures (id uuid PRIMARY KEY, owner_id text, t_invalid timestamptz)")
        await c.execute("CREATE TABLE goal_submissions (id uuid PRIMARY KEY, parent_procedure_id uuid, owner_id text, "
                        "status text, created_at timestamptz DEFAULT now())")
        for name in MIGRATIONS:
            await c.execute((DB / name).read_text(encoding="utf-8"))
    yield p
    await p.close()


async def _sale(pool, *, price=2900, buyer=None, used_days_ago=0, owner=CREATOR, refunded=False) -> str:
    way = str(uuid.uuid4())
    await pool.execute("INSERT INTO procedures (id, owner_id) VALUES ($1::uuid, 'someone-else')", way)
    await pool.execute("INSERT INTO goal_submissions (id, parent_procedure_id, owner_id, status) "
                       "VALUES (gen_random_uuid(), $1::uuid, $2, 'approved')", way, owner)
    return await pool.fetchval(
        "INSERT INTO procedure_purchases (procedure_id, procedure_row_id, procedure_version, buyer_user_id, amount_paise, "
        "status, payment_ref, granted_at, consumed_at) VALUES ($1::uuid, $1::uuid, 1, $2::uuid, $3, $4, $5, now(), "
        "now() - make_interval(days => $6)) RETURNING id::text",
        way, buyer or str(uuid.uuid4()), price, "refunded" if refunded else "paid", f"pay_{uuid.uuid4().hex[:10]}",
        used_days_ago)


class FakeX:
    """RazorpayX: records calls; payouts answer `status`."""

    def __init__(self, status="processing", fail=False):
        self.calls, self.status, self.fail = [], status, fail

    async def request(self, method, url, json=None, headers=None, auth=None):
        self.calls.append((method, url.rsplit("/v1", 1)[-1], json, headers))

        class R:
            def __init__(s, code, body):
                s.status_code, s._b, s.text = code, body, str(body)

            def json(s):
                return s._b
        if self.fail:
            return R(400, {"error": {"description": "insufficient balance"}})
        if url.endswith("/contacts"):
            return R(200, {"id": "cont_1"})
        if url.endswith("/fund_accounts"):
            return R(200, {"id": "fa_1"})
        if method == "POST":
            return R(200, {"id": "pout_1", "status": self.status})
        return R(200, {"id": "pout_1", "status": self.status})


@pytest.fixture
def payouts(monkeypatch):
    monkeypatch.setenv("CREATOR_PAYOUTS", "on")
    monkeypatch.setenv("RAZORPAYX_ACCOUNT_NUMBER", "2323230000000000")
    monkeypatch.setenv("RAZORPAYX_KEY_ID", "rzp_test_x")
    monkeypatch.setenv("RAZORPAYX_KEY_SECRET", "s")


def test_the_share_is_a_quarter_of_net_receipts():
    assert ce.share_paise(2900) == 597          # 29/1.18 = 24.58, minus 2.36% fee 0.68 -> 23.89; a quarter = 5.97
    assert ce.share_paise(15000) == 3089 and ce.share_paise(0) == 0


@pytest.mark.asyncio
async def test_a_used_sale_earns_held_for_seven_days_then_payable(pool):
    await _sale(pool)                                 # used today: held
    await _sale(pool, used_days_ago=8)                # used 8 days ago: past the hold
    await _sale(pool, buyer=None, owner="")           # nobody to pay
    out = await ce.sweep(pool)
    assert out["accrued"] == 3 and out["released"] == 1
    s = await ce.summary(pool, CREATOR)
    assert s["held_paise"] == 597 and s["payable_paise"] == 597 and s["payouts_on"] is False
    assert (await ce.sweep(pool))["accrued"] == 0, "each sale earns once"


@pytest.mark.asyncio
async def test_a_creator_buying_their_own_way_earns_nothing(pool):
    me = str(uuid.uuid4())
    await _sale(pool, buyer=me, owner=me)
    await ce.sweep(pool)
    assert (await ce.summary(pool, me))["held_paise"] == 0


@pytest.mark.asyncio
async def test_refunds_reverse_before_payout_and_debit_after(pool):
    early = await _sale(pool)
    paid = await _sale(pool, price=15000, used_days_ago=8)
    await ce.sweep(pool)
    await pool.execute("UPDATE creator_earnings SET status = 'paid' WHERE purchase_id = $1::uuid", paid)
    await pool.execute("UPDATE procedure_purchases SET status = 'refunded' WHERE id = ANY($1::uuid[])", [early, paid])
    out = await ce.sweep(pool)
    assert out["reversed"] == 2
    s = await ce.summary(pool, CREATOR)
    assert s["held_paise"] == 0 and s["payable_paise"] == -3089 and s["paid_paise"] == 3089


@pytest.mark.asyncio
async def test_no_payout_without_the_switch(pool, monkeypatch):
    monkeypatch.delenv("CREATOR_PAYOUTS", raising=False)
    with pytest.raises(ce.PayoutError) as e:
        await ce.set_account(pool, CREATOR, name="Asha Rao", vpa="asha@okhdfc")
    assert e.value.status_code == 503


@pytest.mark.asyncio
async def test_a_balance_over_the_minimum_is_paid_once_and_settles(pool, payouts):
    x = FakeX(status="processing")
    got = await ce.set_account(pool, CREATOR, name="Asha Rao", ifsc="HDFC0001234", account_number="123456789012",
                               client=x)
    assert got == {"kind": "bank_account", "label": "HDFC0001234 ****9012"}
    stored = await pool.fetchrow("SELECT * FROM creator_payout_accounts WHERE creator_user_id = $1", CREATOR)
    assert "123456789012" not in str(dict(stored)), "the account number is never stored"
    for _ in range(17):                               # 17 x Rs 30.89 = Rs 525 > Rs 500
        await _sale(pool, price=15000, used_days_ago=8)
    await _sale(pool, price=15000)                    # still held: not in this payout
    out = await ce.sweep(pool, client=x)
    assert out["paid"] and out["paid"][0]["amount_paise"] == 17 * 3089
    post = [c for c in x.calls if c[0] == "POST" and c[1] == "/payouts"]
    assert len(post) == 1 and post[0][3]["X-Payout-Idempotency"] == out["paid"][0]["payout_id"]
    assert post[0][2]["mode"] == "IMPS" and post[0][2]["amount"] == 17 * 3089
    s = await ce.summary(pool, CREATOR)
    assert s["in_payout_paise"] == 17 * 3089 and s["held_paise"] == 3089
    assert not (await ce.sweep(pool, client=x)).get("paid"), "one open payout at a time"
    x.status = "processed"
    assert (await ce.sweep(pool, client=x))["settled"] == 1
    s = await ce.summary(pool, CREATOR)
    assert s["paid_paise"] == 17 * 3089 and s["in_payout_paise"] == 0


@pytest.mark.asyncio
async def test_a_refused_payout_gives_the_balance_back(pool, payouts):
    await ce.set_account(pool, CREATOR, name="Asha Rao", vpa="asha@okhdfc", client=FakeX())
    for _ in range(17):
        await _sale(pool, price=15000, used_days_ago=8)
    out = await ce.sweep(pool, client=FakeX(fail=True))
    assert out["paid"] == []
    row = await pool.fetchrow("SELECT status, error FROM creator_payouts")
    assert row["status"] == "failed" and "insufficient balance" in row["error"]
    assert (await ce.summary(pool, CREATOR))["payable_paise"] == 17 * 3089, "paid on the next sweep instead"
    later = await ce.sweep(pool, client=FakeX(status="processed"))
    assert later["paid"][0]["status"] == "processed"
    assert (await ce.summary(pool, CREATOR))["paid_paise"] == 17 * 3089


@pytest.mark.asyncio
async def test_a_bad_upi_id_is_refused_before_razorpay(pool, payouts):
    x = FakeX()
    with pytest.raises(ce.PayoutError):
        await ce.set_account(pool, CREATOR, name="Asha Rao", vpa="not a upi", client=x)
    assert x.calls == []
