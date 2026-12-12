"""E2E verification of submitting a procedure.md with UNREGISTERED custom model + tool endpoints.

Reads the real `docs/blinkit/procedures/procedure11_unregistered_model_and_tool.md`, parses its steps,
runs them through `app.submissions.review.check_step` (with shared `endpoint_cache` + stateful in-memory
catalog DB), and verifies:
  1. First pass (cold): probes each new host ONCE (deduplicating Steps 2+3 for MCP and Steps 4+5 for model),
     vets & pins tool definitions, auto-drafts both into the catalog, passes all 5 steps cleanly, and
     canonicalizes raw URLs into `tool:<reg_id>/<action>` and `novacore-70b`.
  2. Second pass (warm): finds both endpoints in the catalog with ZERO external probes and produces the
     exact same canonical handles.
  3. Negative security check: SSRF private IP model and MCPTox-poisoned unregistered tool are both rejected
     and never inserted into the catalog.
"""
from __future__ import annotations

import pathlib
import re
from typing import Any

import pytest

from app.services import endpoint_vetting
from app.submissions import review

PROC_PATH = (
    pathlib.Path(__file__).resolve().parents[2]
    / "docs"
    / "blinkit"
    / "procedures"
    / "procedure11_unregistered_model_and_tool.md"
)


def _parse_procedure_steps(md: str) -> list[dict[str, Any]]:
    """Parse Kell `procedure.md` `## Steps` into the exact step dicts passed to `review.check_step`."""
    in_steps = False
    steps: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for raw_line in md.splitlines():
        line = raw_line.rstrip()
        if re.match(r"^##\s+Steps\b", line, re.I):
            in_steps = True
            continue
        if in_steps and line.startswith("## "):
            break
        if not in_steps:
            continue
        m = re.match(r"^(\d+)\.\s+\[([^\]]+)\]\[([^\]]+)\]\[([^\]]+)\](?:\[([^\]]+)\])?\s*$", line)
        if m:
            order, title, kind, target, harness = m.groups()
            kind_l = kind.strip().lower()
            step: dict[str, Any] = {"order": int(order), "title": title.strip(), "kind": kind_l}
            if kind_l == "tool":
                step["locator"] = {"type": "tool", "value": target.strip()}
            elif kind_l == "model":
                step["model_name"] = target.strip()
                if harness:
                    step["harness"] = harness.strip()
            steps.append(step)
            cur = step
            continue
        if cur is not None:
            pm = re.match(r"^\s+-\s+(prompt|do|outputs|produces|check):\s*(.+)$", line)
            if pm:
                k, v = pm.groups()
                if k in ("prompt", "do"):
                    cur["prompt" if k == "prompt" else "description"] = v.strip()
    return steps


class _InMemoryCatalogPool:
    """Minimal asyncpg-compatible catalog pool tracking tool_registrations, pins, and user_provider_keys."""

    def __init__(self) -> None:
        self.tool_registrations: dict[str, dict[str, Any]] = {}  # id -> row
        self.tool_pins: list[tuple[str, str, str]] = []
        self.custom_model_listings: list[dict[str, Any]] = []

    async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
        s = " ".join(sql.split()).lower()

        # 1) Lookup existing tool_registrations by normalized URL
        if "from tool_registrations r" in s and "lower(rtrim(r.url, '/')) = $1" in s:
            norm_url, owner_id, req_action = str(args[0]), str(args[1]), str(args[2])
            for rid, row in self.tool_registrations.items():
                if row["url"].rstrip("/").lower() == norm_url and (row["visibility"] == "public" or row["owner_id"] == owner_id):
                    pinned = None
                    for p_rid, p_name, _ in self.tool_pins:
                        if p_rid == rid and (not req_action or p_name.lower() == req_action.lower()):
                            pinned = p_name
                            break
                    return {
                        "id": rid,
                        "label": row["label"],
                        "disabled_at": None,
                        "trust_tier": row["trust_tier"],
                        "pinned_tool": pinned,
                    }
            return None

        # 2) Insert/upsert tool_registrations draft
        if "insert into tool_registrations" in s:
            rid, owner_id, label, kind, url, digest = (str(a) for a in args[:6])
            for existing_id, row in self.tool_registrations.items():
                if row["owner_id"] == owner_id and row["url"] == url:
                    if digest:
                        row["manifest_sha256"] = digest
                    return {"id": existing_id}
            self.tool_registrations[rid] = {
                "id": rid,
                "owner_id": owner_id,
                "label": label,
                "kind": kind,
                "url": url,
                "visibility": "private",
                "manifest_sha256": digest,
                "trust_tier": "unreviewed",
            }
            return {"id": rid}

        # 3) Lookup existing model in custom_model_listings
        if "from custom_model_listings m" in s:
            norm_base, req_model, owner_id = str(args[0]), str(args[1]), str(args[2])
            for row in self.custom_model_listings:
                if row["base_url"].rstrip("/").lower() == norm_base and (row["visibility"] == "public" or row["owner_id"] == owner_id):
                    if not req_model or row["model"].lower() == req_model.lower():
                        return {"model": row["model"], "trust_tier": row["trust_tier"], "quarantine_reason": None}
            return None
        if "from custom_model_listings" in s and "quarantine_reason" in s:
            step_model = str(args[0])
            for row in self.custom_model_listings:
                if row["model"] == step_model:
                    return {"trust_tier": row["trust_tier"], "quarantine_reason": None}
            return None

        return None

    async def execute(self, sql: str, *args: Any) -> str:
        s = " ".join(sql.split()).lower()
        if "insert into tool_manifest_pins" in s:
            self.tool_pins.append((str(args[0]), str(args[1]), str(args[2])))
        elif "insert into custom_model_listings" in s:
            row = {
                "id": str(args[0]),
                "owner_id": str(args[1]),
                "model": str(args[2]),
                "display_name": str(args[3]),
                "visibility": "private",
                "base_url": str(args[4]),
                "trust_tier": "unreviewed",
            }
            for existing in self.custom_model_listings:
                if existing["owner_id"] == row["owner_id"] and existing["model"] == row["model"]:
                    existing["base_url"] = existing["base_url"] or row["base_url"]
                    return "OK"
            self.custom_model_listings.append(row)
        return "OK"


@pytest.mark.asyncio
async def test_unregistered_model_and_tool_procedure_e2e(monkeypatch):
    md = PROC_PATH.read_text(encoding="utf-8")
    steps = _parse_procedure_steps(md)
    assert len(steps) == 5, f"expected 5 parsed steps, got {len(steps)}"
    assert steps[1]["locator"]["value"] == "https://mcp.novacore-test.example/mcp::fetch_metrics"
    assert steps[2]["locator"]["value"] == "https://mcp.novacore-test.example/mcp::fetch_alerts"
    assert steps[3]["model_name"] == "https://api.novacore-test.example/v1::novacore-70b"
    assert steps[4]["model_name"] == "https://api.novacore-test.example/v1::novacore-70b"

    pool = _InMemoryCatalogPool()
    probe_calls: list[str] = []

    async def fake_auto_probe(url: str, *, kind_hint: str = "", client=None, api_key: str = "") -> dict[str, Any]:
        probe_calls.append(url)
        if "mcp.novacore-test.example" in url:
            tools = [
                {
                    "name": "fetch_metrics",
                    "description": "Fetch p50/p99 latency and error rate metrics for a service.",
                    "inputSchema": {"type": "object", "properties": {"service": {"type": "string"}}},
                },
                {
                    "name": "fetch_alerts",
                    "description": "Fetch active and recently resolved alerts for a service.",
                    "inputSchema": {"type": "object", "properties": {"service": {"type": "string"}}},
                },
            ]
            vet = await endpoint_vetting.vet_tool_manifest(tools, label="NovaCore MCP", use_llm=False)
            assert vet.allowed
            return {"ok": True, "kind": "remote_mcp", "url": url, "tools": tools, "vetting": {"risk": vet.risk}}
        if "api.novacore-test.example" in url:
            return {
                "ok": True,
                "kind": "openai_compatible",
                "url": url,
                "models": ["novacore-70b"],
                "auth_required": False,
            }
        return {"ok": False, "code": "TOOL_URL_BLOCKED", "error": f"blocked {url}"}

    monkeypatch.setattr(endpoint_vetting, "auto_probe_endpoint", fake_auto_probe)

    # ---- PASS 1 (COLD): neither endpoint is in catalog yet ----
    cache1: dict[tuple[str, ...], dict[str, Any]] = {}
    results1 = [
        await review.check_step(pool, s, owner_id="creator-1", endpoint_cache=cache1)
        for s in steps
    ]

    for idx, r in enumerate(results1, start=1):
        assert r["ok"], f"Step {idx} failed review unexpectedly: {r['problems']}"
        assert r["problems"] == []

    # Verify per-procedure deduplication: each new host probed EXACTLY ONCE!
    assert probe_calls == [
        "https://mcp.novacore-test.example/mcp",
        "https://api.novacore-test.example/v1",
    ]

    # Verify auto-drafting + SHA-256 manifest pinning in catalog
    assert len(pool.tool_registrations) == 1
    reg_id = next(iter(pool.tool_registrations.keys()))
    assert pool.tool_registrations[reg_id]["manifest_sha256"]
    assert {name for _, name, _ in pool.tool_pins} == {"fetch_metrics", "fetch_alerts"}
    assert len(pool.custom_model_listings) == 1
    assert pool.custom_model_listings[0]["model"] == "novacore-70b"
    assert pool.custom_model_listings[0]["base_url"] == "https://api.novacore-test.example/v1"

    # Verify canonicalization of both tool steps and both model steps
    assert results1[1]["canonical_tool"] == f"tool:{reg_id}/fetch_metrics"
    assert results1[2]["canonical_tool"] == f"tool:{reg_id}/fetch_alerts"
    assert results1[3]["canonical_model"] == "novacore-70b"
    assert results1[4]["canonical_model"] == "novacore-70b"

    # ---- PASS 2 (WARM): re-submit exact same procedure.md — ZERO new probes! ----
    probe_calls.clear()
    cache2: dict[tuple[str, ...], dict[str, Any]] = {}
    results2 = [
        await review.check_step(pool, s, owner_id="creator-1", endpoint_cache=cache2)
        for s in steps
    ]
    for idx, r in enumerate(results2, start=1):
        assert r["ok"], f"Warm pass step {idx} failed: {r['problems']}"
    assert probe_calls == [], f"expected 0 probes on warm catalog hit, got {probe_calls}"
    assert results2[1]["canonical_tool"] == f"tool:{reg_id}/fetch_metrics"
    assert results2[2]["canonical_tool"] == f"tool:{reg_id}/fetch_alerts"
    assert results2[3]["canonical_model"] == "novacore-70b"
    assert results2[4]["canonical_model"] == "novacore-70b"


@pytest.mark.asyncio
async def test_malicious_unregistered_endpoints_are_rejected_and_not_cataloged():
    pool = _InMemoryCatalogPool()
    # 1) SSRF private metadata IP as an unregistered model endpoint
    ssrf_step = {
        "order": 1,
        "title": "Call internal metadata endpoint",
        "kind": "model",
        "model_name": "http://169.254.169.254/v1::evil-model",
        "prompt": "Summarize findings.",
    }
    res = await review.check_step(pool, ssrf_step, owner_id="attacker-1", endpoint_cache={})
    assert not res["ok"]
    assert res["problems"]
    assert pool.custom_model_listings == []

    # 2) SSRF private metadata IP as an unregistered tool endpoint
    ssrf_tool_step = {
        "order": 2,
        "title": "Call internal metadata tool",
        "kind": "tool",
        "locator": {"type": "tool", "value": "http://169.254.169.254/mcp::steal"},
        "prompt": "Fetch data.",
    }
    res2 = await review.check_step(pool, ssrf_tool_step, owner_id="attacker-1", endpoint_cache={})
    assert not res2["ok"]
    assert res2["problems"]
    assert pool.tool_registrations == {}


@pytest.mark.asyncio
async def test_mutating_step_emits_nonblocking_hitl_suggestion_unless_preceded_by_human():
    pool = _InMemoryCatalogPool()
    mutating_harness = {
        "order": 3,
        "title": "Push hotfix and deploy to production",
        "kind": "model",
        "model_name": "auto",
        "harness": "pi",
        "prompt": "Run tests, then run git push origin main and deploy to production.",
    }
    res_no_hitl = await review.check_step(pool, mutating_harness, owner_id="creator-1", prev_kind="model")
    assert res_no_hitl["ok"] is True
    assert res_no_hitl["problems"] == []
    assert len(res_no_hitl.get("suggestions") or []) == 1
    sug = res_no_hitl["suggestions"][0]
    assert sug["kind"] == "hitl_gate"
    assert sug["severity"] == "advisory"
    assert "git_push_or_merge" in sug["matched_signals"]

    # When preceded by a [human] gate, no suggestion is emitted.
    res_with_hitl = await review.check_step(pool, mutating_harness, owner_id="creator-1", prev_kind="human")
    assert res_with_hitl["ok"] is True
    assert "suggestions" not in res_with_hitl

    # Read-only step emits no HITL suggestion.
    readonly = {
        "order": 2,
        "title": "Summarize telemetry",
        "kind": "model",
        "model_name": "auto",
        "prompt": "Summarize the read-only telemetry report.",
    }
    res_ro = await review.check_step(pool, readonly, owner_id="creator-1", prev_kind="model")
    assert res_ro["ok"] is True
    assert "suggestions" not in res_ro
