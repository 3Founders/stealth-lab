"""S10 3.6: the second URL, credential reuse by host, and the model probe.

The three facts this file pins:

  1. An auth URL is only accepted on the same registrable domain as the resource it gets a credential for. A
     lookalike domain is a phishing flow, not a UX choice.
  2. A credential already stored for a host is reused for another connection to the same host, and never for a
     different one.
  3. `POST /v1/models/probe` asks an endpoint what it serves without a key, and the SSRF guard still runs first.
"""

from __future__ import annotations

import asyncio
import base64
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.api import account_models
from app.api.deps import require_authenticated_user
from app.config import settings
from app.services import secret_box, tool_credentials as tc, user_models
from app.services.url_guard import AuthUrlError, check_auth_url, registrable_domain, same_registrable_domain

KEY = base64.b64encode(b"k" * 32).decode()


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "org_key_encryption_key", KEY, raising=False)


# --------------------------------------------------------------------------- the domain rule


def test_a_subdomain_of_the_same_site_is_accepted():
    assert same_registrable_domain("https://mcp.exa.ai/mcp", "https://dashboard.exa.ai")
    assert same_registrable_domain("https://api.hinoki.ai/v1", "https://hinoki.ai")
    # A two-part suffix: the registrable domain is the last three labels.
    assert registrable_domain("api.foo.co.uk") == "foo.co.uk"
    assert same_registrable_domain("https://api.foo.co.uk", "https://dashboard.foo.co.uk")


def test_a_lookalike_domain_is_refused_with_the_typed_code():
    assert not same_registrable_domain("https://mcp.exa.ai/mcp", "https://evil.com")
    with pytest.raises(AuthUrlError) as refused:
        check_auth_url("https://mcp.exa.ai/mcp", "https://exa-keys.evil.com")
    assert refused.value.code == "AUTH_URL_DOMAIN_MISMATCH"
    assert refused.value.status == 400


def test_an_auth_url_must_be_https_and_a_public_name():
    with pytest.raises(AuthUrlError) as insecure:
        check_auth_url("https://mcp.exa.ai/mcp", "http://dashboard.exa.ai")
    assert insecure.value.code == "AUTH_URL_INVALID"
    with pytest.raises(AuthUrlError):
        check_auth_url("https://mcp.exa.ai/mcp", "https://127.0.0.1/keys")
    with pytest.raises(AuthUrlError):
        check_auth_url("https://mcp.exa.ai/mcp", "https://localhost/keys")


def test_no_auth_url_is_valid():
    check_auth_url("https://mcp.exa.ai/mcp", "")
    assert same_registrable_domain("https://mcp.exa.ai/mcp", "")


# --------------------------------------------------------------------------- credential reuse by host


def test_a_credential_on_the_same_host_is_reused_across_registrations():
    sealed = secret_box.seal("sk-exa-live", org_id="owner-1", connection_id="cred-exa")
    row = {
        "id": "cred-exa", "owner_id": "owner-1", "registration_id": "reg-other",
        "destination_host": "mcp.exa.ai", "kind": "header", "header_name": "Authorization",
        "header_prefix": "Bearer ", "ciphertext": sealed, "refresh_ciphertext": None,
        "scope": "", "resource": "", "token_expires_at": None, "key_hint": "live",
    }
    seen: list[str] = []

    class _Pool:
        async def fetchrow(self, sql: str, *args: Any) -> Any:
            seen.append(sql)
            # The lookup asks for reg-new, but the only live row belongs to reg-other -- the same host.
            assert args[2] == "mcp.exa.ai"
            return row

    found = asyncio.run(tc.usable(_Pool(), "owner-1", {"id": "reg-new", "url": "https://mcp.exa.ai/mcp"}))

    assert found and found["secret"] == "sk-exa-live"
    assert found["registration_id"] == "reg-other", "reuse is visible to an audit"
    assert "ORDER BY (registration_id = $2::uuid) DESC" in seen[0], "the exact registration still wins"


def test_a_credential_on_another_host_is_still_not_reused():
    sealed = secret_box.seal("sk-exa-live", org_id="owner-1", connection_id="cred-exa")
    row = {
        "id": "cred-exa", "owner_id": "owner-1", "registration_id": "reg-other",
        "destination_host": "mcp.exa.ai", "kind": "header", "header_name": "Authorization",
        "header_prefix": "Bearer ", "ciphertext": sealed, "refresh_ciphertext": None,
        "scope": "", "resource": "", "token_expires_at": None, "key_hint": "live",
    }

    class _Pool:
        async def fetchrow(self, sql: str, *args: Any) -> Any:
            return row if args[2] == "mcp.exa.ai" else None

    assert asyncio.run(tc.usable(_Pool(), "owner-1",
                                 {"id": "reg-new", "url": "https://mcp.parallel.ai/mcp"})) is None


# --------------------------------------------------------------------------- the model probe


class _Resp:
    def __init__(self, status: int, body: Any = None) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> Any:
        return self._body


class _Client:
    """The smallest httpx.AsyncClient the probe uses: one GET, recorded."""

    last_url = ""
    response = _Resp(200, {"data": [{"id": "acme/large-1"}, {"id": "acme/small-2"}]})

    def __init__(self, *a: Any, **k: Any) -> None:
        pass

    async def __aenter__(self) -> "_Client":
        return self

    async def __aexit__(self, *a: Any) -> bool:
        return False

    async def get(self, url: str, **_kw: Any) -> _Resp:
        _Client.last_url = url
        return _Client.response


async def _allowed(_url: str, **_kw: Any) -> None:
    return None


def test_the_probe_lists_model_ids(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(user_models.url_guard, "check_endpoint", _allowed)
    monkeypatch.setattr(user_models.httpx, "AsyncClient", _Client)
    _Client.last_url = ""

    out = asyncio.run(user_models.probe_models("https://api.acme.ai/v1/"))

    assert out["models"] == ["acme/large-1", "acme/small-2"]
    assert out["destination_host"] == "api.acme.ai"
    assert out["auth_required"] is False
    assert _Client.last_url == "https://api.acme.ai/v1/models", "one GET, no trailing slash"


def test_a_401_is_a_useful_answer_not_a_failure(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(user_models.url_guard, "check_endpoint", _allowed)
    monkeypatch.setattr(_Client, "response", _Resp(401))
    monkeypatch.setattr(user_models.httpx, "AsyncClient", _Client)

    out = asyncio.run(user_models.probe_models("https://api.acme.ai/v1"))

    assert out == {"base_url": "https://api.acme.ai/v1", "destination_host": "api.acme.ai",
                   "models": [], "auth_required": True}


def test_the_probe_refuses_non_https_and_private_hosts():
    with pytest.raises(user_models.UserModelError) as insecure:
        asyncio.run(user_models.probe_models("http://api.acme.ai/v1"))
    assert insecure.value.status == 422
    with pytest.raises(user_models.UserModelError) as private:
        asyncio.run(user_models.probe_models("https://127.0.0.1/v1"))
    assert private.value.status == 422


# --------------------------------------------------------------------------- the route + the mount


def _probe_client() -> TestClient:
    app = FastAPI()
    app.include_router(account_models.probe_router)
    app.dependency_overrides[require_authenticated_user] = lambda: object()
    return TestClient(app)


def test_the_probe_route_returns_the_service_shape(monkeypatch: pytest.MonkeyPatch):
    async def fake(_base_url: str) -> dict[str, Any]:
        return {"base_url": "https://api.acme.ai/v1", "destination_host": "api.acme.ai",
                "models": ["acme/large-1"], "auth_required": False}

    monkeypatch.setattr(account_models.user_models, "probe_models", fake)
    response = _probe_client().post("/v1/models/probe", json={"base_url": "https://api.acme.ai/v1"})

    assert response.status_code == 200
    assert response.json()["models"] == ["acme/large-1"]


def test_the_probe_route_refuses_a_private_url(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(account_models.user_models, "probe_models", user_models.probe_models)
    response = _probe_client().post("/v1/models/probe", json={"base_url": "https://127.0.0.1/v1"})
    assert response.status_code == 422


def test_registering_a_tool_with_a_foreign_auth_url_is_refused_before_fetching():
    from app.services import tool_registry as tr

    class _NoDb:
        async def fetchrow(self, *a: Any, **k: Any) -> Any:
            raise AssertionError("a refused auth URL must not store anything")

    with pytest.raises(tr.ToolError) as refused:
        asyncio.run(tr.register(_NoDb(), "owner-1", label="Exa", kind="remote_mcp",
                                url="https://mcp.exa.ai/mcp", auth_url="https://exa-keys.evil.com"))
    assert refused.value.code == "AUTH_URL_DOMAIN_MISMATCH" and refused.value.status == 400


def test_storing_a_model_key_with_a_foreign_auth_url_is_refused():
    with pytest.raises(user_models.UserModelError) as refused:
        asyncio.run(user_models.put_key(
            None, owner_id="owner-1", provider="acme", base_url="https://api.acme.ai/v1",
            api_key="sk-abcdefgh", auth_url="https://acme-keys.evil.com"))
    assert refused.value.status == 400
    assert "AUTH_URL_DOMAIN_MISMATCH" in str(refused.value)


def test_a_paused_room_prefers_the_registrations_auth_url():
    from app.services import room_runs as rr

    class _Pool:
        async def fetchrow(self, sql: str, *args: Any) -> Any:
            if "FROM tool_calls" in sql:
                return {"registration": "reg-1", "tool_name": "search", "code": "TOOL_CREDENTIAL_MISSING",
                        "detail": {"resource": "https://mcp.exa.ai/mcp", "scopes": [],
                                   "reason": "no usable credential"}}
            return {"auth_url": "https://dashboard.exa.ai/keys"}

    found = asyncio.run(rr._needs_credential(_Pool(), "00000000-0000-0000-0000-000000000001"))

    assert found["signup_url"] == "https://dashboard.exa.ai/keys"
    assert found["signup_host"] == "dashboard.exa.ai"


def test_the_probe_is_mounted_on_the_deployed_origin():
    from app.mcp_server import rest_routes

    assert "/v1/models/probe" in rest_routes.USER_PREFIXES
    assert rest_routes.is_user_path("/v1/models/probe")
    # The OpenAI-compatible catalogue read must keep reaching the MCP server's own route, not the user app.
    assert not rest_routes.is_user_path("/v1/models")


# --------------------------------------------------------------------------- migration 269


def test_migration_269_is_additive_and_idempotent():
    sql = (Path(__file__).resolve().parents[1] / "db" / "269_tool_and_model_auth_urls.sql").read_text(
        encoding="utf-8")
    for column in ("auth_url", "destination_host", "daily_spend_cap_paise"):
        assert re.search(rf"ADD COLUMN IF NOT EXISTS {column}\b", sql), f"{column} must be additive"
    assert "ALTER TABLE tool_registrations ADD COLUMN IF NOT EXISTS auth_url" in sql
    assert "CREATE INDEX IF NOT EXISTS idx_user_provider_keys_owner_host" in sql
    # The tool_credentials index is guarded because that table may not exist when migrations start.
    assert "DO $$" in sql and "information_schema.columns" in sql
    assert "idx_tool_credentials_owner_host" in sql
    # A second run must not fail: no bare ADD COLUMN / CREATE INDEX / ADD CONSTRAINT.
    assert not re.search(r"ADD COLUMN (?!IF NOT EXISTS)", sql)
    assert not re.search(r"CREATE INDEX (?!IF NOT EXISTS)", sql)
    assert "ADD CONSTRAINT user_provider_keys_daily_cap_nonnegative" in sql
    assert "IF NOT EXISTS (\n        SELECT 1 FROM pg_constraint" in sql
