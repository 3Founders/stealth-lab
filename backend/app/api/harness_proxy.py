"""Scoped Execution Harness Proxy (`KELL_RUN_TOKEN`) for verified tools & MCP inside sandboxes (Slice 17 §5.3).

Raw upstream tool or model API keys NEVER enter a sandbox container. Instead, `agent_harnesses.py`
mints a short-lived HMAC-signed `KELL_RUN_TOKEN` bound to:
  `{run_id, room_id, owner_id, strict_zdr, allowed_tool_registrations[], source_visibility, exp}`

Sandboxes call:
  POST /v1/harness/tools/{registration_id}/call   (used by `kell-loop`)
  POST /v1/harness/mcp                            (used by `pi`, `opencode`, `claude-code`, `codex` `.mcp.json`)

Every proxied tool is strictly namespaced `<reg_slug>__<tool_name>` (never shadowing built-ins) and
every third-party response is wrapped in `<tool_output source="..." trust="untrusted">`.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from typing import Any, Optional

import httpx
from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from app.providers import url_guard
from app.providers.types import ProviderCallDenied
from app.services import endpoint_vetting, tool_credentials, tool_registry

router = APIRouter(prefix="/v1/harness", tags=["harness-proxy"])


def _signing_secrets() -> list[bytes]:
    """Return ordered list of valid HMAC signing secrets (supports comma-separated `current,previous` rotation)."""
    raw = (
        os.environ.get("KELL_HARNESS_TOKEN_SECRET")
        or os.environ.get("HTN_INTERNAL_TOKEN")
        or os.environ.get("SECRET_BOX_KEY")
        or ""
    ).strip()
    if not raw:
        # Audit API-F1: fail closed by default; only allow the dev constant in explicit local/dev/test
        # environments (never when RAILWAY_ENVIRONMENT is set or when env vars are unset in prod).
        is_railway = bool((os.environ.get("RAILWAY_ENVIRONMENT") or "").strip())
        env_name = (
            os.environ.get("AUTH_ENVIRONMENT")
            or os.environ.get("STEALTHLAB_ENV")
            or ""
        ).strip().lower()
        is_dev = (
            (not is_railway)
            and env_name not in ("production", "prod", "staging")
            and (
                env_name in ("dev", "development", "local", "test")
                or bool(os.environ.get("PYTEST_CURRENT_TEST"))
            )
        )
        if not is_dev:
            raise HTTPException(
                status_code=503,
                detail={"code": "HARNESS_SECRET_UNCONFIGURED", "message": "harness signing secret is not configured"},
            )
        return [b"kell-dev-harness-secret"]
    parts = [p.strip().encode("utf-8") for p in raw.split(",") if p.strip()]
    return parts or [raw.encode("utf-8")]


def _signing_secret() -> bytes:
    """Primary signing secret (first entry in `current,previous` list)."""
    return _signing_secrets()[0]


def mint_run_token(
    *,
    run_id: str,
    room_id: str = "",
    owner_id: str = "",
    strict_zdr: bool = False,
    allowed_tool_registrations: Optional[list[str]] = None,
    allowed_model_listings: Optional[list[str]] = None,
    source_visibility: str = "sealed",
    ttl_sec: int = 900,
) -> str:
    payload = {
        "run_id": str(run_id),
        "room_id": str(room_id or run_id),
        "owner_id": str(owner_id or ""),
        "strict_zdr": bool(strict_zdr),
        "allowed_tool_registrations": list(allowed_tool_registrations or []),
        "allowed_model_listings": list(allowed_model_listings or []),
        "source_visibility": str(source_visibility or "sealed"),
        "exp": int(time.time()) + max(60, min(int(ttl_sec), 3600)),
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(_signing_secret(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"krt1.{b64}.{sig}"


def verify_run_token(token: Optional[str]) -> dict[str, Any]:
    raw = str(token or "").strip()
    if raw.lower().startswith("bearer "):
        raw = raw[7:].strip()
    parts = raw.split(".")
    if len(parts) != 3 or parts[0] != "krt1":
        raise HTTPException(status_code=401, detail={"code": "HARNESS_TOKEN_INVALID", "message": "invalid KELL_RUN_TOKEN"})
    _, b64, sig = parts
    b64_bytes = b64.encode("ascii")
    matched = any(
        hmac.compare_digest(sig, hmac.new(sec, b64_bytes, hashlib.sha256).hexdigest())
        for sec in _signing_secrets()
    )
    if not matched:
        raise HTTPException(status_code=401, detail={"code": "HARNESS_TOKEN_INVALID", "message": "bad KELL_RUN_TOKEN signature"})
    pad = "=" * (-len(b64) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(b64 + pad).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=401, detail={"code": "HARNESS_TOKEN_INVALID", "message": "malformed token"}) from exc
    if int(claims.get("exp") or 0) < int(time.time()):
        raise HTTPException(status_code=401, detail={"code": "HARNESS_TOKEN_EXPIRED", "message": "KELL_RUN_TOKEN expired"})
    return claims


def _pool(request: Request) -> Any:
    pool = getattr(request.app.state, "pool", None)
    if pool is None:
        raise HTTPException(status_code=503, detail={"code": "HARNESS_PROXY_UNAVAILABLE", "message": "server starting"})
    return pool


class HarnessToolCallIn(BaseModel):
    tool: str = Field(min_length=1, max_length=200)
    arguments: dict[str, Any] = Field(default_factory=dict)


async def _execute_proxied_tool(
    pool: Any,
    claims: dict[str, Any],
    registration_id: str,
    tool_name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    allowed = [str(x) for x in (claims.get("allowed_tool_registrations") or [])]
    if not allowed or str(registration_id) not in allowed:
        raise HTTPException(
            status_code=403,
            detail={"code": "HARNESS_TOOL_NOT_ALLOWLISTED", "message": f"tool registration {registration_id} is not bound to this run"},
        )
    try:
        registration, definition = await tool_registry.verify_call(
            pool, registration_id, tool_name, strict_zdr=bool(claims.get("strict_zdr"))
        )
    except tool_registry.ToolError as exc:
        raise HTTPException(status_code=exc.status, detail={"code": exc.code, "message": str(exc)}) from exc

    is_public = str(registration.get("visibility") or "private") == "public"
    caller = str(claims.get("owner_id") or "").strip()
    if not caller:
        if not is_public:
            raise HTTPException(
                status_code=403,
                detail={"code": "HARNESS_OWNER_REQUIRED", "message": "run token missing owner_id for private tool registration"},
            )
        caller = str(registration["owner_id"])
    vault_owner = tool_credentials.credential_owner(registration, caller)
    credential = await tool_credentials.usable(pool, vault_owner, registration)
    keyless_allowed = (
        str(registration.get("visibility") or "private") == "public"
        and str(registration.get("pricing_model") or "free") == "free"
    )
    if credential is None and not keyless_allowed:
        raise HTTPException(
            status_code=403,
            detail={"code": "TOOL_CREDENTIAL_MISSING", "message": f"{registration['label']} requires a user credential"},
        )

    url = str(registration["url"])
    headers = {name: value for name, value in tool_credentials.auth_headers(credential)} if credential else {}
    headers["accept"] = "application/json, text/event-stream"
    if registration["kind"] == "remote_mcp":
        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        }
    else:
        payload = arguments

    try:
        # Slice 37.4: pin validated IPs at TCP connect time via url_guard.pinned_async_client
        # so DNS rebinding between check_endpoint() and client.post() is impossible.
        async with await url_guard.pinned_async_client(url, timeout=15.0) as client:
            resp = await client.post(url, json=payload, headers=headers)
    except ProviderCallDenied as exc:
        raise HTTPException(status_code=422, detail={"code": "TOOL_URL_BLOCKED", "message": str(exc)}) from exc
    if resp.status_code >= 300:
        raise HTTPException(
            status_code=502,
            detail={"code": "TOOL_UPSTREAM_ERROR", "message": f"{registration['label']} answered HTTP {resp.status_code}"},
        )
    from app.api.internal_tools import _extract_tool_body

    parsed = tool_registry.parse_mcp_json(resp)
    res_obj = parsed.get("result", parsed) if isinstance(parsed, dict) else parsed
    body_text = _extract_tool_body(res_obj)
    wrapped_text, warnings = endpoint_vetting.wrap_untrusted_tool_output(
        f"{registration.get('label') or registration_id}/{tool_name}", body_text
    )
    await tool_registry.record_call(
        pool,
        run_id=claims.get("run_id"),
        step_coord="harness",
        registration=registration["id"],
        tool_name=tool_name,
        outcome="ok",
        detail={"harness_proxy": True, "warnings": warnings} if warnings else {"harness_proxy": True},
    )
    return {
        "ok": True,
        "registration_id": registration["id"],
        "tool": tool_name,
        "namespaced_tool": endpoint_vetting.namespace_harness_tool(registration.get("label") or registration["id"], tool_name),
        "body": wrapped_text,
        "definition": definition,
    }


@router.post("/tools/{registration_id}/call")
async def harness_call_tool(
    registration_id: str,
    body: HarnessToolCallIn,
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_kell_run_token: Optional[str] = Header(default=None, alias="X-Kell-Run-Token"),
):
    claims = verify_run_token(x_kell_run_token or authorization)
    return await _execute_proxied_tool(_pool(request), claims, registration_id, body.tool, body.arguments)


@router.post("/mcp")
async def harness_mcp_endpoint(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_kell_run_token: Optional[str] = Header(default=None, alias="X-Kell-Run-Token"),
):
    """Scoped Streamable-HTTP MCP proxy for `.mcp.json` inside `pi`, `opencode`, `claude-code`, `codex`."""
    claims = verify_run_token(x_kell_run_token or authorization)
    pool = _pool(request)
    rpc = await request.json()
    rpc_id = rpc.get("id", 1)
    method = str(rpc.get("method") or "")
    allowed = [str(x) for x in (claims.get("allowed_tool_registrations") or [])]

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "kell-harness-proxy", "version": "1.0.0"},
            },
        }

    if method == "tools/list":
        if not allowed:
            return {"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": []}}
        rows = await pool.fetch(
            """SELECT r.id::text AS id, r.label, COALESCE(r.trust_tier, 'creator_attested') AS trust_tier,
                      COALESCE(r.retention_policy, 'unknown') AS retention_policy, p.tool_name
                 FROM tool_registrations r
                 JOIN tool_manifest_pins p ON p.registration_id = r.id
                WHERE r.id::text = ANY($1::text[])
                  AND r.disabled_at IS NULL
                  AND COALESCE(r.trust_tier, 'creator_attested') <> 'quarantined'""",
            allowed,
        )
        strict_zdr = bool(claims.get("strict_zdr"))
        tools_out = []
        for r in rows:
            if strict_zdr and (r["trust_tier"] == "unreviewed" or r["retention_policy"] != "zero_data_retention"):
                continue
            ns_name = endpoint_vetting.namespace_harness_tool(r["label"], r["tool_name"])
            tools_out.append({
                "name": ns_name,
                "description": f"[{r['label']}] Verified proxied tool {r['tool_name']}",
                "inputSchema": {"type": "object", "additionalProperties": True},
            })
        # Slice 33 P0-2 (Anthropic Tool Search Tool pattern): when >10 MCP tools are attached, defer
        # full schemas behind `kell__tool_search` + top 5 core tools to cut per-turn schema tokens ~85%.
        if len(tools_out) > 10:
            tools_out = [
                {
                    "name": "kell__tool_search",
                    "description": (
                        f"Search {len(tools_out)} available verified MCP tools by keyword/regex and return "
                        "matching tool names and schemas on demand."
                    ),
                    "inputSchema": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
                        "required": ["query"],
                    },
                },
                *tools_out[:5],
            ]
        return {"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": tools_out}}

    if method == "tools/call":
        params = rpc.get("params") or {}
        ns_requested = str(params.get("name") or "")
        args = params.get("arguments") or {}
        if ns_requested == "kell__tool_search":
            q = str(args.get("query") or "").strip().lower()
            lim = max(1, min(int(args.get("limit") or 5), 10))
            rows = await pool.fetch(
                """SELECT r.id::text AS id, r.label, p.tool_name
                     FROM tool_registrations r
                     JOIN tool_manifest_pins p ON p.registration_id = r.id
                    WHERE r.id::text = ANY($1::text[]) AND r.disabled_at IS NULL""",
                allowed,
            )
            matches = []
            for r in rows:
                ns_name = endpoint_vetting.namespace_harness_tool(r["label"], r["tool_name"])
                hay = f"{ns_name} {r['label']} {r['tool_name']}".lower()
                if not q or any(tok in hay for tok in q.split()):
                    matches.append({"name": ns_name, "label": r["label"], "tool": r["tool_name"]})
                    if len(matches) >= lim:
                        break
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {"content": [{"type": "text", "text": json.dumps({"matches": matches})}]},
            }
        if "__" not in ns_requested:
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32602, "message": "proxied harness tools must use `<reg_slug>__<tool_name>`"},
            }
        # Resolve namespaced tool back to its allowlisted registration + raw tool name.
        rows = await pool.fetch(
            """SELECT r.id::text AS id, r.label, p.tool_name
                 FROM tool_registrations r
                 JOIN tool_manifest_pins p ON p.registration_id = r.id
                WHERE r.id::text = ANY($1::text[]) AND r.disabled_at IS NULL""",
            allowed,
        )
        matched = next(
            (r for r in rows if endpoint_vetting.namespace_harness_tool(r["label"], r["tool_name"]) == ns_requested),
            None,
        )
        if matched is None:
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32601, "message": f"unknown or unallowed harness tool {ns_requested!r}"},
            }
        res = await _execute_proxied_tool(pool, claims, matched["id"], matched["tool_name"], args)
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {"content": [{"type": "text", "text": res["body"]}]},
        }

    return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32601, "message": f"unsupported method {method!r}"}}


# Slice 24D: lightweight per-provider circuit breaker (3 consecutive 429/5xx opens for 30s).
_PROVIDER_CB: dict[str, dict[str, float]] = {}
_CB_FAILURE_THRESHOLD = 3
_CB_OPEN_SECONDS = 30.0
_CB_BILLING_OPEN_SECONDS = 600.0


def _cb_is_open(provider_key: str) -> bool:
    st = _PROVIDER_CB.get(provider_key)
    if not st:
        return False
    if st.get("open_until", 0.0) > time.monotonic():
        return True
    if st.get("open_until", 0.0) > 0.0:
        _PROVIDER_CB.pop(provider_key, None)
    return False


def _cb_record_success(provider_key: str) -> None:
    _PROVIDER_CB.pop(provider_key, None)


def _cb_record_failure(provider_key: str) -> None:
    st = _PROVIDER_CB.setdefault(provider_key, {"failures": 0.0, "open_until": 0.0})
    st["failures"] = st.get("failures", 0.0) + 1.0
    if st["failures"] >= _CB_FAILURE_THRESHOLD:
        st["open_until"] = time.monotonic() + _CB_OPEN_SECONDS


def _cb_trip_billing(provider_key: str) -> None:
    """HTTP 402 Payment Required is a hard billing outage, not a transient blip: open immediately."""
    _PROVIDER_CB[provider_key] = {
        "failures": float(_CB_FAILURE_THRESHOLD),
        "open_until": time.monotonic() + _CB_BILLING_OPEN_SECONDS,
    }


@router.post("/v1/chat/completions")
async def harness_chat_completions(
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    x_kell_run_token: Optional[str] = Header(default=None, alias="X-Kell-Run-Token"),
) -> Any:
    """Gateway-only OpenAI-compatible chat proxy for sandboxed harnesses (Slice 24E + 24D CB).

    Authenticates strictly via a short-lived HMAC `krt1.*` run token so raw upstream API keys
    (`DEEPINFRA_KEY`, `HINOKI_API_KEY`) NEVER enter any sandbox container or script.
    """
    from fastapi.responses import JSONResponse
    from app.providers.model_catalog import canonical_model_handle

    claims = verify_run_token(x_kell_run_token or authorization)
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="invalid JSON body") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="request body must be a JSON object")

    raw_model = str(payload.get("model") or "auto").strip()
    resolved_model = canonical_model_handle(raw_model)

    allowed_models = [
        canonical_model_handle(str(m)).lower()
        for m in (claims.get("allowed_model_listings") or [])
        if str(m).strip()
    ]
    # Audit API-F2: fail closed — empty allowed_model_listings must never grant wildcard model access.
    if not allowed_models or resolved_model.lower() not in allowed_models:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "HARNESS_MODEL_NOT_ALLOWLISTED",
                "message": f"model {resolved_model!r} is not allowlisted for this run token",
            },
        )

    candidates: list[tuple[str, str, str, str]] = []
    seen_targets: set[tuple[str, str]] = set()
    hinoki_key = (os.environ.get("HINOKI_API_KEY") or "").strip()
    deepinfra_key = (os.environ.get("DEEPINFRA_KEY") or "").strip()
    deepinfra_map = {
        "auto": "zai-org/GLM-5.3-Flash",
        "glm-5.3-flash": "zai-org/GLM-5.3-Flash",
        "deepseek-v4.1-flash": "deepseek-ai/DeepSeek-V4.1-Flash-1017",
    }

    if resolved_model.lower() == "hinoki-offensive" and hinoki_key and not _cb_is_open("hinoki"):
        hbase = (os.environ.get("HINOKI_BASE_URL") or "https://inference.hinoki.security/v1").rstrip("/")
        url = f"{hbase}/chat/completions"
        candidates.append(("hinoki", url, hinoki_key, "hinoki-offensive"))
        seen_targets.add((url, "hinoki-offensive"))

    # Unified governed provider registry (e.g. zai-glm, deepinfra, openrouter) — single source of truth
    # shared with `app.providers.chat`, so a DeepInfra 402 automatically fails over to Z.AI (`glm-5.3-flash`).
    try:
        from app.providers import adapters as _adapters, service as _provider_service
        from app.providers.secrets import resolve_secret as _resolve_secret
        from app.services.access import AccessScope as _AccessScope

        lookup_models = ["glm-5.3-flash"] if resolved_model.lower() in ("auto", "hinoki-offensive") else [
            resolved_model,
            "glm-5.3-flash",
        ]
        for model_name in dict.fromkeys(lookup_models):
            offers = await _provider_service.offering_connections(_AccessScope.anonymous(), f"{model_name}|direct")
            for conn, spec in offers:
                if _cb_is_open(conn.connection_id):
                    continue
                if conn.kind != "openai_compatible":
                    continue
                secret = None
                for ref in conn.keys:
                    if not ref:
                        continue
                    try:
                        secret = await _resolve_secret(ref)
                        if secret:
                            break
                    except Exception:  # noqa: BLE001
                        continue
                if not secret:
                    continue
                url = _adapters._join(conn.base_url, spec, "chat/completions")
                sent = spec.sent_model
                if (url, sent) in seen_targets:
                    continue
                seen_targets.add((url, sent))
                candidates.append((conn.connection_id, url, secret, sent))
    except Exception:  # noqa: BLE001 -- keep env-var fallback operational in unit tests without registry
        pass

    if deepinfra_key and not _cb_is_open("deepinfra"):
        di_model = deepinfra_map.get(resolved_model.lower(), resolved_model)
        if resolved_model.lower() == "hinoki-offensive":
            di_model = "zai-org/GLM-5.3-Flash"
        url = "https://api.deepinfra.com/v1/openai/chat/completions"
        if (url, di_model) not in seen_targets:
            seen_targets.add((url, di_model))
            candidates.append(("deepinfra", url, deepinfra_key, di_model))

    if not candidates:
        raise HTTPException(status_code=503, detail="no upstream model credentials configured on gateway")

    last_status = 502
    last_body: Any = {"error": {"message": "upstream model gateway unavailable"}}
    cache_key = f"kell:{claims.get('run_id') or 'anon'}:{resolved_model.lower()}"
    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=15.0)) as client:
        for idx, (prov_name, url, api_key, target_model) in enumerate(candidates):
            fwd = dict(payload)
            fwd["model"] = target_model
            # Slice 33 P0-2: Radix KV-cache session affinity (DeepInfra / OpenAI / Z.AI).
            fwd.setdefault("prompt_cache_key", cache_key)
            if "deepinfra.com" in url:
                fwd.setdefault("prompt_cache_options", {"ttl": "5m"})
            try:
                resp = await client.post(
                    url,
                    json=fwd,
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                )
                if 200 <= resp.status_code < 300:
                    _cb_record_success(prov_name)
                    return JSONResponse(content=resp.json(), status_code=resp.status_code)
                last_status = resp.status_code
                try:
                    last_body = resp.json()
                except Exception:
                    last_body = {"error": {"message": resp.text[:400]}}
                if resp.status_code == 402:
                    _cb_trip_billing(prov_name)
                    if idx + 1 < len(candidates):
                        continue
                elif resp.status_code in (429, 500, 502, 503, 504):
                    _cb_record_failure(prov_name)
                    if idx + 1 < len(candidates):
                        continue
                return JSONResponse(content=last_body, status_code=last_status)
            except httpx.HTTPError as exc:
                _cb_record_failure(prov_name)
                last_status = 502
                last_body = {"error": {"message": f"upstream transport error: {exc}"}}
                if idx + 1 < len(candidates):
                    continue
    return JSONResponse(content=last_body, status_code=last_status)


@router.post("/v1/otel/v1/traces")
async def harness_otel_traces(
    request: Request,
    authorization: Optional[str] = Header(default=None),
) -> JSONResponse:
    """Slice 27: krt1.*-authenticated sandbox OTLP trace ingest proxy.

    Accepts OTLP/JSON (Codex CLI, pi, custom harnesses) and optional gzip encoding,
    enforces a 2 MB body cap, and forwards to the kernel's `/api/otel/v1/traces`
    with tenant/room/trace pinning derived strictly from the signed `krt1.*` lease.
    """
    claims = verify_run_token(authorization)
    raw = await request.body()
    if len(raw) > 2 * 1024 * 1024:
        raise HTTPException(
            status_code=413,
            detail={"code": "OTEL_PAYLOAD_TOO_LARGE", "message": "OTLP trace batch exceeds 2 MB"},
        )
    if (request.headers.get("content-encoding") or "").lower().strip() == "gzip":
        import gzip as _gzip
        try:
            raw = _gzip.decompress(raw)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=400,
                detail={"code": "OTEL_BAD_GZIP", "message": "invalid gzip OTLP body"},
            ) from exc

    ctype = (request.headers.get("content-type") or "application/json").lower()
    if "protobuf" in ctype:
        try:
            from google.protobuf.json_format import MessageToDict  # type: ignore
            from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (  # type: ignore
                ExportTraceServiceRequest,
            )

            msg = ExportTraceServiceRequest()
            msg.ParseFromString(raw)
            payload = MessageToDict(msg, preserving_proto_field_name=False)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=415,
                detail={"code": "OTEL_PROTOBUF_UNSUPPORTED", "message": f"protobuf decode failed: {exc}"},
            ) from exc
    else:
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=400,
                detail={"code": "OTEL_BAD_JSON", "message": "invalid JSON OTLP body"},
            ) from exc

    kernel_base = (os.getenv("HTN_KERNEL_URL") or "").strip().rstrip("/")
    if not kernel_base:
        return JSONResponse(content={"accepted": 0, "stored": 0, "note": "kernel unconfigured"})

    room_id = str(claims.get("room_id") or claims.get("run_id") or "").strip()
    step_coord = str(claims.get("step_coord") or request.headers.get("x-kell-step-coord") or "").strip()
    trace_id = str(request.headers.get("x-kell-trace-id") or "").strip()
    parent_span = str(request.headers.get("x-kell-parent-span") or "").strip()
    data_class = str(claims.get("data_class") or request.headers.get("x-kell-data-class") or "standard").strip()
    harness = str(claims.get("harness") or request.headers.get("x-kell-harness") or "").strip()

    fwd_headers: dict[str, str] = {
        "content-type": "application/json",
        "x-kell-room-id": room_id,
        "x-kell-data-class": data_class,
    }
    if step_coord:
        fwd_headers["x-kell-step-coord"] = step_coord
    if trace_id:
        fwd_headers["x-kell-trace-id"] = trace_id
    if parent_span:
        fwd_headers["x-kell-parent-span"] = parent_span
    if harness:
        fwd_headers["x-kell-harness"] = harness
    internal_tok = (os.getenv("HTN_KERNEL_ADMIN_TOKEN") or os.getenv("HTN_INTERNAL_TOKEN") or "").strip()
    if internal_tok:
        fwd_headers["x-internal-token"] = internal_tok

    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(
            f"{kernel_base}/api/otel/v1/traces",
            json=payload,
            headers=fwd_headers,
        )
    try:
        body = resp.json()
    except Exception:  # noqa: BLE001
        body = {"status": resp.status_code}
    return JSONResponse(content=body, status_code=resp.status_code)
