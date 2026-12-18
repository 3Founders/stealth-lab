"""Unit tests for Kell's sandbox reduction architecture (Phase 1–3):
1. Right-sized VM resources (1 vCPU / 2 GB for agent37-base vs. 2 vCPU / 4 GB for kell-harness) + tight TTLs.
2. Template reuse: active `kell-harness` VM is reused for plain `[python]` steps in the same `(run_id, zone)`.
3. Tier-0 pure-Python fast path (`_is_tier0_pure_python` + `_exec_tier0_pure_python`, zero host env leaks, artifact harvest).
4. Content-addressed deterministic `StepResultCache` (`deny-all` hit, bypassed on `public_only`).
5. `FlySprites` scale-to-zero adapter (mocked HTTP transport).
6. `_needs_typst` keeps Typst scripts off the heavy `kell-latex` template.
"""
from __future__ import annotations

import asyncio
import json

import httpx

from app.services import sandbox_providers as sp


def _run(coro):
    return asyncio.run(coro)


def test_vm_right_sizing_and_tight_ttls(monkeypatch):
    monkeypatch.delenv("AGENT37_TEMPLATE", raising=False)
    assert sp._resources_for_template("agent37-base") == {"cpu": 1, "memory": 2, "disk": 4}
    assert sp._resources_for_template("kell-harness") == {"cpu": 2, "memory": 4, "disk": 8}
    assert sp._resources_for_template("kell-latex") == {"cpu": 2, "memory": 4, "disk": 8}
    assert sp.WARM_IDLE_SECONDS == 300  # Agent37 enforces integer in [300, 259200]
    assert sp.WARM_LEASE_TTL_S <= 900


def test_warm_harness_vm_reused_for_plain_python_step(monkeypatch):
    created: list[dict] = []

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
            if "os.listdir(root)" in cmd:
                return httpx.Response(200, json={"exit_code": 0, "stdout": "[]", "stderr": ""})
            return httpx.Response(200, json={"exit_code": 0, "stdout": "ok", "stderr": ""})
        return httpx.Response(404)

    monkeypatch.setenv("AGENT37_API_KEY", "test-key")
    monkeypatch.setenv("AGENT37_HARNESS_TEMPLATE", "kell-harness")
    monkeypatch.setenv("AGENT37_API_URL", "https://api.agent37.test")
    monkeypatch.setenv("AGENT37_SANDBOX_URL", "https://sandbox.agent37.test")
    monkeypatch.setattr(sp, "WARM_POOL", sp.WarmSandboxPool())

    orig_client = httpx.AsyncClient

    def _patched_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _patched_client)

    # Step 1: Pi/harness script boots 1 `kell-harness` VM (2 vCPU / 4 GB, auto_delete=900)
    r1 = _run(sp.run(
        language="python", script="# KellHarness launcher\nprint('pi')", stdin={}, timeout_s=30,
        network="public_only", run_id="run-reuse-1", step_coord="2",
    ))
    assert r1["sandbox_reused"] is False
    assert len(created) == 1
    assert created[0]["body"]["template"] == "kell-harness"
    assert created[0]["body"]["resources"] == {"cpu": 2, "memory": 4, "disk": 8}
    assert created[0]["body"]["auto_delete_seconds"] == 900

    # Step 2: Plain Python script in same (run_id, zone) REUSES `kell-harness` (0 extra VM boots!)
    r2 = _run(sp.run(
        language="python", script="print('plain')", stdin={}, timeout_s=30,
        network="public_only", run_id="run-reuse-1", step_coord="3",
    ))
    assert r2["sandbox_reused"] is True
    assert len(created) == 1


def test_tier0_pure_python_classifier_and_execution(monkeypatch):
    safe_script = (
        "import json, math, os, sys\n"
        "from pathlib import Path\n"
        "data = json.loads(sys.stdin.read())\n"
        "out = {'sq': int(math.pow(data['x'], 2)), 'leaked_secret': os.environ.get('AGENT37_API_KEY')}\n"
        "(Path(os.environ['KELL_OUTPUT_DIR']) / 'res.json').write_text(json.dumps(out))\n"
        "print(json.dumps(out))\n"
    )
    assert sp._is_tier0_pure_python(safe_script, language="python", network="deny-all", step_coord="10") is True
    # Must reject network != deny-all, third-party imports, subprocess, eval, /work/
    assert sp._is_tier0_pure_python(safe_script, language="python", network="public_only", step_coord="10") is False
    assert sp._is_tier0_pure_python("import requests\nprint(1)", language="python", network="deny-all", step_coord="10") is False
    assert sp._is_tier0_pure_python("import subprocess\nprint(1)", language="python", network="deny-all", step_coord="10") is False
    assert sp._is_tier0_pure_python("eval('1+1')", language="python", network="deny-all", step_coord="10") is False
    assert sp._is_tier0_pure_python("print('/work/repo_full')", language="python", network="deny-all", step_coord="10") is False

    monkeypatch.setenv("KELL_SANDBOX_TIER0_ENABLED", "1")
    monkeypatch.setenv("AGENT37_API_KEY", "super-secret-must-not-leak")
    res = _run(sp.run(
        language="python", script=safe_script, stdin={"x": 9}, timeout_s=15,
        network="deny-all", step_coord="10",
    ))
    assert res["provider"] == "tier0_pure_python"
    assert res["exit_code"] == 0
    parsed = json.loads(res["stdout"])
    assert parsed["sq"] == 81
    assert parsed["leaked_secret"] is None
    assert any(a["filename"] == "res.json" for a in (res.get("artifacts") or []))


def test_content_addressed_step_cache(monkeypatch):
    monkeypatch.setenv("KELL_SANDBOX_TIER0_ENABLED", "1")
    monkeypatch.setenv("KELL_SANDBOX_STEP_CACHE", "1")
    sp.STEP_CACHE.clear()

    script = "import json, sys\nd = json.loads(sys.stdin.read())\nprint(json.dumps({'y': d['x'] + 1}))\n"
    r1 = _run(sp.run(language="python", script=script, stdin={"x": 41}, timeout_s=15, network="deny-all"))
    assert r1.get("cache_hit") is not True
    assert json.loads(r1["stdout"]) == {"y": 42}

    r2 = _run(sp.run(language="python", script=script, stdin={"x": 41}, timeout_s=15, network="deny-all"))
    assert r2.get("cache_hit") is True
    assert json.loads(r2["stdout"]) == {"y": 42}

    # Different stdin -> cache miss
    r3 = _run(sp.run(language="python", script=script, stdin={"x": 99}, timeout_s=15, network="deny-all"))
    assert r3.get("cache_hit") is not True
    assert json.loads(r3["stdout"]) == {"y": 100}


def test_fly_sprites_adapter_offline(monkeypatch):
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        if request.method == "POST" and str(request.url).endswith("/v1/sprites"):
            return httpx.Response(200, json={"name": "kell-test"})
        if request.method == "POST" and "/exec" in str(request.url):
            body = json.loads(request.content.decode())
            if "os.listdir(root)" in " ".join(body.get("cmd") or []):
                return httpx.Response(200, json={"exit_code": 0, "stdout": "[]", "stderr": ""})
            return httpx.Response(200, json={"exit_code": 0, "stdout": "hello-fly\n", "stderr": ""})
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(404)

    monkeypatch.setenv("FLY_API_TOKEN", "fly-test-tok")
    monkeypatch.setenv("FLY_SPRITES_API_URL", "https://api.sprites.test")
    orig_client = httpx.AsyncClient

    def _patched_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _patched_client)

    res = _run(sp.run(
        language="python", script="print('hello-fly')", stdin={}, timeout_s=20,
        network="public_only", provider="fly_sprites",
    ))
    assert res["provider"] == "fly_sprites"
    assert res["exit_code"] == 0
    assert "hello-fly" in res["stdout"]
    assert any(m == "DELETE" for m, _ in calls)


def test_typst_does_not_trigger_heavy_latex_template():
    assert sp._needs_typst("subprocess.run(['typst', 'compile', 'doc.typ'])") is True
    assert sp._needs_latex("subprocess.run(['typst', 'compile', 'doc.typ'])") is False
    assert sp._needs_latex("subprocess.run(['pdflatex', 'doc.tex'])") is True
