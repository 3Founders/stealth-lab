#!/usr/bin/env python3
"""Hermetic Railway deploy script for Kell (Slice 24D).

Always stages a clean repo root containing `backend/` and `htn-kernel/` (excluding `.env*`,
build caches, and venvs), deploys via `railway up` with transient-TLS retry, polls until all
selected services reach `SUCCESS`, and runs a post-deploy `/healthz` smoke check.

Usage:
    python scripts/deploy_railway.py                              # deploys kell-mcp + kell-run-worker to STAGING (default)
    python scripts/deploy_railway.py --all                        # deploys all 3 services to STAGING
    python scripts/deploy_railway.py --env production --all       # explicit PRODUCTION deploy
    python scripts/deploy_railway.py --env staging kell-kernel    # deploys specific service(s) to STAGING
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

PROJECT_ID = "cb8bd85d-3354-40f3-813c-abce490e83a3"
DEFAULT_ENVIRONMENT = "staging"
VALID_ENVIRONMENTS = ("staging", "production")
ALL_SERVICES = ("kell-mcp", "kell-run-worker", "kell-kernel")
DEFAULT_SERVICES = ("kell-mcp", "kell-run-worker")

ENV_HEALTH_URLS = {
    "staging": (
        os.environ.get("KELL_STAGING_MCP_URL", "https://mcp-staging.kell.org.in").rstrip("/") + "/healthz",
    ),
    "production": (
        "https://mcp.kell.org.in/healthz",
        "https://kell-kernel-production.up.railway.app/healthz",
    ),
}


def stage_repo_root(repo: str) -> str:
    stage = tempfile.mkdtemp(prefix="kell_deploy_stage_")
    ignore = shutil.ignore_patterns(
        "target",
        "__pycache__",
        ".venv",
        "venv",
        "node_modules",
        ".pytest_cache",
        "*.pyc",
        ".env",
        ".env.*",
        "*.env",
    )
    for sub in ("backend", "htn-kernel"):
        src = os.path.join(repo, sub)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(stage, sub), ignore=ignore)
    ri = os.path.join(repo, ".railwayignore")
    if os.path.isfile(ri):
        shutil.copy2(ri, os.path.join(stage, ".railwayignore"))
    # Hard safety invariant: never ship a local `.env` file to Railway.
    for root, _dirs, files in os.walk(stage):
        for fn in files:
            if fn == ".env" or fn.startswith(".env."):
                shutil.rmtree(stage, ignore_errors=True)
                raise SystemExit(f"REFUSED: secret file {os.path.join(root, fn)} found in staging dir")
    return stage


def main() -> int:
    parser = argparse.ArgumentParser(description="Hermetic Railway deployer for Kell")
    parser.add_argument("services", nargs="*", help="Services to deploy (default: kell-mcp kell-run-worker)")
    parser.add_argument(
        "--env",
        dest="environment",
        choices=VALID_ENVIRONMENTS,
        default=DEFAULT_ENVIRONMENT,
        help="Target Railway environment (default: staging; pass --env production explicitly to deploy prod)",
    )
    parser.add_argument("--all", action="store_true", help="Deploy kell-mcp, kell-run-worker, and kell-kernel")
    args = parser.parse_args()

    environment = args.environment
    services = list(ALL_SERVICES) if args.all else (args.services or list(DEFAULT_SERVICES))
    if "kell-mcp" in services and "kell-run-worker" not in services:
        print("Note: adding kell-run-worker alongside kell-mcp (required invariant)", flush=True)
        services.append("kell-run-worker")

    print(
        f"TARGET: Railway project={PROJECT_ID} environment={environment.upper()} services={services}",
        flush=True,
    )

    railway = shutil.which("railway")
    if not railway:
        raise SystemExit("railway CLI not found on PATH")

    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    stage = stage_repo_root(repo)
    try:
        for name in services:
            for att in range(3):
                print(f"Deploying {name} to {environment} (attempt {att + 1}/3)...", flush=True)
                p = subprocess.run(
                    [railway, "up", "--detach", "--project", PROJECT_ID, "--environment", environment, "--service", name],
                    cwd=stage,
                    capture_output=True,
                    text=True,
                )
                if p.returncode == 0:
                    break
                print(f"  transient error: {p.stderr.strip()[:200]}", flush=True)
                if att == 2:
                    raise SystemExit(f"railway up failed for {name}: {p.stderr}")
                time.sleep(5)
    finally:
        shutil.rmtree(stage, ignore_errors=True)

    max_polls = 45 if "kell-kernel" in services else 25
    for attempt in range(max_polls):
        time.sleep(10)
        statuses = {}
        for name in services:
            p = subprocess.run(
                [railway, "deployment", "list", "--environment", environment, "--service", name, "--limit", "1", "--json"],
                capture_output=True,
                text=True,
            )
            arr = json.loads(p.stdout) if p.stdout.strip().startswith("[") else []
            dep = arr[0] if arr else {}
            statuses[name] = (dep.get("id", "")[:8], dep.get("status", "?"))
        print(f"[{(attempt + 1) * 10}s] ({environment}) {statuses}", flush=True)
        vals = [s[1] for s in statuses.values()]
        if all(v == "SUCCESS" for v in vals):
            print(f"ALL_DEPLOYED_SUCCESS ({environment})", flush=True)
            break
        if any(v in ("FAILED", "CRASHED", "REMOVED") for v in vals):
            raise SystemExit(f"Deployment failed ({environment}): {statuses}")
    else:
        raise SystemExit(f"Timed out waiting for Railway deployment ({environment})")

    # Post-deploy healthz smoke check
    health_urls = list(ENV_HEALTH_URLS[environment])
    if environment == "staging" and os.environ.get("KELL_STAGING_KERNEL_URL"):
        health_urls.append(os.environ["KELL_STAGING_KERNEL_URL"].rstrip("/") + "/healthz")
    for url in health_urls:
        try:
            with urllib.request.urlopen(url, timeout=15) as r:
                print(f"SMOKE {url} -> {r.status}", flush=True)
        except Exception as exc:
            print(f"SMOKE WARN {url} -> {exc}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
