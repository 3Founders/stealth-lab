"""The user-facing tool registry: register, approve, discover, and give a credential.

Every route is authenticated as the person, and every write is scoped to them. The one thing this file does not do
is call a tool: that is `internal_tools.py`, behind the shared kernel token, because a call must not be something a
browser can make with a user's credential attached.
"""
from __future__ import annotations

import os
from typing import Any, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.deps import require_authenticated_user
from app.services import tool_credentials, tool_oauth, tool_registry
from app.services.auth_context import AuthContext

router = APIRouter(prefix="/v1/tools", tags=["tools"])


def _pool(request: Request) -> Any:
    pool = getattr(request.app.state, "pool", None)
    if pool is None:
        raise HTTPException(status_code=503, detail="the server is starting; retry shortly")
    return pool


def _refuse(exc: Exception) -> HTTPException:
    status = getattr(exc, "status", 400)
    code = getattr(exc, "code", "TOOL_REFUSED")
    return HTTPException(status_code=status, detail={"code": code, "message": str(exc)})


class RegisterBody(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    kind: str = "remote_mcp"
    url: str = Field(min_length=1, max_length=2000)
    visibility: str = "private"
    pricing_model: str = "free"
    unit_price_paise: int = Field(default=0, ge=0)


class CredentialBody(BaseModel):
    secret: str = Field(min_length=1, max_length=tool_credentials.MAX_SECRET)
    kind: str = "header"
    header_name: str = "Authorization"
    header_prefix: str = "Bearer "
    scope: str = ""
    resource: str = ""


class OAuthStartBody(BaseModel):
    redirect_uri: str = Field(min_length=1, max_length=2000)
    scopes: Optional[list[str]] = None


@router.post("/registrations", status_code=201)
async def create_registration(body: RegisterBody, request: Request,
                              principal: AuthContext = Depends(require_authenticated_user)):
    try:
        return await tool_registry.register(
            _pool(request), principal.subject, label=body.label, kind=body.kind, url=body.url,
            visibility=body.visibility, pricing_model=body.pricing_model,
            unit_price_paise=body.unit_price_paise)
    except tool_registry.ToolError as exc:
        raise _refuse(exc) from exc


@router.get("/registrations")
async def my_registrations(request: Request, principal: AuthContext = Depends(require_authenticated_user)):
    found = await tool_registry.discover(_pool(request), principal.subject)
    return {"registrations": [r for r in found if r["mine"]]}


@router.post("/registrations/{registration_id}/approve")
async def approve_registration(registration_id: str, request: Request,
                               principal: AuthContext = Depends(require_authenticated_user)):
    try:
        return await tool_registry.approve(_pool(request), principal.subject, registration_id)
    except tool_registry.ToolError as exc:
        raise _refuse(exc) from exc


@router.post("/registrations/{registration_id}/check")
async def check_registration(registration_id: str, request: Request,
                             principal: AuthContext = Depends(require_authenticated_user)):
    """Whether the live manifest still matches the approved one. Read-only; approving is a separate call."""
    try:
        return await tool_registry.check_registration(_pool(request), principal.subject, registration_id)
    except tool_registry.ToolError as exc:
        raise _refuse(exc) from exc


@router.get("/discover")
async def discover(request: Request, q: str = "",
                   principal: AuthContext = Depends(require_authenticated_user)):
    return {"tools": await tool_registry.discover(_pool(request), principal.subject, q)}


@router.post("/{registration_id}/credentials")
async def put_credential(registration_id: str, body: CredentialBody, request: Request,
                         principal: AuthContext = Depends(require_authenticated_user)):
    pool = _pool(request)
    try:
        saved = await tool_credentials.put_credential(
            pool, principal.subject, registration_id, body.secret, kind=body.kind,
            header_name=body.header_name, header_prefix=body.header_prefix,
            scope=body.scope, resource=body.resource)
    except tool_credentials.CredentialError as exc:
        raise _refuse(exc) from exc
    woken = await _wake_paused_runs(pool, principal.subject, registration_id)
    return {**saved, "resumed_runs": woken}


@router.post("/{registration_id}/oauth/start")
async def oauth_start(registration_id: str, body: OAuthStartBody, request: Request,
                      principal: AuthContext = Depends(require_authenticated_user)):
    try:
        return await tool_oauth.start(_pool(request), principal.subject, registration_id,
                                      redirect_uri=body.redirect_uri, scopes=body.scopes)
    except tool_oauth.OAuthError as exc:
        raise _refuse(exc) from exc


@router.get("/oauth/callback")
async def oauth_callback(request: Request, state: str = "", code: str = "",
                         principal: AuthContext = Depends(require_authenticated_user)):
    if not state or not code:
        raise HTTPException(status_code=400, detail={"code": "TOOL_OAUTH_INVALID", "message": "state and code are required"})
    try:
        saved = await tool_oauth.finish(_pool(request), state, code)
    except tool_oauth.OAuthError as exc:
        raise _refuse(exc) from exc
    # A consent is a credential too: the runs that parked on this tool resume the same way a pasted key resumes
    # them, through the kernel's callback route (S04 §3.5, exit tests 8 and 11).
    registration_id = str(saved.pop("registration_id", "") or "")
    woken = (await _wake_paused_runs(_pool(request), principal.subject, registration_id)
             if registration_id else 0)
    return {**saved, "resumed_runs": woken}


async def _wake_paused_runs(pool: Any, owner_id: str, registration_id: str) -> int:
    """Resume the runs that parked waiting for this credential (S04 §3.5).

    A credential pause parks the room on an S01 callback row; posting the credential is the answer. The row is the
    authority (the kernel wrote it), so this reads it and calls the kernel's callback route. Best effort: a run that
    cannot be woken still sees the credential on its next attempt, and the response says how many were resumed.
    """
    base = (os.environ.get("HTN_KERNEL_URL") or "").strip().rstrip("/")
    token = (os.environ.get("HTN_INTERNAL_TOKEN") or "").strip()
    if not base or not token:
        return 0
    try:
        rows = await pool.fetch(
            """SELECT DISTINCT c.run_id, c.coord, c.callback_id
                 FROM way_run_callbacks c
                 JOIN tool_calls t ON t.run_id = substring(c.run_id from 5)::uuid
                WHERE t.registration = $1::uuid
                  AND t.code IN ('TOOL_CREDENTIAL_MISSING', 'TOOL_CREDENTIAL_REJECTED',
                                 'TOOL_INSUFFICIENT_SCOPE')
                  AND c.consumed_at IS NULL AND c.answered_at IS NULL""",
            str(registration_id))
    except Exception:  # noqa: BLE001 -- an older database without the callback columns: nothing to wake
        return 0
    woken = 0
    for row in rows:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.post(
                    f"{base}/api/rooms/{row['run_id']}/steps/{row['coord']}/human-callback",
                    json={"callback_id": row["callback_id"], "payload": {}},
                    headers={"X-HTN-Subject": owner_id, "X-HTN-Tenant": owner_id,
                             "X-HTN-Internal-Token": token})
            if response.status_code < 400:
                woken += 1
        except httpx.HTTPError:
            continue
    return woken
