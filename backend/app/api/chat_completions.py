"""The OpenAI- and Anthropic-compatible surface over the governed provider connections.

  POST /v1/chat/completions       OpenAI Chat Completions (OpenCode, Cline, most harnesses)
  POST /v1/responses              OpenAI Responses API, stateless (Codex CLI)
  POST /v1/messages               Anthropic Messages (Claude Code via ANTHROPIC_BASE_URL + ANTHROPIC_AUTH_TOKEN)
  POST /v1/messages/count_tokens  a rough estimate, free of charge
  GET  /v1/models                 the models the caller may use

All of them end in one place, app/providers/chat.py, so the policy, budget, ledger, failover and data-class checks are
the same whichever shape a client speaks. The Messages and Responses shapes are translated by app/providers/shims.py.
This module is HTTP only: identity, limits, headers, error envelopes.

Point a client at `{server}/v1` with a kell bearer token (Anthropic clients: ANTHROPIC_AUTH_TOKEN, which is sent as
`Authorization: Bearer`; a key sent only as `x-api-key` is not read).

Per-request controls are headers, because the bodies are the vendors' schemas and must stay that:
  X-Stealthlab-Org              which organisation pays, when the caller belongs to several
  X-Stealthlab-Data-Class       the sensitivity of the prompt (default USER_PRIVATE, the most conservative private class)
  X-Stealthlab-Max-Cost-Usd     refuse if this single call could cost more than this
  X-Stealthlab-Fallback-Models  comma-separated models to try, in order, if every endpoint of the first is down

The org policy must list the tool name `chat_completions` in allowed_tools, like any other tool.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.api.deps import enforce_limits, get_auth_context, get_scope, make_cost_recorder, require_scopes
from app.config import settings
from app.providers import chat as _chat
from app.providers import shims
from app.providers.types import ProviderCallDenied, ProviderCallFailed, estimate_tokens
from app.services import auth_context as _ac
from app.providers import secrets as _secrets
from app.services import user_models
from app.services.access import AccessScope

#: The body field that names `auto` or `pinned` (docs/blinkit/slice03spec.md §3.3). Not part of the OpenAI schema, so
#: it is read here and never forwarded: a provider that received it would reject the request.
MODE_FIELD = "x-stealthlab-mode"

log = logging.getLogger(__name__)

router = APIRouter(prefix="/v1", tags=["openai-compatible"])

TOOL_NAME = "chat_completions"


@dataclass(frozen=True)
class Controls:
    org: Optional[str]
    data_class: str
    max_cost_usd: Optional[float]
    fallbacks: list


def _controls(
    x_stealthlab_org: Optional[str] = Header(default=None),
    x_stealthlab_data_class: Optional[str] = Header(default=None),
    x_stealthlab_max_cost_usd: Optional[float] = Header(default=None),
    x_stealthlab_fallback_models: Optional[str] = Header(default=None),
) -> Controls:
    return Controls(org=x_stealthlab_org, data_class=x_stealthlab_data_class or "USER_PRIVATE",
                    max_cost_usd=x_stealthlab_max_cost_usd,
                    fallbacks=[m.strip() for m in (x_stealthlab_fallback_models or "").split(",") if m.strip()][:5])


def _openai_error(status: int, message: str, kind: str, code: Optional[str] = None) -> JSONResponse:
    """OpenAI's error envelope, which every client library already parses."""
    return JSONResponse({"error": {"message": message, "type": kind, "code": code}}, status_code=status)


def _anthropic_error(status: int, message: str, kind: str, code: Optional[str] = None) -> JSONResponse:
    kinds = {"invalid_request_error": "invalid_request_error", "permission_error": "permission_error",
             "rate_limit_error": "rate_limit_error", "api_error": "api_error"}
    if status == 404:
        kinds["invalid_request_error"] = "not_found_error"
    return JSONResponse({"type": "error", "error": {"type": kinds.get(kind, "api_error"), "message": message}},
                        status_code=status)


Fail = Callable[[int, str, str, Optional[str]], JSONResponse]


def _message(exc: BaseException) -> str:
    """The exception's message, whole.

    Python truncates `str(e)` to 511 characters with no ellipsis once its `args` hold a single string longer than
    that, and our refusals are long (they say which model, why it failed, and that it was not substituted). Read
    `args[0]` so the detail survives into the client's error envelope.
    """
    first = exc.args[0] if exc.args else None
    return first if isinstance(first, str) and first else str(exc)


def _failure_response(exc: Exception, fail: Fail) -> JSONResponse:
    if isinstance(exc, _chat.ChatRequestInvalid):
        return fail(400, str(exc), "invalid_request_error", "invalid_request")
    if isinstance(exc, ProviderCallDenied) and _message(exc).startswith("unknown data_class"):
        return fail(403, _message(exc), "permission_error", "policy_denied")
    # A strict data class on an endpoint that has not declared zero retention (docs/blinkit/slice03spec.md §3.3).
    # 422: the request is well-formed and the caller is allowed; this endpoint is not approved for this data.
    if isinstance(exc, ProviderCallDenied) and "has not declared zero data retention" in _message(exc):
        return fail(422, _message(exc), "invalid_request_error", "data_class_not_allowed")
    # A pinned model that could not answer (docs/blinkit/slice03spec.md §3.3). It is not a permission problem and not
    # an invalid request: the request was fine, the model was not there, and it was not substituted. 503 with its own
    # code, so a client can wait and retry the SAME model rather than "fix" a request that was never wrong.
    if isinstance(exc, ProviderCallFailed) and exc.status is not None and 400 <= exc.status < 500 \
            and exc.status not in (401, 402, 403, 429) and not str(exc).startswith("MODEL_UNAVAILABLE"):
        return fail(400, _message(exc), "invalid_request_error", "upstream_rejected_request")
    if _message(exc).startswith("MODEL_UNAVAILABLE") and "no connection available to you offers" not in _message(exc):
        return fail(503, _message(exc), "api_error", "model_unavailable")
    if str(exc).startswith("BUDGET_EXCEEDED"):
        return fail(402, _message(exc), "permission_error", "budget_exceeded")
    if isinstance(exc, ProviderCallDenied):
        text = _message(exc)
        # "nope" — nobody offers this model: it does not exist for this caller, whether or not naming it pinned it
        # (the pinned wrapper spells that same reason with MODEL_UNAVAILABLE in front, so match inside it too).
        if "no connection available to you offers" in text:
            return fail(404, text, "invalid_request_error", "model_not_found")
        if text.startswith("MODEL_UNAVAILABLE"):
            # The model exists but could not answer, and a pin refused to substitute it (§3.3).
            return fail(503, text, "api_error", "model_unavailable")
        return fail(403, text, "permission_error", "policy_denied")
    if isinstance(exc, ProviderCallFailed):
        if exc.status == 429:
            return fail(429, str(exc), "rate_limit_error", "upstream_rate_limited")
        if exc.status is not None and 400 <= exc.status < 500 and exc.status not in (401, 402, 403):
            return fail(400, str(exc), "invalid_request_error", "upstream_rejected_request")
        return fail(502, str(exc), "api_error", "upstream_unavailable")
    raise exc


async def _json_body(request: Request, fail: Fail):
    try:
        return await request.json(), None
    except ValueError:
        return None, fail(400, "the request body is not valid JSON", "invalid_request_error", "invalid_json")


async def _run(request: Request, scope: AccessScope, limit_key: str, ctl: Controls, chat_body: Any, fail: Fail):
    """Validate the Chat Completions-shaped body and serve it. Returns (params, outcome, None) or (None, None, error)."""
    try:
        params = _chat.parse_chat_body(chat_body)
    except _chat.ChatRequestInvalid as exc:
        return None, None, _failure_response(exc, fail)
    pool = request.app.state.pool
    ctx = await get_auth_context(request)

    # A kernel run's model call (docs/blinkit/slice03spec.md §3.2). The kernel sends X-HTN-Run-Id on every
    # step it executes; when that header is present and the caller is a verified SERVICE, the credential is
    # the run's, not the caller's: the creator's key for that Way, else the buyer's own key, else the
    # platform's. A human request never carries the header, and a header on a human request is ignored.
    run_id = (request.headers.get("x-htn-run-id") or "").strip() or None
    step_coord = (request.headers.get("x-htn-step-coord") or "").strip() or None
    resolved = user_models.RunModel(tier="platform")
    connections = None
    if run_id and isinstance(ctx, _ac.ServiceAuthContext):
        try:
            platform_provider = await _platform_provider(scope, params.unit)
            resolved = await user_models.resolve_for_run(
                pool, run_id=run_id, model=params.unit, platform_provider=platform_provider)
        except user_models.UserModelError as exc:
            await _record_attempts(pool, ctx, scope, params, None, exc, ctl, run_id=run_id, step_coord=step_coord,
                                   tier="platform")
            return None, None, _refusal_response(exc, fail)
        if resolved.key is not None:
            # The plaintext exists for this request only: it is decrypted when the adapter asks for it and the
            # closure that holds it dies when the call returns (§3.4). It never reaches the kernel or a sandbox.
            _secrets.register_secret_resolver("userkey", user_models.UserKeyResolver(pool))
            conn, spec = user_models.connection_for_key(resolved.key, model=params.unit, listing=resolved.listing)
            connections = [(conn, spec)]

    recorder = make_cost_recorder(pool, limit_key, TOOL_NAME)

    async def on_done(prompt_text: str, response_text: str, provider: str, model: str) -> None:
        await recorder(SimpleNamespace(family=provider, model_id=model), prompt_text, response_text)

    try:
        outcome = await _chat.chat(
            pool, scope, params, fallback_models=ctl.fallbacks, actor=ctx.actor_id,
            tenant_id=ctl.org or (scope.org_ids[0] if scope.org_ids else None), org_id=ctl.org,
            governed=settings.deployment_mode == "shared", data_class=ctl.data_class, max_cost_usd=ctl.max_cost_usd,
            tool=TOOL_NAME, on_done=on_done, mode=params.mode, connections=connections)
    except (ProviderCallDenied, ProviderCallFailed) as exc:
        # A refusal is an attempt too (S03 §3.3): "this Way runs on model X" is only a promise if the failure to run
        # on X is visible. Recorded here, not inside `chat`, so nothing about the record can change the refusal.
        await _record_attempts(pool, ctx, scope, params, None, exc, ctl, run_id=run_id, step_coord=step_coord,
                               tier=resolved.tier)
        return None, None, _failure_response(exc, fail)
    await _record_attempts(pool, ctx, scope, params, outcome, None, ctl, run_id=run_id, step_coord=step_coord,
                           tier=resolved.tier)
    return params, outcome, None


async def _platform_provider(scope: AccessScope, unit: str) -> Optional[str]:
    """Which provider the platform would send this model to, so a BYO key for the same provider may be found."""
    try:
        conn, _spec = await _service_find_unit(scope, unit)
    except Exception:  # noqa: BLE001 -- no platform route is simply "no provider hint"
        return None
    return (conn.provider or "").strip().lower() or None


async def _service_find_unit(scope: AccessScope, unit: str):
    from app.providers import service as _provider_service

    return await _provider_service.find_unit(scope, unit)


def _refusal_response(exc: BaseException, fail: Fail) -> JSONResponse:
    """A refusal that names its own HTTP answer (a creator key used on another Way, or a run at its cap)."""
    status = int(getattr(exc, "status", 403) or 403)
    text = _message(exc)
    if text.startswith("BUDGET_EXCEEDED"):
        return fail(402, text, "permission_error", "budget_exceeded")
    return fail(status, text, "permission_error", "policy_denied")


async def _record_attempts(pool: Any, ctx: Any, scope: AccessScope, params: _chat.ChatParams,
                           outcome: Optional[_chat.ChatOutcome], failure: Optional[BaseException],
                           ctl: Controls, *, run_id: Optional[str] = None, step_coord: Optional[str] = None,
                           tier: str = "platform") -> None:
    """One `model_attempts` row per attempt this call made (docs/blinkit/slice03spec.md §3.1, §3.3).

    For chat the run is the caller and the tier is the platform's: a chat request is a person's own call, never a
    Way run, so it is never `creator` (a Way's key is looked up by the Way and never here, §3.2). A kernel run's
    call arrives with its tier already decided by `user_models.resolve_for_run`, and is recorded against the run
    and the step so cost attribution can sum it (§3.1, exit test 7). Never raises.
    """
    from app.providers import attempts

    try:
        mode = params.mode or _chat.chat_mode(params.unit)
        if outcome is not None:
            rows = attempts.attempts_for(outcome.fell_back, requested=params.unit, mode=mode, tier=tier,
                                         final={"connection_id": outcome.connection_id, "provider": outcome.provider,
                                                "model": outcome.model, "latency_ms": outcome.usage.get("latency_ms"),
                                                "cost_usd": outcome.usage.get("cost_usd")})
        else:
            rows = [attempts.Attempt(
                requested=params.unit, mode=mode, tier=tier,
                connection="(none answered)", provider="", model=params.unit,
                outcome="refused" if isinstance(failure, ProviderCallDenied) else "failed",
                reason=str(failure or "")[:400])]
        rows = [attempts.Attempt(**{**row.__dict__, "owner_id": getattr(ctx, "subject", None),
                                    "run_id": run_id, "step_coord": step_coord}) for row in rows]
        await attempts.record(pool, rows)
    except Exception:  # noqa: BLE001 -- the record must never change the answer or the refusal
        log.warning("could not record the chat call's model attempts", exc_info=True)


def _headers(outcome: _chat.ChatOutcome, *, stream: bool) -> dict:
    headers = {"x-stealthlab-unit": outcome.unit, "x-stealthlab-connection": outcome.connection_id}
    if outcome.fell_back:
        headers["x-stealthlab-fell-back"] = ",".join(str(f.get("unit")) for f in outcome.fell_back)
    if stream:
        headers.update({"cache-control": "no-cache", "x-accel-buffering": "no"})
    elif outcome.usage.get("cost_usd") is not None:
        headers["x-stealthlab-cost-usd"] = f"{outcome.usage['cost_usd']:.6f}"
    return headers


_DEP = [Depends(require_scopes(_ac.EXECUTION_RUN))]


@router.post("/chat/completions", dependencies=_DEP)
async def chat_completions(request: Request, scope: AccessScope = Depends(get_scope),
                           limit_key: str = Depends(enforce_limits), ctl: Controls = Depends(_controls)):
    raw, error = await _json_body(request, _openai_error)
    if error is not None:
        return error
    _, outcome, error = await _run(request, scope, limit_key, ctl, raw, _openai_error)
    if error is not None:
        return error
    if outcome.stream is not None:
        return StreamingResponse(outcome.stream, media_type="text/event-stream", headers=_headers(outcome, stream=True))
    return JSONResponse(outcome.json, headers=_headers(outcome, stream=False))


@router.post("/messages", dependencies=_DEP)
async def anthropic_messages(request: Request, scope: AccessScope = Depends(get_scope),
                             limit_key: str = Depends(enforce_limits), ctl: Controls = Depends(_controls)):
    raw, error = await _json_body(request, _anthropic_error)
    if error is not None:
        return error
    try:
        chat_body = shims.anthropic_to_chat(raw)
    except _chat.ChatRequestInvalid as exc:
        return _failure_response(exc, _anthropic_error)
    params, outcome, error = await _run(request, scope, limit_key, ctl, chat_body, _anthropic_error)
    if error is not None:
        return error
    if outcome.stream is not None:
        body = shims.chat_stream_to_anthropic(outcome.stream, model=params.model,
                                              input_tokens=estimate_tokens(params.prompt_text))
        return StreamingResponse(body, media_type="text/event-stream", headers=_headers(outcome, stream=True))
    return JSONResponse(shims.chat_to_anthropic(outcome.json, model=params.model), headers=_headers(outcome, stream=False))


@router.post("/messages/count_tokens", dependencies=_DEP)
async def anthropic_count_tokens(request: Request):
    """A rough estimate (about 3.5 characters a token), the same one the cost caps use. Costs nothing and calls nobody."""
    raw, error = await _json_body(request, _anthropic_error)
    if error is not None:
        return error
    try:
        if not isinstance(raw, dict):
            raise _chat.ChatRequestInvalid("the request body must be a JSON object")
        params = _chat.parse_chat_body(shims.anthropic_to_chat({**raw, "max_tokens": raw.get("max_tokens") or 1}))
    except _chat.ChatRequestInvalid as exc:
        return _failure_response(exc, _anthropic_error)
    return {"input_tokens": estimate_tokens(params.prompt_text)}


@router.post("/responses", dependencies=_DEP)
async def openai_responses(request: Request, scope: AccessScope = Depends(get_scope),
                           limit_key: str = Depends(enforce_limits), ctl: Controls = Depends(_controls)):
    raw, error = await _json_body(request, _openai_error)
    if error is not None:
        return error
    try:
        chat_body = shims.responses_to_chat(raw)
    except _chat.ChatRequestInvalid as exc:
        return _failure_response(exc, _openai_error)
    params, outcome, error = await _run(request, scope, limit_key, ctl, chat_body, _openai_error)
    if error is not None:
        return error
    now = int(time.time())
    if outcome.stream is not None:
        body = shims.chat_stream_to_responses(outcome.stream, model=params.model, now=now)
        return StreamingResponse(body, media_type="text/event-stream", headers=_headers(outcome, stream=True))
    return JSONResponse(shims.chat_to_responses(outcome.json, model=params.model, now=now), headers=_headers(outcome, stream=False))


@router.get("/models", dependencies=_DEP)
async def list_models(scope: AccessScope = Depends(get_scope)):
    return {"object": "list", "data": await _chat.list_models(scope)}
