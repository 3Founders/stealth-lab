"""The credential vault and OAuth binding (S04 §3.4, exit tests 3, 10 and 11).

The two failures these tests exist for are confused deputy and token passthrough: a secret bound to one host sent
to another, and a token minted for one MCP server replayed against a second. Both are refused at write time, so the
two facts cannot disagree later.
"""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from app.config import settings
from app.services import secret_box, tool_credentials as tc, tool_oauth as to

KEY = base64.b64encode(b"k" * 32).decode()


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "org_key_encryption_key", KEY, raising=False)


class _Resp:
    def __init__(self, body: Any, status: int = 200, headers: dict[str, str] | None = None) -> None:
        self._body = body
        self.status_code = status
        self.headers = headers or {}

    def json(self) -> Any:
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class _Client:
    def __init__(self, pages: list[Any]) -> None:
        self.pages = list(pages)
        self.urls: list[str] = []
        self.closed = False

    async def get(self, url: str, **_kw: Any) -> _Resp:
        self.urls.append(url)
        return _Resp(self.pages.pop(0))

    async def aclose(self) -> None:
        self.closed = True


# --------------------------------------------------------------------------- the vault


def test_the_destination_is_a_host_not_a_prefix():
    assert tc.destination_host("https://API.example.com/mcp?x=1") == "api.example.com"


def test_a_resource_on_another_host_is_refused():
    with pytest.raises(tc.CredentialError) as mismatch:
        tc._clean_resource("https://other.example.com", "api.example.com")

    assert mismatch.value.code == "TOOL_RESOURCE_MISMATCH"


def test_a_resource_on_the_same_host_is_kept():
    assert tc._clean_resource("https://api.example.com/mcp", "api.example.com") == "https://api.example.com/mcp"


def test_a_public_tool_uses_its_publishers_credential_but_byo_does_not():
    public = {"owner_id": "publisher", "visibility": "public", "pricing_model": "per_call"}
    byo = {"owner_id": "publisher", "visibility": "public", "pricing_model": "byo_only"}
    private = {"owner_id": "owner", "visibility": "private", "pricing_model": "free"}

    assert tc.credential_owner(public, "buyer") == "publisher", "zero buyer keys is the point of a public tool"
    assert tc.credential_owner(byo, "buyer") == "buyer"
    assert tc.credential_owner(private, "buyer") == "buyer"


class _VaultPool:
    def __init__(self, registration: dict[str, Any], credential: dict[str, Any] | None = None) -> None:
        self.registration = registration
        self.credential = credential
        self.inserted: dict[str, Any] = {}

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        if "FROM tool_registrations" in sql:
            return self.registration
        if sql.lstrip().startswith("INSERT INTO tool_credentials"):
            self.inserted = {"args": args}
            return {"id": args[0], "destination_host": args[3], "kind": args[4], "scope": args[9],
                    "resource": args[10], "key_hint": args[12], "token_expires_at": args[11]}
        if "FROM tool_credentials" in sql:
            return self.credential
        raise AssertionError(sql[:60])


def test_a_secret_is_sealed_and_never_returned():
    pool = _VaultPool({"id": "reg-1", "owner_id": "owner-1", "url": "https://api.example.com/mcp",
                       "visibility": "private", "pricing_model": "free"})

    saved = asyncio.run(tc.put_credential(pool, "owner-1", "reg-1", "sk-live-1234"))

    assert "sk-live-1234" not in str(saved)
    assert saved["key_hint"] == "1234"
    sealed = pool.inserted["args"][7]
    assert sealed.decode("utf-8").startswith("v1."), "the column holds secret_box ciphertext, not the key"


def test_a_usable_credential_decrypts_and_a_moved_row_does_not():
    sealed = secret_box.seal("sk-live", org_id="owner-1", connection_id="cred-1")
    row = {"id": "cred-1", "owner_id": "owner-1", "registration_id": "reg-1", "destination_host": "api.example.com",
           "kind": "header", "header_name": "Authorization", "header_prefix": "Bearer ",
           "ciphertext": sealed, "refresh_ciphertext": None, "scope": "", "resource": "",
           "token_expires_at": None, "key_hint": "live"}

    found = asyncio.run(tc.usable(_VaultPool({}, row), "owner-1",
                                  {"id": "reg-1", "url": "https://api.example.com/mcp"}))
    assert found and found["secret"] == "sk-live"
    assert tc.auth_headers(found) == [("Authorization", "Bearer sk-live")]

    moved = {**row, "owner_id": "someone-else"}
    assert asyncio.run(tc.usable(_VaultPool({}, moved), "someone-else",
                                 {"id": "reg-1", "url": "https://api.example.com/mcp"})) is None


def test_a_credential_for_another_host_is_not_used():
    """Exit test 3: a credential bound to api.example.com is not sent when the tool URL is elsewhere."""
    sealed = secret_box.seal("sk-live", org_id="owner-1", connection_id="cred-1")
    row = {"id": "cred-1", "owner_id": "owner-1", "registration_id": "reg-1",
           "destination_host": "api.example.com", "kind": "header", "header_name": "Authorization",
           "header_prefix": "Bearer ", "ciphertext": sealed, "refresh_ciphertext": None, "scope": "",
           "resource": "", "token_expires_at": None, "key_hint": "live"}

    class _HostPool(_VaultPool):
        async def fetchrow(self, sql: str, *args: Any) -> Any:
            if "FROM tool_credentials" in sql and args[2] != "api.example.com":
                return None
            return await super().fetchrow(sql, *args)

    moved = asyncio.run(tc.usable(_HostPool({}, row), "owner-1",
                                  {"id": "reg-1", "url": "https://other.example.com/mcp"}))
    assert moved is None


def test_an_expired_token_with_no_refresh_is_missing_not_unauthenticated():
    row = {"id": "cred-1", "owner_id": "owner-1", "registration_id": "reg-1", "destination_host": "api.example.com",
           "kind": "oauth", "header_name": "Authorization", "header_prefix": "Bearer ",
           "ciphertext": "v1.x", "refresh_ciphertext": None, "scope": "read", "resource": "",
           "token_expires_at": datetime.now(timezone.utc) - timedelta(minutes=1), "key_hint": ""}

    assert asyncio.run(tc.usable(_VaultPool({}, row), "owner-1",
                                 {"id": "reg-1", "url": "https://api.example.com/mcp"})) is None


# --------------------------------------------------------------------------- OAuth


def test_pkce_is_s256_and_a_legal_verifier():
    verifier, challenge = to.pkce_pair()
    import hashlib

    assert 43 <= len(verifier) <= 128
    assert challenge == base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def test_insufficient_scope_asks_for_exactly_the_missing_scope():
    header = 'Bearer error="insufficient_scope", scope="write:mail read:profile"'
    assert to.insufficient_scope(header) == ["write:mail", "read:profile"]
    assert to.insufficient_scope('Bearer error="invalid_token"') is None
    assert to.insufficient_scope("") is None


def test_discovery_is_server_derived_and_every_url_is_guarded():
    client = _Client([
        {"resource": "https://mcp.example.com", "authorization_servers": ["https://auth.example.com"],
         "scopes_supported": ["read"]},
        {"authorization_endpoint": "https://auth.example.com/authorize",
         "token_endpoint": "https://auth.example.com/token",
         "code_challenge_methods_supported": ["S256"]},
    ])

    meta = asyncio.run(to.discover("https://mcp.example.com", client=client))

    assert meta["authorization_endpoint"] == "https://auth.example.com/authorize"
    assert meta["resource"] == "https://mcp.example.com"
    assert client.urls[0].startswith("https://mcp.example.com/.well-known/oauth-protected-resource")


def test_discovery_refuses_an_authorization_server_on_a_private_address():
    client = _Client([{"authorization_servers": ["http://10.0.0.1"]}])

    with pytest.raises(to.OAuthError) as blocked:
        asyncio.run(to.discover("https://mcp.example.com", client=client))

    assert blocked.value.code == "TOOL_URL_BLOCKED"


def test_the_authorization_url_binds_the_resource_and_uses_pkce(monkeypatch):
    monkeypatch.setenv("TOOL_OAUTH_CLIENT_ID", "kell")
    meta = {"authorization_endpoint": "https://auth.example.com/authorize"}

    url = to.authorization_url(meta, redirect_uri="https://kell.example/cb",
                               resource="https://mcp.example.com", scopes=["read"],
                               state="s", challenge="c")

    assert "resource=https%3A%2F%2Fmcp.example.com" in url
    assert "code_challenge_method=S256" in url and "client_id=kell" in url
