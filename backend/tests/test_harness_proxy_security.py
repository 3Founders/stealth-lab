import asyncio
import os
import pytest
from fastapi import HTTPException

from app.api import harness_proxy
from app.services import object_storage


def test_signing_secret_fails_closed_in_production(monkeypatch):
    for var in ("KELL_HARNESS_TOKEN_SECRET", "HTN_INTERNAL_TOKEN", "SECRET_BOX_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AUTH_ENVIRONMENT", "production")
    with pytest.raises(HTTPException) as exc:
        harness_proxy._signing_secret()
    assert exc.value.status_code == 503
    assert exc.value.detail["code"] == "HARNESS_SECRET_UNCONFIGURED"


def test_signing_secret_fails_closed_when_unset_or_on_railway(monkeypatch):
    for var in (
        "KELL_HARNESS_TOKEN_SECRET",
        "HTN_INTERNAL_TOKEN",
        "SECRET_BOX_KEY",
        "AUTH_ENVIRONMENT",
        "STEALTHLAB_ENV",
        "RAILWAY_ENVIRONMENT",
        "PYTEST_CURRENT_TEST",
    ):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(HTTPException) as exc:
        harness_proxy._signing_secret()
    assert exc.value.status_code == 503
    assert exc.value.detail["code"] == "HARNESS_SECRET_UNCONFIGURED"

    monkeypatch.setenv("STEALTHLAB_ENV", "dev")
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "preview")
    with pytest.raises(HTTPException) as exc2:
        harness_proxy._signing_secret()
    assert exc2.value.status_code == 503


def test_signing_secret_allows_local_dev_fallback(monkeypatch):
    for var in ("KELL_HARNESS_TOKEN_SECRET", "HTN_INTERNAL_TOKEN", "SECRET_BOX_KEY", "AUTH_ENVIRONMENT", "STEALTHLAB_ENV", "RAILWAY_ENVIRONMENT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("STEALTHLAB_ENV", "local")
    assert harness_proxy._signing_secret() == b"kell-dev-harness-secret"


def test_empty_allowed_model_listings_fails_closed(monkeypatch):
    monkeypatch.setenv("KELL_HARNESS_TOKEN_SECRET", "unit-test-secret")
    tok = harness_proxy.mint_run_token(run_id="r1", allowed_model_listings=[])

    class _FakeReq:
        async def json(self):
            return {"model": "glm-5.3-flash", "messages": [{"role": "user", "content": "hi"}]}

    with pytest.raises(HTTPException) as exc:
        asyncio.run(harness_proxy.harness_chat_completions(_FakeReq(), authorization=f"Bearer {tok}", x_kell_run_token=None))
    assert exc.value.status_code == 403
    assert exc.value.detail["code"] == "HARNESS_MODEL_NOT_ALLOWLISTED"


def test_empty_allowed_tool_registrations_fails_closed():
    claims = {"run_id": "r1", "owner_id": "u1", "allowed_tool_registrations": []}
    with pytest.raises(HTTPException) as exc:
        asyncio.run(harness_proxy._execute_proxied_tool(None, claims, "reg-123", "search", {}))
    assert exc.value.status_code == 403
    assert exc.value.detail["code"] == "HARNESS_TOOL_NOT_ALLOWLISTED"


def test_raw_object_aes_gcm_roundtrip_and_legacy_compat(monkeypatch):
    monkeypatch.setenv("KELL_RUN_ENCRYPTION_KEY", "test-kek-for-unit-suite-only")
    store = object_storage.MemoryStore()
    plaintext = b"sensitive customer repository snapshot bytes"

    async def _run():
        plain_sha = object_storage.sha256_hex(plaintext)
        sealed = object_storage._seal_raw_object(plaintext)
        assert sealed.startswith(b"KE1\x00")
        assert plaintext not in sealed
        sha, loc = await store.put(sealed, sha_override=plain_sha)
        assert sha == plain_sha
        # Transparent decryption on get()
        got = await store.get(loc)
        assert got == plaintext
        # Legacy unencrypted object still reads transparently
        legacy_sha, legacy_loc = await store.put(b"legacy plain bytes")
        assert await store.get(legacy_loc) == b"legacy plain bytes"
        # Tampered ciphertext fails authentication
        store.objects[loc] = sealed[:-1] + bytes([sealed[-1] ^ 0xFF])
        with pytest.raises(object_storage.ObjectStoreCorrupt):
            await store.get(loc)

    asyncio.run(_run())


def test_harness_chat_402_trips_billing_cb_and_fails_over_to_registry(monkeypatch):
    import httpx
    from app.providers import service as provider_service, secrets as provider_secrets
    from app.providers.types import Connection, UnitSpec

    monkeypatch.setenv("KELL_HARNESS_TOKEN_SECRET", "unit-test-secret")
    monkeypatch.setenv("DEEPINFRA_KEY", "di-exhausted")
    monkeypatch.delenv("HINOKI_API_KEY", raising=False)
    harness_proxy._PROVIDER_CB.clear()

    zai_conn = Connection(
        connection_id="zai-glm",
        kind="openai_compatible",
        base_url="https://api.z.ai/api/paas/v4",
        units=(UnitSpec(model="glm-5.3-flash", provider_model="glm-5.3-flash"),),
        credential_ref="env:FAKE_ZAI",
    )
    di_conn = Connection(
        connection_id="deepinfra-reg",
        kind="openai_compatible",
        base_url="https://api.deepinfra.com/v1/openai",
        units=(UnitSpec(model="glm-5.3-flash", provider_model="zai-org/GLM-5.3-Flash"),),
        credential_ref="env:FAKE_DI",
    )

    async def _fake_offers(_scope, _unit):
        return [(di_conn, di_conn.units[0]), (zai_conn, zai_conn.units[0])]

    async def _fake_secret(ref):
        return "tok-di" if ref == "env:FAKE_DI" else "tok-zai"

    monkeypatch.setattr(provider_service, "offering_connections", _fake_offers)
    monkeypatch.setattr(provider_secrets, "resolve_secret", _fake_secret)

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if "deepinfra.com" in str(request.url):
            return httpx.Response(402, json={"error": {"message": "Payment Required"}})
        return httpx.Response(200, json={"id": "chatcmpl-zai", "choices": [{"message": {"content": "ok"}}]})

    orig_client = httpx.AsyncClient

    def _patched_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _patched_client)

    tok = harness_proxy.mint_run_token(run_id="r-402", allowed_model_listings=["glm-5.3-flash"])

    class _FakeReq:
        async def json(self):
            return {"model": "glm-5.3-flash", "messages": [{"role": "user", "content": "hi"}]}

    resp = asyncio.run(harness_proxy.harness_chat_completions(_FakeReq(), authorization=f"Bearer {tok}", x_kell_run_token=None))
    assert resp.status_code == 200
    assert any("deepinfra.com" in u for u in calls)
    assert any("api.z.ai" in u for u in calls)
    # Single 402 immediately opens billing circuit breaker (no 3-strike wait)
    assert harness_proxy._cb_is_open("deepinfra-reg") is True
    harness_proxy._PROVIDER_CB.clear()


def test_legacy_run_sandbox_and_auto_sample_runs_off_by_default(monkeypatch):
    from app.execution import run_sandbox
    from app.services import auto_price

    monkeypatch.delenv("KELL_RUN_SANDBOX", raising=False)
    monkeypatch.delenv("KELL_AUTO_SAMPLE_RUNS", raising=False)
    assert run_sandbox.enabled() is False
    assert auto_price._auto_sample_runs_enabled() is False
