"""Offline unit tests verifying Slice 37 architectural hardening components."""
from __future__ import annotations

import asyncio
import json
import logging
import pytest

from app.api import harness_proxy
from app.main import _JsonLogFormatter
from app.services import gcra, idempotency, studio_assistant
from scripts import migrate as migrate_script


def test_harness_proxy_dual_secret_rotation(monkeypatch):
    # Sign with old secret, then rotate to "new_secret,old_secret" -> must verify!
    monkeypatch.setenv("KELL_HARNESS_TOKEN_SECRET", "old_secret_v1")
    tok_v1 = harness_proxy.mint_run_token(run_id="run-1", room_id="room-1", owner_id="u-1")

    monkeypatch.setenv("KELL_HARNESS_TOKEN_SECRET", "new_secret_v2,old_secret_v1")
    claims_v1 = harness_proxy.verify_run_token(tok_v1)
    assert claims_v1["run_id"] == "run-1"

    tok_v2 = harness_proxy.mint_run_token(run_id="run-2", room_id="room-2", owner_id="u-1")
    claims_v2 = harness_proxy.verify_run_token(tok_v2)
    assert claims_v2["run_id"] == "run-2"

    # Once old secret is dropped, tok_v1 must fail.
    monkeypatch.setenv("KELL_HARNESS_TOKEN_SECRET", "new_secret_v2")
    with pytest.raises(Exception):
        harness_proxy.verify_run_token(tok_v1)
    assert harness_proxy.verify_run_token(tok_v2)["run_id"] == "run-2"


def test_migrate_rejects_pooler_dsn_and_detects_no_transaction():
    assert migrate_script._is_no_transaction("-- no-transaction\nCREATE INDEX CONCURRENTLY foo;")
    assert migrate_script._is_no_transaction("--no-transaction\nSELECT 1;")
    assert not migrate_script._is_no_transaction("CREATE TABLE foo (id int);")

    with pytest.raises(RuntimeError, match="-pooler"):
        asyncio.run(
            migrate_script.run("postgresql://u:p@ep-abc-pooler.us-east-2.aws.neon.tech/db")
        )


def test_studio_assistant_pg_window_uses_real_schema():
    seen_sql = []

    class FakePool:
        async def fetchrow(self, sql, *args):
            seen_sql.append(sql)
            return {"hits": 2}

    cnt = asyncio.run(studio_assistant._pg_window_count(FakePool(), "k1", 60))
    assert cnt == 2
    assert "window_start" in seen_sql[0] and "hits" in seen_sql[0]
    assert "bucket" not in seen_sql[0]

    ok, used, retry = asyncio.run(studio_assistant._pg_window_consume(FakePool(), "k1", 5, 60))
    assert (ok, used, retry) == (True, 2, 0)
    assert "window_start" in seen_sql[1] and "hits" in seen_sql[1]


def test_stripe_idempotency_state_machine():
    store: dict[tuple[str, str], dict] = {}

    class FakePool:
        async def fetchrow(self, sql, *args):
            if "INSERT INTO idempotency_keys" in sql:
                t, k, h, _ = args
                if (t, k) in store:
                    return None
                store[(t, k)] = {
                    "request_hash": h,
                    "status": "started",
                    "recovery_point": "started",
                    "response_code": None,
                    "response_body": None,
                    "is_locked": True,
                }
                return {"recovery_point": "started"}
            if "SELECT request_hash" in sql:
                return store.get((args[0], args[1]))
            return None

        async def execute(self, sql, *args):
            if "UPDATE idempotency_keys" in sql:
                t, k, code, body = args
                store[(t, k)].update(
                    status="completed",
                    recovery_point="finished",
                    response_code=code,
                    response_body=json.loads(body),
                )

    pool = FakePool()
    r1 = asyncio.run(idempotency.claim(pool, tenant_id="u1", key="idem-key-1234", payload={"plan": "pro"}))
    assert r1.state == "claimed"

    # Concurrent in-flight request gets 409 state
    r2 = asyncio.run(idempotency.claim(pool, tenant_id="u1", key="idem-key-1234", payload={"plan": "pro"}))
    assert r2.state == "in_flight"

    # Mismatched payload gets mismatch (400)
    r3 = asyncio.run(idempotency.claim(pool, tenant_id="u1", key="idem-key-1234", payload={"plan": "plus"}))
    assert r3.state == "mismatch"

    # After completion, identical payload replays stored response
    asyncio.run(idempotency.complete(pool, tenant_id="u1", key="idem-key-1234", response_code=200, response_body={"order_id": "ord_1"}))
    r4 = asyncio.run(idempotency.claim(pool, tenant_id="u1", key="idem-key-1234", payload={"plan": "pro"}))
    assert r4.state == "replay"
    assert r4.response_code == 200
    assert r4.response_body == {"order_id": "ord_1"}


def test_gcra_decision_helper():
    class AllowPool:
        async def fetchrow(self, sql, *args):
            assert "rate_limit_tat" in sql
            return {"allowed": True, "retry_after": 0}

    class DenyPool:
        async def fetchrow(self, sql, *args):
            return {"allowed": False, "retry_after": 7}

    d1 = asyncio.run(gcra.consume(AllowPool(), key="u1", limit=10, window_sec=60))
    assert d1.allowed is True and d1.retry_after_sec == 0
    d2 = asyncio.run(gcra.consume(DenyPool(), key="u1", limit=10, window_sec=60))
    assert d2.allowed is False and d2.retry_after_sec == 7


def test_json_log_formatter_escapes_quotes_and_newlines():
    fmt = _JsonLogFormatter()
    rec = logging.LogRecord(
        name="kell.test",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg='Error with "quotes"\nand newline',
        args=(),
        exc_info=None,
    )
    rendered = fmt.format(rec)
    parsed = json.loads(rendered)
    assert parsed["level"] == "WARNING"
    assert parsed["message"] == 'Error with "quotes"\nand newline'
