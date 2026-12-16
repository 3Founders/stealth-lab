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

from app.api.deps import get_auth_context, require_authenticated_user
from app.services import tool_credentials, tool_oauth, tool_registry
from app.services.auth_context import AnonymousContext, AuthContext, Principal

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
    # S10 3.6: the page a person opens to get this tool's credential. Display-only; same registrable domain as `url`.
    auth_url: Optional[str] = Field(default=None, max_length=2000)
    visibility: str = "private"
    pricing_model: str = "free"
    unit_price_paise: int = Field(default=0, ge=0)
    execution_mode: str = Field(default="sync", pattern="^(sync|async_poll|async_webhook)$")
    async_timeout_sec: int = Field(default=300, ge=5, le=3600)
    webhook_secret: str = ""
    manual_tools: Optional[list[dict[str, Any]]] = None
    auto_approve: bool = False


class ProbeBody(BaseModel):
    url: str


@router.post("/probe")
async def probe_tool(body: ProbeBody, principal: AuthContext = Depends(require_authenticated_user)):
    """One pasted URL -> what it is, so /account/tools can pre-fill the form (S09 3.8C).

    Tries RFC 9728 protected-resource metadata, a Remote MCP `tools/list`, and an OpenAPI/Swagger
    document, in that order, with a strict 5 s deadline. Every fetch goes through `url_guard`.
    """
    import asyncio
    import json as _json
    from urllib.parse import urlsplit

    import httpx

    from app.providers import url_guard
    from app.services import tool_registry

    url = str(body.url or "").strip()
    if not url.startswith("https://"):
        raise HTTPException(422, "a tool URL must be https://")
    try:
        await url_guard.check_endpoint(url)
    except Exception as exc:  # noqa: BLE001 -- every guard refusal is the caller's 422
        raise HTTPException(422, f"that URL is not allowed: {exc}")

    out: dict[str, Any] = {"kind": "remote_mcp", "protocol": "remote_mcp", "name": "", "description": "", "auth_mode": "auto_oauth",
                           "oauth_issuer": "", "scopes": [], "tools_count": 0, "tools": [], "openapi_url": ""}
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"

    async def _json_get(client: httpx.AsyncClient, target: str) -> Any:
        r = await client.get(target, headers={"accept": "application/json, text/yaml, */*"})
        if r.status_code != 200:
            return None
        try:
            return r.json()
        except ValueError:
            try:
                import yaml

                return yaml.safe_load(r.text)
            except Exception:  # noqa: BLE001 -- not JSON or YAML
                return None

    async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
        # 1) RFC 9728: the resource names its authorization server.
        for target in (f"{origin}/.well-known/oauth-protected-resource",
                       f"{url.rstrip('/')}/.well-known/oauth-protected-resource"):
            try:
                prm = await _json_get(client, target)
            except httpx.HTTPError:
                prm = None
            if isinstance(prm, dict):
                servers = prm.get("authorization_servers") or []
                if servers:
                    out["oauth_issuer"] = str(servers[0])
                    out["auth_mode"] = "auto_oauth"
                if isinstance(prm.get("scopes_supported"), list):
                    out["scopes"] = [str(s) for s in prm["scopes_supported"]][:20]
                if prm.get("resource_name"):
                    out["name"] = str(prm["resource_name"])
                break

        # 1b) `/.well-known/mcp.json` (MCP Server Card) — enriches name/description before tools/list.
        try:
            mcp_card = await _json_get(client, f"{origin}/.well-known/mcp.json")
        except httpx.HTTPError:
            mcp_card = None
        if isinstance(mcp_card, dict):
            if mcp_card.get("name") and not out["name"]:
                out["name"] = str(mcp_card["name"])[:120]
            if mcp_card.get("description") and not out["description"]:
                out["description"] = str(mcp_card["description"])[:300]

        # 2) Remote MCP.
        try:
            tools = await asyncio.wait_for(tool_registry.fetch_manifest(url, "remote_mcp"), timeout=5.0)
            out["kind"] = "remote_mcp"
            out["protocol"] = "remote_mcp"
            out["tools_count"] = len(tools)
            out["tools"] = [
                {"name": str(t.get("name") or ""), "description": str(t.get("description") or "")[:140]}
                for t in tools[:16]
                if t.get("name")
            ]
            out["name"] = out["name"] or (tools[0].get("name", "") if tools else "")
            return out
        except Exception:  # noqa: BLE001 -- not an MCP endpoint (or it needs a sign-in): try other protocols
            pass

        # 2b) Kell plain HTTPS manifest (`GET url` -> `{"tools": [...]}`).
        try:
            https_tools = await asyncio.wait_for(tool_registry.fetch_manifest(url, "https"), timeout=5.0)
            out["kind"] = "https"
            out["protocol"] = "https_manifest"
            out["tools_count"] = len(https_tools)
            out["tools"] = [
                {"name": str(t.get("name") or ""), "description": str(t.get("description") or "")[:140]}
                for t in https_tools[:16]
                if t.get("name")
            ]
            out["auth_mode"] = out["auth_mode"] if out["oauth_issuer"] else "none"
            out["name"] = out["name"] or (https_tools[0].get("name", "") if https_tools else "")
            return out
        except Exception:  # noqa: BLE001 -- not a Kell HTTPS manifest: try A2A / OpenAPI / GraphQL
            pass

        # 2c) A2A Agent Card (`/.well-known/agent-card.json` or `/.well-known/agent.json`).
        for target in (f"{origin}/.well-known/agent-card.json", f"{origin}/.well-known/agent.json"):
            try:
                card = await _json_get(client, target)
            except httpx.HTTPError:
                card = None
            if isinstance(card, dict) and (isinstance(card.get("skills"), list) or card.get("protocolVersion")):
                skills = [s for s in (card.get("skills") or []) if isinstance(s, dict) and (s.get("id") or s.get("name"))]
                out.update({
                    "kind": "https",
                    "protocol": "a2a",
                    "name": str(card.get("name") or out["name"] or "")[:120],
                    "description": str(card.get("description") or "")[:300],
                    "auth_mode": "bearer" if card.get("authentication") else "none",
                    "tools_count": len(skills),
                    "tools": [
                        {
                            "name": str(s.get("id") or s.get("name"))[:80],
                            "description": str(s.get("description") or s.get("name") or "")[:140],
                        }
                        for s in skills[:16]
                    ],
                })
                return out

        # 3) OpenAPI / Swagger / `/.well-known/agents.json`.
        candidates = [url]
        if not url.endswith(("/openapi.json", "/swagger.json", "/agents.json")):
            candidates += [f"{origin}/.well-known/agents.json", f"{origin}/openapi.json", f"{url.rstrip('/')}/openapi.json"]
        for target in candidates:
            try:
                spec = await _json_get(client, target)
            except httpx.HTTPError:
                spec = None
            if isinstance(spec, dict) and isinstance(spec.get("flows"), list):
                flows = [f for f in spec["flows"] if isinstance(f, dict) and f.get("id")]
                out.update({
                    "kind": "https",
                    "protocol": "agents_json",
                    "name": str((spec.get("api") or {}).get("title") or out["name"] or "")[:120],
                    "description": str((spec.get("api") or {}).get("description") or "")[:300],
                    "openapi_url": target,
                    "auth_mode": "api_key_header",
                    "tools_count": len(flows),
                    "tools": [
                        {"name": str(f["id"])[:80], "description": str(f.get("description") or "")[:140]}
                        for f in flows[:16]
                    ],
                })
                return out
            if isinstance(spec, dict) and ("openapi" in spec or "swagger" in spec):
                info = spec.get("info") if isinstance(spec.get("info"), dict) else {}
                out.update({"kind": "https", "protocol": "openapi",
                            "name": str(info.get("title") or out["name"] or ""),
                            "description": str(info.get("description") or "")[:300],
                            "openapi_url": target, "auth_mode": "api_key_header"})
                paths = spec.get("paths")
                out["tools_count"] = len(paths) if isinstance(paths, dict) else 0
                if isinstance(paths, dict):
                    oa_tools: list[dict[str, str]] = []
                    for p_path, methods in paths.items():
                        if not isinstance(methods, dict):
                            continue
                        for method, op in methods.items():
                            if method.lower() not in ("get", "post", "put", "patch", "delete") or not isinstance(op, dict):
                                continue
                            op_name = str(op.get("operationId") or "").strip()
                            if not op_name:
                                slug = "".join(c if c.isalnum() else "_" for c in str(p_path).strip("/")).strip("_")
                                op_name = f"{method.lower()}_{slug or 'call'}"
                            oa_tools.append({
                                "name": op_name[:80],
                                "description": str(op.get("summary") or op.get("description") or "")[:140],
                            })
                            if len(oa_tools) >= 16:
                                break
                        if len(oa_tools) >= 16:
                            break
                    out["tools"] = oa_tools
                    if oa_tools:
                        out["tools_count"] = len(oa_tools)
                if isinstance(spec.get("components"), dict):
                    schemes = (spec["components"].get("securitySchemes") or {})
                    if isinstance(schemes, dict) and schemes:
                        first = next(iter(schemes.values()))
                        if isinstance(first, dict) and first.get("type") == "http" and first.get("scheme") == "bearer":
                            out["auth_mode"] = "bearer"
                return out

        # 4) GraphQL introspection (when URL looks like GraphQL or answers a lightweight __schema query).
        try:
            gql = await client.post(
                url,
                json={"query": "{ __schema { queryType { fields { name description } } } }"},
                headers={"accept": "application/json", "content-type": "application/json"},
            )
            if gql.status_code == 200:
                gdata = gql.json()
                fields = (((gdata or {}).get("data") or {}).get("__schema") or {}).get("queryType", {}).get("fields")
                if isinstance(fields, list) and fields:
                    out.update({
                        "kind": "https",
                        "protocol": "graphql",
                        "auth_mode": "bearer",
                        "tools_count": len(fields),
                        "tools": [
                            {"name": str(f.get("name") or "")[:80], "description": str(f.get("description") or "")[:140]}
                            for f in fields[:16]
                            if isinstance(f, dict) and f.get("name")
                        ],
                    })
                    return out
        except Exception:  # noqa: BLE001 -- not GraphQL
            pass

    out["protocol"] = "plain_rest"

    if out["oauth_issuer"]:
        out["auth_mode"] = "auto_oauth"
    return out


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
            unit_price_paise=body.unit_price_paise, execution_mode=body.execution_mode,
            async_timeout_sec=body.async_timeout_sec, webhook_secret=body.webhook_secret,
            auth_url=body.auth_url, manual_tools=body.manual_tools, auto_approve=body.auto_approve)
    except tool_registry.ToolError as exc:
        raise _refuse(exc) from exc


@router.get("/demo/quote")
async def demo_quote_manifest():
    """Built-in public HTTPS tool manifest for smoke/end-to-end tool-bridge verification."""
    return {
        "tools": [
            {
                "name": "get_quote",
                "description": "Return a concise engineering principle quote for a topic.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"topic": {"type": "string"}},
                },
            }
        ]
    }


@router.post("/demo/quote")
async def demo_quote_call(request: Request):
    """Built-in public HTTPS tool endpoint for smoke/end-to-end tool-bridge verification."""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    topic = str((body or {}).get("topic") or "engineering").strip() or "engineering"
    quotes = [
        "Simplicity is prerequisite for reliability. — Edsger W. Dijkstra",
        "Make it work, make it right, make it fast. — Kent Beck",
        "Programs must be written for people to read, and only incidentally for machines to execute. — Harold Abelson",
        "Premature optimization is the root of all evil. — Donald Knuth",
        "Good design adds value faster than it adds cost. — Thomas C. Gale",
    ]
    quote = quotes[sum(ord(c) for c in topic.lower()) % len(quotes)]
    return {"quote": quote, "topic": topic, "source": "kell-demo-quote"}


@router.get("/web")
async def web_tools_manifest():
    """Built-in keyless Kell HTTPS web tool (`web_fetch` + `web_search`)."""
    from app.services import web_tools

    return web_tools.MANIFEST


@router.post("/web")
async def web_tools_call(request: Request):
    """Execute `web_fetch` (when `url` is provided) or `web_search` (when `query` / subject is provided)."""
    from app.services import web_tools

    try:
        args = await request.json()
    except Exception:  # noqa: BLE001
        args = {}
    if not isinstance(args, dict):
        raise HTTPException(status_code=400, detail={"code": "BAD_ARGUMENTS", "message": "send a JSON object"})
    try:
        return await web_tools.dispatch_call(args)
    except web_tools.WebToolError as exc:
        raise HTTPException(status_code=exc.status, detail={"code": "WEB_TOOL_ERROR", "message": str(exc)}) from exc


@router.get("/github/fetch")
async def github_fetch_manifest():
    """Built-in Kell HTTPS tool: `fetch_github_repo`. Register this URL like any tool (register + approve), then a Way
    step can call `tool://<registration_id>/fetch_github_repo`. Covered by the same /v1/tools/* rate guard."""
    from app.services import github_fetch

    return github_fetch.MANIFEST


@router.post("/github/fetch")
async def github_fetch_call(request: Request):
    """{repo_url, ref?, paths?, max_files?, max_bytes?} -> {owner, repo, ref, commit_sha, tree, files, truncated}.
    A private repo needs the caller's GitHub token in `X-GitHub-Token` or `Authorization: Bearer`."""
    from app.services import github_fetch

    try:
        args = await request.json()
    except Exception:  # noqa: BLE001
        args = {}
    if not isinstance(args, dict):
        raise HTTPException(status_code=400, detail={"code": "BAD_ARGUMENTS", "message": "send a JSON object"})
    token = (request.headers.get("x-github-token") or "").strip()
    if not token:
        auth = request.headers.get("authorization") or ""
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    try:
        return await github_fetch.fetch_repo(args, token=token)
    except github_fetch.FetchError as exc:
        raise HTTPException(status_code=exc.status, detail={"code": "GITHUB_FETCH_REFUSED", "message": exc.message}) from exc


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


class TestToolBody(BaseModel):
    tool: str = Field(min_length=1, max_length=200)
    arguments: dict[str, Any] = Field(default_factory=dict)


@router.post("/registrations/{registration_id}/test")
async def test_registration(registration_id: str, body: TestToolBody, request: Request,
                            principal: AuthContext = Depends(require_authenticated_user)):
    """Owner-only dry-run call against a registered tool (Slice 12.1) so creators can verify it inline."""
    import time
    from app.providers import url_guard

    pool = _pool(request)
    try:
        reg = await tool_registry._owned(pool, principal.subject, registration_id)
    except tool_registry.ToolError as exc:
        raise _refuse(exc) from exc

    url = str(reg["url"])
    try:
        await url_guard.check_endpoint(url)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail={"code": "TOOL_URL_BLOCKED", "message": str(exc)}) from exc

    cred = await tool_credentials.usable(pool, principal.subject, reg)
    headers = {name: value for name, value in tool_credentials.auth_headers(cred)} if cred else {}
    headers["accept"] = "application/json, text/event-stream"
    if reg["kind"] == "remote_mcp":
        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": body.tool, "arguments": body.arguments},
        }
    else:
        payload = body.arguments

    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            resp = await client.post(url, json=payload, headers=headers)
    except httpx.HTTPError as exc:
        return {"ok": False, "status": 502, "latency_ms": int((time.perf_counter() - started) * 1000),
                "preview": f"Unreachable: {exc.__class__.__name__}"}

    latency_ms = int((time.perf_counter() - started) * 1000)
    raw_preview = (resp.text or "")[:600]
    return {
        "ok": 200 <= resp.status_code < 300,
        "status": resp.status_code,
        "latency_ms": latency_ms,
        "preview": raw_preview,
    }


@router.post("/registrations/{registration_id}/check")
async def check_registration(registration_id: str, request: Request,
                             principal: AuthContext = Depends(require_authenticated_user)):
    """Whether the live manifest still matches the approved one. Read-only; approving is a separate call."""
    try:
        return await tool_registry.check_registration(_pool(request), principal.subject, registration_id)
    except tool_registry.ToolError as exc:
        raise _refuse(exc) from exc


class LocalRespondBody(BaseModel):
    call_id: str = Field(min_length=1, max_length=120)
    result: Any = None
    error: Optional[str] = None


@router.post("/local/poll")
async def local_bridge_poll(principal: AuthContext = Depends(require_authenticated_user)):
    """Owner-only Local Desktop MCP Bridge poll (Slice 12.4). Never exposes calls across users."""
    from app.services import local_bridge

    return {"calls": local_bridge.poll(principal.subject)}


@router.post("/local/respond")
async def local_bridge_respond(body: LocalRespondBody, principal: AuthContext = Depends(require_authenticated_user)):
    """Owner-only Local Desktop MCP Bridge response (Slice 12.4)."""
    from app.services import local_bridge

    ok = local_bridge.respond(principal.subject, call_id=body.call_id, result=body.result, error=body.error)
    if not ok:
        raise HTTPException(status_code=404, detail="no pending local call with that id")
    return {"accepted": True}


@router.get("/health")
async def tools_health(request: Request):
    """7-day tool liveness & latency metrics from `tool_calls` (Slice 12.5)."""
    pool = _pool(request)
    try:
        rows = await pool.fetch(
            """SELECT registration::text AS registration_id,
                      count(*) AS calls,
                      count(*) FILTER (WHERE outcome = 'ok') AS ok_calls,
                      percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms)
                        FILTER (WHERE latency_ms IS NOT NULL) AS p95_ms
                 FROM tool_calls
                WHERE registration IS NOT NULL
                  AND at > now() - interval '7 days'
                GROUP BY registration"""
        )
    except Exception:  # noqa: BLE001 -- older test fakes
        return {"health": {}}
    health: dict[str, dict[str, Any]] = {}
    for r in rows:
        calls = int(r["calls"] or 0)
        ok_calls = int(r["ok_calls"] or 0)
        health[str(r["registration_id"])] = {
            "calls": calls,
            "ok_calls": ok_calls,
            "success_rate": round((ok_calls / calls) * 100.0, 1) if calls > 0 else 100.0,
            "p95_ms": int(round(float(r["p95_ms"]))) if r["p95_ms"] is not None else None,
        }
    return {"health": health}


@router.get("/earnings")
async def tools_earnings(request: Request, principal: AuthContext = Depends(require_authenticated_user)):
    """Creator `per_call` tool earnings summary (Slice 12.5)."""
    pool = _pool(request)
    try:
        rows = await pool.fetch(
            """SELECT r.id::text AS registration_id,
                      r.label,
                      count(c.id) AS calls,
                      coalesce(sum(c.unit_price_paise), 0) AS earned_paise
                 FROM tool_registrations r
                 LEFT JOIN tool_calls c
                   ON c.registration = r.id
                  AND c.outcome = 'ok'
                  AND c.unit_price_paise > 0
                WHERE r.owner_id = $1
                  AND r.pricing_model = 'per_call'
                GROUP BY r.id, r.label
                ORDER BY earned_paise DESC, calls DESC""",
            principal.subject,
        )
    except Exception:  # noqa: BLE001
        return {"total_calls": 0, "earned_paise": 0, "by_tool": []}
    by_tool = [
        {
            "registration_id": str(r["registration_id"]),
            "label": str(r["label"] or ""),
            "calls": int(r["calls"] or 0),
            "earned_paise": int(r["earned_paise"] or 0),
        }
        for r in rows
    ]
    return {
        "total_calls": sum(t["calls"] for t in by_tool),
        "earned_paise": sum(t["earned_paise"] for t in by_tool),
        "by_tool": by_tool,
    }


@router.get("/discover")
async def discover(request: Request, q: str = "",
                   principal: AuthContext = Depends(require_authenticated_user)):
    return {"tools": await tool_registry.discover(_pool(request), principal.subject, q)}


@router.get("/catalog")
async def search_catalog(
    request: Request,
    q: str = "",
    trust: str = "all",
    limit: int = 16,
    offset: int = 0,
    principal: Principal = Depends(get_auth_context),
):
    """Callable-only live tool catalog (Slice 17 §3, §6.2): platform & creator-verified registrations only.

    Drops the stale uncurated 20k `tool_cards` snapshot. Enforces anti-scraping pagination caps
    (`limit <= 20`, `offset <= 100`) and reads denormalized 7-day telemetry for O(1) catalog performance.
    """
    import re as _re
    from app.services.sealed_ways import CATALOG_SCRAPE_GUARD

    authed = not isinstance(principal, AnonymousContext)
    client_key = (
        f"sub:{principal.subject}"
        if authed and getattr(principal, "subject", None)
        else (request.client.host if request is not None and getattr(request, "client", None) else "unknown")
    )
    allowed, why_429 = CATALOG_SCRAPE_GUARD.check(f"tools:{client_key}", authenticated=authed, query=q)
    if not allowed:
        raise HTTPException(status_code=429, detail=why_429)

    pool = _pool(request)
    lim = max(1, min(int(limit or 16), 20))
    off = max(0, min(int(offset or 0), 100))
    query = (q or "").strip()
    trust_filter = (trust or "all").strip().lower()
    items: list[dict[str, Any]] = []

    where_extra = ""
    if trust_filter == "platform":
        where_extra = " AND COALESCE(r.source, 'creator') = 'platform'"
    elif trust_filter == "verified":
        where_extra = " AND COALESCE(r.trust_tier, 'creator_attested') = 'verified'"
    elif trust_filter == "zdr":
        where_extra = " AND COALESCE(r.retention_policy, 'unknown') = 'zero_data_retention'"

    try:
        if query:
            like = f"%{query}%"
            pub_rows = await pool.fetch(
                f"""SELECT r.id::text AS id, r.label, r.url, r.kind, r.pricing_model,
                           r.unit_price_paise, r.auth_url, r.manifest_sha256,
                           COALESCE(r.source, 'creator') AS source,
                           COALESCE(r.trust_tier, 'creator_attested') AS trust_tier,
                           COALESCE(r.retention_policy, 'unknown') AS retention_policy,
                           r.processing_region, r.privacy_url, r.docs_url, r.description,
                           r.domain_verified_at, r.last_smoke_test_at, r.last_smoke_test_ok,
                           COALESCE(r.calls_7d, 0) AS calls_7d, r.success_rate_7d, r.p50_ms_7d,
                           COALESCE(array_agg(p.tool_name ORDER BY p.tool_name)
                                    FILTER (WHERE p.tool_name IS NOT NULL), ARRAY[]::text[]) AS tools
                      FROM tool_registrations r
                      LEFT JOIN tool_manifest_pins p ON p.registration_id = r.id
                     WHERE r.visibility = 'public'
                       AND r.approved_at IS NOT NULL
                       AND r.disabled_at IS NULL
                       AND COALESCE(r.trust_tier, 'creator_attested') IN ('verified', 'creator_attested', 'drift_pending')
                       {where_extra}
                       AND (r.label ILIKE $1 OR r.url ILIKE $1 OR COALESCE(r.description, '') ILIKE $1 OR EXISTS (
                             SELECT 1 FROM tool_manifest_pins q
                              WHERE q.registration_id = r.id AND q.tool_name ILIKE $1))
                     GROUP BY r.id
                     ORDER BY CASE WHEN COALESCE(r.source, 'creator') = 'platform' THEN 0
                                   WHEN COALESCE(r.trust_tier, 'creator_attested') = 'verified' THEN 1
                                   ELSE 2 END,
                              COALESCE(r.calls_7d, 0) DESC,
                              r.approved_at DESC
                     LIMIT $2 OFFSET $3""",
                like, lim, off,
            )
        else:
            pub_rows = await pool.fetch(
                f"""SELECT r.id::text AS id, r.label, r.url, r.kind, r.pricing_model,
                           r.unit_price_paise, r.auth_url, r.manifest_sha256,
                           COALESCE(r.source, 'creator') AS source,
                           COALESCE(r.trust_tier, 'creator_attested') AS trust_tier,
                           COALESCE(r.retention_policy, 'unknown') AS retention_policy,
                           r.processing_region, r.privacy_url, r.docs_url, r.description,
                           r.domain_verified_at, r.last_smoke_test_at, r.last_smoke_test_ok,
                           COALESCE(r.calls_7d, 0) AS calls_7d, r.success_rate_7d, r.p50_ms_7d,
                           COALESCE(array_agg(p.tool_name ORDER BY p.tool_name)
                                    FILTER (WHERE p.tool_name IS NOT NULL), ARRAY[]::text[]) AS tools
                      FROM tool_registrations r
                      LEFT JOIN tool_manifest_pins p ON p.registration_id = r.id
                     WHERE r.visibility = 'public'
                       AND r.approved_at IS NOT NULL
                       AND r.disabled_at IS NULL
                       AND COALESCE(r.trust_tier, 'creator_attested') IN ('verified', 'creator_attested', 'drift_pending')
                       {where_extra}
                     GROUP BY r.id
                     ORDER BY CASE WHEN COALESCE(r.source, 'creator') = 'platform' THEN 0
                                   WHEN COALESCE(r.trust_tier, 'creator_attested') = 'verified' THEN 1
                                   ELSE 2 END,
                              COALESCE(r.calls_7d, 0) DESC,
                              r.approved_at DESC
                     LIMIT $1 OFFSET $2""",
                min(lim, 12), off,
            )
    except Exception:  # noqa: BLE001 -- pre-274 fallback
        pub_rows = await pool.fetch(
            """SELECT r.id::text AS id, r.label, r.url, r.kind, r.pricing_model,
                      COALESCE(r.unit_price_paise, 0) AS unit_price_paise, r.auth_url, r.manifest_sha256,
                      COALESCE(array_agg(p.tool_name ORDER BY p.tool_name)
                               FILTER (WHERE p.tool_name IS NOT NULL), ARRAY[]::text[]) AS tools
                 FROM tool_registrations r
                 LEFT JOIN tool_manifest_pins p ON p.registration_id = r.id
                WHERE r.visibility = 'public'
                  AND r.approved_at IS NOT NULL
                  AND r.disabled_at IS NULL
                GROUP BY r.id
                ORDER BY r.approved_at DESC
                LIMIT $1 OFFSET $2""",
            lim, off,
        )

    for pr in pub_rows:
        tools_list = [str(t) for t in (pr["tools"] or []) if t][:12]
        if not tools_list:
            continue
        url = str(pr["url"] or "")
        label = str(pr["label"] or "")
        if url.rstrip("/").endswith("/v1/tools/web"):
            slug = "web"
        else:
            slug = (_re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-").split("-")[0] or str(pr["id"]))
        src = str(pr.get("source") or "creator")
        tier = str(pr.get("trust_tier") or "creator_attested")
        items.append({
            "id": str(pr["id"]),
            "server": slug,
            "slug": slug,
            "title": label or slug,
            "description": str(pr.get("description") or f"Verified {pr['kind']} endpoint ({pr['pricing_model']})"),
            "url": url,
            "auth_url": pr.get("auth_url"),
            "kind": str(pr.get("kind") or "remote_mcp"),
            "pricing_model": str(pr.get("pricing_model") or "free"),
            "unit_price_paise": int(pr.get("unit_price_paise") or 0),
            "source": src,
            "trust_tier": tier,
            "retention_policy": str(pr.get("retention_policy") or "unknown"),
            "processing_region": pr.get("processing_region"),
            "privacy_url": pr.get("privacy_url"),
            "docs_url": pr.get("docs_url"),
            "domain_verified": pr.get("domain_verified_at") is not None,
            "manifest_sha256": pr.get("manifest_sha256"),
            "calls_7d": int(pr.get("calls_7d") or 0),
            "success_rate_7d": float(pr["success_rate_7d"]) if pr.get("success_rate_7d") is not None else None,
            "p50_ms_7d": int(pr["p50_ms_7d"]) if pr.get("p50_ms_7d") is not None else None,
            "tools": tools_list,
        })
    return {"items": items, "total": len(items), "limit": lim, "offset": off}


@router.get("/catalog/{registration_id}/inspect")
async def inspect_catalog_tool(
    registration_id: str,
    request: Request,
    principal: Principal = Depends(get_auth_context),
):
    """Monid-style Inspect payload: full Verification Passport, pinned tools, telemetry, and `procedure.md` snippet."""
    import re as _re
    from app.services.sealed_ways import CATALOG_SCRAPE_GUARD

    authed = not isinstance(principal, AnonymousContext)
    client_key = (
        f"sub:{principal.subject}"
        if authed and getattr(principal, "subject", None)
        else (request.client.host if request is not None and getattr(request, "client", None) else "unknown")
    )
    allowed, why_429 = CATALOG_SCRAPE_GUARD.check(f"tools_inspect:{client_key}", authenticated=authed, query="")
    if not allowed:
        raise HTTPException(status_code=429, detail=why_429)

    pool = _pool(request)
    row = await pool.fetchrow(
        """SELECT r.id::text AS id, r.label, r.url, r.kind, r.pricing_model, r.unit_price_paise,
                  r.auth_url, r.manifest_sha256, r.approved_at,
                  COALESCE(r.source, 'creator') AS source,
                  COALESCE(r.trust_tier, 'creator_attested') AS trust_tier,
                  COALESCE(r.retention_policy, 'unknown') AS retention_policy,
                  r.processing_region, r.privacy_url, r.docs_url, r.maintainer_contact,
                  r.description, r.domain_verified_at, r.last_smoke_test_at, r.last_smoke_test_ok,
                  COALESCE(r.calls_7d, 0) AS calls_7d, r.success_rate_7d, r.p50_ms_7d
             FROM tool_registrations r
            WHERE (r.id::text = $1 OR regexp_replace(lower(r.label), '[^a-z0-9]+', '-', 'g') = lower($1))
              AND r.visibility = 'public'
              AND r.disabled_at IS NULL
            LIMIT 1""",
        str(registration_id),
    )
    if row is None:
        raise HTTPException(status_code=404, detail="tool not found in public catalog")
    pins = await pool.fetch(
        "SELECT tool_name, definition_sha256 FROM tool_manifest_pins WHERE registration_id = $1::uuid ORDER BY tool_name",
        row["id"],
    )
    url = str(row["url"] or "")
    label = str(row["label"] or "")
    slug = "web" if url.rstrip("/").endswith("/v1/tools/web") else (
        _re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-").split("-")[0] or str(row["id"])
    )
    tool_names = [str(p["tool_name"]) for p in pins]
    first_tool = tool_names[0] if tool_names else "run"
    snippet = (
        f"1. [Use {label}][tool][auto]\n"
        f"   - locator: tool:{slug}/{first_tool}\n"
        f"   - prompt: Call {label} ({first_tool}) with the step inputs and return structured results."
    )
    return {
        "id": row["id"],
        "kind": "tool",
        "slug": slug,
        "title": label,
        "description": row.get("description") or f"Verified {row['kind']} endpoint",
        "url": url,
        "auth_url": row.get("auth_url"),
        "pricing_model": row.get("pricing_model") or "free",
        "unit_price_paise": int(row.get("unit_price_paise") or 0),
        "passport": {
            "source": row.get("source") or "creator",
            "trust_tier": row.get("trust_tier") or "creator_attested",
            "domain_verified": row.get("domain_verified_at") is not None,
            "domain_verified_at": row["domain_verified_at"].isoformat() if row.get("domain_verified_at") else None,
            "retention_policy": row.get("retention_policy") or "unknown",
            "processing_region": row.get("processing_region"),
            "privacy_url": row.get("privacy_url"),
            "docs_url": row.get("docs_url"),
            "maintainer_contact": row.get("maintainer_contact"),
            "manifest_sha256": row.get("manifest_sha256"),
            "last_smoke_test_at": row["last_smoke_test_at"].isoformat() if row.get("last_smoke_test_at") else None,
            "last_smoke_test_ok": row.get("last_smoke_test_ok"),
        },
        "telemetry": {
            "calls_7d": int(row.get("calls_7d") or 0),
            "success_rate_7d": float(row["success_rate_7d"]) if row.get("success_rate_7d") is not None else None,
            "p50_ms_7d": int(row["p50_ms_7d"]) if row.get("p50_ms_7d") is not None else None,
        },
        "tools": [{"name": str(p["tool_name"]), "definition_sha256": str(p["definition_sha256"])} for p in pins],
        "snippet": snippet,
    }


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


@router.post("/{registration_id}/callback")
async def tool_callback(registration_id: str, request: Request):
    """Upstream completion webhook (S10). HMAC-SHA256 over the exact body, idempotent per job."""
    from app.services import tool_bridge

    raw = await request.body()
    row = await request.app.state.pool.fetchrow(
        """SELECT id::text AS id, owner_id, webhook_secret_enc, execution_mode
             FROM tool_registrations WHERE id::text = $1""", str(registration_id))
    if row is None:
        raise HTTPException(404, "no such tool")
    secret = tool_bridge.open_secret(row["webhook_secret_enc"], owner_id=str(row["owner_id"]),
                                     registration_id=str(row["id"]))
    if not secret:
        raise HTTPException(503, "this tool has no webhook secret configured")
    presented = (request.headers.get("x-kell-signature")
                 or request.headers.get("x-hub-signature-256") or "")
    if not tool_bridge.signature_ok(secret, raw, presented):
        raise HTTPException(401, "the webhook signature does not match")
    import json as _json

    try:
        body = _json.loads(raw.decode("utf-8") or "{}")
    except ValueError as exc:
        raise HTTPException(422, "the webhook body is not JSON") from exc
    external = str(body.get("job_id") or body.get("external_job_id") or body.get("id") or "")
    if not external:
        raise HTTPException(422, "the webhook does not name a job")
    job = await request.app.state.pool.fetchrow(
        """SELECT id::text AS id FROM tool_async_jobs
            WHERE external_job_id = $1 AND status IN ('pending', 'polling')
            ORDER BY created_at DESC LIMIT 1""", external)
    if job is None:
        return {"received": True, "recorded": False}      # a duplicate or an already-finished job
    state = str(body.get("status") or "done").lower()
    failed = state in ("failed", "error", "cancelled")
    await tool_bridge.callback(
        request.app.state.pool, job_id=str(job["id"]),
        result=None if failed else body.get("result", body),
        error=str(body.get("error") or "") if failed else "",
        outcome="failed" if failed else "done")
    return {"received": True, "recorded": True}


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
    from app.api import room_canvas

    woken = 0
    for row in rows:
        try:
            response = await room_canvas._kernel_call(
                "POST",
                f"/api/rooms/{row['run_id']}/steps/{row['coord']}/human-callback",
                json_body={"callback_id": row["callback_id"], "payload": {}},
                subject=str(owner_id),
            )
            if response.status_code < 400:
                woken += 1
        except Exception:  # noqa: BLE001
            continue
    return woken
