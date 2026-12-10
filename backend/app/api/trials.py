"""Trial rooms: the documents a trial is editing, and starting the run it looks at.

A trial's run is a kernel execution room, created directly through the kernel's own API. That is
deliberate: the kernel's room pool is the durable path, and a trial is exactly the kind of run that
must survive a restart. The product's chat rooms still run inline (`way_runs.advance`) until
`PgRooms` lands; a trial does not wait for that, because it owns its documents here and only needs
the kernel to execute them.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from typing import Any, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.deps import require_authenticated_user
from app.api.room_canvas import _forward, _kernel_call, _room_for_caller
from app.services import rooms as rooms_service
from app.services.auth_context import AuthContext
from app.services.object_storage import get_store, store_blob

router = APIRouter(prefix="/v1/trials", tags=["trial"])

#: The largest file a trial accepts. A PDF or a LaTeX source is far under this; anything larger is
#: a dataset, and a dataset belongs in the room's blob store with its own quota, not in a form post.
MAX_FILE_BYTES = 10 * 1024 * 1024

_CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".tex": "application/x-tex",
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".csv": "text/csv",
    ".json": "application/json",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


def _content_type(name: str) -> str:
    lowered = name.lower()
    for suffix, kind in _CONTENT_TYPES.items():
        if lowered.endswith(suffix):
            return kind
    return "application/octet-stream"


class NewTrial(BaseModel):
    procedure_md: str = Field(min_length=20, max_length=200_000)
    goal_md: Optional[str] = Field(default=None, max_length=200_000)
    title: Optional[str] = Field(default=None, max_length=80)


@router.post("")
async def create_trial(
    body: NewTrial,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Open a trial from documents, without a repository.

    The GitHub importer is one way in; this is the other, and it is what makes a trial testable
    without a commit: paste a `.procedure.md`, press Run. The documents are the trial's own
    (`trial_documents`), not catalogue rows, so nothing here is listed or searchable.
    """
    pool = request.app.state.pool
    slug = re.sub(r"[^a-z0-9]+", "-", (body.title or "trial").lower()).strip("-")[:40] or "trial"
    room = await rooms_service.create_room(
        pool, principal.subject, f"#trial-{slug}-{uuid4().hex[:6]}"
    )
    room_id = str(room["id"])
    await pool.execute(
        "INSERT INTO trial_documents (room_id, procedure_md, goal_md, sandbox) "
        "VALUES ($1::uuid, $2, $3, 'agent37') "
        "ON CONFLICT (room_id) DO UPDATE SET procedure_md = excluded.procedure_md, "
        "goal_md = excluded.goal_md, updated_at = now()",
        room_id,
        body.procedure_md,
        body.goal_md,
    )
    await pool.execute("UPDATE rooms SET room_type = 'trial' WHERE id = $1::uuid", room_id)
    return {"room_id": room_id, "room_url": f"/chat?room={room_id}", "title": room["title"]}


class TrialFile(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    content_base64: str = Field(min_length=1, max_length=14_000_000)


@router.post("/{room_id}/files")
async def upload_file(
    room_id: str,
    body: TrialFile,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Store one input file and answer its `bb://sha256/<hex>` name.

    The name is what goes into the run's `inputs`, and it is what the kernel's blob store already
    uses for a field that holds bytes. The file is frozen here, before the run, so an input cannot
    change under a running room.
    """
    pool = request.app.state.pool
    room = await _room_for_caller(pool, room_id, principal.subject)
    if room.get("owner_sub") != principal.subject:
        raise HTTPException(status_code=403, detail="only the room's owner may attach a file")
    store = get_store()
    if store is None:
        raise HTTPException(
            status_code=503,
            detail="object storage is not configured, so a file cannot be frozen",
        )
    try:
        raw = base64.b64decode(body.content_base64, validate=True)
    except (binascii.Error, ValueError) as error:
        raise HTTPException(status_code=400, detail=f"content_base64 is not base64: {error}") from error
    if len(raw) > MAX_FILE_BYTES:
        raise HTTPException(
            status_code=413, detail=f"a trial file is at most {MAX_FILE_BYTES // (1024 * 1024)} MB"
        )
    stored = await store_blob(pool, store, raw, content_type=_content_type(body.name))
    # The digest is an address, not a permission: the room gets its own `room_blobs` row so the
    # kernel can read these bytes during the run, and no other room can read them by guessing the
    # SHA-256.
    await pool.execute(
        "INSERT INTO room_blobs (room_key, sha256, display_name, content_type, size_bytes, created_by) "
        "VALUES ($1, $2, $3, $4, $5, $6) "
        "ON CONFLICT (room_key, sha256) DO UPDATE SET display_name = excluded.display_name",
        str(room["id"]),
        stored["sha256"],
        body.name[:200],
        _content_type(body.name)[:200],
        int(stored["size"]),
        principal.subject[:200],
    )
    return {
        "bb": f"bb://sha256/{stored['sha256']}",
        "name": body.name,
        "sha256": stored["sha256"],
        "size": stored["size"],
    }


@router.get("/{room_id}/preflight")
async def preflight(
    room_id: str,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """What this trial needs before it can run: declared inputs, which are required, and its steps.

    The kernel answers, not this module: it owns the document format, and a second parser here
    would disagree with it. A document the kernel would refuse comes back as a 422 with its
    message, so the form can show the problem before Run.
    """
    pool = request.app.state.pool
    await _room_for_caller(pool, room_id, principal.subject)
    document = await pool.fetchrow(
        "SELECT procedure_md, goal_md FROM trial_documents WHERE room_id = $1::uuid", room_id
    )
    if document is None:
        raise HTTPException(status_code=409, detail="this room has no documents to run")
    response = await _kernel_call(
        "POST",
        "/api/rooms/preflight",
        subject=principal.subject,
        tenant=principal.tenant_id or principal.subject,
        json_body={
            "procedure": document["procedure_md"],
            "procedure_path": "trial.procedure.md",
            "goal": document["goal_md"],
            "goal_path": "trial.goal.md" if document["goal_md"] else None,
        },
    )
    return _forward(response)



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


class RunInputs(BaseModel):
    """The values the procedure declares. Keys are the document's `## Inputs` keys."""

    inputs: dict[str, Any] = Field(default_factory=dict)
    #: The paid output this run is drawing on, when there is one. Its measured tier carries the hard
    #: input cap (docs/blinkit/slice05spec.md 3.8): a purchase bought as "25 pages" must not run a
    #: 60-page file, and the refusal has to happen before anything spends.
    purchase_id: Optional[str] = None


@router.post("/{room_id}/run")
async def run_trial(
    room_id: str,
    request: Request,
    body: Optional[RunInputs] = None,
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

    # The cap, before any kernel call: measure the same way the tier was priced, and fail closed.
    values = dict(body.inputs) if body else {}
    if body and body.purchase_id:
        purchase = await pool.fetchrow(
            """SELECT size_limit, measure FROM procedure_purchases
                WHERE id = $1::uuid AND buyer_user_id::text = $2 AND status = 'paid'""",
            str(body.purchase_id), str(principal.subject))
        if purchase is None:
            raise HTTPException(status_code=404, detail="no such paid output for you")
        if purchase["size_limit"] is not None:
            from app.services import way_tiers

            text = "\n".join(str(v) for _, v in sorted(values.items()) if isinstance(v, str) and v.strip())
            measured = way_tiers.run_size(purchase["measure"] or "words", task=text, step_inputs=values)
            limit = float(purchase["size_limit"])
            if measured > limit:
                raise HTTPException(status_code=422, detail={
                    "code": "InputExceedsTier",
                    "message": f"this input is {measured:g} {purchase['measure']}; this output was bought for "
                               f"up to {limit:g}",
                    "measured": measured, "size_limit": limit, "unit": purchase["measure"],
                    "upgrade_tier": None,
                })

    payload = {
        "procedure": document["procedure_md"],
        "procedure_path": "trial.procedure.md",
        "goal": document["goal_md"],
        "goal_path": "trial.goal.md",
        "owner_id": principal.subject,
        "tenant_id": principal.tenant_id or principal.subject,
        "room_id": room_id,
        # The values the form collected. The kernel seeds the blackboard from these before the
        # first step runs, so a step that reads `$.invoice_text` finds it instead of failing with
        # "no such path".
        "inputs": values,
    }
    response = await _kernel_call(
        "POST",
        "/api/rooms",
        json_body=payload,
        subject=principal.subject,
        tenant=principal.tenant_id or principal.subject,
    )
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
