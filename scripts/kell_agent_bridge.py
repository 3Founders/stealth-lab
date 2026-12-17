#!/usr/bin/env python3
"""kell-bridge — Zero-token local SSE daemon that wakes headless coding agents on `step.suspended`.

Usage:
  python scripts/kell_agent_bridge.py \
      --base https://mcp.kell.org.in \
      --room room-abc123 \
      --agent-client codex-cli \
      --cmd "codex exec"

  # Dry-run test mode (no external CLI invoked, auto-submits synthetic verification):
  python scripts/kell_agent_bridge.py --base http://127.0.0.1:8000 --room room-1 --dry-run --once
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from typing import Any, Iterable, Iterator, Optional

import httpx


def parse_sse_lines(lines: Iterable[str]) -> Iterator[dict[str, Any]]:
    """Parse SSE text lines into `{id, event, data}` frames."""
    ev_id: Optional[str] = None
    ev_name: str = "message"
    data_lines: list[str] = []
    for raw in lines:
        line = raw.rstrip("\r\n")
        if line == "":
            if data_lines:
                raw_data = "\n".join(data_lines)
                try:
                    parsed = json.loads(raw_data)
                except json.JSONDecodeError:
                    parsed = {"raw": raw_data}
                yield {"id": ev_id, "event": ev_name, "data": parsed}
            ev_id = None
            ev_name = "message"
            data_lines = []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("id:"):
            ev_id = line[3:].strip()
        elif line.startswith("event:"):
            ev_name = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip())


def current_git_sha(cwd: Optional[str] = None) -> Optional[str]:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=cwd or os.getcwd(),
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return out.decode("utf-8", errors="ignore").strip()[:40] or None
    except Exception:
        return None


def invoke_local_agent(
    *,
    cmd: str,
    event_data: dict[str, Any],
    dry_run: bool = False,
    timeout_s: int = 300,
) -> tuple[int, str]:
    """Run the local headless coding agent CLI, feeding the step JSON on stdin."""
    if dry_run or not cmd.strip():
        return 0, json.dumps({"status": "dry_run_ok", "step_coord": event_data.get("step_coord")})
    env = dict(os.environ)
    env["KELL_ROOM_ID"] = str(event_data.get("room_id") or "")
    env["KELL_STEP_COORD"] = str(event_data.get("step_coord") or "1")
    proc = subprocess.run(
        shlex.split(cmd),
        input=json.dumps(event_data),
        text=True,
        capture_output=True,
        timeout=timeout_s,
        env=env,
    )
    output = (proc.stdout or "").strip() or (proc.stderr or "").strip()
    return int(proc.returncode), output


def handle_suspended_event(
    *,
    client: httpx.Client,
    base_url: str,
    event_data: dict[str, Any],
    agent_client: str,
    cmd: str,
    headers: dict[str, str],
    dry_run: bool = False,
) -> dict[str, Any]:
    """Execute local agent for one `step.suspended` event and submit or escalate back to Kell."""
    room_id = str(event_data.get("room_id") or "")
    step_coord = str(event_data.get("step_coord") or "1")
    exit_code, output = invoke_local_agent(cmd=cmd, event_data=event_data, dry_run=dry_run)
    sha = current_git_sha()
    base = base_url.rstrip("/")

    if exit_code == 0:
        resp = client.post(
            f"{base}/v1/adapters/agent/rooms/{room_id}/submit",
            json={
                "step_coord": step_coord,
                "agent_client": agent_client,
                "payload": {"output": output, "source_event_seq": event_data.get("seq")},
                "test_exit_code": exit_code,
                "git_sha": sha,
            },
            headers=headers,
            timeout=30.0,
        )
        resp.raise_for_status()
        return {"action": "submitted", "response": resp.json()}

    resp = client.post(
        f"{base}/v1/adapters/agent/rooms/{room_id}/escalate",
        json={
            "step_coord": step_coord,
            "agent_client": agent_client,
            "reason": f"Local coding agent exited with code {exit_code}",
            "draft_proposal": {"output": output[:4000], "git_sha": sha},
        },
        headers=headers,
        timeout=30.0,
    )
    resp.raise_for_status()
    return {"action": "escalated", "response": resp.json()}


def run_bridge(args: argparse.Namespace) -> int:
    headers: dict[str, str] = {"Accept": "text/event-stream"}
    if args.token:
        headers["Authorization"] = f"Bearer {args.token}"

    after_seq = int(args.after_seq)
    base = args.base.rstrip("/")
    params: dict[str, Any] = {"after_seq": after_seq}
    if args.room:
        params["room_id"] = args.room
    if args.once:
        params["once"] = "true"

    with httpx.Client(timeout=None) as client:
        while True:
            req_headers = dict(headers)
            if after_seq > 0:
                req_headers["Last-Event-ID"] = str(after_seq)
                params["after_seq"] = after_seq
            try:
                with client.stream("GET", f"{base}/v1/adapters/agent/events", params=params, headers=req_headers) as resp:
                    resp.raise_for_status()
                    for frame in parse_sse_lines(resp.iter_lines()):
                        if frame.get("id") and str(frame["id"]).isdigit():
                            after_seq = max(after_seq, int(frame["id"]))
                        if frame["event"] == "step.suspended" and isinstance(frame["data"], dict):
                            result = handle_suspended_event(
                                client=client,
                                base_url=base,
                                event_data=frame["data"],
                                agent_client=args.agent_client,
                                cmd=args.cmd,
                                headers={k: v for k, v in headers.items() if k != "Accept"},
                                dry_run=args.dry_run,
                            )
                            print(json.dumps({"seq": after_seq, **result}), flush=True)
            except KeyboardInterrupt:
                return 0
            except Exception as exc:
                print(f"[kell-bridge] stream error: {exc}", file=sys.stderr, flush=True)
                if args.once:
                    return 1
                time.sleep(2.0)
                continue
            if args.once:
                return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Kell zero-token local SSE coding-agent bridge")
    p.add_argument("--base", default=os.environ.get("KELL_API_BASE", "http://127.0.0.1:8000"))
    p.add_argument("--room", default=None, help="Optional room_id filter")
    p.add_argument("--after-seq", type=int, default=0, help="Initial SSE sequence cursor")
    p.add_argument("--agent-client", default="kell-bridge", help="Attestation client identifier")
    p.add_argument("--cmd", default="", help="Headless coding agent command (e.g. 'codex exec', 'claude -p')")
    p.add_argument("--token", default=os.environ.get("KELL_API_TOKEN", ""), help="Bearer token")
    p.add_argument("--dry-run", action="store_true", help="Do not invoke external CLI; auto-submit verification")
    p.add_argument("--once", action="store_true", help="Drain currently queued events and exit")
    return run_bridge(p.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
