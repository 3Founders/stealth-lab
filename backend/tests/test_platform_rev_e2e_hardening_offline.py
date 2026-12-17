"""Offline regression tests for the 4 platform/runtime fixes from rev_e2e_diagnostic_report.md:
1. Cross-step `/work/` persistence + concurrent run isolation + teardown cleanup
2. Submission intake guards against truncated YAML `|` prompts and dropped `- check:` gates
3. LLM gateway 503 retry, secondary route failover, telemetry, and non-retryable 400
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.providers import chat as chat_mod
from app.providers.types import Connection, ProviderCallFailed, UnitSpec
from app.services import sandbox_providers
from app.services.access import AccessScope
from app.submissions import intake


# ---------------------------------------------------------------------------
# 1. Cross-step /work/ persistence, isolation, non-destructive checkout & cleanup
# ---------------------------------------------------------------------------

def _make_tar_gz(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for rel, data in files.items():
            ti = tarfile.TarInfo(name=rel)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def _read_tar_gz(raw: bytes) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
        for m in tf.getmembers():
            if m.isfile():
                f = tf.extractfile(m)
                if f is not None:
                    out[m.name] = f.read()
    return out


@pytest.mark.asyncio
async def test_run_workspace_store_persists_across_steps_and_isolates_runs(tmp_path: Path):
    store = sandbox_providers.RunWorkspaceStore(base_dir=tmp_path)
    step_a_files = {
        "artifacts/test.json": b'{"grounded_ratio": 1.0}',
        "repo_full/marker.txt": b"commit-sha-abc123\n",
    }
    snap = _make_tar_gz(step_a_files)

    # Step A saves workspace for run-A (public_only)
    assert store.save("run-A", "public_only", snap) is True

    # Step B in same run-A reads exact files back
    loaded_a = store.load("run-A", "public_only")
    assert loaded_a is not None
    assert _read_tar_gz(loaded_a) == step_a_files

    # Strict isolation: concurrent run-B and different IFC zone (deny-all) cannot see run-A's files
    assert store.load("run-B", "public_only") is None
    assert store.load("run-A", "deny-all") is None

    # Terminal cleanup deletes run-A snapshot
    assert store.delete("run-A") is True
    assert store.load("run-A", "public_only") is None


def test_run_workspace_store_logs_warning_on_cap_overflow_and_excludes_git_caches(tmp_path: Path, caplog):
    store = sandbox_providers.RunWorkspaceStore(base_dir=tmp_path)
    # Oversized snapshot logs explicit warning instead of failing silently
    with caplog.at_level("WARNING", logger="app.services.sandbox_providers"):
        oversized = b"x" * (sandbox_providers.MAX_WORK_SNAPSHOT_BYTES + 1)
        assert store.save("run-big", "public_only", oversized) is False
    assert any("exceeded KELL_WORK_SNAPSHOT_MAX_BYTES" in r.message for r in caplog.records)

    # _SNAPSHOT_PACK_PY excludes .git, node_modules, target, __pycache__ while preserving repo_full & artifacts
    work_root = tmp_path / "work_pack"
    (work_root / "repo_full" / ".git" / "objects").mkdir(parents=True)
    (work_root / "repo_full" / "node_modules" / "pkg").mkdir(parents=True)
    (work_root / "repo_full" / "target" / "debug").mkdir(parents=True)
    (work_root / "artifacts").mkdir(parents=True)
    (work_root / "repo_full" / "marker.txt").write_text("keep", encoding="utf-8")
    (work_root / "artifacts" / "test.json").write_text('{"ok":true}', encoding="utf-8")
    (work_root / "repo_full" / ".git" / "objects" / "blob").write_bytes(b"git-junk")
    (work_root / "repo_full" / "node_modules" / "pkg" / "index.js").write_text("nm-junk", encoding="utf-8")
    (work_root / "repo_full" / "target" / "debug" / "bin").write_bytes(b"rust-junk")

    env = dict(os.environ, KELL_WORKSPACE_ROOT=str(work_root))
    p = subprocess.run(
        [sys.executable, "-c", sandbox_providers._SNAPSHOT_PACK_PY],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    packed = _read_tar_gz(base64.b64decode(p.stdout.strip()))
    assert "repo_full/marker.txt" in packed
    assert "artifacts/test.json" in packed
    assert not any(".git/" in k or "node_modules/" in k or "target/" in k for k in packed)


@pytest.mark.asyncio
async def test_submission_route_returns_http_400_on_dropped_check_and_truncated_prompt():
    from starlette.applications import Starlette
    from starlette.testclient import TestClient
    from app.mcp_server import submission_routes

    class _FakeServer:
        def __init__(self):
            self.routes = []
        def custom_route(self, path, methods, include_in_schema=False):
            def deco(fn):
                self.routes.append((path, methods, fn))
                return fn
            return deco

    class _FakeGate:
        async def subject(self, request):
            return "user-test-1", None

    srv = _FakeServer()
    submission_routes.register(srv, _FakeGate(), lambda: object())
    app = Starlette()
    for path, methods, fn in srv.routes:
        app.add_route(path, fn, methods=methods)
    client = TestClient(app)

    # 1. Dropped `- check:` -> HTTP 400
    r1 = client.post("/v1/goals/submissions", json={
        "goal": "Test Way",
        "raw_markdown": "# Test\n1. [model][auto][pi] Pkg\n   - prompt: run\n   - check: $.bundle_bytes > 0\n",
        "steps": [{"kind": "automated", "title": "Pkg", "prompt": "run"}],
    })
    assert r1.status_code == 400
    assert "- check:" in r1.text

    # 2. Truncated YAML `|` prompt -> HTTP 400
    r2 = client.post("/v1/goals/submissions", json={
        "goal": "Test Way",
        "steps": [{"kind": "automated", "title": "Pkg", "prompt": "|\n  truncated"}],
    })
    assert r2.status_code == 400
    assert "YAML block scalar" in r2.text


def test_workspace_checkout_is_nondestructive_and_handles_uri_or_path_keys(tmp_path: Path):
    work_root = tmp_path / "work"
    (work_root / "repo_full").mkdir(parents=True)
    (work_root / "artifacts").mkdir(parents=True)
    marker = work_root / "repo_full" / "marker.txt"
    art = work_root / "artifacts" / "test.json"
    marker.write_text("do-not-delete", encoding="utf-8")
    art.write_text('{"ok": true}', encoding="utf-8")

    out_bytes = b'{"routes": 23}'
    out_sha = hashlib.sha256(out_bytes).hexdigest()
    payload = {
        "manifest": {"/out/contracts_ir.json": f"bb:sha256/{out_sha}"},
        # Also verify legacy uri-keyed blobs_b64 still resolves cleanly
        "blobs": {f"bb:sha256/{out_sha}": base64.b64encode(out_bytes).decode("ascii")},
    }
    env = dict(os.environ, KELL_WORKSPACE_ROOT=str(work_root))
    p = subprocess.run(
        [sys.executable, "-c", sandbox_providers._WORKSPACE_CHECKOUT_PY],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    res = json.loads(p.stdout)
    assert res["deleted"] == []
    # Existing /work files MUST remain untouched
    assert marker.read_text(encoding="utf-8") == "do-not-delete"
    assert art.read_text(encoding="utf-8") == '{"ok": true}'
    # Prior /out file is hydrated into /work/prev_out/
    hydrated = work_root / "prev_out" / "contracts_ir.json"
    assert hydrated.is_file()
    assert hydrated.read_bytes() == out_bytes


# ---------------------------------------------------------------------------
# 2. Server-side submission guards (truncated YAML `|` and dropped `- check:`)
# ---------------------------------------------------------------------------

def test_intake_rejects_truncated_yaml_block_scalar_prompt():
    for bad_prompt in ("|", "|-", ">", "|\n  run something truncated"):
        with pytest.raises(intake.SubmissionError, match="YAML block scalar"):
            intake.parse({
                "goal": "Reverse-Engineer Repo",
                "steps": [{"kind": "automated", "title": "Index", "prompt": bad_prompt}],
            })


def test_intake_rejects_dropped_check_expr_when_raw_markdown_declares_checks():
    raw_md = (
        "# Reverse-Engineer\n"
        "1. [model][auto][pi] Verify and package\n"
        "   - prompt: |\n"
        "     Run rev_verify_and_package.py and emit JSON.\n"
        "   - check: $.bundle_bytes > 0\n"
    )
    # Stale frontend bundle dropped `check`
    with pytest.raises(intake.SubmissionError, match="`- check:`"):
        intake.parse({
            "goal": "Reverse-Engineer",
            "raw_markdown": raw_md,
            "steps": [{"kind": "automated", "title": "Verify", "prompt": "Run rev_verify_and_package.py and emit JSON."}],
        })


def test_intake_accepts_full_multiline_prompt_with_preserved_check():
    raw_md = (
        "# Reverse-Engineer\n"
        "1. [model][auto][pi] Verify and package\n"
        "   - prompt: |\n"
        "     Run rev_verify_and_package.py and emit JSON.\n"
        "     Verify all symbol anchors.\n"
        "   - check: $.bundle_bytes > 0\n"
    )
    sub = intake.parse({
        "goal": "Reverse-Engineer",
        "raw_markdown": raw_md,
        "steps": [{
            "kind": "automated",
            "title": "Verify",
            "prompt": "Run rev_verify_and_package.py and emit JSON.\nVerify all symbol anchors.",
            "harness": "pi",
            "check": "$.bundle_bytes > 0",
        }],
    })
    assert len(sub.steps) == 1
    assert sub.steps[0].check == "$.bundle_bytes > 0"
    assert sub.steps[0].harness == "pi"


# ---------------------------------------------------------------------------
# 3. LLM Gateway 503 retry, secondary failover, telemetry, non-retryable 400
# ---------------------------------------------------------------------------

def _fake_conn(cid: str, provider: str = "deepinfra") -> tuple[Connection, UnitSpec]:
    spec = UnitSpec(
        model="glm-5.3-flash",
        scaffold="direct",
        provider_model="zai-org/GLM-5.3-Flash",
        tier="fast",
        input_per_mtok=0.1,
        output_per_mtok=0.2,
        max_output_tokens=8192,
    )
    conn = Connection(
        connection_id=cid,
        provider=provider,
        kind="openai_compatible",
        base_url="https://example.invalid/v1",
        owner="platform",
        units=(spec,),
    )
    return conn, spec


def _fake_params() -> chat_mod.ChatParams:
    return chat_mod.ChatParams(
        model="glm-5.3-flash",
        unit="glm-5.3-flash|direct",
        body={"messages": [{"role": "user", "content": "hi"}]},
        prompt_text="hi",
        max_tokens=256,
        stream=False,
        mode="auto",
    )


@pytest.mark.asyncio
async def test_gateway_retries_transient_503_and_recovers_on_attempt_2(monkeypatch):
    monkeypatch.setenv("KELL_LLM_RETRY_DELAYS_S", "0,0,0")
    c1, s1 = _fake_conn("conn-primary", "deepinfra")
    calls = {"n": 0}

    async def fake_start_one(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ProviderCallFailed("503 MODEL_UNAVAILABLE", status=503)
        return chat_mod.ChatOutcome(
            unit="glm-5.3-flash|direct",
            requested_unit="glm-5.3-flash|direct",
            connection_id=c1.connection_id,
            provider=c1.provider,
            model=s1.model,
            json={"choices": [{"message": {"content": "ok"}}]},
            usage={"latency_ms": 42},
        )

    scope = AccessScope()
    with patch.object(chat_mod, "_start_one", side_effect=fake_start_one):
        out = await chat_mod._chat_unit(
            None, scope, "glm-5.3-flash|direct", _fake_params(),
            actor="u1", tenant_id=None, org_id=None, governed=False,
            data_class="USER_PRIVATE", max_cost_usd=None, tool="chat_completions",
            on_done=None, connections=[(c1, s1)],
        )
    assert calls["n"] == 2
    assert out.connection_id == "conn-primary"
    assert out.usage["attempt_count"] == 2
    assert out.usage["fallback_triggered"] is False


@pytest.mark.asyncio
async def test_gateway_fails_over_to_secondary_on_persistent_503(monkeypatch):
    monkeypatch.setenv("KELL_LLM_RETRY_DELAYS_S", "0,0")
    c1, s1 = _fake_conn("conn-primary", "deepinfra")
    c2, s2 = _fake_conn("conn-secondary", "openrouter")
    seen: list[str] = []

    async def fake_start_one(pool, scope, unit, conn, spec, *args, **kwargs):
        seen.append(conn.connection_id)
        if conn.connection_id == "conn-primary":
            raise ProviderCallFailed("503 MODEL_UNAVAILABLE", status=503)
        return chat_mod.ChatOutcome(
            unit=unit,
            requested_unit=unit,
            connection_id=conn.connection_id,
            provider=conn.provider,
            model=spec.model,
            json={"choices": [{"message": {"content": "ok-fallback"}}]},
            usage={"latency_ms": 88},
        )

    scope = AccessScope()
    with patch.object(chat_mod.service, "_rotation", side_effect=lambda offers: list(offers)), \
         patch.object(chat_mod, "_start_one", side_effect=fake_start_one):
        out = await chat_mod._chat_unit(
            None, scope, "glm-5.3-flash|direct", _fake_params(),
            actor="u1", tenant_id=None, org_id=None, governed=False,
            data_class="USER_PRIVATE", max_cost_usd=None, tool="chat_completions",
            on_done=None, connections=[(c1, s1), (c2, s2)],
        )
    # 3 attempts on primary (1 initial + 2 retries), then 1 success on secondary
    assert seen == ["conn-primary", "conn-primary", "conn-primary", "conn-secondary"]
    assert out.connection_id == "conn-secondary"
    assert out.usage["attempt_count"] == 4
    assert out.usage["fallback_triggered"] is True


@pytest.mark.asyncio
async def test_gateway_does_not_retry_hard_400(monkeypatch):
    monkeypatch.setenv("KELL_LLM_RETRY_DELAYS_S", "0,0,0")
    c1, s1 = _fake_conn("conn-primary", "deepinfra")
    calls = {"n": 0}

    async def fake_start_one(*args, **kwargs):
        calls["n"] += 1
        raise ProviderCallFailed("400 bad request schema", status=400)

    scope = AccessScope()
    with patch.object(chat_mod, "_start_one", side_effect=fake_start_one):
        with pytest.raises(ProviderCallFailed, match="400 bad request"):
            await chat_mod._chat_unit(
                None, scope, "glm-5.3-flash|direct", _fake_params(),
                actor="u1", tenant_id=None, org_id=None, governed=False,
                data_class="USER_PRIVATE", max_cost_usd=None, tool="chat_completions",
                on_done=None, connections=[(c1, s1)],
            )
    assert calls["n"] == 1
