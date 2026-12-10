"""Run one script in a throwaway sandbox and hand back its output.

This is the service the kernel's `python` executor speaks to. The contract is deliberately tiny and
matches the adapter's side exactly:

    POST {language, script, stdin} -> {exit_code, stdout, stderr}

Why the kernel does not run Python itself: a document that can name a program would be a remote code
execution primitive with extra steps. The kernel fetches the script and posts it here; this process
is the one with the sandbox, and it never trusts the caller's claim about what the script does.

The token is required. An internal endpoint that is reachable without one is not internal — and on
Railway the private domain is only a network boundary, not an authentication one.
"""

from __future__ import annotations

import hmac
import os
import shlex
from typing import Any, Optional

import httpx
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

router = APIRouter(prefix="/internal/sandbox", tags=["internal"])

#: Agent37's floor. Asking for less is `invalid_request` on every create.
MIN_IDLE_SECONDS = 300
#: The whole call (create + write + exec + delete) has to fit inside this.
DEFAULT_TIMEOUT_S = 120
MAX_SCRIPT_BYTES = 512 * 1024

_LANGUAGE: dict[str, tuple[str, str]] = {
    "python": ("python3", "py"),
    "python3": ("python3", "py"),
    "node": ("node", "js"),
    "javascript": ("node", "js"),
    "bash": ("bash", "sh"),
    "sh": ("bash", "sh"),
    "ruby": ("ruby", "rb"),
    "go": ("go run", "go"),
}


def _token() -> str:
    from app.api.internal_auth import current_internal_token

    return current_internal_token() or ""


def _require_token(presented: Optional[str]) -> None:
    from app.api.internal_auth import internal_tokens, token_matches

    if not internal_tokens():
        raise HTTPException(
            status_code=503,
            detail="HTN_INTERNAL_TOKEN is not set, so this endpoint refuses every call",
        )
    if not token_matches(presented):
        raise HTTPException(status_code=401, detail="a valid internal token is required")


def _exit_code(payload: Any) -> int:
    """The sandbox's exit code, with `0` kept as `0`.

    `payload.get("exit_code") or -1` would turn a successful run into `-1`, which is the one value a
    procedure is most likely to assert on (`assert: $.code == 0`). A missing or non-numeric field is
    `-1` — unknown — and that is the only case that becomes `-1`.
    """
    value = payload.get("exit_code") if isinstance(payload, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return -1
    return int(value)


class ExecRequest(BaseModel):
    language: str = Field(default="python", max_length=24)
    script: str = Field(min_length=1, max_length=MAX_SCRIPT_BYTES)
    #: Whatever the step's inputs were. Handed to the script on stdin as JSON.
    stdin: Any = None
    timeout_s: int = Field(default=60, ge=1, le=600)


@router.post("/exec")
async def exec_script(
    body: ExecRequest,
    x_htn_internal_token: Optional[str] = Header(default=None, alias="X-HTN-Internal-Token"),
):
    _require_token(x_htn_internal_token)
    if body.language not in _LANGUAGE:
        raise HTTPException(
            status_code=400,
            detail=f"language `{body.language}` is not one of {', '.join(sorted(_LANGUAGE))}",
        )
    interpreter, extension = _LANGUAGE[body.language]
    key = os.environ.get("AGENT37_API_KEY") or os.environ.get("AGENT37_KEY")
    if not key:
        raise HTTPException(status_code=503, detail="no sandbox is configured (AGENT37_API_KEY)")
    api = (os.environ.get("AGENT37_API_URL") or "https://api.agent37.com").rstrip("/")
    sandbox = (os.environ.get("AGENT37_SANDBOX_URL") or "https://sandbox.agent37.app").rstrip("/")

    import json

    payload = json.dumps(body.stdin if body.stdin is not None else {})
    path = f"/tmp/htn_step.{extension}"
    create = {
        "template": os.environ.get("AGENT37_TEMPLATE") or "agent37-base",
        "type": os.environ.get("AGENT37_INSTANCE_TYPE") or "default",
        "resources": {"cpu": 2, "memory": 4, "disk": 4},
        "auto_sleep": True,
        "idle_timeout_seconds": MIN_IDLE_SECONDS,
        # Parity with the submission sandbox: a stranger's script gets no egress unless an operator
        # deliberately opens it. The string is what Agent37 accepts; the object shape is refused.
        "network": "deny-all",
    }

    timeout = httpx.Timeout(connect=15.0, read=float(body.timeout_s), write=30.0, pool=15.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        made = await client.post(
            f"{api}/v1/instances",
            headers={"Authorization": f"Bearer {key}"},
            json=create,
        )
        if made.status_code >= 400:
            raise HTTPException(
                status_code=502,
                detail=f"the sandbox could not be created ({made.status_code}): {made.text[:200]}",
            )
        instance = made.json()
        iid = instance.get("id")
        if not iid:
            raise HTTPException(status_code=502, detail="the sandbox answered without an id")
        try:
            written = await client.post(
                f"{sandbox}/v1/instances/{iid}/exec",
                headers={"X-Agent37-Key": key, "Content-Type": "application/json"},
                json={
                    "command": (
                        f"cat > {shlex.quote(path)} <<'HTN_SCRIPT_EOF'\n{body.script}\nHTN_SCRIPT_EOF\n"
                        f"printf '%s' {shlex.quote(payload)} | {interpreter} {shlex.quote(path)}"
                    )
                },
            )
            if written.status_code >= 400:
                raise HTTPException(
                    status_code=502,
                    detail=f"the sandbox could not run the script ({written.status_code}): {written.text[:200]}",
                )
            out = written.json()
            return {
                "exit_code": _exit_code(out),
                "stdout": str(out.get("stdout") or "")[:200_000],
                "stderr": str(out.get("stderr") or "")[-4000:],
                "language": body.language,
            }
        finally:
            try:
                await client.delete(
                    f"{api}/v1/instances/{iid}", headers={"Authorization": f"Bearer {key}"}
                )
            except Exception:  # noqa: BLE001 -- a leaked instance auto-sleeps; failing the call is worse
                pass
