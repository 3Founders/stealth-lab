"""Run one script in a throwaway sandbox and hand back its output.

This is the service the kernel's `python` executor speaks to. The contract is deliberately tiny and
matches the adapter's side exactly:

    POST {language, script, stdin, network?, provider?, data_class?}
        -> {exit_code, stdout, stderr, wall_ms, provider, language}

Why the kernel does not run Python itself: a document that can name a program would be a remote code
execution primitive with extra steps. The kernel fetches the script and posts it here; this process
is the one with the sandbox, and it never trusts the caller's claim about what the script does.

Which sandbox runs it (Agent37 / Modal / E2B / Daytona), and how the network policy is enforced, is
`app/services/sandbox_providers.py`. This module is only the authenticated HTTP face.

The token is required. An internal endpoint that is reachable without one is not internal — and on
Railway the private domain is only a network boundary, not an authentication one.
"""

from __future__ import annotations

import logging
from typing import Any, Literal, Optional

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from app.services import sandbox_providers as providers

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/internal/sandbox", tags=["internal"])

#: Agent37's floor. Asking for less is `invalid_request` on every create.
MIN_IDLE_SECONDS = providers.MIN_IDLE_SECONDS
#: The whole call (create + write + exec + delete) has to fit inside this.
DEFAULT_TIMEOUT_S = 120
MAX_SCRIPT_BYTES = 512 * 1024

_LANGUAGE = providers.LANGUAGE
_exit_code = providers.exit_code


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


class ExecRequest(BaseModel):
    language: str = Field(default="python", max_length=24)
    script: str = Field(min_length=1, max_length=MAX_SCRIPT_BYTES)
    #: Whatever the step's inputs were. Handed to the script on stdin as JSON.
    stdin: Any = None
    timeout_s: int = Field(default=180, ge=1, le=600)
    #: Egress for this one step. `deny-all` unless the step asks; `github` is the four GitHub hosts only;
    #: `public_only` is the public internet without private / loopback / metadata ranges.
    network: Literal["deny-all", "github", "public_only"] = "deny-all"
    #: Overrides SANDBOX_PROVIDER for this call. Unset: SANDBOX_PROVIDER, else the first configured provider.
    provider: Optional[Literal["agent37", "modal", "e2b", "daytona"]] = None
    #: `strict_zdr` data is never allowed public egress (403 ZDR_EGRESS_FORBIDDEN).
    data_class: Literal["standard", "strict_zdr"] = "standard"
    #: Optional GitHub repo spec (`owner/repo@ref#entrypoint`) for multi-file zero-host repo runs (Slice 12.4).
    repo_spec: Optional[str] = Field(default=None, max_length=300)


@router.post("/exec")
async def exec_script(
    body: ExecRequest,
    x_htn_internal_token: Optional[str] = Header(default=None, alias="X-HTN-Internal-Token"),
):
    _require_token(x_htn_internal_token)
    try:
        return await providers.run(
            language=body.language, script=body.script, stdin=body.stdin, timeout_s=body.timeout_s,
            network=body.network, provider=body.provider, data_class=body.data_class,
            repo_spec=body.repo_spec)
    except providers.SandboxError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    except Exception as exc:  # noqa: BLE001
        logger.exception("internal sandbox exec failed")
        raise HTTPException(
            status_code=502,
            detail=f"sandbox runner failed ({type(exc).__name__}): {str(exc)[:300]}",
        ) from exc


class AgentExecRequest(BaseModel):
    harness: str = Field(default="auto", max_length=40)
    model: str = Field(default="auto", max_length=120)
    prompt: str = Field(min_length=1, max_length=60_000)
    stdin: Any = None
    max_turns: int = Field(default=12, ge=1, le=25)
    timeout_s: int = Field(default=180, ge=10, le=600)
    network: Literal["deny-all", "github", "public_only"] = "public_only"
    provider: Optional[Literal["agent37", "modal", "e2b", "daytona"]] = None
    data_class: Literal["standard", "strict_zdr"] = "standard"


@router.post("/agent")
async def exec_agent(
    body: AgentExecRequest,
    x_htn_internal_token: Optional[str] = Header(default=None, alias="X-HTN-Internal-Token"),
):
    """Run a model-agnostic + harness-agnostic headless agent inside a Kell sandbox (Slice 13)."""
    _require_token(x_htn_internal_token)
    from app.services import agent_harnesses

    try:
        return await agent_harnesses.run_agent(
            harness=body.harness,
            model=body.model,
            prompt=body.prompt,
            inputs=body.stdin,
            network=body.network,
            provider=body.provider,
            data_class=body.data_class,
            max_turns=body.max_turns,
            timeout_s=body.timeout_s,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except providers.SandboxError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    except Exception as exc:  # noqa: BLE001
        logger.exception("internal sandbox exec failed")
        raise HTTPException(
            status_code=502,
            detail=f"sandbox runner failed ({type(exc).__name__}): {str(exc)[:300]}",
        ) from exc
