"""S06 closure (docs/blinkit/slice06spec.md 3.5/3.6, revision.md 3A.2), without a database.

The decision log on a job, a reviewer payout that a retry cannot duplicate, the canonical `human:`
spelling, and the credential vault's AAD (which used to seal against an id the row did not keep).
"""
from __future__ import annotations

import base64
import pathlib

import pytest

from app.config import settings
from app.services import human_jobs as hj
from app.services import publication, secret_box, tool_credentials as tc

KEY = base64.b64encode(b"k" * 32).decode()


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "org_key_encryption_key", KEY, raising=False)


class _Pool:
    def __init__(self, *, row=None, rows=None, executed=None):
        self.row = row
        self.rows = rows or {}
        self.executed: list[tuple[str, tuple]] = []

    async def fetchrow(self, sql, *args):
        return self.row

    async def fetch(self, sql, *args):
        for fragment, value in self.rows.items():
            if fragment in sql:
                return value
        return []

    async def execute(self, sql, *args):
        self.executed.append((sql, args))
        return "OK"


@pytest.mark.asyncio
async def test_a_job_carries_its_decision_log_in_order():
    pool = _Pool(
        row={"id": "11111111-1111-1111-1111-111111111111", "room_id": None, "run_id": None},
        rows={"human_job_decisions": [
            {"id": 1, "kind": "claim", "decided_by": "u1", "payload": {}, "note": "", "at": None},
            {"id": 2, "kind": "answer", "decided_by": "u1", "payload": {"ok": True}, "note": "", "at": None},
        ]})

    job = await hj.get(pool, "11111111-1111-1111-1111-111111111111")

    assert [d["kind"] for d in job["decisions"]] == ["claim", "answer"]
    assert job["id"] == "11111111-1111-1111-1111-111111111111"


@pytest.mark.asyncio
async def test_a_reviewer_payout_is_keyed_by_the_job_so_a_retry_cannot_double_credit():
    pool = _Pool()
    await hj._pay_reviewer(pool, subject="reviewer-1", amount_paise=5000,
                           procedure_row_id="22222222-2222-2222-2222-222222222222",
                           job_id="33333333-3333-3333-3333-333333333333", hold_days=7)
    sql, args = pool.executed[0]
    assert "job_id" in sql
    assert "ON CONFLICT (job_id) WHERE kind = 'reviewer' DO NOTHING" in sql
    assert args[0] == "33333333-3333-3333-3333-333333333333"


def test_migration_261_adds_the_unique_keys_the_writers_need():
    sql = pathlib.Path("db/261_reviewer_payout_and_refund_debit_keys.sql").read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS job_id" in sql
    assert "uq_creator_earnings_reviewer_job" in sql
    assert "WHERE kind = 'reviewer' AND job_id IS NOT NULL" in sql
    assert "uq_creator_earnings_purchase_kind_creator" in sql
    assert "(purchase_id, kind, creator_user_id)" in sql


@pytest.mark.parametrize("legacy,canonical", [
    ("htn://human/review", "human:review"),
    ("htn://human", "human:"),
    ("htn:human", "human:"),
    ("htn:human://x", "human:x"),
    ("human://x", "human:x"),
    ("procedure://p", "procedure:p"),
    ("webmcp://w", "webmcp:w"),
    ("db://d", "db:d"),
    ("mcp+srv", "mcp:srv"),
    ("a2a+srv", "a2a:srv"),
    ("a2a://srv", "a2a:srv"),
    ("langserve+svc", "langserve:svc"),
])
def test_urn_spellings_normalize_to_one_colon_and_never_htn(legacy, canonical):
    out = publication.normalize_simple_markdown(f"1. [Step][human][{legacy}]\n")
    assert canonical in out
    assert "htn:human" not in out
    assert f"htn://{canonical.split(':')[0]}" not in out


def test_a_secret_is_resealed_against_the_persisted_rows_id():
    """ON CONFLICT keeps the OLD id; sealing with a fresh one made every refresh unreadable."""
    existing = {"id": "44444444-4444-4444-4444-444444444444"}

    class _VaultPool:
        def __init__(self):
            self.inserted = None

        async def fetchrow(self, sql, *args):
            if "FROM tool_registrations" in sql:
                return {"id": "reg-1", "owner_id": "owner-1", "url": "https://api.example.com/mcp",
                        "visibility": "private", "pricing_model": "free"}
            if sql.lstrip().startswith("INSERT INTO tool_credentials"):
                self.inserted = args
                return {"id": args[0], "destination_host": args[3], "kind": args[4], "scope": args[9],
                        "resource": args[10], "key_hint": args[12], "token_expires_at": args[11]}
            if "FROM tool_credentials" in sql:
                return existing                     # the row already there, with its own id
            return None

        async def execute(self, sql, *args):
            raise AssertionError("this path must not need a second write")

    pool = _VaultPool()
    saved = __import__("asyncio").run(
        tc.put_credential(pool, "owner-1", "reg-1", "sk-live-1234"))

    assert saved["id"] == existing["id"]
    sealed = pool.inserted[7].decode("utf-8")
    assert secret_box.open_sealed(sealed, org_id="owner-1", connection_id=existing["id"]) == "sk-live-1234"
    # The old broken behaviour sealed against a different id, which this open would refuse.
    with pytest.raises(Exception):
        secret_box.open_sealed(sealed, org_id="owner-1", connection_id="some-other-id")


def test_a_byo_only_buyer_may_bind_their_own_credential():
    class _Pool:
        async def fetchrow(self, sql, *args):
            if "FROM tool_registrations" in sql:
                return {"id": "reg-1", "owner_id": "publisher", "url": "https://api.example.com/mcp",
                        "visibility": "public", "pricing_model": "byo_only"}
            if sql.lstrip().startswith("INSERT INTO tool_credentials"):
                return {"id": args[0], "destination_host": args[3], "kind": args[4], "scope": args[9],
                        "resource": args[10], "key_hint": args[12], "token_expires_at": args[11]}
            return None

    saved = __import__("asyncio").run(
        tc.put_credential(_Pool(), "buyer", "reg-1", "sk-buyer"))
    assert saved["destination_host"] == "api.example.com"


def test_a_private_registration_still_belongs_to_its_owner():
    class _Pool:
        async def fetchrow(self, sql, *args):
            if "FROM tool_registrations" in sql:
                return {"id": "reg-1", "owner_id": "owner-1", "url": "https://api.example.com/mcp",
                        "visibility": "private", "pricing_model": "free"}
            return None

    with pytest.raises(tc.CredentialError):
        __import__("asyncio").run(tc.put_credential(_Pool(), "someone-else", "reg-1", "sk"))
