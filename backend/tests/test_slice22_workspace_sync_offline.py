"""Offline tests for Slice 22: O(1) Merkle CAS checkout, 409 CAS conflict, lease invalidation,
and inode-independent CoW parallel branch workdirs (zero cp -al hardlinks)."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app.services import sandbox_providers


def _run(coro):
    return asyncio.run(coro)


def test_merkle_o1_noop_checkout_cas_conflict_and_invalidate(monkeypatch):
    exec_cmds: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "POST" and url.endswith("/v1/instances"):
            return httpx.Response(200, json={"id": "inst-cas-1"})
        if request.method == "POST" and "/exec" in url:
            cmd = json.loads(request.content.decode()).get("command", "")
            exec_cmds.append(cmd)
            if "os.listdir(root)" in cmd:
                return httpx.Response(200, json={"exit_code": 0, "stdout": "[]", "stderr": ""})
            if "known_hashes" in cmd or "unchanged" in cmd:
                return httpx.Response(200, json={"exit_code": 0, "stdout": json.dumps({"changed": {}, "unchanged": ["a.txt"], "deleted": []}), "stderr": ""})
            return httpx.Response(200, json={"exit_code": 0, "stdout": json.dumps({"written": ["a.txt"], "skipped": [], "deleted": []}), "stderr": ""})
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(404)

    monkeypatch.setenv("AGENT37_API_KEY", "test-key")
    monkeypatch.setenv("AGENT37_API_URL", "https://api.agent37.test")
    monkeypatch.setenv("AGENT37_SANDBOX_URL", "https://sandbox.agent37.test")
    monkeypatch.setattr(sandbox_providers, "WARM_POOL", sandbox_providers.WarmSandboxPool())
    orig_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: orig_client(*a, **{**kw, "transport": httpx.MockTransport(handler)}))

    # 1. First checkout runs against the sandbox and records target_tree_hash = "h1"
    c1 = _run(sandbox_providers.workspace_checkout(
        run_id="run-cas", network="public_only",
        manifest={"a.txt": "aaa"}, blobs_b64={"a.txt": "YWJj"}, target_tree_hash="h1",
    ))
    assert c1["noop"] is False
    calls_after_first = len(exec_cmds)
    assert calls_after_first > 0

    # 2. Second checkout with same target_tree_hash = "h1" -> O(1) NO-OP (0 exec calls!)
    c2 = _run(sandbox_providers.workspace_checkout(
        run_id="run-cas", network="public_only",
        manifest={"a.txt": "aaa"}, blobs_b64={}, target_tree_hash="h1",
    ))
    assert c2["noop"] is True
    assert len(exec_cmds) == calls_after_first

    # 3. Commit with wrong expected_tree_hash -> 409 WORKSPACE_CAS_CONFLICT!
    with pytest.raises(sandbox_providers.SandboxError) as exc_info:
        _run(sandbox_providers.workspace_commit(
            run_id="run-cas", network="public_only",
            known_hashes={"a.txt": "aaa"}, expected_tree_hash="stale-hash", new_tree_hash="h2",
        ))
    assert exc_info.value.status == 409

    # 4. Invalidate lease (e.g. after Op::Discard) -> next checkout is NOT a no-op
    inv = sandbox_providers.invalidate_workspace_lease("run-cas", network="public_only")
    assert inv["invalidated"] == 1
    c3 = _run(sandbox_providers.workspace_checkout(
        run_id="run-cas", network="public_only",
        manifest={"a.txt": "aaa"}, blobs_b64={}, target_tree_hash="h1",
    ))
    assert c3["noop"] is False
    assert len(exec_cmds) > calls_after_first


def test_parallel_branch_mode_uses_reflink_cow_not_hardlinks(monkeypatch):
    exec_cmds: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "POST" and url.endswith("/v1/instances"):
            return httpx.Response(200, json={"id": "inst-br-1"})
        if request.method == "POST" and "/exec" in url:
            cmd = json.loads(request.content.decode()).get("command", "")
            exec_cmds.append(cmd)
            if "os.listdir(root)" in cmd:
                return httpx.Response(200, json={"exit_code": 0, "stdout": "[]", "stderr": ""})
            return httpx.Response(200, json={"exit_code": 0, "stdout": "ok", "stderr": ""})
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(404)

    monkeypatch.setenv("AGENT37_API_KEY", "test-key")
    monkeypatch.setenv("AGENT37_API_URL", "https://api.agent37.test")
    monkeypatch.setenv("AGENT37_SANDBOX_URL", "https://sandbox.agent37.test")
    monkeypatch.setattr(sandbox_providers, "WARM_POOL", sandbox_providers.WarmSandboxPool())
    orig_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: orig_client(*a, **{**kw, "transport": httpx.MockTransport(handler)}))

    _run(sandbox_providers.run(
        language="python", script="print('branch')", stdin={}, timeout_s=30,
        network="public_only", run_id="run-br", step_coord="2a", branch_mode=True,
    ))
    step_cmd = next(c for c in exec_cmds if "htn_step.py" in c)
    assert "--reflink=auto" in step_cmd
    assert "cp -al" not in step_cmd
    assert "chmod -R u-s,g-s" in step_cmd
    assert "/tmp/kell_branch_" in step_cmd
    # And branch dir is scrubbed in finally:
    rm_cmd = next(c for c in exec_cmds if c.startswith("rm -rf "))
    assert "/tmp/kell_branch_" in rm_cmd
