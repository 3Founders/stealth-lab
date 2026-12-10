"""The REST routers are reachable through the MCP app, and nothing else is.

What this proves without a database, a browser or a token: the dispatcher sends the mounted paths to
their routers, leaves every MCP path alone, and the mounted apps really carry the routes. The auth
behaviour itself is the actor middleware's, which `app.main` already exercises.
"""

from __future__ import annotations

import pytest

from app.mcp_server import rest_routes

#: The paths the website and the kernel call, spelled as a client spells them.
USER_PATHS = [
    "/v1/import/github",
    "/v1/github/claim",
    "/v1/trials/room-1",
    "/v1/trials/room-1/documents",
    "/v1/trials/room-1/run",
    "/v1/rooms/room-1/canvas",
    "/v1/rooms/room-1/canvas/document",
    "/v1/rooms/room-1/canvas/fields",
    "/v1/rooms/room-1/canvas/steps/1/human-callback",
    "/v1/rooms/room-1/blobs",
    "/v1/rooms/room-1/blobs/" + "d" * 64,
    "/v1/tools/registrations",
    "/v1/tools/discover",
    "/v1/tools/oauth/callback",
]

#: Paths the MCP server already owns. Each has its own token check, and the mount must not put the
#: website's actor middleware in front of them.
MCP_PATHS = [
    "/mcp",
    "/oauth/authorize",
    "/v1/contact",
    "/v1/contributions",
    "/v1/rooms/room-1/agent",
    "/v1/rooms/room-1/docs",
    "/v1/rooms/room-1/route",
    "/v1/rooms/room-1/way",
    "/healthz",
    "/readyz",
]


def test_the_mounted_paths_are_the_routers_own_paths():
    for path in USER_PATHS:
        assert rest_routes.is_user_path(path), path
    for path in MCP_PATHS:
        assert not rest_routes.is_user_path(path), f"{path} belongs to the MCP server"


def test_the_runner_is_service_scoped_not_user_scoped():
    # The kernel presents X-HTN-Internal-Token, never a user's bearer.
    assert rest_routes.is_internal_path("/internal/sandbox/exec")
    assert not rest_routes.is_user_path("/internal/sandbox/exec")
    # The tool bridge is the same kind of caller and the same kind of route (S04 §3.6).
    assert rest_routes.is_internal_path("/v1/internal/tools/reg-1/call")
    assert not rest_routes.is_user_path("/v1/internal/tools/reg-1/call")


def test_the_mounted_apps_carry_the_routes():
    # `app.routes` holds the included routers as nested entries in this FastAPI version; the
    # OpenAPI schema is the flattened view, and it is built even though it is not served.
    user = set(rest_routes.user_app.openapi()["paths"])
    for path in (
        "/v1/import/github",
        "/v1/github/claim",
        "/v1/trials/{room_id}",
        "/v1/trials/{room_id}/run",
        "/v1/rooms/{room_id}/canvas",
        "/v1/rooms/{room_id}/canvas/steps/{coord}/human-callback",
        "/v1/rooms/{room_id}/blobs/{sha}",
        "/v1/tools/registrations",
        "/v1/tools/discover",
        "/v1/tools/oauth/callback",
    ):
        assert path in user, f"{path} is not mounted"

    internal = set(rest_routes.internal_app.openapi()["paths"])
    assert internal == {"/internal/sandbox/exec", "/v1/internal/tools/{registration_id}/call"}


@pytest.mark.asyncio
async def test_the_dispatcher_sends_each_path_to_the_right_app(monkeypatch):
    calls: list[tuple[str, str]] = []

    class Recorder:
        def __init__(self, name: str) -> None:
            self.name = name

        async def __call__(self, scope, receive, send):  # noqa: ANN001
            calls.append((self.name, scope["path"]))

    monkeypatch.setattr(rest_routes, "user_app", Recorder("user"))
    monkeypatch.setattr(rest_routes, "internal_app", Recorder("internal"))

    async def mcp(scope, receive, send):  # noqa: ANN001
        calls.append(("mcp", scope["path"]))

    mounted = rest_routes.mount(mcp)
    for path in (
        "/v1/import/github",
        "/v1/rooms/room-1/canvas",
        "/v1/tools/discover",
        "/v1/internal/tools/reg-1/call",
        "/internal/sandbox/exec",
        "/mcp",
        "/v1/contact",
        "/v1/rooms/room-1/docs",
    ):
        await mounted({"type": "http", "path": path}, None, None)
    # A WebSocket (the room-document socket) must reach the MCP app, not a REST app.
    await mounted({"type": "websocket", "path": "/v1/rooms/room-1/docs/ws"}, None, None)

    assert calls == [
        ("user", "/v1/import/github"),
        ("user", "/v1/rooms/room-1/canvas"),
        ("user", "/v1/tools/discover"),
        ("internal", "/v1/internal/tools/reg-1/call"),
        ("internal", "/internal/sandbox/exec"),
        ("mcp", "/mcp"),
        ("mcp", "/v1/contact"),
        ("mcp", "/v1/rooms/room-1/docs"),
        ("mcp", "/v1/rooms/room-1/docs/ws"),
    ]


@pytest.mark.asyncio
async def test_a_lifespan_scope_reaches_the_mcp_app(monkeypatch):
    # If the dispatcher swallowed `lifespan`, the pool would never be created.
    seen: list[str] = []

    async def mcp(scope, receive, send):  # noqa: ANN001
        seen.append(scope["type"])

    mounted = rest_routes.mount(mcp)
    await mounted({"type": "lifespan"}, None, None)
    assert seen == ["lifespan"]

def test_the_browser_preflight_allows_every_method_the_canvas_uses():
    # The canvas saves one field at a time with PATCH. A preflight that refuses PATCH blocks the
    # first saved keystroke, and it looks like a network error in the console.
    from fastapi.testclient import TestClient

    client = TestClient(rest_routes.user_app)
    for path, method in (
        ("/v1/import/github", "POST"),
        ("/v1/trials/x/run", "POST"),
        ("/v1/rooms/x/canvas/fields", "PATCH"),
        ("/v1/rooms/x/canvas/steps/1/human-callback", "POST"),
        ("/v1/rooms/x/blobs", "POST"),
        ("/v1/tools/registrations", "POST"),
        ("/v1/tools/x/oauth/start", "POST"),
    ):
        response = client.options(
            path,
            headers={
                "Origin": "https://www.kell.org.in",
                "Access-Control-Request-Method": method,
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )
        assert response.status_code == 200, f"{method} {path} preflight refused"
        assert response.headers["access-control-allow-origin"] == "https://www.kell.org.in"