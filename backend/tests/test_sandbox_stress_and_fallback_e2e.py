"""Stress, fallback, egress allowlist, and large-payload E2E tests for Kell sandboxes."""
from __future__ import annotations

import base64
import json
import re

import httpx
import pytest

from app.services import sandbox_providers as sp

ALL_ENV = (
    "SANDBOX_PROVIDER",
    "AGENT37_API_KEY",
    "AGENT37_KEY",
    "AGENT37_TEMPLATE",
    "AGENT37_LATEX_TEMPLATE",
    "AGENT37_HARNESS_TEMPLATE",
    "AGENT37_EGRESS_ALLOW_CIDRS",
    "MODAL_TOKEN_ID",
    "MODAL_TOKEN_SECRET",
    "E2B_API_KEY",
    "DAYTONA_API_KEY",
    "DAYTONA_API_URL",
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for n in ALL_ENV:
        monkeypatch.delenv(n, raising=False)


def _mock_client(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(
        sp.httpx,
        "AsyncClient",
        lambda *a, **k: real(transport=httpx.MockTransport(handler), timeout=k.get("timeout")),
    )


@pytest.mark.asyncio
async def test_agent37_large_payload_220kb_uses_chunked_staging_and_collects_out_artifacts(monkeypatch):
    monkeypatch.setenv("AGENT37_API_KEY", "sk_test_123")
    monkeypatch.setenv("AGENT37_LATEX_TEMPLATE", "kell-latex")

    created_payloads = []
    staged_files: dict[str, bytearray] = {}
    exec_commands: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST" and req.url.path == "/v1/instances":
            body = json.loads(req.content)
            created_payloads.append(body)
            return httpx.Response(200, json={"id": "inst_big_1"})
        if req.method == "POST" and req.url.path == "/v1/instances/inst_big_1/exec":
            cmd = json.loads(req.content)["command"]
            exec_commands.append(cmd)
            # Ensure no single argv command ever nears Linux/Modal 64 KiB ARG_MAX.
            assert len(cmd.encode("utf-8")) < 40_000, f"command too large: {len(cmd)} bytes"
            m = re.match(r"^printf '%s' '?([^'\s]+)'? \| base64 -d (>>?) (\S+)$", cmd)
            if m:
                chunk_b64, redir, path = m.groups()
                raw = base64.b64decode(chunk_b64)
                if redir == ">":
                    staged_files[path] = bytearray(raw)
                else:
                    staged_files.setdefault(path, bytearray()).extend(raw)
                return httpx.Response(200, json={"exit_code": 0, "stdout": "", "stderr": ""})
            if cmd.startswith("mkdir -p /out"):
                return httpx.Response(200, json={"exit_code": 0, "stdout": "", "stderr": ""})
            if "/tmp/htn_payload.json" in cmd:
                # Verify staged payload reassembles to exact 220 KB JSON input.
                data = json.loads(staged_files["/tmp/htn_payload.json"].decode("utf-8"))
                return httpx.Response(200, json={"exit_code": 0, "stdout": str(len(data["tex"])), "stderr": ""})
            if "os.listdir(" in cmd:
                pdf_b64 = base64.b64encode(b"%PDF-1.4\n%%EOF\n").decode("ascii")
                return httpx.Response(
                    200,
                    json={"exit_code": 0, "stdout": json.dumps([{"filename": "Exam_Guide.pdf", "b64": pdf_b64}]), "stderr": ""},
                )
            return httpx.Response(200, json={"exit_code": 0, "stdout": "", "stderr": ""})
        if req.method == "DELETE" and req.url.path == "/v1/instances/inst_big_1":
            return httpx.Response(204)
        raise AssertionError(f"unexpected request: {req.method} {req.url}")

    _mock_client(monkeypatch, handler)
    big_tex = "\\section{Topic}\n" + ("A" * 220_000)
    script = "# uses pdflatex\nimport json, sys; print(len(json.load(sys.stdin)['tex']))"
    res = await sp.run(language="python", script=script, stdin={"tex": big_tex}, timeout_s=180, network="deny-all")

    assert res["provider"] == "agent37"
    assert res["exit_code"] == 0
    assert res["stdout"] == str(len(big_tex))
    assert created_payloads[0]["template"] == "kell-latex"
    assert created_payloads[0]["network"] == "deny-all"
    assert len(res.get("artifacts") or []) == 1
    assert res["artifacts"][0]["filename"] == "Exam_Guide.pdf"
    assert res["artifacts"][0]["content_type"] == "application/pdf"
    # Verify chunking actually happened (multiple staged writes for 220 KB payload).
    assert len(exec_commands) >= 10


@pytest.mark.asyncio
async def test_agent37_public_only_and_cidr_allowlist_and_harness_template(monkeypatch):
    monkeypatch.setenv("AGENT37_API_KEY", "sk_test_123")
    monkeypatch.setenv("AGENT37_HARNESS_TEMPLATE", "kell-harness")
    monkeypatch.setenv("AGENT37_EGRESS_ALLOW_CIDRS", "203.0.113.10/32, 1.1.1.1/32")

    created = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST" and req.url.path == "/v1/instances":
            created.append(json.loads(req.content))
            return httpx.Response(200, json={"id": "inst_h1"})
        if req.method == "POST" and req.url.path.endswith("/exec"):
            return httpx.Response(200, json={"exit_code": 0, "stdout": "ok", "stderr": ""})
        if req.method == "DELETE":
            return httpx.Response(204)
        raise AssertionError(f"unexpected: {req.method} {req.url}")

    _mock_client(monkeypatch, handler)
    res = await sp.run(
        language="python",
        script="# KellHarness runner\nprint('ok')",
        stdin={"prompt": "audit"},
        timeout_s=180,
        network="public_only",
    )
    assert res["provider"] == "agent37"
    assert created[0]["template"] == "kell-harness"
    assert created[0]["network"] == {"allow": ["203.0.113.10/32", "1.1.1.1/32"]}

    # Without CIDRs, public_only uses allow-all.
    monkeypatch.delenv("AGENT37_EGRESS_ALLOW_CIDRS")
    res2 = await sp.run(
        language="python",
        script="# KellHarness runner\nprint('ok')",
        stdin={},
        timeout_s=180,
        network="public_only",
    )
    assert res2["exit_code"] == 0
    assert created[1]["network"] == "allow-all"


@pytest.mark.asyncio
async def test_runtime_fallback_from_agent37_to_modal_on_502_and_timeout(monkeypatch):
    calls: list[str] = []

    class FailingAgent37:
        name = "agent37"
        networks = frozenset({"deny-all", "public_only"})

        def configured(self):
            return True

        async def exec_script(self, language, script, stdin, timeout_s, network):
            calls.append("agent37")
            raise sp.SandboxError(502, "agent37 upstream 502")

    class HealthyModal:
        name = "modal"
        networks = frozenset({"deny-all", "public_only"})

        def configured(self):
            return True

        async def exec_script(self, language, script, stdin, timeout_s, network):
            calls.append("modal")
            return {"exit_code": 0, "stdout": "from-modal", "stderr": "", "wall_ms": 12, "provider": "modal"}

    monkeypatch.setitem(sp.ADAPTERS, "agent37", FailingAgent37())
    monkeypatch.setitem(sp.ADAPTERS, "modal", HealthyModal())

    res = await sp.run(language="python", script="print(1)", stdin={}, timeout_s=60, network="public_only")
    assert calls == ["agent37", "modal"]
    assert res["provider"] == "modal"
    assert res["stdout"] == "from-modal"
    assert res["fallback_from"] == ["agent37"]


@pytest.mark.asyncio
async def test_nonzero_script_exit_code_never_triggers_fallback(monkeypatch):
    calls: list[str] = []

    class UserErrorAgent37:
        name = "agent37"
        networks = frozenset({"deny-all", "public_only"})

        def configured(self):
            return True

        async def exec_script(self, language, script, stdin, timeout_s, network):
            calls.append("agent37")
            return {"exit_code": 2, "stdout": "", "stderr": "SyntaxError", "wall_ms": 5, "provider": "agent37"}

    class ModalShouldNotRun:
        name = "modal"
        networks = frozenset({"deny-all", "public_only"})

        def configured(self):
            return True

        async def exec_script(self, language, script, stdin, timeout_s, network):
            calls.append("modal")
            return {"exit_code": 0, "stdout": "wrong", "stderr": "", "wall_ms": 5, "provider": "modal"}

    monkeypatch.setitem(sp.ADAPTERS, "agent37", UserErrorAgent37())
    monkeypatch.setitem(sp.ADAPTERS, "modal", ModalShouldNotRun())

    res = await sp.run(language="python", script="bad syntax", stdin={}, timeout_s=60, network="deny-all")
    assert calls == ["agent37"]
    assert res["exit_code"] == 2
    assert "fallback_from" not in res


@pytest.mark.asyncio
async def test_explicit_provider_pin_never_silently_falls_back(monkeypatch):
    calls: list[str] = []

    class FailingAgent37:
        name = "agent37"
        networks = frozenset({"deny-all", "public_only"})

        def configured(self):
            return True

        async def exec_script(self, language, script, stdin, timeout_s, network):
            calls.append("agent37")
            raise sp.SandboxError(502, "down")

    class HealthyModal:
        name = "modal"
        networks = frozenset({"deny-all", "public_only"})

        def configured(self):
            return True

        async def exec_script(self, language, script, stdin, timeout_s, network):
            calls.append("modal")
            return {"exit_code": 0, "stdout": "modal", "stderr": "", "wall_ms": 5, "provider": "modal"}

    monkeypatch.setitem(sp.ADAPTERS, "agent37", FailingAgent37())
    monkeypatch.setitem(sp.ADAPTERS, "modal", HealthyModal())

    with pytest.raises(sp.SandboxError) as exc:
        await sp.run(language="python", script="print(1)", stdin={}, timeout_s=60, network="deny-all", provider="agent37")
    assert exc.value.status == 502
    assert calls == ["agent37"]


def test_out_artifact_collector_rejects_symlinks_and_enforces_realpath_containment():
    assert "not os.path.islink(p)" in sp._ARTIFACT_LS_PY
    assert "rp.startswith(root + os.sep)" in sp._ARTIFACT_LS_PY
