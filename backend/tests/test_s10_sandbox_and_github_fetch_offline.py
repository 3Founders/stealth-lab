"""S10 §3.5: multi-provider sandbox selection + egress policy, and the built-in GitHub repo snapshot tool (offline)."""
from __future__ import annotations

import io
import json
import tarfile

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.services import github_fetch, sandbox_providers as sp

ALL_ENV = ("SANDBOX_PROVIDER", "AGENT37_API_KEY", "AGENT37_KEY", "MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET",
           "E2B_API_KEY", "DAYTONA_API_KEY", "DAYTONA_API_URL")


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for n in ALL_ENV:
        monkeypatch.delenv(n, raising=False)


def _env(monkeypatch, **kv):
    for k, v in kv.items():
        monkeypatch.setenv(k, v)


# ----------------------------------------------------------------------------- provider selection
def test_nothing_configured_is_503_with_a_clear_message():
    with pytest.raises(sp.SandboxError) as e:
        sp.select(None, "deny-all")
    assert e.value.status == 503 and "no sandbox is configured" in e.value.detail


@pytest.mark.parametrize("env,expected", [
    ({"AGENT37_API_KEY": "k"}, "agent37"),
    ({"MODAL_TOKEN_ID": "a", "MODAL_TOKEN_SECRET": "b"}, "modal"),
    ({"E2B_API_KEY": "k"}, "e2b"),
    ({"DAYTONA_API_KEY": "k", "DAYTONA_API_URL": "https://d.example"}, "daytona"),
])
def test_the_only_configured_provider_is_chosen(monkeypatch, env, expected):
    _env(monkeypatch, **env)
    assert sp.select(None, "deny-all").name == expected


def test_first_configured_wins_and_env_and_request_override(monkeypatch):
    _env(monkeypatch, E2B_API_KEY="k", DAYTONA_API_KEY="k", DAYTONA_API_URL="https://d.example")
    assert sp.select(None, "deny-all").name == "e2b"
    monkeypatch.setenv("SANDBOX_PROVIDER", "daytona")
    assert sp.select(None, "deny-all").name == "daytona"
    assert sp.select("e2b", "deny-all").name == "e2b"            # the request beats the environment


def test_unconfigured_env_choice_falls_back_but_unconfigured_request_is_503(monkeypatch):
    _env(monkeypatch, E2B_API_KEY="k", SANDBOX_PROVIDER="modal")
    assert sp.select(None, "deny-all").name == "e2b"
    with pytest.raises(sp.SandboxError) as e:
        sp.select("modal", "deny-all")
    assert e.value.status == 503


def test_a_policy_a_provider_cannot_enforce_moves_on_or_is_refused(monkeypatch):
    _env(monkeypatch, AGENT37_API_KEY="k", E2B_API_KEY="k")
    assert sp.select(None, "github").name == "e2b"               # agent37 can only deny-all
    with pytest.raises(sp.SandboxError) as e:
        sp.select("agent37", "github")
    assert e.value.status == 422 and e.value.detail["code"] == "NETWORK_POLICY_UNSUPPORTED"


# ----------------------------------------------------------------------------- the HTTP route + egress guard
def _client(monkeypatch):
    from app.api import internal_sandbox

    monkeypatch.setattr(internal_sandbox, "_require_token", lambda presented: None)
    app = FastAPI()
    app.include_router(internal_sandbox.router)
    return TestClient(app)


def _fake_run(monkeypatch, seen):
    class Fake:
        name = "e2b"
        networks = frozenset(sp.NETWORKS)

        def configured(self):
            return True

        async def exec_script(self, language, script, stdin, timeout_s, network):
            seen.append(network)
            return {"exit_code": 0, "stdout": "ok", "stderr": "", "wall_ms": 3, "provider": "e2b"}

    monkeypatch.setitem(sp.ADAPTERS, "e2b", Fake())
    monkeypatch.setenv("E2B_API_KEY", "k")


def test_strict_zdr_with_public_only_is_403(monkeypatch):
    seen = []
    _fake_run(monkeypatch, seen)
    r = _client(monkeypatch).post("/internal/sandbox/exec", json={"script": "print(1)", "network": "public_only",
                                                                  "data_class": "strict_zdr"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "ZDR_EGRESS_FORBIDDEN"
    assert seen == []                                            # refused before any sandbox was touched


@pytest.mark.parametrize("network", ["deny-all", "github"])
def test_strict_zdr_allows_deny_all_and_github_and_keeps_exit_zero(monkeypatch, network):
    seen = []
    _fake_run(monkeypatch, seen)
    r = _client(monkeypatch).post("/internal/sandbox/exec", json={"script": "print(1)", "network": network,
                                                                  "data_class": "strict_zdr"})
    assert r.status_code == 200
    body = r.json()
    assert body["exit_code"] == 0 and body["provider"] == "e2b" and "wall_ms" in body
    assert seen == [network]


def test_default_network_is_deny_all(monkeypatch):
    seen = []
    _fake_run(monkeypatch, seen)
    assert _client(monkeypatch).post("/internal/sandbox/exec", json={"script": "x=1"}).status_code == 200
    assert seen == ["deny-all"]


def test_no_provider_configured_is_503(monkeypatch):
    r = _client(monkeypatch).post("/internal/sandbox/exec", json={"script": "x=1"})
    assert r.status_code == 503


# ----------------------------------------------------------------------------- adapters over mocked HTTP
def _mock_client(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(sp.httpx, "AsyncClient",
                        lambda *a, **k: real(transport=httpx.MockTransport(handler), timeout=k.get("timeout")))


@pytest.mark.asyncio
async def test_daytona_adapter_blocks_network_and_keeps_exit_zero(monkeypatch):
    _env(monkeypatch, DAYTONA_API_KEY="k", DAYTONA_API_URL="https://d.example")
    calls = []

    def handler(req: httpx.Request):
        calls.append((req.method, req.url.path, req.content))
        if req.method == "POST" and req.url.path == "/sandbox":
            return httpx.Response(200, json={"id": "sb1", "state": "started"})
        if req.url.path.endswith("/process/execute"):
            return httpx.Response(200, json={"exitCode": 0, "result": "hello"})
        return httpx.Response(200, json={})

    _mock_client(monkeypatch, handler)
    out = await sp.run(language="python", script="print('hello')", stdin={"a": 1}, timeout_s=10)
    assert out["exit_code"] == 0 and out["stdout"] == "hello" and out["provider"] == "daytona"
    assert json.loads(calls[0][2])["networkBlockAll"] is True
    assert ("DELETE", "/sandbox/sb1") in [(m, p) for m, p, _ in calls]      # always cleaned up


@pytest.mark.asyncio
async def test_e2b_adapter_github_allowlist_and_frame_parsing(monkeypatch):
    _env(monkeypatch, E2B_API_KEY="k")
    sent = {}

    def frame(obj, flag=0):
        raw = json.dumps(obj).encode()
        return bytes([flag]) + len(raw).to_bytes(4, "big") + raw

    def handler(req: httpx.Request):
        if req.url.host == "api.e2b.app" and req.method == "POST":
            sent["create"] = json.loads(req.content)
            return httpx.Response(200, json={"sandboxID": "s1", "envdAccessToken": "t"})
        if req.url.path.endswith("/process.Process/Start"):
            import base64
            body = (frame({"event": {"data": {"stdout": base64.b64encode(b"hi").decode()}}})
                    + frame({"event": {"end": {"exitCode": 0}}}) + frame({}, flag=2))
            return httpx.Response(200, content=body)
        return httpx.Response(204)

    _mock_client(monkeypatch, handler)
    out = await sp.run(language="bash", script="echo hi", stdin=None, timeout_s=10, network="github")
    assert out["exit_code"] == 0 and out["stdout"] == "hi" and out["provider"] == "e2b"
    assert sent["create"]["network"]["allowOut"] == list(sp.GITHUB_HOSTS)
    assert sent["create"]["network"]["denyOut"] == ["0.0.0.0/0"]


@pytest.mark.asyncio
async def test_agent37_adapter_still_denies_all_and_reports_provider(monkeypatch):
    _env(monkeypatch, AGENT37_API_KEY="k")
    sent = {}

    def handler(req: httpx.Request):
        if req.method == "POST" and req.url.path == "/v1/instances":
            sent["create"] = json.loads(req.content)
            return httpx.Response(200, json={"id": "i1"})
        if req.url.path.endswith("/exec"):
            return httpx.Response(200, json={"exit_code": 0, "stdout": "x", "stderr": ""})
        return httpx.Response(200, json={})

    _mock_client(monkeypatch, handler)
    out = await sp.run(language="python", script="print(1)", stdin=None, timeout_s=10)
    assert sent["create"]["network"] == "deny-all"
    assert out["exit_code"] == 0 and out["provider"] == "agent37"


def test_sandbox_choice_reports_all_four(monkeypatch):
    from app.submissions import sandbox_choice

    _env(monkeypatch, E2B_API_KEY="k")
    d = sandbox_choice.describe()
    assert d["providers"] == {"agent37": False, "modal": False, "e2b": True, "daytona": False}
    assert {o["id"] for o in d["options"]} == {"agent37", "modal", "e2b", "daytona"}


# ----------------------------------------------------------------------------- GitHub fetch tool
def _tar(members: dict[str, bytes], extra=None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        if extra:
            extra(tf)
    return buf.getvalue()


def test_extract_skips_traversal_binary_vendored_and_lockfiles():
    data = _tar({
        "o-r-abc/README.md": b"# hi",
        "o-r-abc/src/app.py": b"print(1)\n",
        "o-r-abc/../evil.txt": b"x",
        "o-r-abc/node_modules/x/index.js": b"x",
        "o-r-abc/.git/config": b"x",
        "o-r-abc/package-lock.json": b"{}",
        "o-r-abc/logo.png": b"\x89PNG\x00\x00binary",
    })
    out = github_fetch.extract(data)
    assert [f["path"] for f in out["files"]] == ["README.md", "src/app.py"]
    assert out["tree"] == ["README.md", "src/app.py", ] or "logo.png" in out["tree"]
    assert "evil.txt" not in out["tree"] and not any("node_modules" in p or ".git" in p for p in out["tree"])
    assert out["truncated"] is False


def test_extract_ignores_symlinks_and_honours_caps_and_paths():
    def extra(tf):
        link = tarfile.TarInfo("o-r-abc/link")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        tf.addfile(link)

    many = {f"o-r-abc/f{i:03}.txt": b"a" * 10 for i in range(80)}
    out = github_fetch.extract(_tar(many, extra), max_files=500)
    assert len(out["files"]) == github_fetch.MAX_FILES_CAP and out["truncated"] is True
    assert all(f["path"] != "link" for f in out["files"])
    big = _tar({"o-r-abc/a.txt": b"a" * 100, "o-r-abc/b.txt": b"b" * 100, "o-r-abc/sub/c.txt": b"c"})
    small = github_fetch.extract(big, max_bytes=150)
    assert [f["path"] for f in small["files"]] == ["a.txt", "sub/c.txt"] and small["truncated"] is True
    only = github_fetch.extract(big, paths=["sub"])
    assert [f["path"] for f in only["files"]] == ["sub/c.txt"]


@pytest.mark.parametrize("url", [
    "http://github.com/o/r", "https://gitlab.com/o/r", "https://github.com.evil.com/o/r",
    "https://evil.com/github.com/o/r", "https://user:pw@github.com/o/r", "https://github.com/o",
    "https://github.com/o/r/tree/main", "https://169.254.169.254/o/r", "https://github.com:8443/o/r", "",
])
def test_non_github_or_malformed_urls_are_refused(url):
    with pytest.raises(github_fetch.FetchError) as e:
        github_fetch.parse_repo_url(url)
    assert e.value.status == 400


def test_valid_urls_parse():
    assert github_fetch.parse_repo_url("https://github.com/octo/hello-world") == ("octo", "hello-world")
    assert github_fetch.parse_repo_url("https://github.com/octo/hello.git/") == ("octo", "hello")


def _github_app():
    from app.api import tools

    app = FastAPI()
    app.include_router(tools.router)
    return TestClient(app)


def test_manifest_lists_fetch_github_repo():
    body = _github_app().get("/v1/tools/github/fetch").json()
    tool = body["tools"][0]
    assert tool["name"] == "fetch_github_repo"
    assert tool["inputSchema"]["required"] == ["repo_url"]
    assert set(tool["inputSchema"]["properties"]) == {"repo_url", "ref", "paths", "max_files", "max_bytes"}


def test_post_refuses_a_non_github_url_before_any_request(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("no network for a refused URL")

    monkeypatch.setattr(github_fetch.httpx, "AsyncClient", boom)
    r = _github_app().post("/v1/tools/github/fetch", json={"repo_url": "https://evil.example/o/r"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "GITHUB_FETCH_REFUSED"


def test_post_fetches_and_extracts_the_pinned_commit(monkeypatch):
    sha = "a" * 40
    tarball = _tar({"o-r-aaaaaaa/README.md": b"# hello", "o-r-aaaaaaa/bin.dat": b"\x00\x01"})
    seen = []

    async def ok(url):                       # DNS is out of scope offline; the host allowlist is still enforced
        return None

    from app.providers import url_guard
    monkeypatch.setattr(url_guard, "check_endpoint", ok)

    def handler(req: httpx.Request):
        seen.append((str(req.url), req.headers.get("authorization")))
        p = req.url.path
        if p == "/repos/o/r":
            return httpx.Response(200, json={"default_branch": "main"})
        if p == "/repos/o/r/commits/main":
            return httpx.Response(200, text=sha)
        if p == f"/repos/o/r/tarball/{sha}":
            return httpx.Response(302, headers={"location": f"https://codeload.github.com/o/r/legacy.tar.gz/{sha}"})
        if req.url.host == "codeload.github.com":
            return httpx.Response(200, content=tarball)
        return httpx.Response(404)

    real = httpx.AsyncClient
    monkeypatch.setattr(github_fetch.httpx, "AsyncClient", lambda *a, **k: real(transport=httpx.MockTransport(handler)))
    r = _github_app().post("/v1/tools/github/fetch", json={"repo_url": "https://github.com/o/r"},
                           headers={"X-GitHub-Token": "tok"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["commit_sha"] == sha and body["ref"] == "main" and body["owner"] == "o" and body["repo"] == "r"
    assert [f["path"] for f in body["files"]] == ["README.md"]
    # the token went to api.github.com, never to the codeload redirect
    assert all(auth == "Bearer tok" for url, auth in seen if "api.github.com" in url)
    assert all(auth is None for url, auth in seen if "codeload" in url)


def test_a_redirect_off_github_is_refused(monkeypatch):
    from app.providers import url_guard

    async def ok(url):
        return None

    monkeypatch.setattr(url_guard, "check_endpoint", ok)

    def handler(req: httpx.Request):
        return httpx.Response(302, headers={"location": "https://evil.example/x"})

    real = httpx.AsyncClient
    monkeypatch.setattr(github_fetch.httpx, "AsyncClient", lambda *a, **k: real(transport=httpx.MockTransport(handler)))
    r = _github_app().post("/v1/tools/github/fetch", json={"repo_url": "https://github.com/o/r"})
    assert r.status_code == 400
