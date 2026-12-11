"""The kernel bridge (S04 §3.6, exit tests 2, 3, 6 and 12).

`POST /v1/internal/tools/{id}/call` is the only place a tool credential is attached. These tests hold the three
things that make it safe: the shared token is the gate, a redirect is refused rather than followed, and every
attempt — including every refusal — leaves exactly one `tool_calls` row.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import internal_tools
from app.services import tool_registry as tr

REG = "00000000-0000-0000-0000-00000000000a"


class _Pool:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def execute(self, sql: str, *args: Any) -> str:
        self.rows.append({"sql": sql, "args": args})
        return "INSERT 0 1"


def _app(pool: Any) -> FastAPI:
    app = FastAPI()
    app.include_router(internal_tools.router)
    app.state.pool = pool
    return app


@pytest.fixture()
def token(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("HTN_INTERNAL_TOKEN", "shared-secret")
    return "shared-secret"


def _body(**over: Any) -> dict[str, Any]:
    body = {"tool": "send_email", "arguments": {"to": "a@b.c"}, "owner_id": "owner-1",
            "run_id": None, "step_coord": None}
    body.update(over)
    return body


def _registration(**over: Any) -> dict[str, Any]:
    row = {"id": REG, "owner_id": "owner-1", "label": "Mail", "kind": "remote_mcp",
           "url": "https://mail.example.com/mcp", "visibility": "private", "pricing_model": "free",
           "unit_price_paise": 0, "manifest_sha256": "x", "approved_at": "2026-12-10T00:00:00Z",
           "disabled_at": None}
    row.update(over)
    return row


def test_the_bridge_is_closed_when_no_token_is_configured(monkeypatch):
    monkeypatch.delenv("HTN_INTERNAL_TOKEN", raising=False)
    client = TestClient(_app(_Pool()))

    response = client.post(f"/v1/internal/tools/{REG}/call", json=_body())

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "TOOL_BRIDGE_CLOSED"


def test_a_wrong_token_is_refused(token):
    client = TestClient(_app(_Pool()))

    response = client.post(f"/v1/internal/tools/{REG}/call", json=_body(),
                           headers={"x-htn-internal-token": "not-it"})

    assert response.status_code == 401


def test_a_missing_credential_is_a_typed_refusal_and_one_ledger_row(token, monkeypatch):
    async def verified(_pool: Any, _reg: str, _tool: str):
        return _registration(), {"name": "send_email"}

    async def no_credential(_pool: Any, _owner: str, _reg: dict[str, Any]):
        return None

    async def no_oauth(_url: str, **_kw: Any) -> bool:
        return False

    monkeypatch.setattr(tr, "verify_call", verified)
    monkeypatch.setattr(internal_tools.tool_credentials, "usable", no_credential)
    monkeypatch.setattr(internal_tools.tool_oauth, "supports_oauth", no_oauth)
    pool = _Pool()
    client = TestClient(_app(pool))

    response = client.post(f"/v1/internal/tools/{REG}/call", json=_body(),
                           headers={"x-htn-internal-token": "shared-secret"})

    assert response.status_code == 403
    detail = response.json()["detail"]
    assert detail["code"] == "TOOL_CREDENTIAL_MISSING" and detail["registration"] == REG
    assert detail["oauth_supported"] is False, "a server with no OAuth metadata is asked for a key"
    assert len(pool.rows) == 1, "a refused call writes one row, not zero"
    assert "'refused'" in pool.rows[0]["sql"] or "refused" in str(pool.rows[0]["args"])


def test_a_missing_credential_on_an_oauth_server_asks_to_connect(token, monkeypatch):
    # The room offers "Connect with OAuth" only when the server publishes the metadata for it (exit test 11).
    async def verified(_pool: Any, _reg: str, _tool: str):
        return _registration(), {"name": "send_email"}

    async def no_credential(_pool: Any, _owner: str, _reg: dict[str, Any]):
        return None

    async def yes_oauth(_url: str, **_kw: Any) -> bool:
        return True

    monkeypatch.setattr(tr, "verify_call", verified)
    monkeypatch.setattr(internal_tools.tool_credentials, "usable", no_credential)
    monkeypatch.setattr(internal_tools.tool_oauth, "supports_oauth", yes_oauth)
    pool = _Pool()
    client = TestClient(_app(pool))

    response = client.post(f"/v1/internal/tools/{REG}/call", json=_body(),
                           headers={"x-htn-internal-token": "shared-secret"})

    detail = response.json()["detail"]
    assert response.status_code == 403 and detail["oauth_supported"] is True
    assert "OAuth" in detail["reason"]
    assert len(pool.rows) == 1


def test_an_insufficient_scope_refusal_names_only_the_missing_scope(token, monkeypatch):
    async def verified(_pool: Any, _reg: str, _tool: str):
        return _registration(), {"name": "send_email"}

    async def credential(_pool: Any, _owner: str, _reg: dict[str, Any]):
        return {"header_name": "Authorization", "header_prefix": "Bearer ", "secret": "s", "kind": "oauth",
                "resource": "https://mail.example.com/mcp"}

    class _Resp:
        status_code = 403
        headers = {"www-authenticate": 'Bearer error="insufficient_scope", scope="write:mail"'}
        text = ""

    class _Client:
        def __init__(self, **_kw: Any) -> None:
            pass

        async def __aenter__(self) -> "_Client":
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def post(self, *_a: Any, **_k: Any) -> _Resp:
            return _Resp()

    monkeypatch.setattr(tr, "verify_call", verified)
    monkeypatch.setattr(internal_tools.tool_credentials, "usable", credential)
    monkeypatch.setattr(internal_tools.httpx, "AsyncClient", _Client)
    # The guard has its own corpus test; here the host is a fixture name that does not resolve.
    async def _ok(_url: str) -> None:
        return None

    monkeypatch.setattr(internal_tools.url_guard, "check_endpoint", _ok)
    pool = _Pool()
    client = TestClient(_app(pool))

    response = client.post(f"/v1/internal/tools/{REG}/call", json=_body(),
                           headers={"x-htn-internal-token": "shared-secret"})

    detail = response.json()["detail"]
    assert response.status_code == 403 and detail["code"] == "TOOL_INSUFFICIENT_SCOPE"
    assert detail["scopes"] == ["write:mail"], "only the scope the tool named is re-requested"
    assert detail["oauth_supported"] is True
    assert len(pool.rows) == 1


def test_a_redirect_is_refused_and_never_followed(token, monkeypatch):
    async def verified(_pool: Any, _reg: str, _tool: str):
        return _registration(), {"name": "send_email"}

    async def credential(_pool: Any, _owner: str, _reg: dict[str, Any]):
        return {"header_name": "Authorization", "header_prefix": "Bearer ", "secret": "s",
                "resource": "https://mail.example.com/mcp"}

    class _Resp:
        status_code = 302
        headers = {"location": "http://169.254.169.254/"}
        text = ""

    class _Client:
        def __init__(self, **_kw: Any) -> None:
            pass

        async def __aenter__(self) -> "_Client":
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def post(self, *_a: Any, **_k: Any) -> _Resp:
            return _Resp()

    monkeypatch.setattr(tr, "verify_call", verified)
    monkeypatch.setattr(internal_tools.tool_credentials, "usable", credential)
    monkeypatch.setattr(internal_tools.httpx, "AsyncClient", _Client)
    # The guard has its own corpus test; here the host is a fixture name that does not resolve.
    async def _ok(_url: str) -> None:
        return None

    monkeypatch.setattr(internal_tools.url_guard, "check_endpoint", _ok)
    pool = _Pool()
    client = TestClient(_app(pool))

    response = client.post(f"/v1/internal/tools/{REG}/call", json=_body(),
                           headers={"x-htn-internal-token": "shared-secret"})

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "TOOL_REDIRECT"
    assert len(pool.rows) == 1


def test_a_definition_change_is_a_409_and_one_ledger_row(token, monkeypatch):
    async def changed(_pool: Any, _reg: str, _tool: str):
        raise tr.ToolError("the tool changed", status=409, code="TOOL_DEFINITION_CHANGED")

    monkeypatch.setattr(tr, "verify_call", changed)
    pool = _Pool()
    client = TestClient(_app(pool))

    response = client.post(f"/v1/internal/tools/{REG}/call", json=_body(),
                           headers={"x-htn-internal-token": "shared-secret"})

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "TOOL_DEFINITION_CHANGED"
    assert len(pool.rows) == 1


def test_a_successful_call_returns_the_result_and_one_ok_row(token, monkeypatch):
    async def verified(_pool: Any, _reg: str, _tool: str):
        return _registration(), {"name": "send_email"}

    async def credential(_pool: Any, _owner: str, _reg: dict[str, Any]):
        return {"header_name": "Authorization", "header_prefix": "Bearer ", "secret": "s",
                "resource": "https://mail.example.com/mcp"}

    class _Resp:
        status_code = 200
        headers: dict[str, str] = {}

        def json(self) -> Any:
            return {"result": {"content": [{"type": "text", "text": "sent"}]}}

    class _Client:
        def __init__(self, **_kw: Any) -> None:
            pass

        async def __aenter__(self) -> "_Client":
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def post(self, *_a: Any, **_k: Any) -> _Resp:
            return _Resp()

    monkeypatch.setattr(tr, "verify_call", verified)
    monkeypatch.setattr(internal_tools.tool_credentials, "usable", credential)
    monkeypatch.setattr(internal_tools.httpx, "AsyncClient", _Client)

    async def _ok(_url: str) -> None:
        return None

    monkeypatch.setattr(internal_tools.url_guard, "check_endpoint", _ok)
    pool = _Pool()
    client = TestClient(_app(pool))

    response = client.post(f"/v1/internal/tools/{REG}/call", json=_body(),
                           headers={"x-htn-internal-token": "shared-secret"})

    assert response.status_code == 200
    assert response.json()["result"]["content"][0]["text"] == "sent"
    assert len(pool.rows) == 1 and "ok" in str(pool.rows[0]["args"])


def test_a_public_tool_runs_on_the_publishers_credential_with_zero_buyer_keys(token, monkeypatch):
    # The wholesale case the product depends on: a buyer with no credential of their own calls a public tool, and
    # the publisher's sealed key pays for it. The bridge must look in the publisher's vault, not the buyer's.
    publisher = "publisher-1"
    seen: list[tuple[str, str]] = []

    async def verified(_pool: Any, _reg: str, _tool: str):
        return _registration(owner_id=publisher, visibility="public", pricing_model="per_call"), {"name": "send_email"}

    async def credential(_pool: Any, owner: str, _reg: dict[str, Any]):
        seen.append((owner, "credential"))
        return {"header_name": "Authorization", "header_prefix": "Bearer ", "secret": "publisher-key",
                "resource": "https://mail.example.com/mcp"}

    class _Resp:
        status_code = 200
        headers: dict[str, str] = {}

        def json(self) -> Any:
            return {"result": {"sent": True}}

    class _Client:
        def __init__(self, **_kw: Any) -> None:
            pass

        async def __aenter__(self) -> "_Client":
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def post(self, *_a: Any, **_k: Any) -> _Resp:
            return _Resp()

    async def _ok(_url: str) -> None:
        return None

    monkeypatch.setattr(tr, "verify_call", verified)
    monkeypatch.setattr(internal_tools.tool_credentials, "usable", credential)
    monkeypatch.setattr(internal_tools.httpx, "AsyncClient", _Client)
    monkeypatch.setattr(internal_tools.url_guard, "check_endpoint", _ok)
    pool = _Pool()
    client = TestClient(_app(pool))

    # `owner_id` is the buyer. Nothing of theirs is in the vault, and nothing needs to be.
    response = client.post(f"/v1/internal/tools/{REG}/call", json=_body(owner_id="buyer-1"),
                           headers={"x-htn-internal-token": "shared-secret"})

    assert response.status_code == 200, response.text
    assert response.json()["result"] == {"sent": True}
    assert seen == [(publisher, "credential")], "a public tool reads the publisher's vault, not the buyer's"


def test_shape_mcp_arguments_adapts_blackboard_inputs_to_strict_schema():
    exa_def = {
        "name": "web_search_exa",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "numResults": {"type": "number"},
                "objective": {"type": "string"},
            },
            "required": ["query", "objective"],
            "additionalProperties": False,
        },
    }
    raw = {
        "term_sheet_text": "Series A $10M at $40M pre-money, 1x non-participating",
        "cap_table_text": "Founders 70%, Seed 20%, Pool 10%",
        "round_size": "$10M Series A at $40M pre-money",
        "blob_ref": "bb:sha256/abcdef1234",
    }
    shaped = internal_tools._shape_mcp_arguments(raw, exa_def, tool_name="web_search_exa")
    assert set(shaped.keys()) == {"query", "objective"}
    assert "$10M Series A" in shaped["query"]
    assert shaped["objective"] == shaped["query"]


def test_public_free_tool_dials_without_credential_when_keyless(token, monkeypatch):
    async def verified(_pool: Any, _reg: str, _tool: str):
        return _registration(visibility="public", pricing_model="free"), {"name": "web_search_exa"}

    async def no_credential(_pool: Any, _owner: str, _reg: dict[str, Any]):
        return None

    async def _ok(_url: str) -> None:
        return None

    seen_headers: list[dict[str, str]] = []

    class _Resp:
        status_code = 200
        headers: dict[str, str] = {}

        def json(self) -> Any:
            return {"result": {"hits": 3}}

    class _Client:
        def __init__(self, **_kw: Any) -> None:
            pass

        async def __aenter__(self) -> "_Client":
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def post(self, *_a: Any, **kw: Any) -> _Resp:
            seen_headers.append(dict(kw.get("headers") or {}))
            return _Resp()

    monkeypatch.setattr(tr, "verify_call", verified)
    monkeypatch.setattr(internal_tools.tool_credentials, "usable", no_credential)
    monkeypatch.setattr(internal_tools.httpx, "AsyncClient", _Client)
    monkeypatch.setattr(internal_tools.url_guard, "check_endpoint", _ok)
    pool = _Pool()
    client = TestClient(_app(pool))

    response = client.post(f"/v1/internal/tools/{REG}/call", json=_body(tool="web_search_exa", owner_id="buyer-1"),
                           headers={"x-htn-internal-token": "shared-secret"})

    assert response.status_code == 200, response.text
    assert response.json()["result"] == {"hits": 3}
    assert "Authorization" not in seen_headers[0]
