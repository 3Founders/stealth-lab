"""Trial rooms: the documents a trial is editing, and starting the run it looks at.

A trial's run is a kernel execution room, created directly through the kernel's own API. That is
deliberate: the kernel's room pool is the durable path, and a trial is exactly the kind of run that
must survive a restart. The product's chat rooms still run inline (`way_runs.advance`) until
`PgRooms` lands; a trial does not wait for that, because it owns its documents here and only needs
the kernel to execute them.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.deps import require_authenticated_user
from app.api.room_canvas import _forward, _kernel_call, _room_for_caller
from app.services.auth_context import AuthContext

router = APIRouter(prefix="/v1/trials", tags=["trial"])


@router.get("/{room_id}")
async def trial(
    room_id: str,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    pool = request.app.state.pool
    room = await _room_for_caller(pool, room_id, principal.subject)
    document = await pool.fetchrow(
        "SELECT procedure_md, goal_md, ref_script_bb, commit_sha, spdx, sandbox, updated_at "
        "  FROM trial_documents WHERE room_id = $1::uuid",
        room_id,
    )
    return {
        "room_id": room_id,
        "room_type": room["room_type"],
        "way_run_id": room["way_run_id"],
        "source_github_url": room["source_github_url"],
        "commit_sha": room["source_commit_sha"],
        "spdx": room["source_spdx"],
        "procedure_md": document["procedure_md"] if document else None,
        "goal_md": document["goal_md"] if document else None,
        "ref_script_bb": document["ref_script_bb"] if document else None,
        "sandbox": document["sandbox"] if document else None,
        "documents_updated_at": document["updated_at"].isoformat() if document else None,
    }


class Documents(BaseModel):
    procedure_md: Optional[str] = Field(default=None, max_length=200_000)
    goal_md: Optional[str] = Field(default=None, max_length=200_000)


@router.put("/{room_id}/documents")
async def edit_documents(
    room_id: str,
    body: Documents,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Edit the trial's `.procedure.md` / `.goal.md` before running them."""
    pool = request.app.state.pool
    room = await _room_for_caller(pool, room_id, principal.subject)
    if room.get("owner_sub") != principal.subject:
        raise HTTPException(status_code=403, detail="only the room's owner may edit its documents")
    if body.procedure_md is None and body.goal_md is None:
        raise HTTPException(status_code=400, detail="nothing to update")
    await pool.execute(
        "UPDATE trial_documents SET procedure_md = COALESCE($2, procedure_md), "
        "goal_md = COALESCE($3, goal_md), updated_at = now() WHERE room_id = $1::uuid",
        room_id,
        body.procedure_md,
        body.goal_md,
    )
    return {"ok": True}


@router.post("/{room_id}/run")
async def run_trial(
    room_id: str,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Enqueue the trial on the kernel and remember which run it is.

    The kernel answers `202` with a room id; nothing has executed when this returns. A second call
    starts a second run rather than resuming the first, which is what "run it again after editing"
    means — the old run's document is left alone.
    """
    pool = request.app.state.pool
    room = await _room_for_caller(pool, room_id, principal.subject)
    if room.get("owner_sub") != principal.subject:
        raise HTTPException(status_code=403, detail="only the room's owner may run this trial")

    document = await pool.fetchrow(
        "SELECT procedure_md, goal_md FROM trial_documents WHERE room_id = $1::uuid", room_id
    )
    if document is None:
        raise HTTPException(status_code=409, detail="this room has no documents to run")

    payload = {
        "procedure": document["procedure_md"],
        "procedure_path": "trial.procedure.md",
        "goal": document["goal_md"],
        "goal_path": "trial.goal.md",
        "owner_id": principal.subject,
        "tenant_id": principal.tenant_id or principal.subject,
        "room_id": room_id,
    }
    response = await _kernel_call("POST", "/api/rooms", json_body=payload)
    forwarded = _forward(response)
    if forwarded.status_code >= 400:
        return forwarded
    import json

    created = json.loads(forwarded.body)
    run_id = created.get("room_id")
    if not run_id:
        raise HTTPException(status_code=502, detail="the kernel accepted the trial but returned no run id")
    await pool.execute(
        "UPDATE rooms SET way_run_id = $2 WHERE id = $1::uuid", room_id, str(run_id)
    )
    return {"room_id": room_id, "way_run_id": run_id, "status": created.get("status")}
