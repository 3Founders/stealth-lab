"""CORS preflight on the deployed MCP origin (S10 production hardening)."""
from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from app.mcp_server import server

ORIGIN = "https://kell.org.in"
PATHS = [
    "/v1/rooms/00000000-0000-0000-0000-000000000000/open",
    "/v1/rooms/00000000-0000-0000-0000-000000000000/children",
    "/v1/me/profile",
    "/v1/goals/runs/00000000-0000-0000-0000-000000000000/artifacts/brief.md",
]


@pytest.mark.parametrize("path", PATHS)
def test_options_preflight_is_204_with_cors(path):
    client = TestClient(server.app)
    response = client.options(path, headers={
        "Origin": ORIGIN,
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization, content-type",
    })
    assert response.status_code in (200, 204), f"{path} answered {response.status_code}"
    assert response.headers.get("access-control-allow-origin") == ORIGIN
    assert "GET" in response.headers.get("access-control-allow-methods", "")
    assert "authorization" in response.headers.get("access-control-allow-headers", "").lower()


def test_a_disallowed_origin_is_not_granted_cors():
    client = TestClient(server.app)
    response = client.options("/v1/me/profile", headers={"Origin": "https://evil.example"})
    assert response.headers.get("access-control-allow-origin") != "https://evil.example"
