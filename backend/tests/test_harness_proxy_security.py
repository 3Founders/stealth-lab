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


def test_signing_secret_allows_local_dev_fallback(monkeypatch):
    for var in ("KELL_HARNESS_TOKEN_SECRET", "HTN_INTERNAL_TOKEN", "SECRET_BOX_KEY", "AUTH_ENVIRONMENT", "STEALTHLAB_ENV", "RAILWAY_ENVIRONMENT"):
        monkeypatch.delenv(var, raising=False)
    assert harness_proxy._signing_secret() == b"kell-dev-harness-secret"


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
