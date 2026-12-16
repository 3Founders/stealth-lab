"""Offline tests for Agent37 OOM eviction, per-VM concurrency admission, disk/TTL sizing, and process reaping."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.services import agent_harnesses, sandbox_providers as sp


def test_pool_constants_and_exec_slot_semaphore():
    assert sp.WARM_IDLE_SECONDS == 300
    assert sp.WARM_LEASE_TTL_S == 1800
    assert 1 <= sp.MAX_CONCURRENT_PER_VM <= 4

    pool = sp.WarmSandboxPool()
    s1 = pool.exec_slot("inst-1")
    s2 = pool.exec_slot("inst-1")
    assert s1 is s2
    assert s1._value == sp.MAX_CONCURRENT_PER_VM


@pytest.mark.asyncio
async def test_agent37_warm_oom_137_evicts_deletes_and_retries_cleanly(monkeypatch):
    monkeypatch.setenv("AGENT37_API_KEY", "sk_test_oom")
    monkeypatch.setenv("AGENT37_LATEX_TEMPLATE", "kell-latex")

    created: list[dict] = []
    deleted: list[str] = []
    exec_cmds: list[str] = []
    instance_counter = {"n": 0}
    exec_counter = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST" and req.url.path == "/v1/instances":
            body = json.loads(req.content)
            created.append(body)
            instance_counter["n"] += 1
            return httpx.Response(200, json={"id": f"inst_{instance_counter['n']}"})
        if req.method == "DELETE" and req.url.path.startswith("/v1/instances/"):
            deleted.append(req.url.path.rsplit("/", 1)[-1])
            return httpx.Response(200, json={"ok": True})
        if req.method == "POST" and req.url.path.endswith("/exec"):
            cmd = json.loads(req.content)["command"]
            exec_cmds.append(cmd)
            if "pkill -TERM" in cmd or "os.listdir(" in cmd:
                return httpx.Response(200, json={"exit_code": 0, "stdout": "[]", "stderr": ""})
            exec_counter["n"] += 1
            if exec_counter["n"] == 1:
                return httpx.Response(200, json={"exit_code": 137, "stdout": "", "stderr": "Killed"})
            return httpx.Response(200, json={"exit_code": 0, "stdout": "recovered_ok", "stderr": ""})
        raise AssertionError(f"unexpected request: {req.method} {req.url}")

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *a, **kw: real_async_client(*a, transport=transport, **{k: v for k, v in kw.items() if k != "transport"}),
    )

    sp.WARM_POOL._leases.clear()
    res = await sp.run(
        language="python",
        script="print('hi')",
        stdin={},
        timeout_s=60,
        network="deny-all",
        run_id="run-oom-test-1",
        step_coord="5",
    )

    assert res["exit_code"] == 0
    assert res["stdout"] == "recovered_ok"
    assert len(created) == 2, f"expected fresh VM after OOM 137, got {len(created)}"
    assert created[0]["resources"] == {"cpu": 2, "memory": 4, "disk": 8}
    assert created[0]["idle_timeout_seconds"] == 300
    assert created[0]["auto_delete_seconds"] == 1800
    assert "inst_1" in deleted
    assert any("NODE_OPTIONS=--max-old-space-size=1024" in c and "PIP_NO_CACHE_DIR=1" in c for c in exec_cmds)
    assert any("pkill -TERM -f" in c for c in exec_cmds)


def test_sweep_default_max_concurrency_is_2():
    import inspect
    sig = inspect.signature(agent_harnesses.run_agent_sweep)
    assert sig.parameters["max_concurrency"].default == 2
