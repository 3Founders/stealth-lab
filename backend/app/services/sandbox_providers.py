"""One interface over the sandboxes a script step can run in: Agent37, Modal, E2B, Daytona.

`POST /internal/sandbox/exec` (app/api/internal_sandbox.py) is a thin route over `run()` here. Each adapter implements

    exec_script(language, script, stdin, timeout_s, network) -> {exit_code, stdout, stderr, wall_ms, provider}

and declares which network policies it can ENFORCE. A policy a provider cannot enforce is never silently widened or
narrowed: when the caller did not name a provider, the next configured provider that can enforce it is used; when
the caller named one, the answer is a 422 `NETWORK_POLICY_UNSUPPORTED`.

network policies (default `deny-all`):
    deny-all     no egress at all
    github       HTTPS to GITHUB_HOSTS only
    public_only  public internet, never private / loopback / metadata ranges

The E2B and Daytona adapters speak those vendors' REST APIs over httpx with URLs overridable from the environment;
they are exercised offline against mocked transports, not against the live services.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import shlex
import struct
import time
import uuid
from typing import Any, Optional

import httpx

logger = logging.getLogger(__name__)

PROVIDERS = ("agent37", "modal", "e2b", "daytona")      # also the fallback order
NETWORKS = ("deny-all", "github", "public_only")
GITHUB_HOSTS = ("github.com", "api.github.com", "raw.githubusercontent.com", "codeload.github.com")

MIN_IDLE_SECONDS = 300
MAX_STDOUT = 200_000
MAX_STDERR = 4000

LANGUAGE: dict[str, tuple[str, str]] = {
    "python": ("python3", "py"), "python3": ("python3", "py"),
    "node": ("node", "js"), "javascript": ("node", "js"),
    "bash": ("bash", "sh"), "sh": ("bash", "sh"),
    "ruby": ("ruby", "rb"), "go": ("go run", "go"),
}


class SandboxError(Exception):
    """A failure the route turns into an HTTP answer."""

    def __init__(self, status: int, detail: Any):
        super().__init__(str(detail))
        self.status, self.detail = status, detail


def exit_code(payload: Any) -> int:
    """The sandbox's exit code, with `0` kept as `0`; only a missing / non-numeric field is `-1`."""
    value = payload.get("exit_code") if isinstance(payload, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return -1
    return int(value)


def _env(*names: str) -> str:
    for n in names:
        v = (os.environ.get(n) or "").strip()
        if v:
            return v
    return ""


def _result(provider: str, code: int, out: Any, err: Any, started: float) -> dict:
    return {"exit_code": code, "stdout": str(out or "")[:MAX_STDOUT], "stderr": str(err or "")[-MAX_STDERR:],
            "wall_ms": int((time.monotonic() - started) * 1000), "provider": provider}


def shell_command(script: str, interpreter: str, path: str, payload: str) -> str:
    """Write the script to `path` and run it with the step's inputs on stdin. The heredoc delimiter is random so a
    script containing the old fixed marker cannot end the here-document early."""
    marker = f"HTN_{uuid.uuid4().hex}"
    return (f"cat > {shlex.quote(path)} <<'{marker}'\n{script}\n{marker}\n"
            f"printf '%s' {shlex.quote(payload)} | {interpreter} {shlex.quote(path)}")


def _needs_harness(script: str) -> bool:
    low = str(script or "")
    return "KellHarness" in low or "harness_run_token" in low or "/harness/tools/" in low


def _agent37_network_spec(network: str) -> Any:
    if network == "deny-all":
        return "deny-all"
    if network == "public_only":
        raw_cidrs = _env("AGENT37_EGRESS_ALLOW_CIDRS")
        if raw_cidrs:
            cidrs = [c.strip() for c in raw_cidrs.split(",") if c.strip()]
            if cidrs:
                return {"allow": cidrs[:100]}
        return "allow-all"
    raise SandboxError(422, {"code": "NETWORK_POLICY_UNSUPPORTED",
                             "message": f"agent37 cannot enforce network `{network}`"})


def _agent37_template(script: str) -> str:
    if _needs_latex(script):
        t = _env("AGENT37_LATEX_TEMPLATE")
        if t:
            return t
    if _needs_harness(script):
        t = _env("AGENT37_HARNESS_TEMPLATE")
        if t:
            return t
    return _env("AGENT37_TEMPLATE") or "agent37-base"


_ARTIFACT_LS_PY = (
    "import os, base64, json; out=[]\n"
    "root=os.path.realpath('/out')\n"
    "if os.path.isdir(root):\n"
    " for fn in sorted(os.listdir(root))[:8]:\n"
    "  p=os.path.join(root, fn)\n"
    "  rp=os.path.realpath(p)\n"
    "  if not os.path.islink(p) and rp.startswith(root + os.sep) and os.path.isfile(rp) and os.path.getsize(rp)<=8*1024*1024:\n"
    "   out.append({'filename':fn,'b64':base64.b64encode(open(rp,'rb').read()).decode()})\n"
    "print(json.dumps(out))"
)

_ARTIFACT_LS_CMD = f'python3 -c "{_ARTIFACT_LS_PY}"'


def _parse_artifacts(raw_art: str) -> list[dict[str, Any]]:
    artifacts: list[dict[str, Any]] = []
    txt = (raw_art or "").strip()
    if txt.startswith("["):
        for item in json.loads(txt):
            fn = str(item.get("filename") or "").strip()
            b64 = str(item.get("b64") or "").strip()
            if fn and b64:
                artifacts.append({"filename": fn, "content_type": _artifact_mime(fn), "b64": b64})
    return artifacts


# --------------------------------------------------------------------------------------------- adapters
class Agent37:
    name = "agent37"
    networks = frozenset({"deny-all", "public_only"})  # deny-all, allow-all, or IPv4/CIDR allowlist (not hostname allowlist)

    def configured(self) -> bool:
        return bool(_env("AGENT37_API_KEY", "AGENT37_KEY"))

    async def _write_chunked(self, client: httpx.AsyncClient, exec_url: str, headers: dict, remote_path: str, data: bytes) -> None:
        # Write in 24 KiB raw chunks (~32 KiB base64) so every `sh -c` call stays far below Linux ARG_MAX.
        first = True
        for i in range(0, max(len(data), 1), 24576):
            chunk_b64 = base64.b64encode(data[i:i + 24576]).decode("ascii")
            redir = ">" if first else ">>"
            first = False
            cmd = f"printf '%s' {shlex.quote(chunk_b64)} | base64 -d {redir} {shlex.quote(remote_path)}"
            r = await client.post(exec_url, headers=headers, json={"command": cmd})
            if r.status_code >= 400:
                raise SandboxError(502, f"the sandbox could not stage input ({r.status_code}): {r.text[:200]}")

    async def exec_script(self, language, script, stdin, timeout_s, network) -> dict:
        key = _env("AGENT37_API_KEY", "AGENT37_KEY")
        api = (_env("AGENT37_API_URL") or "https://api.agent37.com").rstrip("/")
        sandbox = (_env("AGENT37_SANDBOX_URL") or "https://sandbox.agent37.app").rstrip("/")
        interpreter, ext = LANGUAGE[language]
        started = time.monotonic()
        create = {
            "template": _agent37_template(script),
            "type": _env("AGENT37_INSTANCE_TYPE") or "default",
            "resources": {"cpu": 2, "memory": 4, "disk": 4},
            "auto_sleep": True, "idle_timeout_seconds": MIN_IDLE_SECONDS,
            "network": _agent37_network_spec(network),
        }
        timeout = httpx.Timeout(connect=15.0, read=float(timeout_s), write=30.0, pool=15.0)
        artifacts: list[dict[str, Any]] = []
        async with httpx.AsyncClient(timeout=timeout) as client:
            made = await client.post(f"{api}/v1/instances", headers={"Authorization": f"Bearer {key}"}, json=create)
            if made.status_code >= 400:
                raise SandboxError(502, f"the sandbox could not be created ({made.status_code}): {made.text[:200]}")
            iid = (made.json() or {}).get("id")
            if not iid:
                raise SandboxError(502, "the sandbox answered without an id")
            exec_url = f"{sandbox}/v1/instances/{iid}/exec"
            exec_headers = {"X-Agent37-Key": key, "Content-Type": "application/json"}
            try:
                payload = json.dumps(stdin if stdin is not None else {})
                script_path = f"/tmp/htn_step.{ext}"
                if len(script.encode("utf-8")) + len(payload.encode("utf-8")) <= 32_000:
                    cmd = f"mkdir -p /out && export KELL_OUTPUT_DIR=/out && {shell_command(script, interpreter, script_path, payload)}"
                    ran = await client.post(exec_url, headers=exec_headers, json={"command": cmd})
                else:
                    await client.post(exec_url, headers=exec_headers, json={"command": "mkdir -p /out"})
                    await self._write_chunked(client, exec_url, exec_headers, script_path, script.encode("utf-8"))
                    payload_path = "/tmp/htn_payload.json"
                    await self._write_chunked(client, exec_url, exec_headers, payload_path, payload.encode("utf-8"))
                    ran = await client.post(
                        exec_url, headers=exec_headers,
                        json={"command": f"export KELL_OUTPUT_DIR=/out && {interpreter} {shlex.quote(script_path)} < {shlex.quote(payload_path)}"},
                    )
                if ran.status_code >= 400:
                    raise SandboxError(502, f"the sandbox could not run the script ({ran.status_code}): {ran.text[:200]}")
                out = ran.json()
                # Best-effort collection of up to 4 generated files from /out (e.g. compiled PDFs) for Canvas.
                try:
                    ls = await client.post(exec_url, headers=exec_headers, json={"command": _ARTIFACT_LS_CMD})
                    if ls.status_code < 400:
                        artifacts = _parse_artifacts((ls.json() or {}).get("stdout") or "")
                except Exception:  # noqa: BLE001 -- artifact collection is best-effort
                    pass
                res = _result(self.name, exit_code(out), out.get("stdout"), out.get("stderr"), started)
                if artifacts:
                    res["artifacts"] = artifacts
                return res
            finally:
                try:
                    await client.delete(f"{api}/v1/instances/{iid}", headers={"Authorization": f"Bearer {key}"})
                except Exception:  # noqa: BLE001 -- a leaked instance auto-sleeps; failing the call is worse
                    pass


def _needs_latex(script: str) -> bool:
    low = str(script or "").lower()
    return any(tok in low for tok in ("pdflatex", "tectonic", "xelatex", "lualatex", "latexmk"))


def _artifact_mime(name: str) -> str:
    low = name.lower()
    if low.endswith(".pdf"):
        return "application/pdf"
    if low.endswith(".html") or low.endswith(".htm"):
        return "text/html"
    if low.endswith(".json"):
        return "application/json"
    if low.endswith(".csv"):
        return "text/csv"
    if low.endswith(".png"):
        return "image/png"
    if low.endswith(".jpg") or low.endswith(".jpeg"):
        return "image/jpeg"
    if low.endswith(".svg"):
        return "image/svg+xml"
    if low.endswith(".tex"):
        return "application/x-tex"
    return "application/octet-stream"


_MODAL_RUNNER = (
    "import json, os, shlex, subprocess, sys\n"
    "os.makedirs('/out', exist_ok=True)\n"
    "os.environ['KELL_OUTPUT_DIR'] = '/out'\n"
    "env = json.loads(sys.stdin.read())\n"
    "path = env['path']\n"
    "with open(path, 'w', encoding='utf-8') as f:\n"
    "    f.write(env['script'])\n"
    "cmd = shlex.split(env['interpreter']) + [path]\n"
    "p = subprocess.run(cmd, input=env['payload'].encode('utf-8'))\n"
    "sys.exit(p.returncode)\n"
)


class Modal:
    name = "modal"
    networks = frozenset({"deny-all", "public_only"})    # a hostname allowlist is not expressible as block_network

    def configured(self) -> bool:
        return bool(_env("MODAL_TOKEN_ID") and _env("MODAL_TOKEN_SECRET"))

    async def exec_script(self, language, script, stdin, timeout_s, network) -> dict:
        import modal                                      # heavy; only when this provider runs

        interpreter, ext = LANGUAGE[language]
        started = time.monotonic()
        app = await modal.App.lookup.aio("htn-sandbox", create_if_missing=True)
        if _needs_latex(script):
            image = modal.Image.debian_slim(python_version="3.12").apt_install(
                "ca-certificates",
                "curl",
                "nodejs",
                "latexmk",
                "biber",
                "texlive-latex-base",
                "texlive-latex-extra",
                "texlive-fonts-recommended",
                "texlive-pictures",
                "texlive-science",
                "texlive-bibtex-extra",
                "texlive-xetex",
            )
        else:
            image = modal.Image.debian_slim(python_version="3.12").apt_install("nodejs")
        sb = await modal.Sandbox.create.aio(app=app, image=image, timeout=timeout_s + 30, cpu=1.0, memory=1024,
                                            block_network=(network == "deny-all"))
        artifacts: list[dict[str, Any]] = []
        try:
            payload = json.dumps(stdin if stdin is not None else {})
            # Stream script + stdin payload over proc.stdin instead of passing them in argv;
            # Modal enforces a 64 KiB ARG_MAX on exec arguments, while LaTeX/JSON inputs often exceed 150 KiB.
            envelope = json.dumps({
                "path": f"/tmp/htn_step.{ext}",
                "interpreter": interpreter,
                "script": script,
                "payload": payload,
            }).encode("utf-8")
            proc = await sb.exec.aio("python3", "-c", _MODAL_RUNNER, timeout=timeout_s)
            for i in range(0, len(envelope), 32768):
                proc.stdin.write(envelope[i:i + 32768])
                await proc.stdin.drain.aio()
            proc.stdin.write_eof()
            await proc.stdin.drain.aio()
            code = await proc.wait.aio()
            out = await proc.stdout.read.aio()
            err = await proc.stderr.read.aio()
            # Collect up to 4 generated files from /out (e.g. compiled PDFs) so callers can attach them to Canvas.
            try:
                ls = await sb.exec.aio(
                    "python3", "-c",
                    _ARTIFACT_LS_PY,
                    timeout=15,
                )
                await ls.wait.aio()
                raw_art = (await ls.stdout.read.aio() or "").strip()
                if raw_art.startswith("["):
                    for item in json.loads(raw_art):
                        fn = str(item.get("filename") or "").strip()
                        b64 = str(item.get("b64") or "").strip()
                        if fn and b64:
                            artifacts.append({"filename": fn, "content_type": _artifact_mime(fn), "b64": b64})
            except Exception:  # noqa: BLE001 -- artifact collection is best-effort
                pass
        finally:
            try:
                await sb.terminate.aio()
            except Exception:  # noqa: BLE001 -- it ends at its own timeout anyway
                pass
        res = _result(self.name, exit_code({"exit_code": code}), out, err, started)
        if artifacts:
            res["artifacts"] = artifacts
        return res


class E2B:
    name = "e2b"
    networks = frozenset({"deny-all", "github", "public_only"})

    def configured(self) -> bool:
        return bool(_env("E2B_API_KEY"))

    @staticmethod
    def _frame(obj: dict) -> bytes:
        raw = json.dumps(obj).encode()
        return b"\x00" + struct.pack(">I", len(raw)) + raw

    @staticmethod
    def _frames(blob: bytes):
        i = 0
        while i + 5 <= len(blob):
            size = struct.unpack(">I", blob[i + 1:i + 5])[0]
            chunk = blob[i + 5:i + 5 + size]
            i += 5 + size
            if blob[i - size - 5] & 0x02:               # end-of-stream trailer, not an event
                continue
            try:
                yield json.loads(chunk)
            except ValueError:
                continue

    async def exec_script(self, language, script, stdin, timeout_s, network) -> dict:
        key = _env("E2B_API_KEY")
        api = (_env("E2B_API_URL") or "https://api.e2b.app").rstrip("/")
        domain = _env("E2B_DOMAIN") or "e2b.app"
        interpreter, ext = LANGUAGE[language]
        started = time.monotonic()
        create: dict[str, Any] = {"templateID": _env("E2B_TEMPLATE") or "base", "timeout": timeout_s + 60,
                                  "allowInternetAccess": network != "deny-all"}
        if network == "github":
            create["network"] = {"allowOut": list(GITHUB_HOSTS), "denyOut": ["0.0.0.0/0"]}
        elif network == "public_only":
            create["network"] = {"denyOut": ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
                                             "127.0.0.0/8"]}
        timeout = httpx.Timeout(connect=15.0, read=float(timeout_s) + 15, write=30.0, pool=15.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            made = await client.post(f"{api}/sandboxes", headers={"X-API-Key": key}, json=create)
            if made.status_code >= 400:
                raise SandboxError(502, f"the sandbox could not be created ({made.status_code}): {made.text[:200]}")
            info = made.json() or {}
            sid = info.get("sandboxID")
            if not sid:
                raise SandboxError(502, "the sandbox answered without an id")
            try:
                envd = (_env("E2B_ENVD_URL") or f"https://49983-{sid}.{info.get('domain') or domain}").rstrip("/")
                headers = {"Content-Type": "application/connect+json", "Connect-Protocol-Version": "1",
                           "X-Access-Token": info.get("envdAccessToken") or ""}
                request = {"process": {"cmd": "/bin/bash", "args": [
                    "-c", shell_command(script, interpreter, f"/tmp/htn_step.{ext}",
                                        json.dumps(stdin if stdin is not None else {}))]}}
                ran = await client.post(f"{envd}/process.Process/Start", headers=headers, content=self._frame(request))
                if ran.status_code >= 400:
                    raise SandboxError(502, f"the sandbox could not run the script ({ran.status_code}): {ran.text[:200]}")
                out, err, code = [], [], None
                for frame in self._frames(ran.content):
                    event = frame.get("event") or {}
                    data = event.get("data") or {}
                    if "stdout" in data:
                        out.append(base64.b64decode(data["stdout"]).decode("utf-8", "replace"))
                    if "stderr" in data:
                        err.append(base64.b64decode(data["stderr"]).decode("utf-8", "replace"))
                    if "end" in event:
                        code = (event["end"] or {}).get("exitCode", 0)
                return _result(self.name, exit_code({"exit_code": code}), "".join(out), "".join(err), started)
            finally:
                try:
                    await client.delete(f"{api}/sandboxes/{sid}", headers={"X-API-Key": key})
                except Exception:  # noqa: BLE001
                    pass


class Daytona:
    name = "daytona"
    networks = frozenset({"deny-all", "public_only"})    # its allowlist is CIDR-only, so a hostname list is not enforceable

    def configured(self) -> bool:
        return bool(_env("DAYTONA_API_KEY") and _env("DAYTONA_API_URL"))

    async def exec_script(self, language, script, stdin, timeout_s, network) -> dict:
        key = _env("DAYTONA_API_KEY")
        api = _env("DAYTONA_API_URL").rstrip("/")
        interpreter, ext = LANGUAGE[language]
        started = time.monotonic()
        headers = {"Authorization": f"Bearer {key}"}
        create: dict[str, Any] = {"networkBlockAll": network == "deny-all", "autoStopInterval": 5}
        timeout = httpx.Timeout(connect=15.0, read=float(timeout_s) + 15, write=30.0, pool=15.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            made = await client.post(f"{api}/sandbox", headers=headers, json=create)
            if made.status_code >= 400:
                raise SandboxError(502, f"the sandbox could not be created ({made.status_code}): {made.text[:200]}")
            info = made.json() or {}
            sid = info.get("id")
            if not sid:
                raise SandboxError(502, "the sandbox answered without an id")
            try:
                for _ in range(30):                       # wait for it to start
                    if (info.get("state") or "started") == "started":
                        break
                    await asyncio.sleep(1)
                    polled = await client.get(f"{api}/sandbox/{sid}", headers=headers)
                    info = polled.json() if polled.status_code < 400 else info
                command = shell_command(script, interpreter, f"/tmp/htn_step.{ext}",
                                        json.dumps(stdin if stdin is not None else {}))
                ran = await client.post(f"{api}/toolbox/{sid}/toolbox/process/execute", headers=headers,
                                        json={"command": f"bash -c {shlex.quote(command)}", "timeout": timeout_s})
                if ran.status_code >= 400:
                    raise SandboxError(502, f"the sandbox could not run the script ({ran.status_code}): {ran.text[:200]}")
                body = ran.json() or {}
                # Daytona returns one combined stream in `result`; it is stdout (stderr is not split out).
                return _result(self.name, exit_code({"exit_code": body.get("exitCode")}), body.get("result"), "", started)
            finally:
                try:
                    await client.delete(f"{api}/sandbox/{sid}", headers=headers)
                except Exception:  # noqa: BLE001
                    pass


ADAPTERS: dict[str, Any] = {"agent37": Agent37(), "modal": Modal(), "e2b": E2B(), "daytona": Daytona()}


# --------------------------------------------------------------------------------------------- selection
def configured_providers() -> list[str]:
    return [n for n in PROVIDERS if ADAPTERS[n].configured()]


def select(requested: Optional[str], network: str) -> Any:
    """The adapter to use. `requested` is the per-request provider, else SANDBOX_PROVIDER, else the first configured
    one that can enforce `network`. -> adapter, or SandboxError (503 nothing configured, 422 cannot enforce)."""
    named = requested or _env("SANDBOX_PROVIDER").lower() or None
    if named:
        if named not in ADAPTERS:
            raise SandboxError(400, f"provider `{named}` is not one of {', '.join(PROVIDERS)}")
        adapter = ADAPTERS[named]
        if adapter.configured():
            if network not in adapter.networks:
                if requested:
                    raise SandboxError(422, {"code": "NETWORK_POLICY_UNSUPPORTED",
                                             "message": f"{named} cannot enforce network `{network}`"})
            else:
                return adapter
        elif requested:
            raise SandboxError(503, f"provider `{named}` is not configured")
        # SANDBOX_PROVIDER names a provider that is unconfigured or cannot enforce this policy: fall back below.
    ready = [ADAPTERS[n] for n in configured_providers()]
    if not ready:
        raise SandboxError(503, "no sandbox is configured (set AGENT37_API_KEY, MODAL_TOKEN_ID + MODAL_TOKEN_SECRET, "
                                "E2B_API_KEY, or DAYTONA_API_KEY + DAYTONA_API_URL)")
    for adapter in ready:
        if network in adapter.networks:
            return adapter
    raise SandboxError(422, {"code": "NETWORK_POLICY_UNSUPPORTED",
                             "message": f"no configured sandbox can enforce network `{network}`"})


def check_egress(network: str, data_class: str) -> None:
    """The IFC / ZDR invariant: strictly zero-retention data never goes near the public internet."""
    if network not in NETWORKS:
        raise SandboxError(400, f"network is one of {', '.join(NETWORKS)}")
    if data_class == "strict_zdr" and network == "public_only":
        raise SandboxError(403, {"code": "ZDR_EGRESS_FORBIDDEN",
                                 "message": "strict_zdr data may not run with public internet egress; "
                                            "use network `deny-all` (or `github` for a repo fetch)"})


def select_candidates(requested: Optional[str], network: str, *, prefer_modal: bool = False) -> list[Any]:
    """Ordered list of configured adapters that can enforce `network`.

    When `requested` is explicitly specified, returns only that single adapter (no silent fallback).
    Otherwise returns all policy-compatible configured adapters in priority order so `run()` can
    fail over cleanly on infrastructure/timeout errors without ever weakening network isolation.
    """
    if requested:
        return [select(requested, network)]
    ordered: list[Any] = []
    seen: set[str] = set()

    def _add(name: str) -> None:
        if name in seen or name not in ADAPTERS:
            return
        ad = ADAPTERS[name]
        if ad.configured() and network in ad.networks:
            ordered.append(ad)
            seen.add(name)

    if prefer_modal:
        _add("modal")
    env_pref = _env("SANDBOX_PROVIDER").lower()
    if env_pref:
        _add(env_pref)
    for n in PROVIDERS:
        _add(n)

    if ordered:
        return ordered
    # Delegate to select() to produce the exact canonical 503 / 422 SandboxError.
    return [select(None, network)]


def _is_retryable_infra_error(exc: Exception) -> bool:
    if isinstance(exc, SandboxError):
        return exc.status >= 500 or exc.status == 429
    return True


async def run(*, language: str, script: str, stdin: Any, timeout_s: int, network: str = "deny-all",
              provider: Optional[str] = None, data_class: str = "standard",
              repo_spec: Optional[str] = None) -> dict:
    if language not in LANGUAGE:
        raise SandboxError(400, f"language `{language}` is not one of {', '.join(sorted(LANGUAGE))}")
    check_egress(network, data_class)
    # Prefer Modal for LaTeX ONLY when Agent37 doesn't have a dedicated LaTeX template configured,
    # or when a multi-file repo_spec needs Modal's image builder.
    prefer_modal = (
        provider is None
        and ((_needs_latex(script) and not _env("AGENT37_LATEX_TEMPLATE")) or bool(repo_spec))
    )
    candidates = select_candidates(provider, network, prefer_modal=prefer_modal)
    attempted: list[dict[str, str]] = []
    last_exc: Optional[Exception] = None
    for adapter in candidates:
        try:
            out = await adapter.exec_script(language, script, stdin, timeout_s, network)
            out["language"] = language
            if repo_spec:
                out["repo_spec"] = repo_spec
            if attempted:
                out["fallback_from"] = [a["provider"] for a in attempted]
            return out
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if not _is_retryable_infra_error(exc) or len(candidates) == 1:
                if isinstance(exc, SandboxError):
                    raise
                raise SandboxError(502, f"sandbox `{adapter.name}` failed ({type(exc).__name__}): {str(exc)[:300]}") from exc
            attempted.append({"provider": adapter.name, "error": f"{type(exc).__name__}: {str(exc)[:180]}"})
            logger.warning("sandbox `%s` failed (%s); falling back to next provider", adapter.name, attempted[-1]["error"])
    if isinstance(last_exc, SandboxError):
        raise last_exc
    raise SandboxError(502, f"all configured sandboxes failed: {attempted}") from last_exc
