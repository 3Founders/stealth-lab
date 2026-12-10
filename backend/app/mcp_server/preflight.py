"""Answer browser CORS preflights before auth or routing (S09/S10 production hardening).

`OPTIONS` carries no `Authorization` header. Any auth middleware, custom-route handler or missing
route in front of it turns a legitimate preflight into a 401/404 and the browser blocks the real
call. This outermost ASGI wrapper answers every preflight for an allowed origin with a 204 and the
same CORS headers the REST app uses; everything else passes through untouched.
"""
from __future__ import annotations

from typing import Callable, Iterable

from starlette.types import ASGIApp, Message, Receive, Scope, Send

ALLOW_METHODS = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
ALLOW_HEADERS = ("authorization, content-type, x-requested-with, x-stealthlab-data-class, "
                 "x-stealthlab-org, x-stealthlab-max-cost-usd, x-htn-internal-token, x-htn-subject")


class PreflightMiddleware:
    def __init__(self, app: ASGIApp, *, origins: Callable[[], Iterable[str]]) -> None:
        self.app = app
        self._origins = origins

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http" or scope.get("method") != "OPTIONS":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        origin = headers.get("origin", "")
        allowed = set(self._origins())
        if origin and origin in allowed:
            wanted = headers.get("access-control-request-headers") or ALLOW_HEADERS
            response_headers = [
                (b"access-control-allow-origin", origin.encode("latin-1")),
                (b"vary", b"Origin"),
                (b"access-control-allow-methods", ALLOW_METHODS.encode("latin-1")),
                (b"access-control-allow-headers", wanted.encode("latin-1")),
                (b"access-control-max-age", b"600"),
                (b"content-length", b"0"),
            ]
            await send({"type": "http.response.start", "status": 204, "headers": response_headers})
            await send({"type": "http.response.body", "body": b""})
            return
        # No (or an unknown) origin: route it normally so a non-browser caller sees the real answer.
        await self.app(scope, receive, send)
