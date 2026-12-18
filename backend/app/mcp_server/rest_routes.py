"""The REST app's routers, mounted on the MCP server so one service serves both surfaces.

`app.main:app` and `app.mcp_server.server:app` are two FastAPI applications with different jobs:
the first is the website's API (`/v1/*`), the second is the MCP transport plus a handful of
`custom_route`s. Only the second has ever been deployed, which is why `/v1/import/github`,
`/v1/trials/*`, `/v1/rooms/*/canvas*` and `/internal/sandbox/exec` answered 404 in production even
though the code was in the image.

This module closes that gap without folding the two *processes* together: the four routers are
mounted on their own FastAPI apps, and an ASGI dispatcher sends only their paths to them. Everything
else — `/mcp`, `/oauth/*`, `/v1/contact`, `/v1/rooms/{id}/agent`, the WebSocket — reaches the MCP
server untouched.

## Why the paths are listed explicitly

The MCP server already owns `/v1/rooms/{id}/agent`, `/route`, `/way`, `/docs` and more, each with its
own token check. A prefix match on `/v1/rooms/` would put those behind the website's actor
middleware and change their auth without anyone asking. So a request is a *user* path only when it
is one of the routers' own paths, and the room paths are matched by their suffix (`/canvas`,
`/blobs`) rather than by their prefix.

## Why two sub-apps and not one

`/internal/sandbox/exec` is service-to-service: the kernel presents `X-HTN-Internal-Token`, not a
user's bearer. The actor middleware would see no identity and either pass it through anonymously or
refuse it, depending on the deployment's visibility flag — neither is the check that route wants. It
gets its own app, with no actor middleware, and answers with its own token.

## Why CORS is added last

Starlette builds the middleware stack by wrapping in reverse, so the middleware added **last** is the
outermost. CORS must be outermost: a browser's `OPTIONS` preflight carries no `Authorization`
header, and an auth middleware in front of it would refuse the preflight and block the real request.
`allowed_origins()` is the same explicit allow-list the MCP server's own browser-facing routes use
(`DELEGATE_ALLOWED_ORIGINS`, defaulting to the production site) — never `*`, never cookies.
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.mcp_server.delegate_routes import allowed_origins
from app.services.authn import install_actor_middleware

#: Paths whose identity is a website session. `github_import`, `trials`, `account_models` and `tools` carry their own
#: prefixes; the canvas router is matched below because its prefix (`/v1/rooms/`) is shared with routes this
#: module must not touch.
USER_PREFIXES = ("/v1/import", "/v1/github/claim", "/v1/trials", "/v1/account/models", "/v1/models/probe",
                 "/v1/models/catalog",
                 "/v1/tools", "/v1/endpoints",
                 "/v1/search", "/v1/review", "/v1/admin/reviewers", "/v1/procedures",
                 "/v1/contributors", "/v1/recommendations", "/v1/ads", "/v1/studio",
                 "/v1/admin/metrics", "/v1/me/profile", "/v1/ways", "/v1/attribution", "/v1/latex",
                 "/v1/discussions", "/v1/ranking", "/v1/adapters")

#: Service-to-service paths: authenticated by the route itself, never by a user's bearer. The tool bridge is
#: `/v1/internal/...` because it is versioned beside the surface it serves; the sandbox runner predates that.
INTERNAL_PREFIXES = ("/internal/", "/v1/internal/", "/v1/harness/")


_AGENT_HANDOFF_PATH_RE = re.compile(
    r"^/v1/rooms/[^/]+/agent-(brief|wait|resume|blobs/[0-9a-fA-F]{64})$"
)


def is_user_path(path: str) -> bool:
    """True only for the paths `app.main` serves from these routers."""
    # One-off Way checkout and preflight quote live on the MCP server (procedure_billing_routes.py),
    # not on app.api.procedures; letting `/v1/procedures` shadow them turned both into 404s.
    if path.startswith("/v1/procedures/") and (path.endswith("/purchase") or path.endswith("/quote")):
        return False
    if _AGENT_HANDOFF_PATH_RE.match(path):
        return False
    if path.startswith(USER_PREFIXES):
        return True
    return path.startswith("/v1/rooms/") and (
        "/canvas" in path or "/blobs" in path or "/recommendations" in path
        or path.endswith("/agent-handoff") or path.endswith("/agent-presence")
        or path.endswith("/open") or path.endswith("/children")
        or path.endswith("/shred") or path.endswith("/retention"))


def is_internal_path(path: str) -> bool:
    return path.startswith(INTERNAL_PREFIXES) or bool(_AGENT_HANDOFF_PATH_RE.match(path))


def _new_app(title: str) -> FastAPI:
    # No schema, no docs: these are mounted endpoints, not a second published API.
    return FastAPI(title=title, docs_url=None, redoc_url=None, openapi_url=None)


def _build_user_app() -> FastAPI:
    from app.api import (account_models, ads, admin_metrics, contributors as contributors_api,
                         endpoints_verify, github_import, latex, procedures, profile as profile_api, recommendations, review,
                         room_canvas, search, studio, tools, trials)

    app = _new_app("kell REST (mounted on the MCP server)")
    # Added first so CORS ends up outermost; see the module docstring.
    install_actor_middleware(app, settings)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(allowed_origins()),
        # PATCH is `/v1/rooms/{id}/canvas/fields`: the canvas edits one field at a time, and a
        # preflight that refuses PATCH blocks the first keystroke that is saved.
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )
    app.include_router(github_import.router)
    app.include_router(trials.router)
    app.include_router(room_canvas.router)
    app.include_router(account_models.router)
    app.include_router(account_models.probe_router)
    app.include_router(tools.router)
    app.include_router(endpoints_verify.router)
    app.include_router(latex.router)
    # `GET /v1/search` is mounted here as well as on `app.main` (S06 parity): `/task` reads
    # MCP_ORIGIN, so a Goal group has to exist on that origin or the UI cannot render it without a
    # second, different search shape. Same router, same response: `{query, object_types, results,
    # counts}`.
    app.include_router(search.router)
    # S05's publish route and S06's review queue live on the deployed MCP service too: a router mounted
    # only in pp/main 404s in production, which is exactly how POST /v1/procedures/{id}/publish
    # shipped without a reachable endpoint. Same routers, mounted, not re-implemented.
    app.include_router(procedures.router)
    app.include_router(review.router)
    app.include_router(review.admin)
    # The creator avatar the Way card and /task draw (S05 byline).
    app.include_router(contributors_api.router)
    # S09: the room's discovery cards and the ad endpoints. Same routers as `app.main`.
    app.include_router(recommendations.router)
    app.include_router(ads.router)
    app.include_router(studio.router)
    app.include_router(admin_metrics.router)
    # /v1/me/profile was only on app.main, so the deployed MCP origin answered 404 (and the browser's
    # preflight looked like a CORS failure). Same router, mounted here.
    app.include_router(profile_api.router)
    from app.api import attribution, internal_ways

    app.include_router(internal_ways.public_router)
    app.include_router(attribution.router)
    for _mod_name in ("discussions", "ranking", "channel_adapters"):
        try:
            _mod = __import__(f"app.api.{_mod_name}", fromlist=["router"])
            app.include_router(_mod.router)
        except Exception:  # noqa: BLE001 -- never crash kell-mcp boot on an optional router
            import logging
            logging.getLogger(__name__).warning("optional router app.api.%s skipped", _mod_name, exc_info=True)
    return app


def _build_internal_app() -> FastAPI:
    from app.api import harness_proxy, internal_blobs, internal_sandbox, internal_tools, internal_ways, room_canvas

    app = _new_app("kell internal (mounted on the MCP server)")
    app.include_router(internal_sandbox.router)
    app.include_router(harness_proxy.router)
    app.include_router(room_canvas.agent_router)
    # The kernel's tool bridge (S04 §3.6). It carries the credential, so it must not sit behind the actor
    # middleware: the caller is the kernel with `X-HTN-Internal-Token`, not a person with a bearer.
    app.include_router(internal_tools.router)
    # The kernel's nested-Way bridge (S10 §3.10): fetches compiled `.procedure.md` for `https://kell.org.in/way/<id>`.
    app.include_router(internal_ways.router)
    # The kernel's blob gateway path (/internal/blobs/{room}/{digest}): the kernel fetches b://
    # bytes from the product, and in production the product is this service.
    app.include_router(internal_blobs.router)
    return app


user_app = _build_user_app()
internal_app = _build_internal_app()


def set_pool(pool: Any) -> None:
    """Called from the MCP lifespan. The routers read `request.app.state.pool`."""
    user_app.state.pool = pool
    internal_app.state.pool = pool
    try:
        from app.services import sandbox_providers
        sandbox_providers.WARM_POOL.attach_pool(pool)
        sandbox_providers.start_orphan_reconciler(pool)
    except Exception:  # noqa: BLE001
        pass


def mount(app: Any) -> Any:
    """Return an ASGI app that sends the mounted paths to their routers and the rest to `app`."""

    async def dispatch(scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            path = scope.get("path") or ""
            if is_user_path(path):
                await user_app(scope, receive, send)
                return
            if is_internal_path(path):
                await internal_app(scope, receive, send)
                return
        await app(scope, receive, send)

    return dispatch
