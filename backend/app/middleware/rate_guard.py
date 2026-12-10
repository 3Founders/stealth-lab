"""ASGI rate guard for the expensive/user-triggered routes (S09 launch hardening).

The counters live in Postgres (`rate_windows`, migration 263), so two `kell-mcp` replicas share one
budget. The middleware is deliberately small: it matches three prefixes, keys on the caller's
address, and answers 429 before the route does any work.

Configured with `pool_getter`, because the MCP app learns its pool in `lifespan`, after the ASGI app
was built. `app.main` can rely on `request.app.state.pool`.
"""
from __future__ import annotations

import os
import re
from typing import Any, Callable, Iterable, Optional

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse


def _limit(env: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(env, str(default))))
    except ValueError:
        return default


class SharedRateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: Any, *, pool_getter: Optional[Callable[[Request], Any]] = None) -> None:
        super().__init__(app)
        self._pool_getter = pool_getter
        # (name, matcher, limit). `/v1/tools` is a prefix; the run start is exactly one path segment deep.
        self._rules: Iterable[tuple[str, Any, int]] = (
            ("import", lambda p: p == "/v1/import" or p.startswith("/v1/import/"),
             _limit("RATE_IMPORT_PER_MIN", 12)),
            ("tools", lambda p: p == "/v1/tools" or p.startswith("/v1/tools/"),
             _limit("RATE_TOOLS_PER_MIN", 120)),
            ("run_start", lambda p: bool(re.match(r"^/v1/rooms/[^/]+/run/start$", p)),
             _limit("RATE_RUN_START_PER_MIN", 30)),
        )

    def _pool(self, request: Request) -> Any:
        if self._pool_getter is not None:
            return self._pool_getter(request)
        return getattr(request.app.state, "pool", None)

    @staticmethod
    def _address(request: Request) -> str:
        fwd = request.headers.get("x-forwarded-for", "")
        return fwd.split(",")[0].strip() or (
            request.client.host if getattr(request, "client", None) else "unknown")

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if request.method == "OPTIONS":
            return await call_next(request)
        for name, matches, limit in self._rules:
            if not matches(path):
                continue
            from app.services import rate_limit

            key = f"http:{name}:{self._address(request)}"
            if not await rate_limit.allow(self._pool(request), key, limit):
                return JSONResponse(
                    {"detail": "too many requests; slow down and try again in a minute"},
                    status_code=429, headers={"Retry-After": "60"})
            break
        return await call_next(request)
