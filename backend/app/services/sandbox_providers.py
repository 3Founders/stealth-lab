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

import ast
import asyncio
import base64
import hashlib
import json
import logging
import os
import shlex
import shutil
import struct
import sys
import tarfile
import tempfile
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any, Optional

import httpx

logger = logging.getLogger(__name__)

PROVIDERS = ("agent37", "fly_sprites", "modal", "e2b", "daytona")      # also the fallback order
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


_TEMPLATE_DIRECTIVE_ENVS: dict[str, str] = {
    "kell-latex": "AGENT37_LATEX_TEMPLATE",
    "kell-sec": "AGENT37_SEC_TEMPLATE",
    "kell-formal-data": "AGENT37_FORMAL_DATA_TEMPLATE",
    "kell-rattle": "AGENT37_RATTLE_TEMPLATE",
    "kell-db": "AGENT37_DB_TEMPLATE",
    "kell-harness": "AGENT37_HARNESS_TEMPLATE",
}


def _explicit_template_hint(script: str) -> str:
    """Optional `# kell-template: <name>` directive inside a script to pin a specialized Agent37 image."""
    for line in str(script or "").splitlines()[:20]:
        s = line.strip().lower()
        if "kell-template:" in s:
            _, _, rest = s.partition("kell-template:")
            name = rest.strip().split()[0] if rest.strip() else ""
            if name in _TEMPLATE_DIRECTIVE_ENVS:
                return _env(_TEMPLATE_DIRECTIVE_ENVS[name])
    return ""


def _needs_sec(script: str) -> bool:
    low = str(script or "").lower()
    return any(tok in low for tok in (
        "mcpsec", "mcp-security-scanner", "mcpwn", "mcp-safeguard", "agent-scan",
        "semgrep", "schemathesis", "nuclei", "inspect_ai", "inspect eval",
        "agentdojo", "garak", "pyrit", "inotifywait", "prompt-injection", "prompt-guard",
    ))


def _needs_db(script: str) -> bool:
    low = str(script or "").lower()
    return any(tok in low for tok in ("squawk", "pgroll", "pg_locks", "atlas migrate", "pg_ctlcluster"))


def _needs_formal_data(script: str) -> bool:
    low = str(script or "").lower()
    return any(tok in low for tok in (
        "import z3", "from z3 ", "crosshair", "hypothesis-crosshair", "ortools",
        "docling", "cleanlab", "datatrove", "sloptotal", "infracost", "ast-grep",
        "presidio_analyzer", "import duckdb", "from grim",
    ))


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
    explicit = _explicit_template_hint(script)
    if explicit:
        return explicit
    if _needs_latex(script):
        t = _env("AGENT37_LATEX_TEMPLATE")
        if t:
            return t
    if _needs_sec(script):
        t = _env("AGENT37_SEC_TEMPLATE")
        if t:
            return t
    if _needs_db(script):
        t = _env("AGENT37_DB_TEMPLATE")
        if t:
            return t
    if _needs_formal_data(script):
        t = _env("AGENT37_FORMAL_DATA_TEMPLATE")
        if t:
            return t
    if _needs_harness(script):
        t = _env("AGENT37_HARNESS_TEMPLATE")
        if t:
            return t
    return _env("AGENT37_TEMPLATE") or "agent37-base"


def _artifact_ls_py(out_dir: str = "/out") -> str:
    dirs = [out_dir] if out_dir == "/out" else [out_dir, "/out"]
    return (
        "import os, base64, json; out=[]; seen=set()\n"
        f"for d in {dirs!r}:\n"
        " root=os.path.realpath(d)\n"
        " if not os.path.isdir(root): continue\n"
        " for fn in sorted(os.listdir(root))[:12]:\n"
        "  if fn in seen: continue\n"
        "  p=os.path.join(root, fn)\n"
        "  rp=os.path.realpath(p)\n"
        "  if not os.path.islink(p) and rp.startswith(root + os.sep) and os.path.isfile(rp) and os.path.getsize(rp)<=8*1024*1024:\n"
        "   seen.add(fn)\n"
        "   out.append({'filename':fn,'b64':base64.b64encode(open(rp,'rb').read()).decode()})\n"
        "print(json.dumps(out))"
    )


def _artifact_ls_cmd(out_dir: str = "/out") -> str:
    return f"python3 -c {shlex.quote(_artifact_ls_py(out_dir))}"


_ARTIFACT_LS_PY = _artifact_ls_py("/out")
_ARTIFACT_LS_CMD = _artifact_ls_cmd("/out")


# --------------------------------------------------------------------------------------------- warm pool (Slice 21)
WARM_IDLE_SECONDS = max(300, int(os.environ.get("KELL_SANDBOX_WARM_IDLE_S") or "300"))
WARM_LEASE_TTL_S = max(300, int(os.environ.get("KELL_SANDBOX_LEASE_TTL_S") or "900"))
MAX_CONCURRENT_PER_VM = max(1, min(int(os.environ.get("KELL_SANDBOX_MAX_CONCURRENT_PER_VM") or "2"), 4))
MIN_WARM_FREE_DISK_MB = max(128, int(os.environ.get("KELL_SANDBOX_MIN_FREE_DISK_MB") or "512"))
MAX_WARM_MEM_PSI_AVG10 = float(os.environ.get("KELL_SANDBOX_MAX_MEM_PSI_AVG10") or "40.0")
MAX_WORK_SNAPSHOT_BYTES = max(1 * 1024 * 1024, int(os.environ.get("KELL_WORK_SNAPSHOT_MAX_BYTES") or str(32 * 1024 * 1024)))
WORK_SNAPSHOT_TTL_S = max(300, int(os.environ.get("KELL_WORK_SNAPSHOT_TTL_S") or str(WARM_LEASE_TTL_S)))
WORKSPACE_ROOT = "/home/node/work"


def _resources_for_template(template: str) -> dict[str, int]:
    """Right-size VM resources: plain `agent37-base` Python scripts only need 1 vCPU / 2 GB / 4 GB;
    heavy harness / LaTeX / security / DB images keep 2 vCPU / 4 GB / 8 GB."""
    base_tpl = (_env("AGENT37_TEMPLATE") or "agent37-base").strip().lower()
    if (template or "").strip().lower() == base_tpl:
        return {"cpu": 1, "memory": 2, "disk": 4}
    return {"cpu": 2, "memory": 4, "disk": 8}


def _symlink_work_aliases_cmd(work_dir: str) -> str:
    """Ensure `/work` and `/workspace` resolve to the run's persistent `work_dir` (`/home/node/work`)."""
    q = shlex.quote(work_dir)
    return (
        f"mkdir -p {q} {q}/artifacts {q}/prev_out && "
        f"for _alias in /work /workspace; do "
        f"if [ \"$_alias\" != {q} ]; then "
        f"if [ -L \"$_alias\" ]; then ln -sfn {q} \"$_alias\"; "
        f"elif [ ! -e \"$_alias\" ]; then ln -s {q} \"$_alias\" 2>/dev/null || true; "
        f"elif [ -d \"$_alias\" ] && [ -z \"$(ls -A \"$_alias\" 2>/dev/null)\" ]; then rmdir \"$_alias\" 2>/dev/null && ln -s {q} \"$_alias\" 2>/dev/null || true; "
        f"fi; fi; done"
    )


class RunWorkspaceStore:
    """Bounded run-scoped persistent workspace snapshot store keyed by `(run_id, zone)`.

    Backs ephemeral sandboxes (Modal / E2B / Daytona) and recycled Agent37 VMs so files written
    to `/work` (e.g. `/work/repo_full`, `/work/artifacts/`) survive across steps within a run,
    stay strictly isolated between concurrent runs, and are reaped on `teardown_run(run_id)` or TTL.
    """

    def __init__(self, base_dir: Optional[Path] = None) -> None:
        self._base_dir = base_dir

    def _root(self) -> Path:
        if self._base_dir is not None:
            root = self._base_dir
        else:
            env_dir = _env("KELL_SANDBOX_WORK_SNAPSHOT_DIR")
            root = Path(env_dir) if env_dir else (Path(tempfile.gettempdir()) / "kell_run_workspaces")
        root.mkdir(parents=True, exist_ok=True)
        return root

    @staticmethod
    def _safe_id(raw: str) -> str:
        cleaned = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in str(raw or "").strip())
        return cleaned[:96] or "unknown"

    def _snap_path(self, run_id: str, zone: str) -> Path:
        return self._root() / self._safe_id(run_id) / f"{self._safe_id(zone)}.tar.gz"

    def reap_expired(self) -> int:
        reaped = 0
        now = time.time()
        root = self._root()
        for run_dir in list(root.iterdir()):
            if not run_dir.is_dir():
                continue
            try:
                mtime = max((p.stat().st_mtime for p in run_dir.rglob("*") if p.is_file()), default=run_dir.stat().st_mtime)
                if (now - mtime) > WORK_SNAPSHOT_TTL_S:
                    shutil.rmtree(run_dir, ignore_errors=True)
                    reaped += 1
            except OSError:
                continue
        return reaped

    def save(self, run_id: str, network: str, tar_gz_bytes: bytes) -> bool:
        if not run_id or not tar_gz_bytes:
            return False
        if len(tar_gz_bytes) > MAX_WORK_SNAPSHOT_BYTES:
            logger.warning(
                "RunWorkspaceStore: snapshot for run=%s zone=%s (%d bytes) exceeded KELL_WORK_SNAPSHOT_MAX_BYTES (%d); skipping persist",
                run_id,
                _zone_for_network(network),
                len(tar_gz_bytes),
                MAX_WORK_SNAPSHOT_BYTES,
            )
            return False
        self.reap_expired()
        zone = _zone_for_network(network)
        path = self._snap_path(run_id, zone)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(tar_gz_bytes)
        tmp.replace(path)
        return True

    def load(self, run_id: str, network: str) -> Optional[bytes]:
        if not run_id:
            return None
        zone = _zone_for_network(network)
        path = self._snap_path(run_id, zone)
        if not path.is_file():
            return None
        try:
            if (time.time() - path.stat().st_mtime) > WORK_SNAPSHOT_TTL_S:
                path.unlink(missing_ok=True)
                return None
            data = path.read_bytes()
            return data if 0 < len(data) <= MAX_WORK_SNAPSHOT_BYTES else None
        except OSError:
            return None

    def delete(self, run_id: str) -> bool:
        if not run_id:
            return False
        run_dir = self._root() / self._safe_id(run_id)
        if run_dir.exists():
            shutil.rmtree(run_dir, ignore_errors=True)
            return True
        return False


WORK_SNAPSHOTS = RunWorkspaceStore()

_SNAPSHOT_PACK_PY = (
    "import base64, io, os, sys, tarfile\n"
    "root = os.path.realpath(os.environ.get('KELL_WORKSPACE_ROOT', '/home/node/work'))\n"
    "max_b = int(os.environ.get('KELL_WORK_SNAPSHOT_MAX_BYTES', str(32*1024*1024)))\n"
    "skip = {'.git', '.kell', 'node_modules', '__pycache__', '.venv', 'venv', 'target', '.pytest_cache', '.mypy_cache', '.cache', 'dist', 'build'}\n"
    "buf = io.BytesIO()\n"
    "total = 0\n"
    "skipped_cap = 0\n"
    "if os.path.isdir(root):\n"
    " with tarfile.open(fileobj=buf, mode='w:gz', compresslevel=1) as tf:\n"
    "  for dp, dns, fns in os.walk(root):\n"
    "   dns[:] = sorted(d for d in dns if d not in skip)\n"
    "   for fn in sorted(fns):\n"
    "    fp = os.path.join(dp, fn)\n"
    "    if os.path.islink(fp) or not os.path.isfile(fp): continue\n"
    "    sz = os.path.getsize(fp)\n"
    "    if sz > 8*1024*1024 or total + sz > max_b:\n"
    "     skipped_cap += 1\n"
    "     continue\n"
    "    rel = os.path.relpath(fp, root)\n"
    "    tf.add(fp, arcname=rel, recursive=False)\n"
    "    total += sz\n"
    "raw = buf.getvalue()\n"
    "if skipped_cap:\n"
    " sys.stderr.write(f'[kell-workspace] snapshot skipped {skipped_cap} file(s) due to {max_b}-byte cap\\n')\n"
    "if len(raw) > max_b:\n"
    " sys.stderr.write(f'[kell-workspace] compressed snapshot ({len(raw)} bytes) exceeded {max_b}-byte cap; not persisted\\n')\n"
    "elif total > 0:\n"
    " print(base64.b64encode(raw).decode('ascii'))\n"
)
_SANDBOX_MEM_ENV = "NODE_OPTIONS=--max-old-space-size=1024 PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1"
_SANDBOX_ULIMIT_PREFIX = "(ulimit -c 0 2>/dev/null || true); (ulimit -u 256 2>/dev/null || true)"
_WARM_HEALTH_PROBE_CMD = (
    "python3 -c 'import json,shutil; "
    "f=shutil.disk_usage(\"/tmp\").free//(1024*1024); p=0.0\n"
    "try:\n"
    " for l in open(\"/proc/pressure/memory\"):\n"
    "  if l.startswith(\"some\"): p=float(l.split(\"avg10=\")[1].split()[0])\n"
    "except Exception: pass\n"
    "print(json.dumps({\"free_mb\":f,\"psi_avg10\":p}))'"
)


def _zone_for_network(network: str) -> str:
    return "deny_all" if network == "deny-all" else "public_only"


def _step_slug(step_coord: Optional[str]) -> str:
    raw = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in str(step_coord or ""))
    raw = raw.strip("_")[:32]
    return f"{raw}_{uuid.uuid4().hex[:8]}" if raw else uuid.uuid4().hex[:12]


class WarmSandboxPool:
    """Run-scoped warm Agent37 lease pool keyed by `(run_id, zone, template)` (Slice 21 §3 B.2).

    * Lazy creation: first step in a `(run_id, zone, template)` provisions ONE Agent37 instance.
    * Concurrent branches share the same lock so two parallel steps never double-provision.
    * IFC invariant: `deny_all` and `public_only` are strictly separate keys and never share a VM.
    * Teardown: `teardown_run(run_id)` deletes every instance leased for that run; idle leases
      past `WARM_LEASE_TTL_S` are reaped opportunistically.
    """

    def __init__(self) -> None:
        self._leases: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._locks: dict[tuple[str, str, str], asyncio.Lock] = {}
        self._exec_sems: dict[str, asyncio.Semaphore] = {}
        self._pool: Any = None

    def exec_slot(self, instance_id: str) -> asyncio.Semaphore:
        """Per-VM concurrency admission semaphore to prevent >4 GB RAM OOM spikes under parallel waves."""
        sem = self._exec_sems.get(instance_id)
        if sem is None:
            sem = asyncio.Semaphore(MAX_CONCURRENT_PER_VM)
            self._exec_sems[instance_id] = sem
        return sem

    def attach_pool(self, pool: Any) -> None:
        """Attach Postgres pool for durable `sandbox_leases` persistence across restarts (Slice 24A)."""
        self._pool = pool

    async def _db_get_lease(self, run_id: str, zone: str, template: str) -> Optional[str]:
        if self._pool is None:
            return None
        try:
            row = await self._pool.fetchrow(
                """SELECT instance_id FROM sandbox_leases
                   WHERE run_id = $1 AND zone = $2 AND template = $3 AND expires_at > now()""",
                run_id, zone, template,
            )
            if row:
                await self._pool.execute(
                    """UPDATE sandbox_leases
                       SET last_used_at = now(), expires_at = now() + ($4::int * interval '1 second')
                       WHERE run_id = $1 AND zone = $2 AND template = $3""",
                    run_id, zone, template, int(WARM_LEASE_TTL_S),
                )
                return str(row["instance_id"])
        except Exception:  # noqa: BLE001
            pass
        return None

    async def _db_upsert_lease(self, run_id: str, zone: str, template: str, instance_id: str) -> None:
        if self._pool is None:
            return
        try:
            await self._pool.execute(
                """INSERT INTO sandbox_leases (run_id, zone, template, instance_id, provider, created_at, last_used_at, expires_at)
                   VALUES ($1, $2, $3, $4, 'agent37', now(), now(), now() + ($5::int * interval '1 second'))
                   ON CONFLICT (run_id, zone, template) DO UPDATE
                   SET instance_id = EXCLUDED.instance_id,
                       last_used_at = now(),
                       expires_at = EXCLUDED.expires_at""",
                run_id, zone, template, instance_id, int(WARM_LEASE_TTL_S),
            )
        except Exception:  # noqa: BLE001
            pass

    async def _db_delete_lease(self, run_id: str, zone: str, template: str) -> None:
        if self._pool is None:
            return
        try:
            await self._pool.execute(
                "DELETE FROM sandbox_leases WHERE run_id = $1 AND zone = $2 AND template = $3",
                run_id, zone, template,
            )
        except Exception:  # noqa: BLE001
            pass

    async def _db_pop_run_leases(self, run_id: str) -> list[str]:
        if self._pool is None:
            return []
        try:
            rows = await self._pool.fetch(
                "DELETE FROM sandbox_leases WHERE run_id = $1 RETURNING instance_id",
                run_id,
            )
            return [str(r["instance_id"]) for r in rows if r.get("instance_id")]
        except Exception:  # noqa: BLE001
            return []

    async def _db_pop_expired(self) -> list[str]:
        if self._pool is None:
            return []
        try:
            rows = await self._pool.fetch(
                "DELETE FROM sandbox_leases WHERE expires_at <= now() RETURNING instance_id",
            )
            return [str(r["instance_id"]) for r in rows if r.get("instance_id")]
        except Exception:  # noqa: BLE001
            return []

    def _lock_for(self, key: tuple[str, str, str]) -> asyncio.Lock:
        lk = self._locks.get(key)
        if lk is None:
            lk = asyncio.Lock()
            self._locks[key] = lk
        return lk

    async def acquire(
        self,
        *,
        run_id: str,
        network: str,
        template: str,
        client: httpx.AsyncClient,
        api: str,
        key: str,
    ) -> tuple[str, bool]:
        """Return `(instance_id, reused)` for `(run_id, zone, template)`."""
        await self.reap_expired(client=client, api=api, key=key)
        zone = _zone_for_network(network)
        k = (run_id, zone, template)
        async with self._lock_for(k):
            now = time.monotonic()
            existing = self._leases.get(k)
            if existing and (now - existing["last_used"]) < WARM_LEASE_TTL_S:
                existing["last_used"] = now
                await self._db_upsert_lease(run_id, zone, template, str(existing["instance_id"]))
                return str(existing["instance_id"]), True
            if not existing:
                db_iid = await self._db_get_lease(run_id, zone, template)
                if db_iid:
                    self._leases[k] = {
                        "instance_id": db_iid,
                        "run_id": run_id,
                        "zone": zone,
                        "template": template,
                        "created_at": now,
                        "last_used": now,
                        "checked_out_tree_hash": None,
                    }
                    return db_iid, True
            if existing:
                # Expired locally: best-effort delete before recreating.
                try:
                    await client.delete(f"{api}/v1/instances/{existing['instance_id']}", headers={"Authorization": f"Bearer {key}"})
                except Exception:  # noqa: BLE001
                    pass
                self._leases.pop(k, None)
                await self._db_delete_lease(run_id, zone, template)

            short_run = run_id.removeprefix("run-")[:8]
            create = {
                "name": f"kell-run-{short_run}",
                "metadata": {"run_id": run_id, "zone": zone, "template": template},
                "template": template,
                "type": _env("AGENT37_INSTANCE_TYPE") or "default",
                "resources": _resources_for_template(template),
                "auto_sleep": True,
                "idle_timeout_seconds": WARM_IDLE_SECONDS,
                "auto_delete_seconds": max(900, WARM_LEASE_TTL_S),
                "network": _agent37_network_spec(network),
            }
            made = await client.post(f"{api}/v1/instances", headers={"Authorization": f"Bearer {key}"}, json=create)
            if made.status_code >= 400:
                raise SandboxError(502, f"the sandbox could not be created ({made.status_code}): {made.text[:200]}")
            iid = (made.json() or {}).get("id")
            if not iid:
                raise SandboxError(502, "the sandbox answered without an id")
            self._leases[k] = {
                "instance_id": str(iid),
                "run_id": run_id,
                "zone": zone,
                "template": template,
                "created_at": now,
                "last_used": now,
                "checked_out_tree_hash": None,
            }
            await self._db_upsert_lease(run_id, zone, template, str(iid))
            return str(iid), False

    def active_template(self, *, run_id: str, network: str) -> Optional[str]:
        """Return the template of an active warm lease for `(run_id, zone)`, if any."""
        zone = _zone_for_network(network)
        for (rid, z, tpl), _entry in self._leases.items():
            if rid == run_id and z == zone:
                return tpl
        return None

    def get_tree_hash(self, *, run_id: str, network: str, template: Optional[str] = None) -> Optional[str]:
        zone = _zone_for_network(network)
        for (rid, z, tpl), entry in self._leases.items():
            if rid == run_id and z == zone and (template is None or tpl == template):
                return entry.get("checked_out_tree_hash")
        return None

    def set_tree_hash(
        self,
        *,
        run_id: str,
        network: str,
        tree_hash: Optional[str],
        template: Optional[str] = None,
    ) -> None:
        zone = _zone_for_network(network)
        for (rid, z, tpl), entry in self._leases.items():
            if rid == run_id and z == zone and (template is None or tpl == template):
                entry["checked_out_tree_hash"] = tree_hash

    def invalidate_tree_hash(self, run_id: str, network: Optional[str] = None) -> int:
        zone = _zone_for_network(network) if network else None
        count = 0
        for (rid, z, _tpl), entry in self._leases.items():
            if rid == run_id and (zone is None or z == zone):
                entry["checked_out_tree_hash"] = None
                count += 1
        return count

    def evict(self, *, run_id: str, network: str, template: str, instance_id: str) -> None:
        zone = _zone_for_network(network)
        k = (run_id, zone, template)
        cur = self._leases.get(k)
        if cur and cur.get("instance_id") == instance_id:
            self._leases.pop(k, None)

    async def reap_expired(self, *, client: httpx.AsyncClient, api: str, key: str) -> int:
        now = time.monotonic()
        stale = [k for k, v in list(self._leases.items()) if (now - v["last_used"]) >= WARM_LEASE_TTL_S]
        reaped = 0
        for k in stale:
            entry = self._leases.pop(k, None)
            self._locks.pop(k, None)
            if entry:
                reaped += 1
                try:
                    await client.delete(f"{api}/v1/instances/{entry['instance_id']}", headers={"Authorization": f"Bearer {key}"})
                except Exception:  # noqa: BLE001
                    pass
        for iid in await self._db_pop_expired():
            reaped += 1
            try:
                await client.delete(f"{api}/v1/instances/{iid}", headers={"Authorization": f"Bearer {key}"})
            except Exception:  # noqa: BLE001
                pass
        return reaped

    async def teardown_run(self, run_id: str) -> dict[str, Any]:
        keys = [k for k in list(self._leases.keys()) if k[0] == run_id]
        key = _env("AGENT37_API_KEY", "AGENT37_KEY")
        api = (_env("AGENT37_API_URL") or "https://api.agent37.com").rstrip("/")
        deleted_ids: list[str] = []
        db_iids = await self._db_pop_run_leases(run_id)
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
            for k in keys:
                entry = self._leases.pop(k, None)
                self._locks.pop(k, None)
                if not entry:
                    continue
                iid = str(entry["instance_id"])
                if iid not in deleted_ids:
                    deleted_ids.append(iid)
                if key:
                    try:
                        await client.delete(f"{api}/v1/instances/{iid}", headers={"Authorization": f"Bearer {key}"})
                    except Exception:  # noqa: BLE001
                        pass
            for iid in db_iids:
                if iid not in deleted_ids:
                    deleted_ids.append(iid)
                    if key:
                        try:
                            await client.delete(f"{api}/v1/instances/{iid}", headers={"Authorization": f"Bearer {key}"})
                        except Exception:  # noqa: BLE001
                            pass
            # If kell-mcp restarted mid-run, local `_leases` won't know about the instance;
            # fall back to scanning Agent37 by metadata/name so orphaned instances never leak.
            if not deleted_ids and key:
                short_run = run_id.removeprefix("run-")[:8]
                try:
                    listed = await client.get(f"{api}/v1/instances", headers={"Authorization": f"Bearer {key}"})
                    if listed.status_code == 200:
                        raw = listed.json()
                        items = raw if isinstance(raw, list) else (raw.get("instances") or raw.get("data") or [])
                        for it in items:
                            if not isinstance(it, dict) or not it.get("id"):
                                continue
                            meta = it.get("metadata") if isinstance(it.get("metadata"), dict) else {}
                            if meta.get("run_id") == run_id or it.get("name") == f"kell-run-{short_run}":
                                iid = str(it["id"])
                                try:
                                    await client.delete(f"{api}/v1/instances/{iid}", headers={"Authorization": f"Bearer {key}"})
                                    deleted_ids.append(iid)
                                except Exception:  # noqa: BLE001
                                    pass
                except Exception:  # noqa: BLE001
                    pass
        return {"run_id": run_id, "deleted": len(deleted_ids), "instances": deleted_ids}

    def active_count(self, run_id: Optional[str] = None) -> int:
        if run_id is None:
            return len(self._leases)
        return sum(1 for k in self._leases if k[0] == run_id)


WARM_POOL = WarmSandboxPool()
_FLY_RUN_SPRITES: dict[str, set[str]] = {}


async def _teardown_fly_sprites(run_id: str) -> int:
    """Slice 33 P0-4: Delete any FlySprites microVMs tracked for `run_id`."""
    names = _FLY_RUN_SPRITES.pop(run_id, None)
    if not names:
        return 0
    token = _env("FLY_SPRITES_TOKEN", "SPRITES_API_TOKEN")
    if not token:
        return 0
    api = (_env("FLY_SPRITES_API_URL") or "https://api.sprites.dev").rstrip("/")
    headers = {"Authorization": f"Bearer {token}"}
    deleted = 0
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            for name in names:
                try:
                    r = await client.delete(f"{api}/v1/sprites/{name}", headers=headers)
                    if r.status_code < 400 or r.status_code == 404:
                        deleted += 1
                except Exception:  # noqa: BLE001
                    pass
    except Exception:  # noqa: BLE001
        pass
    return deleted


async def teardown_run(run_id: str) -> dict[str, Any]:
    """Delete all warm sandbox leases, FlySprites, and persisted workspace snapshots owned by `run_id`."""
    res = await WARM_POOL.teardown_run(run_id)
    res["fly_sprites_deleted"] = await _teardown_fly_sprites(run_id)
    res["workspace_snapshot_deleted"] = WORK_SNAPSHOTS.delete(run_id)
    return res


async def reconcile_orphan_sandboxes(pool: Any = None) -> dict[str, Any]:
    """Reconcile Agent37 `kell-run-*` instances against active runs; reap orphans and sleeping/suspended VMs.

    Designed to run every 5 minutes inside `kell-mcp` so deploys, crashes, or `SUSPENDED`
    human-in-the-loop gates never leave leaked VMs behind.
    """
    key = _env("AGENT37_API_KEY", "AGENT37_KEY")
    if not key:
        return {"skipped": "no_agent37_key", "deleted": 0, "kept": 0}
    api = (_env("AGENT37_API_URL", "AGENT37_API_BASE") or "https://api.agent37.com").rstrip("/")

    # Non-blocking Postgres advisory lock so multi-replica kell-mcp never runs duplicate Agent37 reconciles.
    _lock_conn = None
    _LOCK_ID = 714002
    if pool is not None and hasattr(pool, "acquire"):
        try:
            _lock_conn = await pool.acquire()
            got = await _lock_conn.fetchval("SELECT pg_try_advisory_lock($1)", _LOCK_ID)
            if not got:
                await pool.release(_lock_conn)
                return {"skipped": "lock_held_by_peer", "deleted": 0, "kept": 0}
        except Exception:  # noqa: BLE001
            if _lock_conn is not None:
                try:
                    await pool.release(_lock_conn)
                except Exception:  # noqa: BLE001
                    pass
                _lock_conn = None

    try:
        return await _reconcile_orphan_sandboxes_locked(pool, api, key)
    finally:
        if _lock_conn is not None:
            try:
                await _lock_conn.fetchval("SELECT pg_advisory_unlock($1)", _LOCK_ID)
            except Exception:  # noqa: BLE001
                pass
            try:
                await pool.release(_lock_conn)
            except Exception:  # noqa: BLE001
                pass


async def _reconcile_orphan_sandboxes_locked(pool: Any, api: str, key: str) -> dict[str, Any]:
    active_prefixes: set[str] = set()
    if pool is not None:
        try:
            rows = await pool.fetch(
                "SELECT id::text AS id FROM way_runs WHERE status IN ('running', 'queued')"
            )
            active_prefixes = {str(r["id"])[:8] for r in rows if r.get("id")}
        except Exception:  # noqa: BLE001
            logger.debug("reconcile_orphan_sandboxes: way_runs query failed", exc_info=True)
            return {"skipped": "db_error", "deleted": 0, "kept": 0}

    deleted: list[str] = []
    kept: list[str] = []
    now = time.time()
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.get(f"{api}/v1/instances", headers={"Authorization": f"Bearer {key}"})
            if resp.status_code >= 400:
                return {"error": f"list_http_{resp.status_code}", "deleted": 0, "kept": 0}
            data = resp.json()
            items = data if isinstance(data, list) else (data.get("instances") or data.get("data") or [])
            for it in items:
                iid = str(it.get("id") or "")
                name = str(it.get("name") or "")
                status = str(it.get("status") or "").lower()
                if not iid or not name.startswith("kell-run-"):
                    continue
                prefix = name.removeprefix("kell-run-")[:8]
                created_ts = it.get("created")
                age_s = (now - float(created_ts)) if isinstance(created_ts, (int, float)) else 0.0
                should_reap = (
                    status == "sleeping"
                    or (pool is not None and prefix not in active_prefixes)
                    or age_s > WARM_LEASE_TTL_S
                )
                if should_reap:
                    try:
                        dr = await client.delete(f"{api}/v1/instances/{iid}", headers={"Authorization": f"Bearer {key}"})
                        if dr.status_code < 400 or dr.status_code == 404:
                            deleted.append(iid)
                            for k, v in list(WARM_POOL._leases.items()):
                                if v.get("instance_id") == iid:
                                    WARM_POOL._leases.pop(k, None)
                            if pool is not None:
                                try:
                                    await pool.execute("DELETE FROM sandbox_leases WHERE instance_id = $1", iid)
                                except Exception:  # noqa: BLE001
                                    pass
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    kept.append(iid)
    except Exception as exc:  # noqa: BLE001
        logger.debug("reconcile_orphan_sandboxes failed: %s", exc)
        return {"error": str(exc)[:200], "deleted": len(deleted), "kept": len(kept)}
    return {"deleted": len(deleted), "deleted_ids": deleted, "kept": len(kept)}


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

    async def exec_script(
        self,
        language,
        script,
        stdin,
        timeout_s,
        network,
        *,
        run_id: Optional[str] = None,
        step_coord: Optional[str] = None,
        branch_mode: bool = False,
    ) -> dict:
        key = _env("AGENT37_API_KEY", "AGENT37_KEY")
        api = (_env("AGENT37_API_URL") or "https://api.agent37.com").rstrip("/")
        sandbox = (_env("AGENT37_SANDBOX_URL") or "https://sandbox.agent37.app").rstrip("/")
        interpreter, ext = LANGUAGE[language]
        base_tpl = _env("AGENT37_TEMPLATE") or "agent37-base"
        requested_tpl = _agent37_template(script)
        active_tpl = (
            WARM_POOL.active_template(run_id=str(run_id).strip(), network=network)
            if (run_id and str(run_id).strip())
            else None
        )
        # Reuse an already-warm specialized VM (e.g. kell-harness / kell-latex) for plain Python steps
        # in the same (run_id, network_zone) instead of booting a second `agent37-base` VM.
        if active_tpl and (step_coord in ("checkout", "commit") or requested_tpl == base_tpl):
            template = active_tpl
        else:
            template = requested_tpl
        started = time.monotonic()
        timeout = httpx.Timeout(connect=15.0, read=float(timeout_s), write=30.0, pool=15.0)
        warm = bool(run_id and str(run_id).strip())
        clean_run_id = str(run_id).strip() if warm else ""

        async with httpx.AsyncClient(timeout=timeout) as client:
            for attempt in range(2 if warm else 1):
                artifacts: list[dict[str, Any]] = []
                branch_dir = ""
                if warm:
                    iid, reused = await WARM_POOL.acquire(
                        run_id=clean_run_id,
                        network=network,
                        template=template,
                        client=client,
                        api=api,
                        key=key,
                    )
                    slug = _step_slug(step_coord)
                    out_dir = f"/tmp/kell_out/{slug}"
                    tmp_dir = f"/tmp/kell_step_{slug}"
                    script_path = f"{tmp_dir}/htn_step.{ext}"
                    payload_path = f"{tmp_dir}/htn_payload.json"
                    if branch_mode:
                        # Slice 22 §3 F.1: Inode-independent CoW clone (NEVER `cp -al` hardlinks!).
                        # Uses block-level `--reflink=auto` where supported, falling back to `cp -a`,
                        # and strips SUID/SGID bits for unprivileged container hygiene.
                        branch_dir = f"/tmp/kell_branch_{slug}"
                        work_dir = branch_dir
                        clone_cmd = (
                            f"mkdir -p {shlex.quote(WORKSPACE_ROOT)} {shlex.quote(branch_dir)} && "
                            f"(cp -a --reflink=auto {shlex.quote(WORKSPACE_ROOT)}/. {shlex.quote(branch_dir)}/ 2>/dev/null "
                            f"|| cp -a {shlex.quote(WORKSPACE_ROOT)}/. {shlex.quote(branch_dir)}/ 2>/dev/null || true) && "
                            f"(chmod -R u-s,g-s {shlex.quote(branch_dir)} 2>/dev/null || true)"
                        )
                    else:
                        work_dir = WORKSPACE_ROOT
                        clone_cmd = _symlink_work_aliases_cmd(work_dir)
                    if branch_mode:
                        clone_cmd = f"{clone_cmd} && {_symlink_work_aliases_cmd(work_dir)}"
                    setup_prefix = (
                        f"{_SANDBOX_ULIMIT_PREFIX}; {clone_cmd} && (mkdir -p /out 2>/dev/null || true) "
                        f"&& mkdir -p {shlex.quote(out_dir)} {shlex.quote(tmp_dir)} "
                        f"&& cd {shlex.quote(work_dir)} "
                        f"&& export KELL_OUTPUT_DIR={shlex.quote(out_dir)} TMPDIR={shlex.quote(tmp_dir)} "
                        f"KELL_WORKSPACE_ROOT={shlex.quote(work_dir)} {_SANDBOX_MEM_ENV}"
                    )
                else:
                    reused = False
                    create = {
                        "template": template,
                        "type": _env("AGENT37_INSTANCE_TYPE") or "default",
                        "resources": _resources_for_template(template),
                        "auto_sleep": True,
                        "idle_timeout_seconds": min(MIN_IDLE_SECONDS, WARM_IDLE_SECONDS),
                        "auto_delete_seconds": max(900, WARM_LEASE_TTL_S),
                        "network": _agent37_network_spec(network),
                    }
                    made = await client.post(f"{api}/v1/instances", headers={"Authorization": f"Bearer {key}"}, json=create)
                    if made.status_code >= 400:
                        raise SandboxError(502, f"the sandbox could not be created ({made.status_code}): {made.text[:200]}")
                    iid = (made.json() or {}).get("id")
                    if not iid:
                        raise SandboxError(502, "the sandbox answered without an id")
                    out_dir = "/tmp/kell_out"
                    tmp_dir = ""
                    script_path = f"/tmp/htn_step.{ext}"
                    payload_path = "/tmp/htn_payload.json"
                    setup_prefix = (
                        f"{_SANDBOX_ULIMIT_PREFIX}; (mkdir -p /out 2>/dev/null || true) "
                        f"&& mkdir -p /tmp/kell_out && export KELL_OUTPUT_DIR=/tmp/kell_out {_SANDBOX_MEM_ENV}"
                    )

                exec_url = f"{sandbox}/v1/instances/{iid}/exec"
                exec_headers = {"X-Agent37-Key": key, "Content-Type": "application/json"}
                oom_evicted = False
                try:
                    sem = WARM_POOL.exec_slot(iid) if warm else None
                    if sem is not None:
                        await sem.acquire()
                    try:
                        # Proactive disk + Linux PSI memory-pressure check on reused warm VMs before running the step.
                        if warm and reused and attempt == 0:
                            try:
                                hp = await client.post(
                                    exec_url,
                                    headers=exec_headers,
                                    json={"command": _WARM_HEALTH_PROBE_CMD},
                                )
                                if hp.status_code in (404, 410):
                                    WARM_POOL.evict(run_id=clean_run_id, network=network, template=template, instance_id=iid)
                                    oom_evicted = True
                                    continue
                                if hp.status_code < 400:
                                    h_out = (hp.json() or {}).get("stdout") or ""
                                    metrics = json.loads(h_out.strip().splitlines()[-1]) if h_out.strip() else {}
                                    free_mb = metrics.get("free_mb")
                                    psi = metrics.get("psi_avg10")
                                    if (
                                        (isinstance(free_mb, (int, float)) and free_mb < MIN_WARM_FREE_DISK_MB)
                                        or (isinstance(psi, (int, float)) and psi >= MAX_WARM_MEM_PSI_AVG10)
                                    ):
                                        logger.warning(
                                            "recycling degraded warm VM %s (free_mb=%s, psi_avg10=%s)",
                                            iid, free_mb, psi,
                                        )
                                        WARM_POOL.evict(run_id=clean_run_id, network=network, template=template, instance_id=iid)
                                        oom_evicted = True
                                        try:
                                            await client.delete(f"{api}/v1/instances/{iid}", headers={"Authorization": f"Bearer {key}"})
                                        except Exception:  # noqa: BLE001
                                            pass
                                        continue
                            except Exception:  # noqa: BLE001 -- health probe is best-effort
                                pass
                        # If this warm VM was newly created or recycled, restore any persisted run workspace snapshot.
                        if warm and not reused and not branch_mode and step_coord not in ("checkout", "commit"):
                            snap = WORK_SNAPSHOTS.load(clean_run_id, network)
                            if snap:
                                try:
                                    snap_remote = f"{tmp_dir}/ws_restore.tar.gz"
                                    await client.post(
                                        exec_url,
                                        headers=exec_headers,
                                        json={"command": f"mkdir -p {shlex.quote(WORKSPACE_ROOT)} {shlex.quote(tmp_dir)}"},
                                    )
                                    await self._write_chunked(client, exec_url, exec_headers, snap_remote, snap)
                                    await client.post(
                                        exec_url,
                                        headers=exec_headers,
                                        json={"command": f"tar -xzf {shlex.quote(snap_remote)} -C {shlex.quote(WORKSPACE_ROOT)} 2>/dev/null; rm -f {shlex.quote(snap_remote)}"},
                                    )
                                except Exception:  # noqa: BLE001 -- snapshot restore is best-effort
                                    pass
                        payload = json.dumps(stdin if stdin is not None else {})

                        async def _post_exec(body: dict[str, Any]) -> httpx.Response:
                            resp = await client.post(exec_url, headers=exec_headers, json=body)
                            deadline = time.monotonic() + min(90.0, float(timeout_s))
                            delay = 1.5
                            while resp.status_code in (409, 503) and time.monotonic() < deadline:
                                await asyncio.sleep(delay)
                                delay = min(delay * 1.35, 5.0)
                                resp = await client.post(exec_url, headers=exec_headers, json=body)
                            return resp

                        if len(script.encode("utf-8")) + len(payload.encode("utf-8")) <= 32_000:
                            cmd = f"{setup_prefix} && {shell_command(script, interpreter, script_path, payload)}"
                            ran = await _post_exec({"command": cmd})
                        else:
                            mk = await _post_exec(
                                {"command": f"mkdir -p {shlex.quote(WORKSPACE_ROOT)} {shlex.quote(out_dir)} {shlex.quote(tmp_dir or '/tmp')}"},
                            )
                            if warm and attempt == 0 and mk.status_code in (404, 410):
                                WARM_POOL.evict(run_id=clean_run_id, network=network, template=template, instance_id=iid)
                                continue
                            await self._write_chunked(client, exec_url, exec_headers, script_path, script.encode("utf-8"))
                            await self._write_chunked(client, exec_url, exec_headers, payload_path, payload.encode("utf-8"))
                            ran = await _post_exec(
                                {"command": f"{setup_prefix} && {interpreter} {shlex.quote(script_path)} < {shlex.quote(payload_path)}"},
                            )
                        if warm and attempt == 0 and ran.status_code in (404, 410):
                            WARM_POOL.evict(run_id=clean_run_id, network=network, template=template, instance_id=iid)
                            continue
                        if ran.status_code >= 400:
                            raise SandboxError(502, f"the sandbox could not run the script ({ran.status_code}): {ran.text[:200]}")
                        out = ran.json()
                        code = exit_code(out)
                        if warm and code == 137:
                            # Linux OOM killer / SIGKILL: evict & delete the tainted VM so it never crash-loops.
                            WARM_POOL.evict(run_id=clean_run_id, network=network, template=template, instance_id=iid)
                            oom_evicted = True
                            try:
                                await client.delete(f"{api}/v1/instances/{iid}", headers={"Authorization": f"Bearer {key}"})
                            except Exception:  # noqa: BLE001
                                pass
                            if attempt == 0:
                                continue
                            err_txt = (out.get("stderr") or "").rstrip()
                            out["stderr"] = (
                                f"{err_txt}\n[kell-sandbox] OOM/SIGKILL (exit 137): process exceeded 4 GB VM memory limit; lease evicted."
                            ).lstrip()
                        # Best-effort collection of generated files from this step's isolated KELL_OUTPUT_DIR.
                        try:
                            ls = await client.post(exec_url, headers=exec_headers, json={"command": _artifact_ls_cmd(out_dir)})
                            if ls.status_code < 400:
                                artifacts = _parse_artifacts((ls.json() or {}).get("stdout") or "")
                        except Exception:  # noqa: BLE001 -- artifact collection is best-effort
                            pass
                        # Slice 33 P0-4: Skip unconditional 32 MB `_SNAPSHOT_PACK_PY` on healthy warm VMs
                        # (the warm VM already preserves `/work` on disk in-place). Opt-in via KELL_SANDBOX_EAGER_SNAPSHOT=1.
                        eager_snap = (_env("KELL_SANDBOX_EAGER_SNAPSHOT") or "0").lower() in ("1", "true", "yes", "on")
                        if eager_snap and warm and code == 0 and not branch_mode and not oom_evicted and step_coord not in ("checkout", "commit"):
                            try:
                                pk = await client.post(
                                    exec_url,
                                    headers=exec_headers,
                                    json={"command": f"KELL_WORKSPACE_ROOT={shlex.quote(WORKSPACE_ROOT)} python3 -c {shlex.quote(_SNAPSHOT_PACK_PY)}"},
                                )
                                if pk.status_code < 400:
                                    b64_snap = ((pk.json() or {}).get("stdout") or "").strip()
                                    if b64_snap:
                                        WORK_SNAPSHOTS.save(clean_run_id, network, base64.b64decode(b64_snap))
                            except Exception:  # noqa: BLE001 -- snapshot save is best-effort
                                pass
                        res = _result(self.name, code, out.get("stdout"), out.get("stderr"), started)
                        if artifacts:
                            res["artifacts"] = artifacts
                        if warm:
                            res["sandbox_reused"] = reused
                            res["sandbox_zone"] = _zone_for_network(network)
                        return res
                    finally:
                        if sem is not None:
                            sem.release()
                finally:
                    if warm and not oom_evicted:
                        # Per-step integrity & RAM hygiene: reap stray processes tied to this step's tmp_dir, then scrub dirs.
                        scrub_targets = [tmp_dir, out_dir] + ([branch_dir] if branch_dir else [])
                        reap_cmd = (
                            f"(pkill -TERM -f {shlex.quote(tmp_dir)} 2>/dev/null || true); "
                            f"(pkill -KILL -f {shlex.quote(tmp_dir)} 2>/dev/null || true); "
                            f"rm -rf " + " ".join(shlex.quote(p) for p in scrub_targets)
                        )
                        try:
                            await client.post(exec_url, headers=exec_headers, json={"command": reap_cmd})
                        except Exception:  # noqa: BLE001
                            pass
                    elif not warm:
                        try:
                            await client.delete(f"{api}/v1/instances/{iid}", headers={"Authorization": f"Bearer {key}"})
                        except Exception:  # noqa: BLE001 -- a leaked instance auto-sleeps; failing the call is worse
                            pass
            raise SandboxError(502, "warm sandbox instance could not be reached after recreate")


def _needs_typst(script: str) -> bool:
    low = str(script or "").lower()
    return "typst " in low or "typst.compile" in low or "\"typst\"" in low or "'typst'" in low


def _needs_latex(script: str) -> bool:
    if _needs_typst(script):
        return False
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
    "import base64, io, json, os, shlex, subprocess, sys, tarfile\n"
    "os.makedirs('/out', exist_ok=True)\n"
    "os.makedirs('/home/node/work/artifacts', exist_ok=True)\n"
    "os.makedirs('/home/node/work/prev_out', exist_ok=True)\n"
    "for _a in ('/work', '/workspace'):\n"
    "    if not os.path.exists(_a):\n"
    "        try: os.symlink('/home/node/work', _a)\n"
    "        except OSError: pass\n"
    "os.environ['KELL_OUTPUT_DIR'] = '/out'\n"
    "os.environ['KELL_WORKSPACE_ROOT'] = '/home/node/work'\n"
    "env = json.loads(sys.stdin.read())\n"
    "snap_b64 = env.get('workspace_snapshot_b64') or ''\n"
    "if snap_b64:\n"
    "    try:\n"
    "        with tarfile.open(fileobj=io.BytesIO(base64.b64decode(snap_b64)), mode='r:gz') as tf:\n"
    "            tf.extractall('/home/node/work')\n"
    "    except Exception:\n"
    "        pass\n"
    "path = env['path']\n"
    "with open(path, 'w', encoding='utf-8') as f:\n"
    "    f.write(env['script'])\n"
    "cmd = shlex.split(env['interpreter']) + [path]\n"
    "p = subprocess.run(cmd, input=env['payload'].encode('utf-8'), cwd='/home/node/work')\n"
    "sys.exit(p.returncode)\n"
)


class Modal:
    name = "modal"
    networks = frozenset({"deny-all", "public_only"})    # a hostname allowlist is not expressible as block_network

    def configured(self) -> bool:
        return bool(_env("MODAL_TOKEN_ID") and _env("MODAL_TOKEN_SECRET"))

    async def exec_script(self, language, script, stdin, timeout_s, network, *, run_id: Optional[str] = None) -> dict:
        import modal                                      # heavy; only when this provider runs

        interpreter, ext = LANGUAGE[language]
        started = time.monotonic()
        clean_run_id = str(run_id or "").strip()
        snap_bytes = WORK_SNAPSHOTS.load(clean_run_id, network) if clean_run_id else None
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
                "workspace_snapshot_b64": base64.b64encode(snap_bytes).decode("ascii") if snap_bytes else "",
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
            # Persist `/work` snapshot back to `WORK_SNAPSHOTS` for the next step in this run.
            if clean_run_id and exit_code({"exit_code": code}) == 0:
                try:
                    pk = await sb.exec.aio("python3", "-c", _SNAPSHOT_PACK_PY, timeout=20)
                    await pk.wait.aio()
                    b64_snap = (await pk.stdout.read.aio() or "").strip()
                    if b64_snap:
                        WORK_SNAPSHOTS.save(clean_run_id, network, base64.b64decode(b64_snap))
                except Exception:  # noqa: BLE001 -- snapshot capture is best-effort
                    pass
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


_ORPHAN_RECONCILER_TASK: Optional[asyncio.Task[Any]] = None


def start_orphan_reconciler(pool: Any) -> None:
    """Start a background orphan-VM reclamation loop inside `kell-mcp` (replaces legacy run-worker GC)."""
    global _ORPHAN_RECONCILER_TASK
    if _ORPHAN_RECONCILER_TASK is not None and not _ORPHAN_RECONCILER_TASK.done():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    interval_s = max(60.0, float(os.environ.get("KELL_SANDBOX_RECONCILE_SECONDS") or "300"))

    async def _loop() -> None:
        while True:
            await asyncio.sleep(interval_s)
            try:
                summary = await reconcile_orphan_sandboxes(pool)
                if summary.get("deleted"):
                    logger.info("orphan sandbox GC reaped %d VMs: %s", len(summary["deleted"]), summary["deleted"])
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.debug("orphan sandbox GC tick failed: %s", exc)

    _ORPHAN_RECONCILER_TASK = loop.create_task(_loop(), name="kell-orphan-sandbox-gc")


class FlySprites:
    """Scale-to-zero Firecracker microVM adapter (Fly.io Sprites).

    Bills strictly on active CPU cycles while disk state persists across sleeps — ideal for bursty
    LLM-wait and HITL Kell workflows. Activated via `FLY_API_TOKEN` (+ optional `FLY_SPRITES_API_URL`).
    """
    name = "fly_sprites"
    networks = ("deny-all", "github", "public_only")

    def configured(self) -> bool:
        return bool(_env("FLY_API_TOKEN"))

    async def exec_script(
        self,
        language: str,
        script: str,
        stdin: Any,
        timeout_s: int,
        network: str,
        *,
        run_id: Optional[str] = None,
    ) -> dict:
        token = _env("FLY_API_TOKEN")
        api = (_env("FLY_SPRITES_API_URL") or "https://api.sprites.dev").rstrip("/")
        interpreter, ext = LANGUAGE[language]
        started = time.monotonic()
        sprite_name = f"kell-{str(run_id or uuid.uuid4().hex)[:16]}".lower().replace("_", "-")
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        payload = json.dumps(stdin if stdin is not None else {})
        cmd = (
            f"mkdir -p /tmp/kell_out && export KELL_OUTPUT_DIR=/tmp/kell_out && "
            f"{shell_command(script, interpreter, f'/tmp/htn_step.{ext}', payload)}"
        )
        timeout = httpx.Timeout(connect=15.0, read=float(timeout_s) + 15.0, write=30.0, pool=15.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            cr = await client.post(
                f"{api}/v1/sprites",
                headers=headers,
                json={"name": sprite_name, "network_policy": network},
            )
            if cr.status_code >= 400 and cr.status_code != 409:
                raise SandboxError(502, f"fly_sprites create failed ({cr.status_code}): {cr.text[:200]}")
            try:
                ex = await client.post(
                    f"{api}/v1/sprites/{sprite_name}/exec",
                    headers=headers,
                    json={"cmd": ["sh", "-c", cmd], "timeout_s": int(timeout_s)},
                )
                if ex.status_code >= 400:
                    raise SandboxError(502, f"fly_sprites exec failed ({ex.status_code}): {ex.text[:200]}")
                data = ex.json() or {}
                res = _result(self.name, exit_code(data), data.get("stdout"), data.get("stderr"), started)
                try:
                    ls = await client.post(
                        f"{api}/v1/sprites/{sprite_name}/exec",
                        headers=headers,
                        json={"cmd": ["sh", "-c", _artifact_ls_cmd("/tmp/kell_out")], "timeout_s": 15},
                    )
                    if ls.status_code < 400:
                        arts = _parse_artifacts((ls.json() or {}).get("stdout") or "")
                        if arts:
                            res["artifacts"] = arts
                except Exception:  # noqa: BLE001
                    pass
                return res
            finally:
                if run_id:
                    _FLY_RUN_SPRITES.setdefault(run_id, set()).add(sprite_name)
                else:
                    try:
                        await client.delete(f"{api}/v1/sprites/{sprite_name}", headers=headers)
                    except Exception:  # noqa: BLE001
                        pass


# --------------------------------------------------------------------------------------------- Tier-0 pure-Python fast path
_TIER0_ALLOWED_STDLIB = frozenset({
    "bisect", "calendar", "collections", "copy", "csv", "dataclasses", "datetime", "decimal",
    "difflib", "enum", "fractions", "functools", "hashlib", "heapq", "html", "io", "itertools",
    "json", "math", "numbers", "operator", "pathlib", "pprint", "random", "re", "statistics",
    "string", "sys", "textwrap", "time", "typing", "unicodedata", "urllib", "uuid", "zipfile",
    "os",
})
_TIER0_FORBIDDEN_ATTRS = frozenset({
    "system", "popen", "execv", "execve", "execl", "spawnv", "fork", "kill", "remove", "unlink",
    "rmdir", "urlopen", "Request",
})


def _is_tier0_pure_python(script: str, *, language: str, network: str, step_coord: Optional[str]) -> bool:
    """True when `script` is a deterministic, stdlib-only `deny-all` Python script safe for the
    Tier-0 local isolated fast path (0 cloud VM boots, <50ms cold start)."""
    if language != "python" or network != "deny-all":
        return False
    if step_coord in ("checkout", "commit") or _needs_harness(script) or _needs_latex(script) or _needs_typst(script):
        return False
    if "/work/" in script or "/home/node/work" in script or "git " in script:
        return False
    try:
        tree = ast.parse(script)
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".")[0]
                if root_mod not in _TIER0_ALLOWED_STDLIB:
                    return False
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                return False
            root_mod = (node.module or "").split(".")[0]
            if root_mod not in _TIER0_ALLOWED_STDLIB:
                return False
            if root_mod == "urllib" and any("request" in (a.name or "") for a in node.names):
                return False
        elif isinstance(node, ast.Attribute) and node.attr in _TIER0_FORBIDDEN_ATTRS:
            return False
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("eval", "exec", "__import__", "compile"):
            return False
    return True


async def _exec_tier0_pure_python(script: str, stdin: Any, timeout_s: int) -> dict:
    """Execute a verified stdlib-only `deny-all` Python script in an isolated temp dir with stripped env."""
    started = time.monotonic()
    tmp_root = Path(tempfile.mkdtemp(prefix="kell_tier0_"))
    out_dir = tmp_root / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    script_file = tmp_root / "step.py"
    script_file.write_text(script, encoding="utf-8")
    payload_bytes = json.dumps(stdin if stdin is not None else {}).encode("utf-8")
    clean_env = {
        "PATH": os.environ.get("PATH", ""),
        "KELL_OUTPUT_DIR": str(out_dir),
        "TMPDIR": str(tmp_root),
        "TEMP": str(tmp_root),
        "TMP": str(tmp_root),
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", str(script_file),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(tmp_root),
            env=clean_env,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(payload_bytes), timeout=min(float(timeout_s), 60.0))
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            return _result("tier0_pure_python", 124, "", f"tier0 script timed out after {min(int(timeout_s), 60)}s", started)
        res = _result(
            "tier0_pure_python",
            int(proc.returncode or 0),
            stdout_b.decode("utf-8", errors="replace"),
            stderr_b.decode("utf-8", errors="replace"),
            started,
        )
        artifacts = []
        for fp in sorted(out_dir.iterdir())[:12]:
            if fp.is_file() and not fp.is_symlink() and fp.stat().st_size <= 8 * 1024 * 1024:
                artifacts.append({
                    "filename": fp.name,
                    "b64": base64.b64encode(fp.read_bytes()).decode("ascii"),
                    "mime": _artifact_mime(fp.name),
                })
        if artifacts:
            res["artifacts"] = artifacts
        return res
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


# --------------------------------------------------------------------------------------------- content-addressed step cache
class StepResultCache:
    """Content-addressed LRU + TTL memoization cache for deterministic `deny-all` sandbox steps."""

    def __init__(self, max_entries: int = 256, ttl_s: int = 3600) -> None:
        self._max_entries = max(16, max_entries)
        self._ttl_s = max(60, ttl_s)
        self._store: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()

    @staticmethod
    def key_for(language: str, script: str, stdin: Any) -> str:
        canon = json.dumps(
            {"language": language, "script": script, "stdin": stdin},
            sort_keys=True, separators=(",", ":"), default=str,
        )
        return hashlib.sha256(canon.encode("utf-8")).hexdigest()

    def get(self, key: str) -> Optional[dict[str, Any]]:
        item = self._store.get(key)
        if item is None:
            return None
        ts, val = item
        if time.monotonic() - ts > self._ttl_s:
            self._store.pop(key, None)
            return None
        self._store.move_to_end(key)
        out = dict(val)
        out["cache_hit"] = True
        return out

    def put(self, key: str, value: dict[str, Any]) -> None:
        self._store[key] = (time.monotonic(), dict(value))
        self._store.move_to_end(key)
        while len(self._store) > self._max_entries:
            self._store.popitem(last=False)

    def clear(self) -> None:
        self._store.clear()


STEP_CACHE = StepResultCache(
    max_entries=int(os.environ.get("KELL_SANDBOX_CACHE_MAX") or "256"),
    ttl_s=int(os.environ.get("KELL_SANDBOX_CACHE_TTL_S") or "3600"),
)


ADAPTERS: dict[str, Any] = {"agent37": Agent37(), "fly_sprites": FlySprites(), "modal": Modal(), "e2b": E2B(), "daytona": Daytona()}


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
              repo_spec: Optional[str] = None, run_id: Optional[str] = None,
              step_coord: Optional[str] = None, branch_mode: bool = False) -> dict:
    if language not in LANGUAGE:
        raise SandboxError(400, f"language `{language}` is not one of {', '.join(sorted(LANGUAGE))}")
    check_egress(network, data_class)

    # Content-addressed memoization for deterministic `deny-all` steps (opt-in via KELL_SANDBOX_STEP_CACHE=1).
    cache_enabled = (os.environ.get("KELL_SANDBOX_STEP_CACHE") or "").strip().lower() in ("1", "true", "on", "yes")
    cache_key = (
        StepResultCache.key_for(language, script, stdin)
        if (cache_enabled and network == "deny-all" and not repo_spec and not branch_mode and step_coord not in ("checkout", "commit"))
        else None
    )
    if cache_key:
        cached = STEP_CACHE.get(cache_key)
        if cached is not None:
            return cached

    # Tier-0 pure-Python fast path (0 cloud VM boots, <50ms) when enabled via KELL_SANDBOX_TIER0_ENABLED=1.
    tier0_enabled = (os.environ.get("KELL_SANDBOX_TIER0_ENABLED") or "").strip().lower() in ("1", "true", "on", "yes")
    if (
        tier0_enabled
        and provider is None
        and not repo_spec
        and not branch_mode
        and _is_tier0_pure_python(script, language=language, network=network, step_coord=step_coord)
    ):
        out = await _exec_tier0_pure_python(script, stdin, timeout_s)
        out["language"] = language
        if cache_key and out.get("exit_code") == 0:
            STEP_CACHE.put(cache_key, out)
        return out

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
            if isinstance(adapter, Agent37):
                out = await adapter.exec_script(
                    language, script, stdin, timeout_s, network,
                    run_id=run_id, step_coord=step_coord, branch_mode=branch_mode,
                )
            elif isinstance(adapter, (Modal, FlySprites)):
                out = await adapter.exec_script(language, script, stdin, timeout_s, network, run_id=run_id)
            else:
                out = await adapter.exec_script(language, script, stdin, timeout_s, network)
            out["language"] = language
            if repo_spec:
                out["repo_spec"] = repo_spec
            if attempted:
                out["fallback_from"] = [a["provider"] for a in attempted]
            if cache_key and out.get("exit_code") == 0:
                STEP_CACHE.put(cache_key, out)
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


_WORKSPACE_CHECKOUT_PY = """
import base64, hashlib, json, os, sys
root = os.path.realpath(os.environ.get("KELL_WORKSPACE_ROOT", "/home/node/work"))
prev_out = os.path.join(root, "prev_out")
os.makedirs(root, exist_ok=True)
os.makedirs(prev_out, exist_ok=True)
req = json.loads(sys.stdin.read() or "{}")
manifest = req.get("manifest") or {}   # {rel_path: sha256_hex or bb:sha256/<hex>}
blobs = req.get("blobs") or {}         # {rel_path or uri: b64_bytes}
written, skipped, deleted = [], [], []
# Non-destructive sync: NEVER delete existing `/work` files (like `/work/repo_full` or `/work/artifacts/`).
for rel, expected_sha in manifest.items():
    norm = os.path.normpath(rel).replace("\\\\", "/").lstrip("/")
    if not norm or norm.startswith("..") or "/../" in norm:
        continue
    sha_hex = str(expected_sha or "").removeprefix("bb:sha256/").removeprefix("bb://sha256/").strip().lower()
    # Map prior `/out/<name>` artifacts into `/work/prev_out/<name>` (and keep relative paths under `root`).
    dest_rel = os.path.join("prev_out", norm[4:]) if norm.startswith("out/") else norm
    full = os.path.realpath(os.path.join(root, dest_rel))
    if not full.startswith(root + os.sep):
        continue
    if os.path.isfile(full):
        cur_sha = hashlib.sha256(open(full, "rb").read()).hexdigest()
        if cur_sha == sha_hex:
            skipped.append(dest_rel)
            continue
    b64 = blobs.get(rel) or blobs.get(norm) or blobs.get(expected_sha) or blobs.get(sha_hex)
    if b64 is None:
        continue
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as fh:
        fh.write(base64.b64decode(b64))
    written.append(dest_rel)
print(json.dumps({"written": written, "skipped": skipped, "deleted": deleted}))
"""

_WORKSPACE_COMMIT_PY = """
import base64, hashlib, json, os, sys
root = os.path.realpath(os.environ.get("KELL_WORKSPACE_ROOT", "/home/node/work"))
req = json.loads(sys.stdin.read() or "{}")
known = req.get("known_hashes") or {}  # {rel_path: sha256_hex}
max_bytes = int(req.get("max_file_bytes") or (4 * 1024 * 1024))
max_files = int(req.get("max_files") or 64)
changed, unchanged, present = {}, [], set()
if os.path.isdir(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in sorted(dirnames) if d not in (".kell", "node_modules", "__pycache__", ".git")]
        for fn in sorted(filenames):
            if len(present) >= max_files:
                break
            full = os.path.join(dirpath, fn)
            if os.path.islink(full):
                continue
            rp = os.path.realpath(full)
            if not rp.startswith(root + os.sep) or not os.path.isfile(rp):
                continue
            sz = os.path.getsize(rp)
            if sz > max_bytes:
                continue
            rel = os.path.relpath(rp, root).replace("\\\\", "/")
            present.add(rel)
            raw = open(rp, "rb").read()
            sha = hashlib.sha256(raw).hexdigest()
            if known.get(rel) == sha:
                unchanged.append(rel)
            else:
                changed[rel] = {"sha256": sha, "size_bytes": sz, "b64": base64.b64encode(raw).decode("ascii")}
deleted = sorted(set(known.keys()) - present)
print(json.dumps({"changed": changed, "unchanged": unchanged, "deleted": deleted}))
"""


async def workspace_checkout(
    *,
    run_id: str,
    network: str = "deny-all",
    data_class: str = "standard",
    manifest: dict[str, str],
    blobs_b64: dict[str, str],
    target_tree_hash: Optional[str] = None,
    timeout_s: int = 60,
) -> dict[str, Any]:
    """Incrementally sync `manifest` (`{path: sha256}`) + changed `blobs_b64` into `/home/node/work`.

    Slice 22 §3 D.3: O(1) fast-path no-op when `target_tree_hash` already matches the warm lease's
    `checked_out_tree_hash` (0 ms, 0 HTTP calls).
    """
    if target_tree_hash and WARM_POOL.get_tree_hash(run_id=run_id, network=network) == target_tree_hash:
        return {"noop": True, "tree_hash": target_tree_hash, "written": [], "skipped": list(manifest.keys()), "deleted": []}
    out = await run(
        language="python",
        script=_WORKSPACE_CHECKOUT_PY,
        stdin={"manifest": manifest, "blobs": blobs_b64},
        timeout_s=timeout_s,
        network=network,
        data_class=data_class,
        run_id=run_id,
        step_coord="checkout",
    )
    if target_tree_hash and out.get("exit_code") == 0:
        WARM_POOL.set_tree_hash(run_id=run_id, network=network, tree_hash=target_tree_hash)
    try:
        parsed = json.loads((out.get("stdout") or "{}").strip() or "{}")
        parsed["noop"] = False
        if target_tree_hash:
            parsed["tree_hash"] = target_tree_hash
        return parsed
    except Exception:
        return {"noop": False, "written": [], "skipped": [], "deleted": [], "raw": out.get("stdout", "")}


async def workspace_commit(
    *,
    run_id: str,
    network: str = "deny-all",
    data_class: str = "standard",
    known_hashes: dict[str, str],
    expected_tree_hash: Optional[str] = None,
    new_tree_hash: Optional[str] = None,
    timeout_s: int = 60,
) -> dict[str, Any]:
    """Scan `/home/node/work` and return only new/changed files (with SHA-256 + base64) and deleted paths.

    Enforces optimistic CAS (`409 WORKSPACE_CAS_CONFLICT`) when `expected_tree_hash` mismatches the
    warm lease's current `checked_out_tree_hash` (Slice 22 §3 D.3).
    """
    if expected_tree_hash:
        cur_hash = WARM_POOL.get_tree_hash(run_id=run_id, network=network)
        if cur_hash is not None and cur_hash != expected_tree_hash:
            raise SandboxError(
                409,
                {
                    "code": "WORKSPACE_CAS_CONFLICT",
                    "expected_tree_hash": expected_tree_hash,
                    "actual_tree_hash": cur_hash,
                },
            )
    out = await run(
        language="python",
        script=_WORKSPACE_COMMIT_PY,
        stdin={"known_hashes": known_hashes},
        timeout_s=timeout_s,
        network=network,
        data_class=data_class,
        run_id=run_id,
        step_coord="commit",
    )
    if new_tree_hash and out.get("exit_code") == 0:
        WARM_POOL.set_tree_hash(run_id=run_id, network=network, tree_hash=new_tree_hash)
    try:
        return json.loads((out.get("stdout") or "{}").strip() or "{}")
    except Exception:
        return {"changed": {}, "unchanged": [], "deleted": [], "raw": out.get("stdout", "")}


def invalidate_workspace_lease(run_id: str, network: Optional[str] = None) -> dict[str, Any]:
    """Mark a warm lease's `checked_out_tree_hash` dirty (e.g. after Op::Discard or post-merge)."""
    n = WARM_POOL.invalidate_tree_hash(run_id, network=network)
    return {"run_id": run_id, "invalidated": n}
