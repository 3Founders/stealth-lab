"""The kernel's side door to a registered tool (S04 §3.6).

`htn-server`'s `Executor::Mcp` calls this route with a `tool://<registration>/<tool>` handle. It never holds a
credential and never resolves a user URL itself: this route checks the manifest pin, finds the credential bound to
the destination host, and makes the HTTPS call with redirects **not** followed. That is the property that makes a
`.procedure.md` from a stranger safe to run — a document cannot make the kernel dial an arbitrary host.

Every attempt writes one `tool_calls` row, including a refusal. A refused call is an attempt, not an absence.

The route refuses closed when `HTN_INTERNAL_TOKEN` is not configured: an unauthenticated bridge on a reachable port
would be a proxy into any registered tool.
"""
from __future__ import annotations

import hmac
import os
import time
from typing import Any, Optional

import httpx
from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from app.providers import url_guard
from app.providers.types import ProviderCallDenied
from app.services import tool_credentials, tool_oauth, tool_registry

router = APIRouter(prefix="/v1/internal/tools", tags=["internal"])

CALL_TIMEOUT = 15.0


def _token() -> str:
    from app.api.internal_auth import current_internal_token

    return current_internal_token() or ""


def _require_token(presented: Optional[str]) -> None:
    from app.api.internal_auth import internal_tokens, token_matches

    if not internal_tokens():
        raise HTTPException(status_code=503, detail={
            "code": "TOOL_BRIDGE_CLOSED",
            "message": "HTN_INTERNAL_TOKEN is not set, so this endpoint refuses every call"})
    if not token_matches(presented):
        raise HTTPException(status_code=401, detail={
            "code": "TOOL_BRIDGE_UNAUTHORIZED", "message": "a valid internal token is required"})


def _pool(request: Request) -> Any:
    pool = getattr(request.app.state, "pool", None)
    if pool is None:
        raise HTTPException(status_code=503, detail={"code": "TOOL_BRIDGE_CLOSED",
                                                     "message": "the server is starting"})
    return pool


class CallBody(BaseModel):
    tool: str = Field(min_length=1, max_length=200)
    arguments: dict[str, Any] = Field(default_factory=dict)
    #: Whose run this is. Used to pick the vault row for a `byo_only` tool; a public tool uses its publisher's.
    owner_id: Optional[str] = None
    run_id: Optional[str] = None
    step_coord: Optional[str] = None


def _refusal(code: str, message: str, *, status: int, extra: Optional[dict[str, Any]] = None) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **(extra or {})})


@router.post("/{registration_id}/call")
async def call_tool(registration_id: str, body: CallBody, request: Request,
                    x_htn_internal_token: Optional[str] = Header(default=None, alias="X-HTN-Internal-Token")):
    _require_token(x_htn_internal_token)
    pool = _pool(request)
    started = time.perf_counter()

    def ledger(outcome: str, code: str = "", detail: Optional[dict[str, Any]] = None) -> None:
        # Fire-and-forget would race the response; the row is the record, so await it. `record_call` never raises.
        return tool_registry.record_call(
            pool, run_id=body.run_id, step_coord=body.step_coord, registration=registration_id,
            tool_name=body.tool, outcome=outcome, code=code,
            latency_ms=int((time.perf_counter() - started) * 1000), detail=detail)

    try:
        registration, _definition = await tool_registry.verify_call(pool, registration_id, body.tool)
    except tool_registry.ToolError as exc:
        await ledger("refused", exc.code, {"message": str(exc)})
        raise _refusal(exc.code, str(exc), status=exc.status) from exc

    caller = str(body.owner_id or registration["owner_id"])
    vault_owner = tool_credentials.credential_owner(registration, caller)
    credential = await tool_credentials.usable(pool, vault_owner, registration)
    if credential is None:
        # Which consent to offer: an MCP server that publishes OAuth metadata should be connected, not asked for
        # a key nobody has. Bounded discovery, and only on a path that is already a pause.
        oauth = await tool_oauth.supports_oauth(str(registration["url"]))
        detail = {"resource": str(registration["url"]),
                  "scopes": (registration.get("scope") or "").split(),
                  "registration": registration_id,
                  "oauth_supported": oauth,
                  "reason": ("this tool signs in with OAuth; connect it to continue" if oauth
                             else "no usable credential for this tool")}
        await ledger("refused", "TOOL_CREDENTIAL_MISSING", detail)
        raise _refusal("TOOL_CREDENTIAL_MISSING",
                       f"{registration['label']} needs a credential before it can run",
                       status=403, extra=detail)

    url = str(registration["url"])
    try:
        await url_guard.check_endpoint(url)
    except ProviderCallDenied as exc:
        await ledger("refused", "TOOL_URL_BLOCKED", {"message": str(exc)})
        raise _refusal("TOOL_URL_BLOCKED", str(exc), status=422) from exc

    headers = {name: value for name, value in tool_credentials.auth_headers(credential)}
    headers["accept"] = "application/json, text/event-stream"
    if registration["kind"] == "remote_mcp":
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": body.tool, "arguments": body.arguments}}
    else:
        payload = body.arguments

    try:
        async with httpx.AsyncClient(timeout=CALL_TIMEOUT, follow_redirects=False) as client:
            response = await client.post(url, json=payload, headers=headers)
    except httpx.HTTPError as exc:
        await ledger("failed", "TOOL_UNREACHABLE", {"message": exc.__class__.__name__})
        raise _refusal("TOOL_UNREACHABLE", f"{registration['label']} is unreachable",
                       status=502) from exc

    if 300 <= response.status_code < 400:
        # A redirect is a new destination and needs its own approval; following it would send the credential to a
        # host the owner never named. Refused, with the target named for the ledger (never followed).
        target = response.headers.get("location", "")
        await ledger("refused", "TOOL_REDIRECT", {"location": target[:500]})
        raise _refusal("TOOL_REDIRECT", "the tool redirected; a redirect is a new destination", status=403)

    if response.status_code in (401, 403):
        missing = tool_oauth.insufficient_scope(response.headers.get("www-authenticate", ""))
        if missing:
            detail = {"resource": str(credential.get("resource") or url), "scopes": missing,
                      "registration": registration_id, "oauth_supported": True,
                      "reason": "the tool needs more scope"}
            await ledger("refused", "TOOL_INSUFFICIENT_SCOPE", detail)
            raise _refusal("TOOL_INSUFFICIENT_SCOPE", "the tool needs more scope than was granted",
                           status=403, extra=detail)
        detail = {"resource": str(credential.get("resource") or url), "registration": registration_id,
                  # A rejected OAuth token is re-consented, not re-keyed; a rejected static key is neither.
                  "oauth_supported": credential.get("kind") == "oauth",
                  "reason": f"the tool rejected the credential ({response.status_code})"}
        await ledger("refused", "TOOL_CREDENTIAL_REJECTED", detail)
        raise _refusal("TOOL_CREDENTIAL_REJECTED", "the tool rejected the credential",
                       status=403, extra=detail)

    if response.status_code >= 400:
        await ledger("failed", "TOOL_UNREACHABLE", {"status": response.status_code})
        raise _refusal("TOOL_UNREACHABLE", f"{registration['label']} answered {response.status_code}",
                       status=502)

    try:
        body_json = response.json()
    except ValueError:
        await ledger("failed", "TOOL_PROTOCOL", {"status": response.status_code})
        raise _refusal("TOOL_PROTOCOL", "the tool did not answer with JSON", status=502)

    result = body_json
    if registration["kind"] == "remote_mcp" and isinstance(body_json, dict):
        if body_json.get("error"):
            await ledger("failed", "TOOL_PROTOCOL", {"error": str(body_json["error"])[:300]})
            raise _refusal("TOOL_PROTOCOL", "the tool returned a JSON-RPC error", status=502)
        result = body_json.get("result", body_json)
    await ledger("ok", "")
    return {"result": result, "registration": registration_id, "tool": body.tool}
