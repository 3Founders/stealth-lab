"""
The OpenAI-compatible chat surface on the hosted MCP service, for the kell website:

  POST /v1/chat/completions   OpenAI Chat Completions, optionally streamed (Server-Sent Events)
  GET  /v1/models             the direct models this person may use

Why here. The same router exists on the full API app (app/api/chat_completions.py), but the hosted deployment runs only the
MCP service, so the site had nothing to call for kell's own pilot models. This is a thin HTTP layer over the same governed
path (app/providers/chat.py): org policy, allow-lists, data classes, per-user daily and organization monthly dollar caps,
the platform egress policy and the ledger all apply exactly as they do for the `call_model` tool. Nothing here widens them.

Who may call: a signed-in person's Supabase WEBSITE-SESSION token (same rule as /v1/delegate; see delegate_routes.py for why
MCP-flow tokens are not accepted here). The person must hold the `execution:run` scope, which every signed-in user gets.

Which organization pays: the caller names one with X-Stealthlab-Org, which must be one they belong to. When they send none
and the pilot is configured (KELL_PILOT_ORG_ID), the pilot organization pays, so a person in several organizations still
gets the capped pilot without choosing. Otherwise the governed path decides (one membership -> that one; several -> refused
with a message asking them to name one).

Data class: X-Stealthlab-Data-Class, default USER_PRIVATE (the most conservative), which the pilot policy refuses. The
pilot models take PUBLIC_SOURCE, PUBLIC_DERIVED and GLOBAL_PROCEDURE only.

Abuse limits (in this process only; the MCP service runs one worker): per client address 120 requests a minute before the
token is even checked, per signed-in person 20 a minute, and one request body at most 256 KB. They stand beside the dollar
caps, which stay the real control. Every answer carries `x-stealthlab-ai-generated: true`, so a client can label it as
machine-written (Z.ai's terms ask end users to be told). This surface is for kell's own apps and signed-in people, not a
public pass-through to the providers: do not hand its token to third parties.

Honest limits: the counters reset on restart and are not shared across machines, and a streamed answer is charged on the
provider's usage when the stream ends, so a client that drops mid-stream may be charged an estimate (chat.py decides).
"""
from __future__ import annotations

import logging

from types import SimpleNamespace
from typing import Any, Callable, Optional

from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from app.mcp_server.delegate_routes import allowed_origins

import os
import time
from collections import defaultdict, deque

ALLOWED_HEADERS = "authorization, content-type, x-stealthlab-data-class, x-stealthlab-org, x-stealthlab-max-cost-usd"
EXPOSED_HEADERS = "x-stealthlab-unit, x-stealthlab-connection, x-stealthlab-cost-usd, x-stealthlab-ai-generated"
log = logging.getLogger(__name__)

MAX_BODY_BYTES = int(os.environ.get("KELL_CHAT_MAX_BODY", str(512 * 1024)))
MAX_SERVICE_BODY_BYTES = int(os.environ.get("KELL_SERVICE_CHAT_MAX_BODY", str(6 * 1024 * 1024)))


class Window:
    """A sliding-window counter per key. In memory: enough for one worker, not a distributed limiter."""

    def __init__(self, limit: int, seconds: float = 60.0) -> None:
        self.limit, self.seconds, self._hits = limit, seconds, defaultdict(deque)

    def allow(self, key: str, now: Optional[float] = None) -> bool:
        now = time.monotonic() if now is None else now
        q = self._hits[key]
        while q and now - q[0] >= self.seconds:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        if len(self._hits) > 20000:                       # forget idle keys so the table cannot grow without bound
            for k in [k for k, v in self._hits.items() if not v or now - v[-1] >= self.seconds][:5000]:
                self._hits.pop(k, None)
        return True


BY_ADDRESS = Window(int(os.environ.get("KELL_CHAT_PER_IP_PER_MIN", "120")))
BY_PERSON = Window(int(os.environ.get("KELL_CHAT_PER_USER_PER_MIN", "20")))

#: The limits, shared by the in-process fallback and the Postgres counter (S09: `numReplicas: 2`).
ADDRESS_PER_MIN = int(os.environ.get("KELL_CHAT_PER_IP_PER_MIN", "120"))
PERSON_PER_MIN = int(os.environ.get("KELL_CHAT_PER_USER_PER_MIN", "20"))


async def allow_shared(pool: Any, key: str, limit: int, *, seconds: float = 60.0) -> bool:
    """One atomic fixed-window counter in Postgres, shared by every replica.

    The in-process `Window` halved the real budget with two replicas. This is one upsert per request;
    a database error falls back to allowing the request (availability over a false 429).
    """
    if pool is None:
        return True
    try:
        hits = await pool.fetchval(
            """INSERT INTO rate_windows (key, window_start, hits)
               VALUES ($1, to_timestamp(floor(extract(epoch FROM now()) / $2) * $2), 1)
               ON CONFLICT (key, window_start) DO UPDATE SET hits = rate_windows.hits + 1
               RETURNING hits""", str(key), float(seconds))
        return int(hits or 0) <= int(limit)
    except Exception:  # noqa: BLE001 -- before 263: the in-process fallback still protects one worker
        return True


def client_address(request: Request) -> str:
    """The caller's address; behind Railway's proxy that is the first X-Forwarded-For entry."""
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() or (request.client.host if getattr(request, "client", None) else "unknown")
TOOL_NAME = "chat_completions"


def cors_headers(request: Request) -> dict[str, str]:
    origin = request.headers.get("origin", "")
    if origin and origin in allowed_origins():
        return {"Access-Control-Allow-Origin": origin, "Vary": "Origin", "Access-Control-Allow-Headers": ALLOWED_HEADERS,
                "Access-Control-Allow-Methods": "GET, POST, PUT, OPTIONS", "Access-Control-Expose-Headers": EXPOSED_HEADERS,
                "Access-Control-Max-Age": "600"}
    return {"Vary": "Origin"}


def _error(request: Request, status: int, message: str, kind: str, code: Optional[str] = None) -> JSONResponse:
    """OpenAI's error envelope, which every client library already parses."""
    return JSONResponse({"error": {"message": message, "type": kind, "code": code}}, status_code=status,
                        headers={**cors_headers(request), "Cache-Control": "no-store"})


def _kind(status: int) -> str:
    return {401: "authentication_error", 429: "rate_limit_error"}.get(status, "api_error")


def _failure(request: Request, exc: Exception) -> JSONResponse:
    """The MCP route's envelope, around the same shared decision as the API app's surface."""
    from app.providers import attempts
    from app.providers import chat as _chat

    if isinstance(exc, _chat.ChatRequestInvalid):
        return _error(request, 400, str(exc), "invalid_request_error", "invalid_request")
    answer = attempts.answer_for(exc)
    if answer is None:
        raise exc
    status, kind, code = answer
    return _error(request, status, attempts.message_of(exc), kind, code)


class Identity:
    """Who the website request is, as far as the governed path needs it."""

    def __init__(self, actor_id: str, scope: Any, org_ids: tuple[str, ...], user_id: Optional[str] = None) -> None:
        self.actor_id, self.scope, self.org_ids = actor_id, scope, org_ids
        self.user_id = str(user_id).lower() if user_id else None       # also the id of the person's own wallet account
        self.claims: dict = {}                                          # the validated token's claims (phone, amr ...), set by resolve_identity


async def resolve_identity(verifier: Any, pool: Any, request: Request, is_local: Callable[[Request], bool]
                           ) -> tuple[Optional[Identity], Optional[tuple[str, int]]]:
    """Website-session token -> Identity (with organization memberships, pilot enrolment applied), or (None, (why, status))."""
    from app.services import auth_context as ac
    from app.services.access import AccessScope

    cfg = getattr(verifier, "_oidc_config", None)
    if cfg is None:
        if is_local(request):                      # a bare local checkout: loopback only, the single local user
            return Identity("local-user", AccessScope.for_user("local-user"), ()), None
        return None, ("sign-in is not configured on this server", 503)
    h = request.headers.get("authorization", "")
    token = h[7:].strip() if h.lower().startswith("bearer ") else ""
    if not token:
        return None, ("sign in first", 401)
    from app.config import settings
    from app.services.authn import IdentityInactive, TokenRejected, supabase_token_allowed, validate_token_async

    try:
        actor = await validate_token_async(token, config=cfg, jwks_provider=verifier._jwks_provider)
    except TokenRejected:
        return None, ("your session is not valid; sign in again", 401)
    why = supabase_token_allowed(actor, cfg, surface="api", split=bool(getattr(settings, "split_supabase_tokens", True)))
    if why:
        return None, (why, 401)
    if pool is None:
        return None, ("the server is starting; retry shortly", 503)
    try:
        ctx = await ac.resolve_auth_context(pool, actor)
    except IdentityInactive:
        return None, ("this account is inactive", 403)
    except Exception:  # noqa: BLE001 -- cannot establish identity state: no access
        return None, ("could not verify your account right now", 503)
    if ac.EXECUTION_RUN not in ctx.scopes:
        return None, ("this account may not run models", 403)
    org_ids = tuple(ctx.org_ids)
    from app.services import pilot_enrol as pilot
    from app.services import accounts
    if accounts.enabled():
        org_ids = await accounts.resolve_orgs(pool, user_id=ctx.user_id, org_ids=org_ids)
    elif await pilot.ensure_pilot_member(pool, user_id=ctx.user_id, org_ids=org_ids):
        org_ids = (*org_ids, pilot.pilot_org_id())
    scope = (AccessScope.for_org_member(actor.subject, list(org_ids), ctx.user_id) if org_ids
             else AccessScope.for_user(actor.subject))
    ident = Identity(actor.subject, scope, org_ids, ctx.user_id)
    ident.claims = dict(actor.claims or {})
    return ident, None


def paying_org(requested: Optional[str], org_ids: tuple[str, ...], pilot_org: Optional[str],
               own_account: Optional[str] = None) -> tuple[Optional[str], Optional[str]]:
    """(account, error). A named account must be one the person belongs to (their own wallet account counts); unnamed -> the
    pilot org when configured and they are in it; else a team they belong to when it is the only one, else their own wallet."""
    member = {o.lower() for o in org_ids}
    own = own_account.lower() if own_account else None
    if requested:
        req = requested.strip().lower()
        return (req, None) if req in member else (None, "you are not a member of that organization")
    if pilot_org and pilot_org in member:
        return pilot_org, None
    teams = member - ({own} if own else set())
    if len(teams) == 1:
        return next(iter(teams)), None
    if not teams and own in member:
        return own, None
    if len(member) == 1:
        return next(iter(member)), None
    return None, None


def fallback_models(header: Optional[str]) -> list[str]:
    """X-Stealthlab-Fallback-Models: the models to try, in order, when the chosen one cannot answer (a dead provider, no connection
    for it). The same header and limit as app/api/chat_completions.py; the desktop app sends kell's whole ladder (desktop/lib/pooled.ts).
    It was ignored here, so a dead model failed the desktop's turn (2026-11-08)."""
    return [m.strip() for m in (header or "").split(",") if m.strip()][:5]


async def _service_caller(pool: Any, request: Request) -> tuple[Optional[tuple[str, str]], Optional[tuple[int, str]]]:
    """-> ((run_id, owner_id), None) when a verified service calls for one run, else (None, refusal|None).

    None/None means "not a service call", which is the website path. A service credential that is
    present but wrong is a refusal, never a fallthrough to the anonymous path.
    """
    raw = (request.headers.get("x-stealth-service-token") or "").strip()
    if not raw:
        return None, None
    from app.config import settings
    from app.services.service_identity import PgServiceRegistry, ServiceTokenConfig, verify_service_token

    cfg = ServiceTokenConfig.from_settings(settings)
    if cfg is None:
        return None, ("service authentication is not configured", 401)
    try:
        ctx = await verify_service_token(raw, config=cfg, registry=PgServiceRegistry(pool))
    except Exception:  # noqa: BLE001 -- any verifier failure is a 401, never anonymous
        log.warning("service credential rejected at the chat gateway", exc_info=True)
        return None, ("invalid service credential", 401)
    if "execution:run" not in (getattr(ctx, "scopes", ()) or ()):
        return None, ("this service may not make model calls for a run", 403)
    run_id = (request.headers.get("x-htn-run-id") or "").strip()
    if not run_id:
        return None, ("a service model call must name the run it is for (X-HTN-Run-Id)", 400)
    row = await pool.fetchrow(
        """SELECT COALESCE(
                      NULLIF(w.owner_id, ''),
                      NULLIF(w.tenant_key, ''),
                      NULLIF(p.owner_id, ''),
                      NULLIF(p.tenant_key, '')
                  ) AS owner_id
             FROM way_runs w
             LEFT JOIN way_runs p ON p.room_key = w.parent_room_key
            WHERE w.id = $1::uuid""",
        run_id[4:] if run_id.startswith("run-") else run_id,
    )
    if row is None or not row["owner_id"]:
        return None, ("no such run", 404)
    return (run_id, str(row["owner_id"])), None


def _service_refusal(request: Request, exc: BaseException) -> Response:
    status = int(getattr(exc, "status", 403) or 403)
    kind = "permission_error" if status in (401, 402, 403) else "invalid_request_error"
    return _error(request, status, str(exc), kind)


async def _record_run_attempt(pool: Any, request: Request, params: Any, resolved: Any,
                              outcome: Any, failure: Optional[BaseException], run_id: str) -> None:
    """One `model_attempts` row per attempt, against the run and its step (never raises)."""
    from app.providers import attempts

    if params is None:
        return
    try:
        tier = getattr(resolved, "tier", "platform") or "platform"
        mode = params.mode or _chat_mode(params.unit)
        if outcome is not None:
            rows = attempts.attempts_for(
                outcome.fell_back, requested=params.unit, mode=mode, tier=tier,
                final={"connection_id": outcome.connection_id, "provider": outcome.provider,
                       "model": outcome.model, "latency_ms": outcome.usage.get("latency_ms"),
                       "cost_usd": outcome.usage.get("cost_usd"),
                       "input_tokens": outcome.usage.get("tokens_in"),
                       "cached_tokens": outcome.usage.get("tokens_cache_read")})
        else:
            rows = [attempts.Attempt(
                requested=params.unit, mode=mode, tier=tier, connection="(none answered)", provider="",
                model=params.unit,
                outcome="refused" if isinstance(failure, ProviderCallDenied) else "failed",
                reason=str(failure or "")[:400])]
        step = (request.headers.get("x-htn-step-coord") or "").strip() or None
        # The kernel sends run-<uuid>; model_attempts.run_id is a uuid column.
        ident = run_id[4:] if run_id.startswith("run-") else run_id
        rows = [attempts.Attempt(**{**row.__dict__, "run_id": ident, "step_coord": step}) for row in rows]
        await attempts.record(pool, rows)
    except Exception:  # noqa: BLE001 -- the record must never change the answer
        log.warning("could not record this run's model attempts", exc_info=True)


def _chat_mode(unit: str) -> str:
    from app.providers import chat as _provider_chat

    return _provider_chat.chat_mode(unit)


def register(server: Any, verifier: Any, pool_getter: Callable[[], Any], is_local: Callable[[Request], bool]) -> None:
    """Attach the routes to the MCP server's custom-route table."""

    async def authed(request: Request):
        address_ok = await allow_shared(pool_getter(), f"chat:ip:{client_address(request)}", ADDRESS_PER_MIN)
        if not address_ok:
            return None, ("too many requests from this address; slow down", 429)
        who, refusal = await resolve_identity(verifier, pool_getter(), request, is_local)
        if who is not None:
            person_ok = await allow_shared(pool_getter(), f"chat:user:{who.actor_id}", PERSON_PER_MIN)
            if not person_ok:
                return None, ("too many requests; wait a minute", 429)
        return who, refusal

    @server.custom_route("/v1/models", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def models(request: Request) -> Response:
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        who, refusal = await authed(request)
        if refusal is not None:
            return _error(request, refusal[1], refusal[0], _kind(refusal[1]))
        from app.providers import chat as _chat
        return JSONResponse({"object": "list", "data": await _chat.list_models(who.scope)},
                            headers={**cors_headers(request), "Cache-Control": "no-store"})

    @server.custom_route("/v1/tools/prefs", methods=["GET", "PUT", "OPTIONS"], include_in_schema=False)
    async def tool_prefs(request: Request) -> Response:
        """The person's tool preference: may kell use tools that need a sign-in? (app/tool_routing/prefs.py)"""
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        who, refusal = await authed(request)
        if refusal is not None:
            return _error(request, refusal[1], refusal[0], _kind(refusal[1]))
        from app.tool_routing import prefs as _prefs
        pool = pool_getter()
        headers = {**cors_headers(request), "Cache-Control": "no-store"}
        if request.method == "GET":
            return JSONResponse({"allow_signin_tools": await _prefs.allow_signin(pool, who.actor_id)}, headers=headers)
        try:
            body = await request.json()
        except ValueError:
            return _error(request, 400, "the body must be JSON", "invalid_request_error")
        if not isinstance(body, dict) or not isinstance(body.get("allow_signin_tools"), bool):
            return _error(request, 400, "give allow_signin_tools as true or false", "invalid_request_error")
        value = await _prefs.set_allow_signin(pool, who.actor_id, body["allow_signin_tools"])
        return JSONResponse({"allow_signin_tools": value}, headers=headers)

    @server.custom_route("/v1/chat/completions", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def completions(request: Request) -> Response:
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        # A kernel run's model step arrives as a SERVICE, not as a person: it carries the run's id and
        # the gateway decides whose credential pays (docs/blinkit/slice03spec.md §3.2). A request with
        # no service credential takes the website path exactly as before.
        service, service_refusal = await _service_caller(pool_getter(), request)
        if service_refusal is not None:
            return _error(request, service_refusal[1], service_refusal[0], _kind(service_refusal[1]))
        if service is not None:
            run_id, owner = service
            from app.services.access import AccessScope

            who = Identity(owner, AccessScope.for_user(owner), ())
        else:
            who, refusal = await authed(request)
            if refusal is not None:
                return _error(request, refusal[1], refusal[0], _kind(refusal[1]))
        body_limit = MAX_SERVICE_BODY_BYTES if service is not None else MAX_BODY_BYTES
        declared_len = int(request.headers.get("content-length") or 0)
        if declared_len > body_limit:
            return JSONResponse(
                {
                    "error": {
                        "message": "the request body is too large",
                        "type": "invalid_request_error",
                        "code": "request_too_large",
                        "max_bytes": body_limit,
                        "received_bytes": declared_len,
                    }
                },
                status_code=413,
                headers=cors_headers(request),
            )
        try:
            raw_bytes = await request.body()
            if len(raw_bytes) > body_limit:
                return JSONResponse(
                    {
                        "error": {
                            "message": "the request body is too large",
                            "type": "invalid_request_error",
                            "code": "request_too_large",
                            "max_bytes": body_limit,
                            "received_bytes": len(raw_bytes),
                        }
                    },
                    status_code=413,
                    headers=cors_headers(request),
                )
            import json as _json
            raw = _json.loads(raw_bytes)
        except ValueError:
            return _error(request, 400, "the request body is not valid JSON", "invalid_request_error", "invalid_json")
        from app.config import settings
        from app.providers import chat as _chat
        from app.providers.types import ProviderCallDenied, ProviderCallFailed
        from app.services import pilot_enrol as pilot

        org, why = paying_org(request.headers.get("x-stealthlab-org"), who.org_ids, pilot.pilot_org_id(), who.user_id)
        if why:
            return _error(request, 403, why, "permission_error", "policy_denied")
        try:
            max_cost = float(request.headers["x-stealthlab-max-cost-usd"]) if request.headers.get("x-stealthlab-max-cost-usd") else None
        except ValueError:
            return _error(request, 400, "X-Stealthlab-Max-Cost-Usd must be a number", "invalid_request_error", "invalid_request")
        fallbacks = fallback_models(request.headers.get("x-stealthlab-fallback-models"))
        pool = pool_getter()
        resolved = None
        connections = None
        params = None
        from app.services import user_models

        try:
            params = _chat.parse_chat_body(raw)
            if service is not None and run_id:

                # params.model is the bare model id; params.unit carries the |direct scaffold, and a
                # listing (and the provider body) are keyed on the name. Passing the unit here made every
                # creator/BYO lookup miss and fall back to the platform (found live, 2026-12-10).

                resolved = await user_models.resolve_for_run(pool, run_id=run_id, model=params.model)
                if resolved.key is not None:
                    from app.providers import secrets as _secrets

                    _secrets.register_secret_resolver("userkey", user_models.UserKeyResolver(pool))
                    conn, spec = user_models.connection_for_key(resolved.key, model=params.model,
                                                                listing=resolved.listing)
                    connections = [(conn, spec)]
            outcome = await _chat.chat(
                pool, who.scope, params, fallback_models=fallbacks, actor=who.actor_id,
                tenant_id=org or (who.org_ids[0] if who.org_ids else None), org_id=org,
                # A run’s model step is paid the way a headless run’s steps are paid: the run owner’s own
                # scope, never an organisation’s (run_chat_routes.py makes the same distinction). An
                # organisation governs only a call the website makes on its behalf.
                governed=settings.deployment_mode == "shared" and service is None,
                data_class=request.headers.get("x-stealthlab-data-class") or "USER_PRIVATE",
                max_cost_usd=max_cost, tool=TOOL_NAME, mode=params.mode, connections=connections)
        except user_models.UserModelError as exc:
            return _service_refusal(request, exc)
        except (_chat.ChatRequestInvalid, ProviderCallDenied, ProviderCallFailed) as exc:
            if service is not None:
                await _record_run_attempt(pool, request, params, resolved, None, exc, run_id)
            return _failure(request, exc)
        if service is not None:
            await _record_run_attempt(pool, request, params, resolved, outcome, None, run_id)
        headers = {**cors_headers(request), "x-stealthlab-unit": outcome.unit, "x-stealthlab-connection": outcome.connection_id,
                   "x-stealthlab-ai-generated": "true"}
        if outcome.fell_back:
            headers["x-stealthlab-fell-back"] = ",".join(str(f.get("unit")) for f in outcome.fell_back)
        if outcome.stream is not None:
            headers.update({"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
            return StreamingResponse(outcome.stream, media_type="text/event-stream", headers=headers)
        if outcome.usage.get("cost_usd") is not None:
            from app.services import fx
            cost_usd = outcome.usage["cost_usd"]
            headers["x-stealthlab-cost-usd"] = f"{cost_usd:.6f}"
            headers["x-htn-metered-cost-inr"] = f"{fx.usd_to_inr(cost_usd):.6f}"
        headers["Cache-Control"] = "no-store"
        return JSONResponse(outcome.json, headers=headers)
