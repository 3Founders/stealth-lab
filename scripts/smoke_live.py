#!/usr/bin/env python3
"""Live smoke verification for Kell staging or production environments.

Run before promoting `staging` -> `main` (or right after a production deploy):
    python scripts/smoke_live.py                     # checks staging (default)
    python scripts/smoke_live.py --env production    # checks production
    python scripts/smoke_live.py --api-url https://mcp-staging.kell.org.in --web-url https://staging.kell.org.in
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

ENV_DEFAULTS = {
    "staging": {
        "api": "https://mcp-staging.kell.org.in",
        "web": "https://staging.kell.org.in",
    },
    "production": {
        "api": "https://mcp.kell.org.in",
        "web": "https://www.kell.org.in",
    },
}


def fetch(url: str, timeout: int = 20) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "kell-smoke-live/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, headers, resp.read()
    except urllib.error.HTTPError as exc:
        headers = {k.lower(): v for k, v in exc.headers.items()}
        return exc.code, headers, exc.read()


def main() -> int:
    parser = argparse.ArgumentParser(description="Live environment smoke check for Kell")
    parser.add_argument("--env", choices=("staging", "production"), default="staging")
    parser.add_argument("--api-url", default=None, help="Override backend MCP/API base URL")
    parser.add_argument("--web-url", default=None, help="Override frontend base URL")
    parser.add_argument("--skip-web", action="store_true", help="Only verify backend API endpoints")
    args = parser.parse_args()

    api = (args.api_url or ENV_DEFAULTS[args.env]["api"]).rstrip("/")
    web = (args.web_url or ENV_DEFAULTS[args.env]["web"]).rstrip("/")

    failures: list[str] = []

    def check(label: str, ok: bool, detail: str) -> None:
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {label}: {detail}", flush=True)
        if not ok:
            failures.append(f"{label}: {detail}")

    print(f"Running live smoke check for {args.env.upper()} (api={api}, web={web})\n", flush=True)

    # 1. Backend /healthz
    try:
        code, _, _ = fetch(f"{api}/healthz")
        check("api /healthz", code == 200, f"HTTP {code}")
    except Exception as exc:
        check("api /healthz", False, str(exc))

    # 2. Dynamic model catalog
    try:
        code, _, body = fetch(f"{api}/v1/models/catalog")
        data = json.loads(body.decode("utf-8")) if code == 200 else {}
        total = int(data.get("total", len(data.get("models", []))))
        check("api /v1/models/catalog", code == 200 and total >= 150, f"HTTP {code}, total={total}")
    except Exception as exc:
        check("api /v1/models/catalog", False, str(exc))

    # 3. Frontend checks
    if not args.skip_web:
        try:
            code, headers, _ = fetch(f"{web}/")
            x_robots = headers.get("x-robots-tag", "")
            check("web /", code == 200, f"HTTP {code}")
            if args.env == "staging":
                check(
                    "web staging X-Robots-Tag",
                    "noindex" in x_robots.lower(),
                    f"X-Robots-Tag={x_robots!r} (expected noindex)",
                )
            else:
                check(
                    "web prod X-Robots-Tag",
                    "noindex" not in x_robots.lower(),
                    f"X-Robots-Tag={x_robots!r} (must not block indexing)",
                )
        except Exception as exc:
            check("web /", False, str(exc))

        try:
            code, _, body = fetch(f"{web}/robots.txt")
            text = body.decode("utf-8", errors="replace").strip()
            if args.env == "staging":
                ok = code == 200 and "disallow: /" in text.lower()
                check("web /robots.txt (staging)", ok, f"HTTP {code}, body={text!r}")
            else:
                ok = code == 200 and "allow: /" in text.lower()
                check("web /robots.txt (prod)", ok, f"HTTP {code}, body={text!r}")
        except Exception as exc:
            check("web /robots.txt", False, str(exc))

        try:
            code, _, body = fetch(f"{web}/api/feed")
            check("web /api/feed", code == 200 and len(body) > 2, f"HTTP {code}, bytes={len(body)}")
        except Exception as exc:
            check("web /api/feed", False, str(exc))

    if failures:
        print(f"\nFAILED ({len(failures)} check(s))", flush=True)
        return 1
    print(f"\nALL_SMOKE_CHECKS_PASSED ({args.env})", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
