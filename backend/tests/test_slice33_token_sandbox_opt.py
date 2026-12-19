"""Slice 33 unit tests: End-to-End Token, Sandbox & State-Machine Cost Optimization."""
from __future__ import annotations

import asyncio
import json

import httpx

from app.api import harness_proxy
from app.providers import chat as provider_chat
from app.services import agent_harnesses, auto_price, room_runs, sandbox_providers as sp


def test_p0_1_kernel_document_scopes_vision_and_prior_outputs():
    """Downstream text steps must NOT receive 8-PNG `{k}_pages` or unbounded O(K^2) prior outputs."""
    steps = [
        {
            "step_order": 1, "step_coord": "1", "kind": "human", "title": "Upload PDF",
            "inputs": [{"key": "report", "label": "Report PDF", "kind": "file", "required": True}],
        },
        {"step_order": 2, "step_coord": "2", "kind": "model", "title": "Extract", "prompt": "Extract findings from report."},
        {"step_order": 3, "step_coord": "3", "kind": "model", "title": "Clean", "prompt": "Clean the extracted notes."},
        {"step_order": 4, "step_coord": "4", "kind": "model", "title": "Analyze", "prompt": "Analyze trends."},
        {"step_order": 5, "step_coord": "5", "kind": "model", "title": "Critique", "prompt": "Critique assumptions."},
        {"step_order": 6, "step_coord": "6", "kind": "model", "title": "Outline", "prompt": "Build executive outline."},
        {"step_order": 7, "step_coord": "7", "kind": "model", "title": "Draft", "prompt": "Draft final memo using step_6."},
    ]

    class _FakePool:
        async def fetchval(self, _sql, *_args):
            return None

        async def fetchrow(self, _sql, *_args):
            return {"goal_name": "Multi-step PDF Synthesis"}

        async def fetch(self, _sql, *_args):
            return steps

    doc = asyncio.run(room_runs._kernel_document(_FakePool(), submission_id="sub-1", parent="proc-1"))
    # Step 2 (first model step) gets vision keys `report_pages`
    s2_block = doc.split("2. ")[1].split("3. ")[0]
    assert "report_pages: $.report_pages?" in s2_block
    # Step 7 (explicitly referencing step_6, non-vision) must NOT get `report_pages` or `step_2`
    s7_block = doc.split("7. ")[1]
    assert "report_pages" not in s7_block
    assert "step_6: $.step_6" in s7_block
    assert "step_2: $.step_2" not in s7_block


def test_p0_2_harness_script_deduplicates_stdin_and_masks_observations():
    script = agent_harnesses.build_kell_loop_script(
        prompt="Analyze repo\n\nsource:\nhttps://github.com/pallets/flask",
        model="glm-5.3-flash",
        api_base="https://mcp.kell.org.in/v1/harness/v1",
        api_token="tok",
    )
    assert "_compact_stdin_tail" in script
    assert "_mask_old_observations" in script
    assert 'k != "reasoning_content"' in script


def test_p0_2_chat_passthrough_allows_prompt_cache_and_lower_default_max_tokens():
    assert "prompt_cache_key" in provider_chat._PASSTHROUGH
    assert "prompt_cache_options" in provider_chat._PASSTHROUGH
    assert provider_chat.DEFAULT_MAX_TOKENS <= 4096


def test_p0_2_harness_proxy_deferred_tool_search_over_10_tools(monkeypatch):
    monkeypatch.setenv("KELL_HARNESS_TOKEN_SECRET", "unit-test-secret")
    tok = harness_proxy.mint_run_token(
        run_id="r-tools",
        allowed_tool_registrations=[f"reg-{i}" for i in range(12)],
    )

    class _FakePool:
        async def fetch(self, _sql, _allowed):
            return [
                {
                    "id": f"reg-{i}",
                    "label": f"srv{i}",
                    "trust_tier": "verified",
                    "retention_policy": "zero_data_retention",
                    "tool_name": f"tool_{i}",
                }
                for i in range(12)
            ]

    class _FakeApp:
        state = type("S", (), {"pool": _FakePool()})()

    class _FakeReq:
        app = _FakeApp()

        async def json(self):
            return {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}

    res = asyncio.run(harness_proxy.harness_mcp_endpoint(_FakeReq(), authorization=f"Bearer {tok}", x_kell_run_token=None))
    tools = res["result"]["tools"]
    assert len(tools) == 6  # kell__tool_search + top 5 core tools
    assert tools[0]["name"] == "kell__tool_search"


def test_p0_3_auto_price_ensure_soon_gated_by_flag(monkeypatch):
    monkeypatch.delenv("KELL_AUTO_SAMPLE_RUNS", raising=False)
    auto_price._IN_FLIGHT.clear()
    auto_price.ensure_soon(None, "proc-123")
    assert "proc-123" not in auto_price._IN_FLIGHT


def test_p0_4_reconcile_uses_agent37_api_url_and_key_fallback(monkeypatch):
    monkeypatch.delenv("AGENT37_API_KEY", raising=False)
    monkeypatch.setenv("AGENT37_KEY", "alt-key")
    monkeypatch.setenv("AGENT37_API_URL", "https://api.agent37.test")
    seen_urls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_urls.append(str(req.url))
        return httpx.Response(200, json={"data": []})

    orig_client = httpx.AsyncClient

    def _patched(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _patched)
    out = asyncio.run(sp.reconcile_orphan_sandboxes(pool=None))
    assert out["deleted"] == 0
    assert seen_urls == ["https://api.agent37.test/v1/instances"]


def test_slice33_1_way_thumbnails_auto_gen_disabled_by_default(monkeypatch):
    from app.services import way_thumbnails

    monkeypatch.delenv("WAY_THUMBNAILS", raising=False)
    way_thumbnails._IN_FLIGHT.clear()
    way_thumbnails.ensure_soon(None, ["sub-abc"])
    assert "sub-abc" not in way_thumbnails._IN_FLIGHT


def test_slice33_1_matching_single_shot_jev_default(monkeypatch):
    from app.submissions import matching

    monkeypatch.delenv("KELL_JEV_VOTE3", raising=False)
    calls = {"n": 0}

    class _FakeJudge:
        async def judge_identity(self, kind, x, y):
            calls["n"] += 1
            return type("R", (), {"ok": True, "value": {"relation": "different", "confidence": 0.9}, "provider": "jev", "model": "flash"})()

    res = asyncio.run(matching.vote(_FakeJudge(), "A", "A desc", "B", "B desc"))
    assert calls["n"] == 1
    assert res["relation"] == "different"


def test_slice33_1_step_checks_batches_multiple_steps_into_one_llm_call():
    from app.execution import step_checks

    calls = {"n": 0}
    stored: dict[str, str] = {}

    async def _fake_complete(messages, *, json_mode=True, max_tokens=600):
        calls["n"] += 1
        return json.dumps({"w1": [], "w2": []}), "fake-flash"

    class _FakePool:
        async def fetchval(self, _sql, *_args):
            return None

        async def execute(self, _sql, wid, rules_json):
            stored[wid] = rules_json

    way_rows = [
        {"id": "w1", "steps": [{"title": "Step 1", "prompt": "Analyze data"}]},
        {"id": "w2", "steps": [{"title": "Step 2", "prompt": "Summarize findings"}]},
    ]
    n = asyncio.run(step_checks.draft_for_ways(_FakePool(), way_rows, complete=_fake_complete))
    assert n == 2
    assert calls["n"] == 1  # Single batched LLM call instead of 2!
    assert set(stored.keys()) == {"w1", "w2"}


def test_slice33_1_wants_vision_no_false_positive_on_write_pdf():
    steps = [
        {"step_order": 1, "step_coord": "1", "kind": "human", "title": "Upload", "inputs": [{"key": "doc", "kind": "file", "required": True}]},
        {"step_order": 2, "step_coord": "2", "kind": "model", "title": "Extract", "prompt": "Extract text."},
        {"step_order": 3, "step_coord": "3", "kind": "model", "title": "Compile", "prompt": "Write a 5-page PDF summary from step_2."},
    ]

    class _FakePool:
        async def fetchval(self, _sql, *_args): return None
        async def fetchrow(self, _sql, *_args): return {"goal_name": "PDF Summary"}
        async def fetch(self, _sql, *_args): return steps

    doc = asyncio.run(room_runs._kernel_document(_FakePool(), submission_id="s1", parent="p1"))
    s3_block = doc.split("3. ")[1]
    assert "doc_pages" not in s3_block
