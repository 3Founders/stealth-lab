"""Offline tests for Slice 21: warm per-run Agent37 sandbox pool, 2-zone IFC isolation,
per-step hygiene, in-sandbox sweep, and teardown."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app.services import agent_harnesses, sandbox_providers


def _run(coro):
    return asyncio.run(coro)


def test_warm_pool_reuses_single_instance_per_zone_and_separates_ifc_zones(monkeypatch):
    created: list[dict] = []
    execs: list[dict] = []
    deleted: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "POST" and url.endswith("/v1/instances"):
            body = json.loads(request.content.decode())
            iid = f"inst-{len(created) + 1}"
            created.append({"id": iid, "body": body})
            return httpx.Response(200, json={"id": iid})
        if request.method == "POST" and "/exec" in url:
            body = json.loads(request.content.decode())
            cmd = body.get("command", "")
            execs.append({"url": url, "cmd": cmd})
            if "os.listdir(root)" in cmd:
                return httpx.Response(200, json={"exit_code": 0, "stdout": "[]", "stderr": ""})
            return httpx.Response(200, json={"exit_code": 0, "stdout": "ok", "stderr": ""})
        if request.method == "DELETE" and "/v1/instances/" in url:
            deleted.append(url.rsplit("/", 1)[-1])
            return httpx.Response(204)
        return httpx.Response(404)

    monkeypatch.setenv("AGENT37_API_KEY", "test-key")
    monkeypatch.setenv("AGENT37_API_URL", "https://api.agent37.test")
    monkeypatch.setenv("AGENT37_SANDBOX_URL", "https://sandbox.agent37.test")
    monkeypatch.setattr(sandbox_providers, "WARM_POOL", sandbox_providers.WarmSandboxPool())

    orig_client = httpx.AsyncClient

    def _patched_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _patched_client)

    # 2 steps in public_only -> EXACTLY 1 instance created and reused
    r1 = _run(sandbox_providers.run(
        language="python", script="print(1)", stdin={}, timeout_s=30,
        network="public_only", run_id="run-s21", step_coord="2",
    ))
    r2 = _run(sandbox_providers.run(
        language="python", script="print(2)", stdin={}, timeout_s=30,
        network="public_only", run_id="run-s21", step_coord="3",
    ))
    assert r1["sandbox_reused"] is False
    assert r2["sandbox_reused"] is True
    assert r1["sandbox_zone"] == "public_only"
    assert len(created) == 1
    assert deleted == []

    # 1 step in deny-all (Private IFC zone) -> creates a SECOND isolated instance, never reuses public_only
    r3 = _run(sandbox_providers.run(
        language="python", script="print(3)", stdin={}, timeout_s=30,
        network="deny-all", run_id="run-s21", step_coord="4",
    ))
    assert r3["sandbox_reused"] is False
    assert r3["sandbox_zone"] == "deny_all"
    assert len(created) == 2
    assert created[1]["body"]["network"] == "deny-all"

    # Per-step hygiene: each step used isolated writable /tmp/kell_out/<coord>_... (never failing on root-owned /out)
    run_cmds = [e["cmd"] for e in execs if "htn_step.py" in e["cmd"]]
    assert len(run_cmds) == 3
    assert all("/tmp/kell_out/" in c and "TMPDIR=/tmp/kell_step_" in c for c in run_cmds)
    assert all("mkdir -p /out 2>/dev/null || true" in c for c in run_cmds)
    rm_cmds = [e["cmd"] for e in execs if "rm -rf " in e["cmd"]]
    assert len(rm_cmds) == 3

    # Teardown deletes both instances for run-s21
    td = _run(sandbox_providers.teardown_run("run-s21"))
    assert td["deleted"] == 2
    assert set(deleted) == {"inst-1", "inst-2"}
    assert sandbox_providers.WARM_POOL.active_count("run-s21") == 0


def test_in_sandbox_agent_sweep_runs_all_items_on_one_warm_instance(monkeypatch):
    created: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "POST" and url.endswith("/v1/instances"):
            iid = f"sweep-inst-{len(created) + 1}"
            created.append(iid)
            return httpx.Response(200, json={"id": iid})
        if request.method == "POST" and "/exec" in url:
            body = json.loads(request.content.decode())
            if "os.listdir(root)" in body.get("command", ""):
                return httpx.Response(200, json={"exit_code": 0, "stdout": "[]", "stderr": ""})
            return httpx.Response(200, json={"exit_code": 0, "stdout": "item-done", "stderr": ""})
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(404)

    monkeypatch.setenv("AGENT37_API_KEY", "test-key")
    monkeypatch.setenv("AGENT37_API_URL", "https://api.agent37.test")
    monkeypatch.setenv("AGENT37_SANDBOX_URL", "https://sandbox.agent37.test")
    monkeypatch.setattr(sandbox_providers, "WARM_POOL", sandbox_providers.WarmSandboxPool())

    orig_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: orig_client(*a, **{**kw, "transport": httpx.MockTransport(handler)}))

    out = _run(agent_harnesses.run_agent_sweep(
        harness="pi",
        model="auto",
        prompt_template="Research {{item}}",
        items=["a", "b", "c", "d", "e", "f"],
        max_concurrency=3,
        run_id="run-sweep-1",
        step_coord="2",
    ))
    assert out["count"] == 6
    assert all(it["ok"] for it in out["items"])
    # All 6 concurrent sweep items shared ONE warm Agent37 instance!
    assert len(created) == 1
    _run(sandbox_providers.teardown_run("run-sweep-1"))
