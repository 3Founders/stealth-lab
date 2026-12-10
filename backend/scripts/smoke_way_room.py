#!/usr/bin/env python3
"""Read-only post-deploy smoke test for kell-mcp and kell-kernel.

Verifies health, readiness, cross-origin CORS preflights (kell.org.in -> mcp.kell.org.in),
and public catalog/search endpoints without writing any database rows.

Usage:
    python backend/scripts/smoke_way_room.py
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

MCP_ORIGIN = os.environ.get("KELL_MCP_ORIGIN", "https://mcp.kell.org.in").rstrip("/")
KERNEL_ORIGIN = os.environ.get("KELL_KERNEL_ORIGIN", "https://kell-kernel-production.up.railway.app").rstrip("/")
SITE_ORIGIN = os.environ.get("KELL_SITE_ORIGIN", "https://kell.org.in").rstrip("/")
DUMMY_ID = "00000000-0000-0000-0000-000000000000"


def _req(url: str, *, method: str = "GET", headers: dict[str, str] | None = None, timeout: float = 15.0) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}, exc.read()


def main() -> int:
    failures: list[str] = []

    def check(label: str, ok: bool, detail: str = "") -> None:
        mark = "OK  " if ok else "FAIL"
        print(f"[{mark}] {label}" + (f" — {detail}" if detail else ""))
        if not ok:
            failures.append(f"{label}: {detail}")

    # 1. Service health & readiness
    st, _, body = _req(f"{MCP_ORIGIN}/healthz")
    check("mcp /healthz", st == 200, f"status={st}")

    st, _, body = _req(f"{MCP_ORIGIN}/readyz")
    ready = {}
    try:
        ready = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        pass
    check("mcp /readyz", st == 200 and ready.get("status") == "ready", f"status={st} body={ready}")

    st, _, _ = _req(f"{KERNEL_ORIGIN}/healthz")
    check("kernel /healthz", st == 200, f"status={st}")

    # 2. Browser CORS preflight matrix (Origin: https://kell.org.in)
    cors_paths = [
        f"/v1/rooms/{DUMMY_ID}/open",
        f"/v1/rooms/{DUMMY_ID}/children",
        f"/v1/rooms/{DUMMY_ID}/recommendations",
        f"/v1/rooms/{DUMMY_ID}/run",
        f"/v1/goals/runs/{DUMMY_ID}/artifacts/brief",
        "/v1/me/profile",
        "/v1/me/photo",
        "/v1/search?q=brief&object_types=goal",
        "/v1/goals/submissions/public",
    ]
    pre_headers = {
        "Origin": SITE_ORIGIN,
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization",
    }
    for path in cors_paths:
        st, hdrs, _ = _req(f"{MCP_ORIGIN}{path}", method="OPTIONS", headers=pre_headers)
        acao = hdrs.get("access-control-allow-origin", "")
        check(f"OPTIONS {path}", st in (200, 204) and acao == SITE_ORIGIN, f"status={st} acao={acao!r}")

    # 3. Public catalog & goal search
    st, hdrs, body = _req(f"{MCP_ORIGIN}/v1/goals/submissions/public?limit=5", headers={"Origin": SITE_ORIGIN})
    items = []
    try:
        payload = json.loads(body.decode("utf-8", "replace"))
        items = payload.get("submissions") or payload.get("ways") or payload.get("items") or []
    except ValueError:
        payload = {}
    check("GET /v1/goals/submissions/public", st == 200 and len(items) > 0, f"status={st} count={len(items)}")

    st, _, body = _req(f"{MCP_ORIGIN}/v1/search?q=brief&object_types=goal", headers={"Origin": SITE_ORIGIN})
    try:
        search_payload = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        search_payload = {}
    check("GET /v1/search?q=brief&object_types=goal", st == 200 and isinstance(search_payload, dict), f"status={st}")

    if failures:
        print(f"\n{len(failures)} smoke check(s) failed.", file=sys.stderr)
        return 1
    print("\nAll smoke checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
