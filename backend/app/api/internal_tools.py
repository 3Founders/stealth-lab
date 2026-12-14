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
import re
import time
import uuid
from typing import Any, Optional

import httpx
from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse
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
    strict_zdr: bool = False


def _refusal(code: str, message: str, *, status: int, extra: Optional[dict[str, Any]] = None) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **(extra or {})})


async def _step_context(pool: Any, run_id: Optional[str], step_coord: Optional[str]) -> tuple[str, str]:
    """Look up (title, prompt) for this step so search tools like Exa/Keenable/Cloudflare know the step's intent."""
    if not pool or not run_id or not step_coord or not hasattr(pool, "fetchrow"):
        return "", ""
    raw_run = str(run_id).strip()
    if raw_run.startswith("run-"):
        raw_run = raw_run[4:]
    coord_str = str(step_coord).strip()
    if not coord_str:
        return "", ""
    try:
        row = await pool.fetchrow(
            """SELECT s.title, s.prompt
                 FROM way_runs wr
                 JOIN goal_submissions gs ON gs.parent_procedure_id = wr.procedure_row_id
                 JOIN goal_submission_steps s
                   ON s.submission_id = gs.id
                  AND (COALESCE(s.step_coord, '') = $2 OR s.step_order::text = $2)
                WHERE wr.id = $1::uuid
                LIMIT 1""",
            raw_run,
            coord_str,
        )
        if row:
            return str(row.get("title") or "").strip(), str(row.get("prompt") or "").strip()
    except Exception:  # noqa: BLE001 -- best-effort enrichment; never block a tool call
        pass
    return "", ""


def _shape_mcp_arguments(
    arguments: dict[str, Any],
    definition: dict[str, Any],
    *,
    tool_name: str,
    step_title: str = "",
    step_prompt: str = "",
) -> dict[str, Any]:
    """Adapt kernel blackboard inputs to a remote MCP tool's declared JSON Schema.

    `htn-server` forwards the step's blackboard inputs as `arguments`. Strict MCP servers (such as Exa's
    `web_search_exa`) declare `additionalProperties: false` and required fields like `query` and `objective`.
    """
    schema = definition.get("inputSchema") if isinstance(definition, dict) else None
    if not isinstance(schema, dict):
        return dict(arguments)
    props = schema.get("properties")
    if not isinstance(props, dict) or not props:
        return dict(arguments)

    shaped = dict(arguments)
    required = {str(r) for r in (schema.get("required") or [])}

    def _interpolate_prompt(text: str) -> str:
        out = text.strip()
        if not out:
            return ""
        # Replace both snake_case keys and humanized labels (e.g. "Company name", "GitHub repo URL")
        # with concise blackboard scalar values (stripping any hydrated multi-line repo trees).
        for k, v in shaped.items():
            if str(k).startswith(("step_", "__htn_")) or not isinstance(v, str):
                continue
            s = v.strip()
            if not s or s.startswith("bb:sha256/"):
                continue
            first_line = s.splitlines()[0].strip()[:180]
            if not first_line:
                continue
            label = str(k).replace("_", " ").strip()
            for needle in (f"{{{{{k}}}}}", f"$.{k}", label, str(k)):
                if len(needle) >= 3:
                    out = re.sub(re.escape(needle), first_line, out, flags=re.I)
        return " ".join(out.split())[:350]

    def _fallback_text() -> str:
        # 1. Explicit search query already present in arguments
        for pref in ("query", "search_query", "objective"):
            val = shaped.get(pref)
            if isinstance(val, str) and val.strip() and not val.strip().startswith("bb:sha256/"):
                return val.strip()[:350]
        # 2. Step prompt interpolated with blackboard inputs (preserves real search intent!)
        if step_prompt:
            interp = _interpolate_prompt(step_prompt)
            if interp:
                return interp
        # 3. Fallback: combine step title with concise scalar inputs
        for pref in ("topic", "question", "prompt", "company_name", "round_size"):
            val = shaped.get(pref)
            if isinstance(val, str) and val.strip() and not val.strip().startswith("bb:sha256/"):
                base = val.strip().splitlines()[0][:180]
                return f"{step_title[:90]} {base}".strip()[:350] if step_title else base[:350]
        parts: list[str] = []
        for k, v in shaped.items():
            if str(k).startswith(("step_", "__htn_")) or not isinstance(v, str):
                continue
            s = v.strip().splitlines()[0].strip()
            if not s or s.startswith("bb:sha256/"):
                continue
            parts.append(s[:140])
            if sum(len(p) for p in parts) >= 240:
                break
        subject = " ".join(parts).strip()
        intent_blob = f"{step_title} {step_prompt}".lower()
        if "youtube.com" in intent_blob or "youtu.be" in intent_blob or "youtube" in intent_blob:
            q = f"site:youtube.com {subject} lecture tutorial".strip()
            return q[:350] or tool_name
        if step_title:
            return f"{step_title[:90]} {subject}".strip()[:350] or tool_name
        return subject[:350] or tool_name

    def _extract_github_slug() -> str:
        for v in shaped.values():
            if not isinstance(v, str):
                continue
            m = re.search(r"https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", v)
            if m:
                return m.group(1).removesuffix(".git")
        return ""

    def _extract_http_urls() -> list[str]:
        found: list[str] = []
        for k, v in shaped.items():
            if str(k).startswith("step_") or not isinstance(v, str):
                continue
            for m in re.finditer(r"https?://[^\s\"'<>)\]]+", v):
                u = m.group(0).rstrip(".,;:")
                if u not in found:
                    found.append(u)
                if len(found) >= 5:
                    return found
        return found

    if "query" in props and not str(shaped.get("query") or "").strip():
        shaped["query"] = _fallback_text()
    if "objective" in props and "objective" in required and not str(shaped.get("objective") or "").strip():
        shaped["objective"] = str(shaped.get("query") or _fallback_text())[:1000]
    if "question" in props and not str(shaped.get("question") or "").strip():
        shaped["question"] = (step_prompt or step_title or _fallback_text())[:1000]
    for rk in ("repoName", "repo", "repository"):
        if rk in props and not str(shaped.get(rk) or "").strip():
            slug = _extract_github_slug()
            if slug:
                shaped[rk] = slug
    if "libraryName" in props and not str(shaped.get("libraryName") or "").strip():
        slug = _extract_github_slug()
        shaped["libraryName"] = (slug.split("/")[-1] if slug else _fallback_text()[:80])
    if "url" in props and not str(shaped.get("url") or "").strip():
        urls = _extract_http_urls()
        if urls:
            shaped["url"] = urls[0]
    if "urls" in props and not shaped.get("urls"):
        urls = _extract_http_urls()
        if urls:
            shaped["urls"] = urls
    # Always project down to declared `properties` when the schema declares properties, so strict MCP
    # servers (DeepWiki, Context7, Exa, Cloudflare) never reject extra blackboard fields or oversized trees.
    shaped = {k: v for k, v in shaped.items() if k in props}
    return shaped


@router.post("/{registration_id}/call")
async def call_tool(registration_id: str, body: CallBody, request: Request,
                    x_htn_internal_token: Optional[str] = Header(default=None, alias="X-HTN-Internal-Token")):
    _require_token(x_htn_internal_token)
    pool = _pool(request)
    started = time.perf_counter()

    def ledger(outcome: str, code: str = "", detail: Optional[dict[str, Any]] = None,
               *, price: int = 0, async_job_id: Optional[str] = None):
        # Fire-and-forget would race the response; the row is the record, so await it. `record_call` never raises.
        return tool_registry.record_call(
            pool, run_id=body.run_id, step_coord=body.step_coord, registration=registration_id,
            tool_name=body.tool, outcome=outcome, code=code,
            latency_ms=int((time.perf_counter() - started) * 1000), detail=detail,
            unit_price_paise=price, async_job_id=async_job_id)

    try:
        if body.strict_zdr:
            registration, _definition = await tool_registry.verify_call(
                pool, registration_id, body.tool, strict_zdr=True
            )
        else:
            registration, _definition = await tool_registry.verify_call(pool, registration_id, body.tool)
    except tool_registry.ToolError as exc:
        await ledger("refused", exc.code, {"message": str(exc)})
        raise _refusal(exc.code, str(exc), status=exc.status) from exc

    # Paid tools: refuse before the host is dialled when the run's budget cannot cover this call.
    from app.services import tool_bridge

    price = tool_bridge.price_paise(registration)
    over = await tool_bridge.budget_refusal(pool, run_id=body.run_id, registration=registration)
    if over is not None:
        await ledger("refused", "BUDGET_EXCEEDED", over, price=price)
        raise _refusal("budget_exceeded", str(over["message"]), status=402, extra=over)

    caller = str(body.owner_id or registration["owner_id"])
    vault_owner = tool_credentials.credential_owner(registration, caller)
    credential = await tool_credentials.usable(pool, vault_owner, registration)
    keyless_allowed = (
        str(registration.get("pricing_model") or "free") == "free"
        and (
            str(registration.get("visibility") or "private") == "public"
            or str(registration.get("trust_tier") or "") in ("verified", "creator_attested", "drift_pending")
        )
    )
    if credential is None and not keyless_allowed:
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

    headers = {name: value for name, value in tool_credentials.auth_headers(credential)} if credential else {}
    from urllib.parse import urlparse
    if not credential and (urlparse(url).hostname or "").lower() == "api.keenable.ai":
        from app.tool_providers.keenable.client import _key as _keenable_key
        k_key = _keenable_key()
        if k_key:
            headers["X-API-Key"] = k_key
    headers["accept"] = "application/json, text/event-stream"
    idem_key = request.headers.get("x-idempotency-key")
    if idem_key:
        headers["X-Idempotency-Key"] = idem_key[:128]
    if registration["kind"] == "remote_mcp":
        step_title, step_prompt = await _step_context(pool, body.run_id, body.step_coord)
        mcp_args = _shape_mcp_arguments(
            body.arguments,
            _definition,
            tool_name=body.tool,
            step_title=step_title,
            step_prompt=step_prompt,
        )
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": body.tool, "arguments": mcp_args}}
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
        if credential is None:
            oauth = await tool_oauth.supports_oauth(url)
            detail = {"resource": url, "scopes": (registration.get("scope") or "").split(),
                      "registration": registration_id, "oauth_supported": oauth,
                      "reason": ("this tool signs in with OAuth; connect it to continue" if oauth
                                 else f"{registration['label']} requires a credential ({response.status_code})")}
            await ledger("refused", "TOOL_CREDENTIAL_MISSING", detail)
            raise _refusal("TOOL_CREDENTIAL_MISSING",
                           f"{registration['label']} needs a credential before it can run",
                           status=403, extra=detail)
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

    # 202 Accepted: the upstream started a long render. Park it as a job instead of holding the socket.
    if response.status_code == 202 or str(registration.get("execution_mode") or "sync") != "sync":
        try:
            accepted = response.json() if response.content else {}
        except ValueError:
            accepted = {}
        accepted = accepted if isinstance(accepted, dict) else {}
        external = str(accepted.get("job_id") or accepted.get("id")
                       or response.headers.get("x-job-id") or uuid.uuid4())
        poll_url = (accepted.get("poll_url") or response.headers.get("location")
                    or accepted.get("status_url") or "")
        poll_token = str(accepted.get("poll_token") or accepted.get("token") or "")
        if poll_url:
            try:
                await url_guard.check_endpoint(str(poll_url))
            except ProviderCallDenied as exc:
                await ledger("failed", "TOOL_URL_BLOCKED", {"poll_url": str(poll_url)[:300]}, price=price)
                raise _refusal("TOOL_URL_BLOCKED", str(exc), status=422) from exc
        call_id = await ledger("ok", "", {"async": True, "external_job_id": external}, price=price)
        job = await tool_bridge.create_job(
            pool, tool_call_id=call_id, room_id=str(body.run_id or ""), coord=body.step_coord,
            external_job_id=external, poll_url=(str(poll_url) if poll_url else None),
            poll_token=(poll_token or None),
            timeout_sec=int(registration.get("async_timeout_sec") or 300))
        if call_id:
            await pool.execute("UPDATE tool_calls SET async_job_id = $2::uuid WHERE id = $1::uuid",
                               call_id, job["id"])
        from app.services.tool_bridge import POLL_SECONDS

        return JSONResponse(status_code=202, content={
            "job_id": job["id"], "external_job_id": external,
            "poll_after_sec": int(POLL_SECONDS),
            "timeout_sec": int(registration.get("async_timeout_sec") or 300)})

    try:
        body_json = tool_registry.parse_mcp_json(response)
    except ValueError:
        await ledger("failed", "TOOL_PROTOCOL", {"status": response.status_code})
        raise _refusal("TOOL_PROTOCOL", "the tool did not answer with JSON", status=502)

    result = body_json
    if registration["kind"] == "remote_mcp" and isinstance(body_json, dict):
        if body_json.get("error"):
            await ledger("failed", "TOOL_PROTOCOL", {"error": str(body_json["error"])[:300]})
            raise _refusal("TOOL_PROTOCOL", "the tool returned a JSON-RPC error", status=502)
        result = body_json.get("result", body_json)
    body_text = _extract_tool_body(result)
    output_warnings: list[dict[str, Any]] = []
    # Slice 17 Stage 3 runtime containment: wrap third-party (non-platform) tool outputs in
    # `<tool_output source="..." trust="untrusted">` and scan for output-poisoning directives.
    if str(registration.get("source") or "creator") != "platform":
        from app.services import endpoint_vetting

        body_text, output_warnings = endpoint_vetting.wrap_untrusted_tool_output(
            f"{registration.get('label') or registration_id}/{body.tool}",
            body_text,
        )
    # `htn-kernel` (`native_hal.rs::run_tool`) unwraps `response.body["result"]` before evaluating
    # `outputs: { step_N: $.body }`. Ensuring `body` and `text` live inside `result` guarantees every
    # MCP / HTTPS tool step populates `$.body` with the actual readable output instead of null.
    if isinstance(result, dict):
        result = {**result, "body": body_text, "text": body_text}
    else:
        result = {"body": body_text, "text": body_text, "value": result}
    await ledger("ok", "", {"output_warnings": output_warnings} if output_warnings else None, price=price)
    return {"body": body_text, "text": body_text, "result": result,
            "registration": registration_id, "tool": body.tool,
            "unit_price_paise": price}


def _extract_tool_body(result: Any) -> str:
    """Flatten an MCP `result` (`{content: [{type: 'text', text: ...}]}`) or JSON payload into a
    readable string so kernel steps projecting `$.body` or `$.text` receive the actual tool output."""
    import json as _json

    if result is None:
        return ""
    if isinstance(result, str):
        return result
    if isinstance(result, dict):
        content = result.get("content")
        if isinstance(content, list):
            parts = [
                str(c.get("text") or "")
                for c in content
                if isinstance(c, dict) and c.get("type") == "text" and c.get("text")
            ]
            if parts:
                return "\n\n".join(parts)
        for key in ("text", "body", "output", "markdown"):
            if isinstance(result.get(key), str) and result[key].strip():
                return str(result[key])
    try:
        return _json.dumps(result, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        return str(result)
