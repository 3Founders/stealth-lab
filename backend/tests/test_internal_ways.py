from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import internal_ways
from app.submissions.intake import classify_locator, extract_way_id


def test_classify_https_way_url_and_legacy_db_url():
    way_id = "0002529e-2c95-464a-8fce-e961cb690fee"
    https_url = f"https://kell.org.in/way/{way_id}"
    assert extract_way_id(https_url) == way_id
    assert extract_way_id(f"https://www.kell.org.in/way/{way_id}/?ref=test") == way_id
    assert extract_way_id(f"/way/{way_id}") == way_id
    assert extract_way_id(f"db://procedures/{way_id}") == way_id
    assert extract_way_id("https://example.com/way/123") is None

    assert classify_locator(https_url, "step 2") == {"type": "procedure", "value": https_url}
    assert classify_locator(f"db://procedures/{way_id}", "step 2") == {"type": "procedure", "value": https_url}
    assert classify_locator({"type": "procedure", "value": https_url}, "step 2") == {
        "type": "procedure",
        "value": https_url,
    }


class _FakePool:
    def __init__(self, row, doc_body):
        self._row = row
        self._doc_body = doc_body

    async def fetchrow(self, query, *args):
        if "FROM goal_submissions g" in query:
            return self._row
        if "FROM procedures" in query:
            return None
        return {"goal_name": "Child Way"}

    async def fetchval(self, query, *args):
        return self._doc_body

    async def fetch(self, query, *args):
        return []


def test_internal_way_endpoint_auth_and_delivery(monkeypatch):
    monkeypatch.setenv("HTN_INTERNAL_TOKEN", "test-secret-token")
    app = FastAPI()
    app.include_router(internal_ways.router)
    app.state.pool = _FakePool(
        {"submission_id": "0002529e-2c95-464a-8fce-e961cb690fee", "parent_id": "11111111-1111-1111-1111-111111111111"},
        "# Child Way\n\n## Steps\n1. [Do thing][model][https://mcp.kell.org.in/v1/chat/completions]\n",
    )
    client = TestClient(app)

    # Missing token -> 401
    r_unauth = client.get("/v1/internal/ways/0002529e-2c95-464a-8fce-e961cb690fee/procedure.md")
    assert r_unauth.status_code == 401

    # Wrong token -> 401
    r_bad = client.get(
        "/v1/internal/ways/0002529e-2c95-464a-8fce-e961cb690fee/procedure.md",
        headers={"X-HTN-Internal-Token": "wrong"},
    )
    assert r_bad.status_code == 401

    # Valid token -> 200 text/markdown
    r_ok = client.get(
        "/v1/internal/ways/0002529e-2c95-464a-8fce-e961cb690fee/procedure.md",
        headers={"X-HTN-Internal-Token": "test-secret-token", "X-HTN-Subject": "user-123"},
    )
    assert r_ok.status_code == 200
    assert "text/markdown" in r_ok.headers["content-type"]
    assert "# Child Way" in r_ok.text


def test_public_way_endpoint_free_vs_paid_vs_missing():
    # Free public Way -> 200 text/markdown without any auth header
    app_free = FastAPI()
    app_free.include_router(internal_ways.public_router)
    app_free.state.pool = _FakePool(
        {
            "submission_id": "0002529e-2c95-464a-8fce-e961cb690fee",
            "parent_id": "11111111-1111-1111-1111-111111111111",
            "price_paise": 0,
        },
        "# Free Public Way\n\n## Steps\n1. [Step][model][https://mcp.kell.org.in/v1/chat/completions]\n",
    )
    r_free = TestClient(app_free).get("/v1/ways/0002529e-2c95-464a-8fce-e961cb690fee/procedure.md")
    assert r_free.status_code == 200
    assert "text/markdown" in r_free.headers["content-type"]
    assert "# Free Public Way" in r_free.text

    # Paid public Way -> 402 Payment Required (protects creator prompts)
    app_paid = FastAPI()
    app_paid.include_router(internal_ways.public_router)
    app_paid.state.pool = _FakePool(
        {
            "submission_id": "9fde556a-8738-4412-bfc8-417fce5d4ff8",
            "parent_id": "22222222-2222-2222-2222-222222222222",
            "price_paise": 29900,
        },
        "# Paid Way\n",
    )
    r_paid = TestClient(app_paid).get("/v1/ways/9fde556a-8738-4412-bfc8-417fce5d4ff8/procedure.md")
    assert r_paid.status_code == 402
    assert r_paid.json()["detail"]["code"] == "WAY_PAID_SOURCE_PROTECTED"

    # Private / missing Way -> 404 Not Found
    app_missing = FastAPI()
    app_missing.include_router(internal_ways.public_router)
    app_missing.state.pool = _FakePool(None, None)
    r_missing = TestClient(app_missing).get("/v1/ways/does-not-exist/procedure.md")
    assert r_missing.status_code == 404


@pytest.mark.asyncio
async def test_inputs_needed_propagates_sub_procedure_inputs():
    from app.services.room_runs import inputs_needed

    parent_id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    child_id = "0002529e-2c95-464a-8fce-e961cb690fee"

    class _NestedPool:
        async def fetchval(self, query, *args):
            if args and str(args[0]) == child_id:
                return child_id
            return None

        async def fetch(self, query, *args):
            sub = str(args[0]) if args else ""
            if sub == parent_id:
                return [
                    {
                        "step_order": 1,
                        "title": "Parent intake",
                        "kind": "human",
                        "locator": None,
                        "inputs": [{"key": "audience", "label": "Target audience", "kind": "text", "required": False}],
                    },
                    {
                        "step_order": 2,
                        "title": "Run Child Way",
                        "kind": "automated",
                        "locator": {"type": "procedure", "value": f"https://kell.org.in/way/{child_id}"},
                        "inputs": None,
                    },
                ]
            if sub == child_id:
                return [
                    {
                        "step_order": 1,
                        "title": "Child intake",
                        "kind": "human",
                        "locator": None,
                        "inputs": [
                            {"key": "research_question_or_topic", "label": "Research question", "kind": "text", "required": True},
                            {"key": "audience", "label": "Target audience", "kind": "text", "required": False},
                        ],
                    }
                ]
            return []

    got = await inputs_needed(_NestedPool(), submission_id=parent_id)
    keys = [i["key"] for i in got]
    # Both parent's `audience` and child's `research_question_or_topic` surface, with `audience` deduplicated.
    assert keys == ["audience", "research_question_or_topic"]
    assert got[1]["step"] == 2
    assert got[1]["required"] is True
