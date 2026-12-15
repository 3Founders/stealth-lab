"""Offline tests for the built-in byo_only Kaggle MCP bridge (`/v1/builtin-mcp/kaggle`)."""
from __future__ import annotations

import base64
import json

import httpx
import pytest

from app.mcp_server import kaggle_mcp_routes as km


def test_parse_kaggle_auth_accepts_basic_json_and_colon():
    b64 = base64.b64encode(b"alice:secret123").decode("ascii")
    assert km.parse_kaggle_auth(f"Basic {b64}") == ("alice", "secret123")
    assert km.parse_kaggle_auth('Bearer {"username": "alice", "key": "secret123"}') == ("alice", "secret123")
    assert km.parse_kaggle_auth("Bearer alice:secret123") == ("alice", "secret123")
    assert km.parse_kaggle_auth("alice:secret123") == ("alice", "secret123")
    assert km.parse_kaggle_auth("") is None
    assert km.parse_kaggle_auth("Bearer not-valid-no-colon") is None
    assert km.parse_kaggle_auth("Bearer {}") is None


@pytest.mark.asyncio
async def test_call_kaggle_tool_competitions_and_kernels_push():
    seen: list[tuple[str, str, dict, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((
            request.method,
            str(request.url),
            json.loads(request.content.decode("utf-8")) if request.content else {},
            request.headers.get("authorization", ""),
        ))
        if request.url.path.endswith("/competitions/list"):
            return httpx.Response(200, json=[{"ref": "arc-prize-2025", "title": "ARC Prize"}])
        if request.url.path.endswith("/kernels/push"):
            return httpx.Response(200, json={"ref": "alice/exp-1", "versionNumber": 1, "url": "https://kaggle.com/code/alice/exp-1"})
        return httpx.Response(404, text="not found")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        res1 = await km._call_kaggle_tool("competitions_list", {"search": "arc"}, ("alice", "k123"), client=client)
        assert res1["ok"] is True
        assert res1["data"][0]["ref"] == "arc-prize-2025"

        res2 = await km._call_kaggle_tool(
            "kernels_push",
            {
                "slug": "alice/exp-1",
                "title": "Experiment 1",
                "code": "print('hello gpu')",
                "enable_gpu": True,
                "competition_data_sources": ["arc-prize-2025"],
            },
            ("alice", "k123"),
            client=client,
        )
        assert res2["ok"] is True
        assert res2["data"]["versionNumber"] == 1

    expected_auth = "Basic " + base64.b64encode(b"alice:k123").decode("ascii")
    assert seen[0][3] == expected_auth
    assert seen[1][0] == "POST"
    assert seen[1][2]["enableGpu"] is True
    assert seen[1][2]["competitionDataSources"] == ["arc-prize-2025"]


@pytest.mark.asyncio
async def test_call_kaggle_tool_rejects_path_traversal_slugs():
    async with httpx.AsyncClient() as client:
        with pytest.raises(ValueError, match="invalid competition"):
            await km._call_kaggle_tool("competitions_files", {"competition": "../secret"}, ("a", "b"), client=client)
        with pytest.raises(ValueError, match="invalid slug"):
            await km._call_kaggle_tool("kernels_push", {"slug": "bad-no-slash", "title": "t", "code": "x=1"}, ("a", "b"), client=client)
