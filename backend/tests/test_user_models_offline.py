"""A person's own provider keys and their model listings (docs/blinkit/slice03spec.md §3.1, §3.4, §3.5, §3.6).

The rules here are the ones that keep mode 2 honest. A key stored server-side is a real cost — kell can decrypt it
while a run uses it — so each rule is a bound on that: a key goes to ONE host, belongs to ONE scope, and a Way's key is
found by the Way rather than named by the caller.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.services import secret_box, user_models


class _Pool:
    """Just enough of asyncpg: the SQL each call runs, and rows that behave like the table's."""

    def __init__(self) -> None:
        self.keys: dict[str, dict[str, Any]] = {}
        self.models: dict[str, dict[str, Any]] = {}
        self.executed: list[tuple[str, tuple]] = []

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        s = " ".join(sql.split())
        if s.startswith("INSERT INTO user_provider_keys"):
            (key_id, owner, provider, base_url, label, scope, way_row_id, cap, ciphertext, hint,
             auth_url, destination_host, daily_cap) = args
            row = {"id": key_id, "owner_id": owner, "provider": provider, "base_url": base_url, "label": label,
                   "scope": scope, "way_row_id": way_row_id, "per_run_cap_paise": cap, "ciphertext": ciphertext,
                   "key_hint": hint, "auth_url": auth_url, "destination_host": destination_host,
                   "daily_spend_cap_paise": daily_cap, "created_at": None, "revoked_at": None}
            self.keys[f"{owner}:{provider}:{label}"] = row
            return row
        if s.startswith("SELECT * FROM user_provider_keys WHERE way_row_id"):
            for row in self.keys.values():
                if row["way_row_id"] == args[0] and row["scope"] == "way" and row["revoked_at"] is None:
                    return row
            return None
        if s.startswith("SELECT * FROM user_provider_keys WHERE id ="):
            for row in self.keys.values():
                if row["id"] == args[0] and row["revoked_at"] is None:
                    return row
            return None
        if s.startswith("UPDATE user_provider_keys SET revoked_at"):
            for row in self.keys.values():
                if row["id"] == args[0] and row["owner_id"] == args[1] and row["revoked_at"] is None:
                    row["revoked_at"] = "now"
                    row["ciphertext"] = ""
                    return {"id": row["id"]}
            return None
        if s.startswith("INSERT INTO custom_model_listings"):
            model_id, owner, key_id, model, name, ctx, inp, out = args[:8]
            vis = args[8] if len(args) > 8 else "private"
            row = {"id": model_id, "owner_id": owner, "provider_key": key_id, "model": model, "display_name": name,
                   "context_tokens": ctx, "input_per_mtok": inp, "output_per_mtok": out, "visibility": vis,
                   "created_at": None, "revoked_at": None}
            self.models[f"{owner}:{model}"] = row
            return row
        if s.startswith("SELECT 1 FROM user_provider_keys WHERE id"):
            return {"?": 1} if any(r["id"] == args[0] and r["owner_id"] == args[1] for r in self.keys.values()) else None
        raise AssertionError(f"unexpected SQL: {s[:80]}")

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        s = " ".join(sql.split())
        if "FROM user_provider_keys" in s:
            only_runs = "scope IN ('runs', 'chat')" in s
            include_revoked = len(args) > 1 and args[1]
            rows = [r for r in self.keys.values() if r["owner_id"] == args[0]
                    and (include_revoked or r["revoked_at"] is None) and (not only_runs or r["scope"] in ("runs", "chat"))]
            return rows
        if "FROM custom_model_listings" in s:
            if "input_per_mtok IS NULL" in s:
                return [{"model": r["model"]} for r in self.models.values()
                        if r["owner_id"] == args[0] and r["revoked_at"] is None and r["input_per_mtok"] is None]
            return [r for r in self.models.values() if r["owner_id"] == args[0]]
        if "FROM model_attempts" in s:
            return []
        raise AssertionError(f"unexpected SQL: {s[:80]}")

    async def execute(self, *_a: Any, **_k: Any) -> None:
        self.executed.append((_a[0], _a[1:]))


@pytest.fixture(autouse=True)
def sealed_key(monkeypatch):
    # secret_box needs a deployment key; the tests use one so the real encrypt/decrypt path runs.
    import base64

    monkeypatch.setattr(secret_box.settings, "org_key_encryption_key", base64.b64encode(b"k" * 32).decode())


# ---------------------------------------------------------------- the bound host (§3.4)

def test_a_known_provider_s_key_is_pinned_to_its_own_api():
    plain = user_models.check_base_url("deepinfra", "https://api.deepinfra.com/v1/openai")
    assert plain.endswith("/v1/openai")
    with pytest.raises(user_models.UserModelError) as exc:
        user_models.check_base_url("deepinfra", "https://evil.example.com/v1")
    assert "api.deepinfra.com" in str(exc.value)


def test_an_unknown_provider_may_point_anywhere_over_https():
    assert user_models.check_base_url("my-gateway", "https://gw.example.com/v1")
    with pytest.raises(user_models.UserModelError):
        user_models.check_base_url("my-gateway", "http://gw.example.com/v1")     # plaintext off the box is refused
    assert user_models.check_base_url("my-gateway", "http://localhost:8080/v1")   # ...except to this machine


# ---------------------------------------------------------------- storing, and what a browser may see

def test_a_stored_key_is_readable_only_through_open_key_and_never_by_public():
    pool = _Pool()
    out = asyncio.run(user_models.put_key(pool, owner_id="user:me", provider="deepinfra",
                                          base_url="https://api.deepinfra.com/v1/openai", api_key="sk-live-abcdef123456"))
    assert out["key_hint"] == "...3456"
    assert "ciphertext" not in out and "sk-live" not in str(out), "the key never reaches the page"
    secret = asyncio.run(user_models.open_key(pool, key_id=out["id"]))
    assert secret == "sk-live-abcdef123456"


def test_one_row_per_owner_provider_label_and_a_replacement_revives_it():
    pool = _Pool()
    first = asyncio.run(user_models.put_key(pool, owner_id="user:me", provider="deepinfra",
                                            base_url="https://api.deepinfra.com/v1/openai", api_key="sk-first-key-0001"))
    asyncio.run(user_models.revoke_key(pool, owner_id="user:me", key_id=first["id"]))
    second = asyncio.run(user_models.put_key(pool, owner_id="user:me", provider="deepinfra",
                                             base_url="https://api.deepinfra.com/v1/openai", api_key="sk-second-key-0002"))
    assert len(pool.keys) == 1, "the same (owner, provider, label) is one row"
    assert second["key_hint"] == "...0002"


def test_a_revoked_key_is_destroyed_not_just_hidden():
    pool = _Pool()
    out = asyncio.run(user_models.put_key(pool, owner_id="user:me", provider="deepinfra",
                                          base_url="https://api.deepinfra.com/v1/openai", api_key="sk-live-abcdef123456"))
    assert asyncio.run(user_models.revoke_key(pool, owner_id="user:me", key_id=out["id"]))
    stored = next(iter(pool.keys.values()))
    assert stored["ciphertext"] == "", "a revoked key should not linger in a backup"
    with pytest.raises(user_models.UserModelError):
        asyncio.run(user_models.open_key(pool, key_id=out["id"]))


def test_a_key_cannot_be_read_by_another_person():
    pool = _Pool()
    out = asyncio.run(user_models.put_key(pool, owner_id="user:me", provider="deepinfra",
                                          base_url="https://api.deepinfra.com/v1/openai", api_key="sk-live-abcdef123456"))
    assert asyncio.run(user_models.revoke_key(pool, owner_id="user:someone-else", key_id=out["id"])) is False


# ---------------------------------------------------------------- scopes (§3.2)

def test_a_way_key_must_name_its_way_and_only_a_way_key_may():
    with pytest.raises(user_models.UserModelError):
        asyncio.run(user_models.put_key(_Pool(), owner_id="user:me", provider="deepinfra",
                                        base_url="https://api.deepinfra.com/v1/openai", api_key="sk-live-abcdef123456",
                                        scope="way"))
    with pytest.raises(user_models.UserModelError):
        asyncio.run(user_models.put_key(_Pool(), owner_id="user:me", provider="deepinfra",
                                        base_url="https://api.deepinfra.com/v1/openai", api_key="sk-live-abcdef123456",
                                        scope="runs", way_row_id="w-1"))


def test_a_way_s_key_is_found_by_the_way_and_not_by_the_caller():
    pool = _Pool()
    way = "01a1f4b9-ea5c-7e3d-a2e3-d0774d22980c"
    other = "01a1f4b9-ea5c-7e3d-a2e3-d0774d22980d"
    asyncio.run(user_models.put_key(pool, owner_id="user:creator", provider="hinoki",
                                    base_url="https://api.hinoki.ai", api_key="sk-creator-key-123456",
                                    scope="way", way_row_id=way))
    found = asyncio.run(user_models.key_for_way(pool, way_row_id=way))
    assert found is not None and found.owner_id == "user:creator"
    assert asyncio.run(user_models.key_for_way(pool, way_row_id=other)) is None, "a creator's key never answers another Way"
    # And it is not one of the person's ordinary run keys: the creator tier is only reachable through the Way.
    assert asyncio.run(user_models.keys_for_owner(pool, owner_id="user:creator")) == []


# ---------------------------------------------------------------- custom models (§3.6)

def test_a_listing_is_unpriced_only_when_it_has_no_prices():
    pool = _Pool()
    priced = asyncio.run(user_models.put_model(pool, owner_id="user:me", model="acme/large-1",
                                               input_per_mtok=0.5, output_per_mtok=1.5))
    unpriced = asyncio.run(user_models.put_model(pool, owner_id="user:me", model="acme/trial"))
    assert priced["unpriced"] is False and priced["input_per_mtok"] == 0.5
    assert unpriced["unpriced"] is True and unpriced["input_per_mtok"] is None
    assert asyncio.run(user_models.unpriced_models(pool, owner_id="user:me")) == {"acme/trial"}


def test_one_price_without_the_other_is_refused():
    with pytest.raises(user_models.UserModelError):
        asyncio.run(user_models.put_model(_Pool(), owner_id="user:me", model="acme/x", input_per_mtok=0.5))
