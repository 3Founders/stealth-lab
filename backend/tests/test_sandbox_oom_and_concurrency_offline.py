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


@pytest.mark.asyncio
async def test_reused_warm_vm_recycled_on_low_disk_or_high_psi(monkeypatch):
    monkeypatch.setenv("AGENT37_API_KEY", "sk_test_psi")
    monkeypatch.setenv("AGENT37_LATEX_TEMPLATE", "kell-latex")

    created: list[str] = []
    deleted: list[str] = []
    exec_cmds: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST" and req.url.path == "/v1/instances":
            iid = f"inst_psi_{len(created) + 1}"
            created.append(iid)
            return httpx.Response(200, json={"id": iid})
        if req.method == "DELETE" and req.url.path.startswith("/v1/instances/"):
            deleted.append(req.url.path.rsplit("/", 1)[-1])
            return httpx.Response(200, json={"ok": True})
        if req.method == "POST" and req.url.path.endswith("/exec"):
            cmd = json.loads(req.content)["command"]
            exec_cmds.append(cmd)
            if "/proc/pressure/memory" in cmd:
                return httpx.Response(200, json={"exit_code": 0, "stdout": json.dumps({"free_mb": 120, "psi_avg10": 55.2}), "stderr": ""})
            if "pkill -TERM" in cmd or "os.listdir(" in cmd:
                return httpx.Response(200, json={"exit_code": 0, "stdout": "[]", "stderr": ""})
            return httpx.Response(200, json={"exit_code": 0, "stdout": "clean_after_recycle", "stderr": ""})
        raise AssertionError(f"unexpected request: {req.method} {req.url}")

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *a, **kw: real_async_client(*a, transport=transport, **{k: v for k, v in kw.items() if k != "transport"}),
    )

    sp.WARM_POOL._leases.clear()
    # First call provisions inst_psi_1; second call reuses it and hits the degraded health probe -> recycles to inst_psi_2.
    res1 = await sp.run(
        language="python",
        script="print('boot')",
        stdin={},
        timeout_s=60,
        network="deny-all",
        run_id="run-psi-1",
        step_coord="6",
    )
    assert res1["exit_code"] == 0
    res2 = await sp.run(
        language="python",
        script="print('ok')",
        stdin={},
        timeout_s=60,
        network="deny-all",
        run_id="run-psi-1",
        step_coord="7",
    )
    assert res2["exit_code"] == 0
    assert res2["stdout"] == "clean_after_recycle"
    assert "inst_psi_1" in deleted
    assert created == ["inst_psi_1", "inst_psi_2"]
    assert any("ulimit -c 0" in c and "ulimit -u 256" in c for c in exec_cmds)


@pytest.mark.asyncio
async def test_reconcile_orphan_sandboxes_reaps_sleeping_and_orphans_keeps_active(monkeypatch):
    monkeypatch.setenv("AGENT37_API_KEY", "sk_test_reap")
    deleted: list[str] = []

    class _FakePool:
        async def fetch(self, sql: str, *args):
            return [{"id": "aaaaaaaa-1111-2222-3333-444444444444"}]

        async def execute(self, sql: str, *args):
            return "DELETE 1"

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path.endswith("/v1/instances"):
            import time as _t
            now = _t.time()
            return httpx.Response(200, json=[
                {"id": "vm-active", "name": "kell-run-aaaaaaaa", "status": "running", "created": now - 60},
                {"id": "vm-sleep", "name": "kell-run-aaaaaaaa", "status": "sleeping", "created": now - 60},
                {"id": "vm-orphan", "name": "kell-run-deadbeef", "status": "running", "created": now - 60},
                {"id": "vm-other", "name": "my-personal-vm", "status": "sleeping", "created": now - 99999},
            ])
        if req.method == "DELETE" and "/v1/instances/" in req.url.path:
            deleted.append(req.url.path.rsplit("/", 1)[-1])
            return httpx.Response(200, json={"ok": True})
        raise AssertionError(f"unexpected request: {req.method} {req.url}")

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *a, **kw: real_async_client(*a, transport=transport, **{k: v for k, v in kw.items() if k != "transport"}),
    )

    out = await sp.reconcile_orphan_sandboxes(_FakePool())
    assert out["deleted"] == 2
    assert set(deleted) == {"vm-sleep", "vm-orphan"}
    assert out["kept"] == 1

