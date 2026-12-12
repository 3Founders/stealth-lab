"""S08 cross-engine, ledger and ads hardening (docs/blinkit/slice08spec.md 3.5, revision.md 3A.2).

Pure/offline: SQL shape where a fake pool can capture it, and the small pure helpers directly.
"""
from __future__ import annotations

import asyncio
import inspect

import pytest

from app.db.session import _is_transaction_pooler
from app.execution import run_worker, way_runs
from app.services import ads as ads_service
from app.services import creator_earnings, room_runs


class _Pool:
    def __init__(self, *, fetchrow=None, fetch=None, fetchval=None):
        self._fetchrow = fetchrow or (lambda sql, *a: None)
        self._fetch = fetch or (lambda sql, *a: [])
        self._fetchval = fetchval or (lambda sql, *a: None)
        self.executed: list[tuple[str, tuple]] = []

    async def fetchrow(self, sql, *args):
        return await self._fetchrow(sql, *args)

    async def fetch(self, sql, *args):
        return await self._fetch(sql, *args)

    async def fetchval(self, sql, *args):
        return await self._fetchval(sql, *args)

    async def execute(self, sql, *args):
        self.executed.append((sql, args))
        return "OK"


# ---------------------------------------------------------------- cross-engine ownership


def test_python_never_claims_a_rust_kernel_room():
    captured = {}

    class _P:
        async def fetchrow(self, sql, *args):
            captured["sql"] = sql
            return None

    asyncio.run(run_worker.claim(_P(), "w1"))
    assert "room_key IS NULL" in captured["sql"]
    assert "lease_epoch = lease_epoch + 1" in captured["sql"]


def test_a_run_finished_by_the_kernel_is_terminal():
    for status in ("verified", "rolled_back"):
        assert status in way_runs.TERMINAL_STATUSES
        assert way_runs.run_is_live({"status": status}) is False


def test_save_is_fenced_on_the_lease():
    pool = _Pool()
    run = {"id": "11111111-1111-1111-1111-111111111111", "status": "running", "next_step": 1,
           "outputs": [], "error": "", "waiting": None, "plan": [], "step_records": [], "retries": {},
           "lease_owner": "worker-1", "lease_epoch": 4}
    asyncio.run(way_runs._save(pool, run))
    sql, args = pool.executed[0]
    assert "lease_owner = $8" in sql and "lease_epoch = $9" in sql
    assert args[-2:] == ("worker-1", 4)


def test_restart_is_one_transaction_fenced_and_dispatch():
    src = inspect.getsource(room_runs.restart)
    assert "status IN ('done', 'failed', 'verified', 'rolled_back')" in src
    assert "tenant_transaction" in src
    assert "_go_on" in src
    assert "restart_charges" in src


# ---------------------------------------------------------------- poolers & shutdown


@pytest.mark.parametrize("dsn,pooler", [
    ("postgresql://u:p@ep-x-pooler.aws.neon.tech/db", True),
    ("postgresql://u:p@pgbouncer.internal:5432/db", True),
    ("postgresql://u:p@db.internal:6432/db", True),
    ("postgresql://u:p@db.internal/db?pgbouncer=true", True),
    ("postgresql://u:p@db.internal/db?pool_mode=transaction", True),
    ("postgresql://u:p@db.internal:5432/db", False),
])
def test_transaction_poolers_are_detected(dsn, pooler):
    assert _is_transaction_pooler(dsn) is pooler


def test_ingestion_claim_requeues_expired_leases():
    captured = []

    class _Conn:
        async def fetch(self, sql, *args):
            if "SELECT id, job_type" in sql:
                return [{"id": 1, "job_type": "x", "payload": {}}]
            return []

        async def execute(self, sql, *args):
            captured.append((sql, args))
            return "UPDATE 1"

    class _Acquire:
        async def __aenter__(self):
            return _Conn()

        async def __aexit__(self, *a):
            return False

    class _P:
        def acquire(self):
            return _Acquire()

    from app.services import ingestion_jobs

    class _Txn:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *a):
            return False

    # claim_jobs opens `conn.transaction()`; give the fake connection one.
    conn = _Conn()

    class _TxnConn(_Conn):
        def transaction(self):
            return _Txn()

    class _Acquire2:
        async def __aenter__(self):
            return _TxnConn()

        async def __aexit__(self, *a):
            return False

    class _P2:
        def acquire(self):
            return _Acquire2()

    asyncio.run(ingestion_jobs.claim_jobs(_P2(), limit=1))
    repair = next(sql for sql, _ in captured if "lease expired" in sql)
    claim = next(sql for sql, _ in captured if "SET status = 'processing'" in sql)
    assert "status = 'processing'" in repair and "lease_until" in repair
    assert "lease_until = now() + make_interval" in claim


def test_review_pending_has_a_scheduler():
    from app.submissions import review

    assert inspect.iscoroutinefunction(review.review_loop)


# ---------------------------------------------------------------- payouts


def test_payout_polling_includes_created_rows():
    sql_seen = []

    class _Conn:
        async def fetch(self, sql, *args):
            sql_seen.append(sql)
            return []

    asyncio.run(creator_earnings.settle(_Conn()))
    assert "'created'" in sql_seen[0]


def test_a_refund_claws_back_paid_verifier_and_tool_rows():
    executed = []

    class _Conn:
        async def execute(self, sql, *args):
            executed.append(sql)
            return "INSERT 0 1"

    asyncio.run(creator_earnings.reverse_refunded(_Conn()))
    debit_sql = next(sql for sql in executed if "refund_debit" in sql)
    for k in ("'sale'", "'verifier'", "'tool_usage'"):
        assert k in debit_sql
    assert "ON CONFLICT (purchase_id, kind, creator_user_id)" in debit_sql


# ---------------------------------------------------------------- ads integrity


def test_an_edit_cannot_force_a_campaign_active():
    with pytest.raises(ads_service.AdError):
        asyncio.run(ads_service.update_campaign(_Pool(), campaign_id="c1", advertiser_sub="a",
                                                status="active"))


def test_ad_rollback_deletes_the_exact_room_row():
    class _P:
        def __init__(self):
            self.statements = []

        async def fetchrow(self, sql, *args):
            if "FROM ad_campaigns WHERE id" in sql:
                return {"id": "c1", "bid_cpm_paise": 1000, "bid_cpc_paise": 10,
                        "budget_paise": 100, "spent_paise": 0, "status": "active"}
            if sql.lstrip().startswith("INSERT INTO ad_events"):
                return {"id": 1}
            return None                        # the spend UPDATE loses: budget exhausted

        async def execute(self, sql, *args):
            self.statements.append((sql, args))
            return "OK"

    pool = _P()
    out = asyncio.run(ads_service.record_event(pool, campaign_id="c1", viewer_sub="u",
                                               kind="impression",
                                               room_id="22222222-2222-2222-2222-222222222222"))
    assert out["recorded"] is False
    delete = next(sql for sql, _ in pool.statements if sql.startswith("DELETE FROM ad_events"))
    assert "room_id IS NOT DISTINCT FROM" in delete


def test_the_daily_cap_is_todays_spend_not_lifetime():
    captured = {}

    class _P:
        async def fetchrow(self, sql, *args):
            captured["sql"] = sql
            return None

    import os

    os.environ["ADS_ENABLED"] = "on"
    try:
        asyncio.run(ads_service.served_card(_P(), room={}, viewer_sub="u"))
    finally:
        os.environ.pop("ADS_ENABLED", None)
    assert "SUM(e.charge_paise)" in captured["sql"]
    assert "date_trunc('day'" in captured["sql"]


def test_funding_moves_the_prepaid_wallet_and_needs_no_payment_id():
    class _Tx:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *exc):
            return False

    class _Conn:
        def __init__(self, funded: bool):
            self.funded = funded

        async def fetchrow(self, sql, *args):
            if "INSERT INTO advertiser_wallet_ledger" in sql:
                return {"id": 1}
            if "UPDATE advertiser_wallets" in sql:
                return {"balance_paise": 500} if self.funded else None
            if "UPDATE ad_campaigns" in sql:
                return {"id": "c1", "budget_paise": 1000, "spent_paise": 0, "status": "active"}
            return None

        def transaction(self):
            return _Tx()

    class _Acquire:
        def __init__(self, funded: bool):
            self.funded = funded

        async def __aenter__(self):
            return _Conn(self.funded)

        async def __aexit__(self, *exc):
            return False

    class _WalletPool:
        def __init__(self, funded: bool):
            self.funded = funded

        def acquire(self):
            return _Acquire(self.funded)

    with pytest.raises(ads_service.AdError):
        asyncio.run(ads_service.fund_campaign(_WalletPool(False), campaign_id="c1",
                                              advertiser_sub="a", amount_paise=1000))

    out = asyncio.run(ads_service.fund_campaign(_WalletPool(True), campaign_id="c1",
                                                advertiser_sub="a", amount_paise=1000))
    assert out["budget_paise"] == 1000
