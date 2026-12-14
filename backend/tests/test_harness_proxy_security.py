import asyncio
import os
import pytest
from fastapi import HTTPException

from app.api import harness_proxy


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
