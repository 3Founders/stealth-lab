"""The authenticated bridge from a Trial room to the kernel's execution room.

A Trial room is a Postgres room (membership, events, access) that points at a kernel run
(`rooms.way_run_id`). Everything the browser edits — a field, a revision, a human answer — is a call
on the kernel's own API, and this module is the only place that holds the kernel URL. The browser
never talks to the kernel directly: the kernel has no user authentication of its own, and putting it
on a public origin would hand every room to anyone who found it.

Two rules this file exists to enforce:

* **Membership first.** Every route checks `room_members` for the caller before it forwards
  anything. The kernel's own ACL is a second line, not the first.
* **A stale edit is a 409, not a lost edit.** The kernel refuses an edit made against a revision the
  run has left; that refusal is passed through with its current revision so the client can merge.
"""

from __future__ import annotations

import os
from typing import Any, Optional
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.api.deps import require_authenticated_user
from app.services.auth_context import AuthContext
from app.services.object_storage import get_store, sha256_hex

router = APIRouter(prefix="/v1/rooms", tags=["trial-canvas"])


def _kernel() -> str:
    return (os.environ.get("HTN_KERNEL_URL") or "http://127.0.0.1:8080").rstrip("/")


async def _room_for_caller(pool: Any, room_id: str, subject: str) -> dict[str, Any]:
    row = await pool.fetchrow(
        "SELECT r.id, r.room_type, r.way_run_id, r.owner_sub, r.source_github_url, "
        "       r.source_commit_sha, r.source_spdx "
        "  FROM rooms r "
        "  JOIN room_members m ON m.room_id = r.id "
        " WHERE r.id = $1::uuid AND m.member_sub = $2 AND m.removed_at IS NULL AND r.deleted_at IS NULL",
        room_id,
        subject,
    )
    if row is None:
        # The same answer for "no such room" and "not yours": a room id must not be an oracle.
        raise HTTPException(status_code=404, detail="no such room")
    return dict(row)


def _run_id(room: dict[str, Any]) -> str:
    run_id = room.get("way_run_id")
    if not run_id:
        raise HTTPException(
            status_code=409,
            detail="this room has no execution yet; start one with POST /v1/trials/{id}/run",
        )
    return str(run_id)


async def _kernel_call(
    method: str, path: str, *, json_body: Optional[dict] = None, accept: str = "application/json"
) -> httpx.Response:
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            return await client.request(
                method, f"{_kernel()}{path}", json=json_body, headers={"Accept": accept}
            )
    except httpx.HTTPError as error:
        raise HTTPException(
            status_code=502, detail=f"the execution kernel is unreachable: {error}"
        ) from error


def _forward(response: httpx.Response) -> Response:
    """Pass the kernel's answer through, including a 409 and the revision it carries."""
    if response.status_code >= 500:
        raise HTTPException(status_code=502, detail=response.text[:400] or "the kernel failed")
    content_type = response.headers.get("content-type", "application/json")
    return Response(content=response.content, status_code=response.status_code, media_type=content_type)


@router.get("/{room_id}/canvas")
async def canvas(
    room_id: str,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """The kernel's `workspace.html` for this room's run, as the raw document."""
    room = await _room_for_caller(request.app.state.pool, room_id, principal.subject)
    run_id = _run_id(room)
    response = await _kernel_call("GET", f"/rooms/{quote(run_id)}", accept="text/html")
    return _forward(response)


@router.get("/{room_id}/canvas/document")
async def canvas_document(
    room_id: str,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """`snapshot_json()` — the blackboard as data, for the React editor."""
    room = await _room_for_caller(request.app.state.pool, room_id, principal.subject)
    run_id = _run_id(room)
    response = await _kernel_call("GET", f"/api/rooms/{quote(run_id)}")
    return _forward(response)


class FieldEdit(BaseModel):
    key: str = Field(min_length=1, max_length=200)
    value: Any = None
    base_revision: Optional[int] = Field(default=None, ge=0)
    editor: Optional[str] = Field(default=None, max_length=80)


class FieldEdits(BaseModel):
    #: One edit, or several applied in order against the same base revision.
    edits: list[FieldEdit] = Field(min_length=1, max_length=20)
    base_revision: Optional[int] = Field(default=None, ge=0)


@router.patch("/{room_id}/canvas/fields")
async def canvas_fields(
    room_id: str,
    body: FieldEdits,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Apply edits against a base revision. A stale base is the kernel's 409, passed through."""
    room = await _room_for_caller(request.app.state.pool, room_id, principal.subject)
    run_id = _run_id(room)
    if room.get("owner_sub") != principal.subject:
        raise HTTPException(status_code=403, detail="only the room's owner may edit the blackboard")

    last: Optional[httpx.Response] = None
    for edit in body.edits:
        payload = {
            "key": edit.key,
            "value": edit.value,
            "base_revision": edit.base_revision if edit.base_revision is not None else body.base_revision,
            "editor": edit.editor or f"human:{principal.subject[:24]}",
        }
        last = await _kernel_call("PATCH", f"/api/rooms/{quote(run_id)}/fields", json_body=payload)
        if last.status_code >= 400:
            return _forward(last)
    assert last is not None
    return _forward(last)


class HumanAnswer(BaseModel):
    callback_id: str = Field(min_length=8, max_length=200)
    payload: Any = None


@router.post("/{room_id}/canvas/steps/{coord}/human-callback")
async def canvas_callback(
    room_id: str,
    coord: str,
    body: HumanAnswer,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    room = await _room_for_caller(request.app.state.pool, room_id, principal.subject)
    run_id = _run_id(room)
    response = await _kernel_call(
        "POST",
        f"/api/rooms/{quote(run_id)}/steps/{quote(coord)}/human-callback",
        json_body={"callback_id": body.callback_id, "payload": body.payload},
    )
    return _forward(response)


@router.post("/{room_id}/blobs")
async def put_blob(
    room_id: str,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
    name: str = "upload.bin",
):
    """Upload an arbitrary file into the room's blob space.

    The bytes go to object storage, the digest is the name (`bb://sha256/<hex>`), and a
    `generated_files` row records who put it there — so the same file uploaded twice costs one
    object and one row.
    """
    room = await _room_for_caller(request.app.state.pool, room_id, principal.subject)
    store = get_store()
    if store is None:
        raise HTTPException(status_code=503, detail="object storage is not configured")
    data = await request.body()
    if not data:
        raise HTTPException(status_code=400, detail="an empty file is not a file")
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="the file is over 25 MB")

    content_type = request.headers.get("content-type") or "application/octet-stream"
    sha, locator = await store.put(data, content_type=content_type)
    if sha256_hex(data) != sha:
        raise HTTPException(status_code=500, detail="the store returned a digest that does not match")
    pool = request.app.state.pool
    await pool.execute(
        "INSERT INTO generated_files (disk_path, display_name, content_type, scope_key) "
        "VALUES ($1, $2, $3, $4)",
        locator,
        name[:200],
        content_type,
        f"room:{room['id']}",
    )
    return {
        "bb_uri": f"bb://sha256/{sha}",
        "sha256": sha,
        "size": len(data),
        "content_type": content_type,
        "url": f"/v1/rooms/{room_id}/blobs/{sha}",
    }


@router.get("/{room_id}/blobs/{sha}")
async def get_blob(
    room_id: str,
    sha: str,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    room = await _room_for_caller(request.app.state.pool, room_id, principal.subject)
    store = get_store()
    if store is None:
        raise HTTPException(status_code=503, detail="object storage is not configured")
    pool = request.app.state.pool
    locator = await pool.fetchval(
        "SELECT locator FROM raw_objects WHERE sha256 = $1", sha
    )
    if locator is None:
        raise HTTPException(status_code=404, detail="no such blob")
    data = await store.get(locator)
    if sha256_hex(data) != sha:
        raise HTTPException(status_code=500, detail="the stored bytes do not match their digest")
    return Response(content=data, media_type="application/octet-stream")
