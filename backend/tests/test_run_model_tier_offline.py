"""Which credential a RUN's model call uses (docs/blinkit/slice03spec.md §3.2, §3.3).

The rule the slice exists for: a buyer runs a Way on a model they did not choose and did not pay
for directly. Three tiers, one lookup, and the lookup is by the WAY the run names — never by the
caller — so a buyer cannot spend a creator's account somewhere else, and a person's own key is
never used for another person's run.

These are decisions, not HTTP calls: a FakePool answers the four queries `resolve_for_run` makes.
"""
from __future__ import annotations

import pytest
from starlette.datastructures import Headers

from app.providers.chat import strict_data_refusal
from app.providers.types import Connection, UnitSpec
from app.services import user_models

WAY = "11111111-1111-1111-1111-111111111111"
OTHER_WAY = "22222222-2222-2222-2222-222222222222"


class FakePool:
    """Answers the queries the resolver makes, from dicts keyed by the argument it asks with."""

    def __init__(self, *, run=None, listing=None, keys=None, spend=0.0):
        self.run = run
        self.listing = listing
        self.keys = keys or {}
        self.spend = spend

    async def fetchrow(self, sql, *args):
        if "FROM way_runs" in sql:
            return self.run
        if "FROM user_provider_keys" in sql:
            key = self.keys.get(str(args[0]))
            return _key(**key) if key is not None else None
        raise AssertionError(f"unexpected fetchrow: {sql}")

    async def fetch(self, sql, *args):
        if "FROM custom_model_listings" in sql:
            return [self.listing] if self.listing else []
        if "FROM user_provider_keys" in sql:
            return [_key(**row) for row in self.keys.values()
                    if row.get("owner_id") == args[0] and row.get("scope") != "way"]
        raise AssertionError(f"unexpected fetch: {sql}")

    async def fetchval(self, sql, *args):
        return self.spend


def _key(**over):
    row = {"id": "k1", "owner_id": "user:creator", "provider": "deepinfra",
           "base_url": "https://api.deepinfra.com/v1/openai", "label": "", "scope": "way",
           "way_row_id": WAY, "per_run_cap_paise": None, "key_hint": "abcd", "ciphertext": b"sealed"}
    row.update(over)
    return row


def _run(owner="user:buyer", way=WAY):
    return {"owner_id": owner, "procedure_row_id": way}


def _listing(provider_key="k1", owner="user:creator", visibility="public"):
    return {"id": "l1", "owner_id": owner, "provider_key": provider_key, "model": "deepseek-v4.1-flash",
            "input_per_mtok": 0.1, "output_per_mtok": 0.2, "visibility": visibility,
            "allowed_data_classes": ["public"], "revoked_at": None}


@pytest.mark.asyncio
async def test_a_creator_key_serves_its_own_way():
    pool = FakePool(run=_run(), listing=_listing(), keys={"k1": {}})
    resolved = await user_models.resolve_for_run(pool, run_id="run-" + WAY, model="deepseek-v4.1-flash")
    assert resolved.tier == "creator"
    assert resolved.key is not None and resolved.key.id == "k1"


@pytest.mark.asyncio
async def test_a_creator_key_is_refused_for_another_way():
    pool = FakePool(run=_run(way=OTHER_WAY), listing=_listing(), keys={"k1": {}})
    with pytest.raises(user_models.UserModelError) as caught:
        await user_models.resolve_for_run(pool, run_id="run-" + OTHER_WAY, model="deepseek-v4.1-flash")
    assert caught.value.status == 403
    assert "different Way" in str(caught.value)


@pytest.mark.asyncio
async def test_a_public_listing_serves_a_buyer_with_no_keys():
    pool = FakePool(run=_run(owner="user:buyer"), listing=_listing(visibility="public"), keys={"k1": {}})
    resolved = await user_models.resolve_for_run(pool, run_id="run-" + WAY, model="deepseek-v4.1-flash")
    assert resolved.tier == "creator", "a public listing is the zero-key path"


@pytest.mark.asyncio
async def test_a_private_listing_of_somebody_else_is_invisible():
    # The query filters it out, so the resolver sees nothing and the platform answers.
    pool = FakePool(run=_run(owner="user:buyer"), listing=None, keys={})
    resolved = await user_models.resolve_for_run(pool, run_id="run-" + WAY, model="deepseek-v4.1-flash")
    assert resolved.tier == "platform"


@pytest.mark.asyncio
async def test_a_persons_key_is_never_used_for_another_persons_run():
    pool = FakePool(run=_run(owner="user:buyer"), listing=_listing(owner="user:creator"), keys={"k1": {}})
    # A 'runs'-scope key listed by one person, reached by another person's run.
    pool.keys = {"k1": {"owner_id": "user:someone-else", "scope": "runs", "way_row_id": None}}
    with pytest.raises(user_models.UserModelError) as caught:
        await user_models.resolve_for_run(pool, run_id="run-" + WAY, model="deepseek-v4.1-flash")
    assert caught.value.status == 403
    assert "another person's run" in str(caught.value)


@pytest.mark.asyncio
async def test_your_own_key_is_used_for_your_own_run():
    pool = FakePool(run=_run(owner="user:buyer"), listing=_listing(owner="user:buyer"), keys={"k1": {}})
    pool.keys = {"k1": {"owner_id": "user:buyer", "scope": "runs", "way_row_id": None}}
    resolved = await user_models.resolve_for_run(pool, run_id="run-" + WAY, model="deepseek-v4.1-flash")
    assert resolved.tier == "byo"


@pytest.mark.asyncio
async def test_a_byo_key_is_found_by_provider_when_there_is_no_listing():
    pool = FakePool(run=_run(owner="user:buyer"), listing=None,
                    keys={"k1": {"owner_id": "user:buyer", "scope": "runs", "way_row_id": None,
                                 "provider": "deepinfra"}})
    resolved = await user_models.resolve_for_run(pool, run_id="run-" + WAY, model="deepseek-v4.1-flash",
                                                 platform_provider="deepinfra")
    assert resolved.tier == "byo"


@pytest.mark.asyncio
async def test_a_key_for_another_provider_is_not_picked():
    pool = FakePool(run=_run(owner="user:buyer"), listing=None,
                    keys={"k1": {"owner_id": "user:buyer", "scope": "runs", "way_row_id": None,
                                 "provider": "openai"}})
    resolved = await user_models.resolve_for_run(pool, run_id="run-" + WAY, model="deepseek-v4.1-flash",
                                                 platform_provider="deepinfra")
    assert resolved.tier == "platform"


@pytest.mark.asyncio
async def test_a_run_at_its_cap_is_refused_not_downgraded():
    pool = FakePool(run=_run(), listing=_listing(),
                    keys={"k1": {"per_run_cap_paise": 100}}, spend=1.0)   # 1 INR cap, 1 USD spent
    with pytest.raises(user_models.UserModelError) as caught:
        await user_models.resolve_for_run(pool, run_id="run-" + WAY, model="deepseek-v4.1-flash")
    assert caught.value.status == 402
    assert str(caught.value).startswith("BUDGET_EXCEEDED")


def test_a_stored_key_becomes_a_one_model_connection_bound_to_its_own_host():
    key = user_models._stored(_key())
    conn, spec = user_models.connection_for_key(key, model="deepseek-v4.1-flash", listing=_listing())
    assert conn.connection_id == "userkey:k1"
    assert conn.base_url == "https://api.deepinfra.com/v1/openai"
    assert conn.credential_ref == "userkey:k1"
    assert conn.credential_owner == "customer"
    assert conn.owner == "user:creator"
    assert spec.model == "deepseek-v4.1-flash"
    assert spec.input_per_mtok == 0.1


def test_a_strict_data_class_needs_a_declared_zdr_endpoint():
    conn = Connection(connection_id="userkey:k1", kind="openai_compatible", base_url="https://x.test",
                      units=(UnitSpec(model="m"),), zdr=None)
    assert strict_data_refusal(conn, "PERSONAL_DATA") is not None
    assert strict_data_refusal(conn, "USER_PRIVATE") is None, "the gateway's own default is not gated on zdr"
    declared = Connection(connection_id="userkey:k1", kind="openai_compatible", base_url="https://x.test",
                          units=(UnitSpec(model="m"),), zdr=True)
    assert strict_data_refusal(declared, "PERSONAL_DATA") is None
