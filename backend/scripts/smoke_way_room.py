#!/usr/bin/env python3
"""Post-deploy smoke for kell-mcp and kell-kernel.

Default mode is READ-ONLY: health/readiness, the browser CORS preflight matrix, and the public
catalogue/search. Safe to run against production at any time.

    python backend/scripts/smoke_way_room.py

Optional cutover mode writes ONE room/run/files and needs a signed-in JWT and a Way submission id.
It refuses production unless `ALLOW_PRODUCTION_WRITES=1` is explicitly set:

    ALLOW_PRODUCTION_WRITES=1 python backend/scripts/smoke_way_room.py \\
        --verify-cutover --token "$KELL_TOKEN" --way-id <submission_id> --expect-kernel
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

MCP_ORIGIN = os.environ.get("KELL_MCP_ORIGIN", "https://mcp.kell.org.in").rstrip("/")
KERNEL_ORIGIN = os.environ.get("KELL_KERNEL_ORIGIN", "https://kell-kernel-production.up.railway.app").rstrip("/")
SITE_ORIGIN = os.environ.get("KELL_SITE_ORIGIN", "https://kell.org.in").rstrip("/")
DUMMY_ID = "00000000-0000-0000-0000-000000000000"
PRODUCTION_HOSTS = ("mcp.kell.org.in", "kell.org.in", "up.railway.app")


def _req(url: str, *, method: str = "GET", headers: dict[str, str] | None = None,
         body: bytes | None = None, timeout: float = 15.0) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, method=method, headers=headers or {}, data=body)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}, exc.read()


def _json(headers: dict[str, str], token: str | None = None) -> dict[str, str]:
    out = {"Accept": "application/json", **headers}
    if token:
        out["Authorization"] = f"Bearer {token}"
    return out


def _post(path: str, payload: object, *, token: str) -> tuple[int, dict[str, str], bytes]:
    return _req(f"{MCP_ORIGIN}{path}", method="POST",
                headers={**_json({}, token), "Content-Type": "application/json"},
                body=json.dumps(payload).encode("utf-8"))


def _check(failures: list[str], label: str, ok: bool, detail: str = "") -> None:
    print(f"[{'OK  ' if ok else 'FAIL'}] {label}" + (f" — {detail}" if detail else ""))
    if not ok:
        failures.append(f"{label}: {detail}")


def read_only() -> int:
    failures: list[str] = []

    def check(label: str, ok: bool, detail: str = "") -> None:
        _check(failures, label, ok, detail)

    # 1. Service health & readiness
    st, _, _ = _req(f"{MCP_ORIGIN}/healthz")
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
    st, _, body = _req(f"{MCP_ORIGIN}/v1/goals/submissions/public?limit=5", headers={"Origin": SITE_ORIGIN})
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


def _is_production() -> bool:
    return any(host in MCP_ORIGIN for host in PRODUCTION_HOSTS)


def _inputs(body: dict) -> dict[str, object]:
    """Fill the Way's declared inputs: a text box gets 'smoke', a file gets the uploaded file."""
    values: dict[str, object] = {}
    for item in body.get("inputs") or []:
        if not isinstance(item, dict):
            continue
        key = f"{item.get('step')}.{item.get('key')}"
        if str(item.get("kind") or "") == "file":
            values[key] = item.get("_file")
        else:
            values[key] = "smoke test input"
    return values


def cutover(*, token: str, way_id: str, expect_kernel: bool, timeout_s: int) -> int:
    failures: list[str] = []

    def check(label: str, ok: bool, detail: str = "") -> None:
        _check(failures, label, ok, detail)

    # 1. Create (or find) the Way room.
    st, _, body = _post("/v1/rooms/from-way", {"submission_id": way_id}, token=token)
    room = {}
    try:
        room = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        pass
    room_id = str(room.get("room_id") or "")
    check("POST /v1/rooms/from-way", st in (200, 201) and bool(room_id), f"status={st} room={room_id}")
    if not room_id:
        return 1

    # 2. Upload one tiny text file (the room's own blob path).
    name = f"smoke-{uuid.uuid4().hex[:8]}.txt"
    st, _, body = _req(f"{MCP_ORIGIN}/v1/rooms/{room_id}/files?name={urllib.parse.quote(name)}",
                       method="POST", headers={**_json({}, token), "Content-Type": "text/plain"},
                       body=b"kell cutover smoke\n")
    uploaded = {}
    try:
        uploaded = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        pass
    check("POST /v1/rooms/{id}/files", st in (200, 201) and bool(uploaded.get("id") or uploaded.get("file_id")),
          f"status={st}")
    file_answer = {"file_id": uploaded.get("id") or uploaded.get("file_id"), "name": name}

    # 3. Start the run with the Way's declared inputs.
    st, _, body = _req(f"{MCP_ORIGIN}/v1/rooms/{room_id}/run", headers=_json({}, token))
    readiness = json.loads(body.decode("utf-8", "replace")) if body else {}
    for item in readiness.get("inputs") or []:
        if isinstance(item, dict):
            item["_file"] = file_answer
    st, _, body = _post(f"/v1/rooms/{room_id}/run/start",
                        {"submission_id": way_id, "values": _inputs(readiness)}, token=token)
    started = {}
    try:
        started = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        pass
    run_id = str((started.get("run") or {}).get("run_id") or started.get("run_id") or "")
    check("POST /v1/rooms/{id}/run/start", st in (200, 201) and bool(run_id), f"status={st} run={run_id}")
    if not run_id:
        return 1

    # 4. Poll to terminal.
    terminal = {"done", "failed", "cancelled"}
    state = {}
    deadline = time.time() + max(30, int(timeout_s))
    while time.time() < deadline:
        st, _, body = _req(f"{MCP_ORIGIN}/v1/rooms/{room_id}/run", headers=_json({}, token))
        try:
            state = json.loads(body.decode("utf-8", "replace"))
        except ValueError:
            state = {}
        if str(state.get("state")) in terminal:
            break
        time.sleep(3)
    check("run reaches terminal", str(state.get("state")) in terminal,
          f"state={state.get('state')!r} note={state.get('status_note')!r}")
    if expect_kernel:
        check("run execution is kernel", state.get("execution") == "kernel",
              f"execution={state.get('execution')!r}")

    # 5. Final output must not contain a raw tool-call blob.
    st, _, body = _req(f"{MCP_ORIGIN}/v1/goals/runs/{run_id}", headers=_json({}, token))
    detail = json.loads(body.decode("utf-8", "replace")) if body else {}
    text = json.dumps(detail)
    check("no raw <tool_call> in output", "<tool_call" not in text.lower(), f"status={st}")

    # 6. Artifact view + browser-origin download are 200 with CORS, never a 302 to storage.
    artifacts = detail.get("artifacts") or []
    if artifacts:
        fname = urllib.parse.quote(str(artifacts[0].get("name") or "brief"))
        for mode in ("view", ""):
            suffix = f"?mode={mode}" if mode else ""
            st, hdrs, _ = _req(f"{MCP_ORIGIN}/v1/goals/runs/{run_id}/artifacts/{fname}{suffix}",
                               headers={"Origin": SITE_ORIGIN, "Authorization": f"Bearer {token}"})
            acao = hdrs.get("access-control-allow-origin", "")
            check(f"artifact {'view' if mode else 'download'} is 200 + CORS",
                  st == 200 and acao == SITE_ORIGIN, f"status={st} acao={acao!r}")
    else:
        print("[SKIP] no artifacts produced by this Way")

    if failures:
        print(f"\n{len(failures)} cutover check(s) failed.", file=sys.stderr)
        return 1
    print("\nCutover smoke passed.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="kell Way-room post-deploy smoke")
    ap.add_argument("--verify-cutover", action="store_true",
                    help="write one room/run/files and verify the kernel adapter (needs --token and --way-id)")
    ap.add_argument("--token", default=os.environ.get("KELL_TOKEN", ""), help="bearer JWT for cutover mode")
    ap.add_argument("--way-id", default="", help="goal_submissions id to run in cutover mode")
    ap.add_argument("--expect-kernel", action="store_true", help="fail unless the run reports execution=kernel")
    ap.add_argument("--timeout", type=int, default=180, help="seconds to poll for a terminal run")
    args = ap.parse_args(argv)

    if not args.verify_cutover:
        return read_only()

    if not args.token or not args.way_id:
        print("cutover mode needs --token and --way-id", file=sys.stderr)
        return 2
    if _is_production() and (os.environ.get("ALLOW_PRODUCTION_WRITES") or "").strip().lower() not in (
            "1", "on", "true", "yes"):
        print("refusing cutover writes against production: set ALLOW_PRODUCTION_WRITES=1 to confirm", file=sys.stderr)
        return 2
    return cutover(token=args.token, way_id=args.way_id, expect_kernel=args.expect_kernel,
                   timeout_s=args.timeout)


if __name__ == "__main__":
    raise SystemExit(main())
