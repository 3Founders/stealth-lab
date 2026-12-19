"""The kernel's side door to a room's blobs.

`bb://sha256/<hex>` is a value a `workspace.html` field holds. When a step produces a PDF, a deck or
a video, the bytes live in object storage and the field holds the digest. The kernel has to be able
to resolve that digest while it runs, and it must not be able to resolve somebody else's.

## Why this is a separate router from `/v1/rooms/{id}/blobs`

`/v1/...` is for a person: it authenticates a Supabase session and checks `room_members`. The kernel
has no session and no membership; it has a shared secret. Mixing the two on one route is how the
weaker check ends up guarding the stronger operation.

## Why the key is resolved, not trusted

`room_blobs.room_key` is the product's `rooms.id`, because that exists before a run does (a trial
file is attached before `POST /run`). The kernel only knows its own room key, which is the product's
`rooms.way_run_id`. So this endpoint accepts either and resolves one to the other, and then the
authorization check is the same single row it always was:

    EXISTS (SELECT 1 FROM room_blobs WHERE room_key = <rooms.id> AND sha256 = <digest>)

A digest is content-addressed and shared between rooms, so **knowing it must never grant a read**.
That is the whole reason this table exists.

## Honest limit

A shared secret is a bearer token: whoever holds it can name any room. That is the same posture as
`X-HTN-Subject` - the kernel's model is "the gateway authenticated, the kernel enforces what it is
told" - and it is why the secret must be a deployment secret, rotated like one, and never sent to a
browser. It is not mTLS, and this module does not claim it is.
"""

from __future__ import annotations

import os
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request, Response

from app.services.object_storage import get_store, sha256_hex, store_blob

router = APIRouter(prefix="/internal/blobs", tags=["internal-blobs"], include_in_schema=False)

MAX_BLOB_BYTES = 64 * 1024 * 1024


def _expected_token() -> Optional[str]:
    from app.api.internal_auth import current_internal_token

    return current_internal_token()


def _require_kernel(request: Request) -> None:
    """Refuse anything that is not the kernel.

    With no token configured this endpoint is closed rather than open: an unauthenticated blob
    reader is a data leak, and "nobody configured it" is not a reason to hand one out. The kernel
    only calls this route when it has a gateway configured, which implies a token. Any configured
    key is accepted (`current,previous`) so a rotation does not break the kernel mid-deploy.
    """
    from app.api.internal_auth import internal_tokens, token_matches

    if not internal_tokens():
        raise HTTPException(status_code=503, detail="HTN_INTERNAL_TOKEN is not configured")
    if not token_matches(request.headers.get("x-htn-internal-token") or ""):
        raise HTTPException(status_code=401, detail="the internal token does not match")


async def _room_id(pool: Any, room_key: str) -> str:
    """Resolve a product room id or a kernel room key to the product room id using indexed lookups (Slice 37.11)."""
    import uuid as _uuid

    row = None
    try:
        _uuid.UUID(str(room_key))
        row = await pool.fetchrow("SELECT id::text AS id FROM rooms WHERE id = $1::uuid", str(room_key))
    except ValueError:
        row = None
    if row is None:
        row = await pool.fetchrow("SELECT id::text AS id FROM rooms WHERE way_run_id = $1", str(room_key))
    if row is None:
        raise HTTPException(status_code=404, detail="no such room")
    return row["id"]


@router.get("/{room_key}/{sha256}")
async def read_blob(room_key: str, sha256: str, request: Request) -> Response:
    """The bytes, if this room may read this digest."""
    _require_kernel(request)
    if len(sha256) != 64 or any(c not in "0123456789abcdef" for c in sha256.lower()):
        raise HTTPException(status_code=400, detail="a digest is 64 hex characters")
    store = get_store()
    if store is None:
        raise HTTPException(status_code=503, detail="object storage is not configured")
    pool = request.app.state.pool
    room_id = await _room_id(pool, room_key)

    row = await pool.fetchrow(
        "SELECT r.locator, COALESCE(b.content_type, r.content_type, 'application/octet-stream') AS content_type "
        "  FROM room_blobs b "
        "  JOIN raw_objects r ON r.sha256 = b.sha256 "
        " WHERE b.room_key = $1 AND b.sha256 = $2",
        room_id,
        sha256,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="no such blob")
    data = await store.get(row["locator"])
    if sha256_hex(data) != sha256:
        raise HTTPException(status_code=500, detail="the stored bytes do not match their digest")
    return Response(content=data, media_type=row["content_type"])


@router.post("/{room_key}")
async def write_blob(room_key: str, request: Request) -> dict:
    """Store bytes the kernel produced (a step's PDF, deck, image) and authorise this room for them.

    The kernel uses this when `HTN_BLOB_GATEWAY` is set, so a produced artefact lands in the same
    place an uploaded one does. Without it the kernel would keep a second, sealed copy in Postgres
    and the product would never see the file.
    """
    _require_kernel(request)
    store = get_store()
    if store is None:
        raise HTTPException(status_code=503, detail="object storage is not configured")
    data = await request.body()
    if not data:
        raise HTTPException(status_code=400, detail="an empty blob is not a blob")
    if len(data) > MAX_BLOB_BYTES:
        raise HTTPException(status_code=413, detail="a blob is at most 64 MiB")
    content_type = request.headers.get("content-type") or "application/octet-stream"
    pool = request.app.state.pool
    room_id = await _room_id(pool, room_key)

    stored = await store_blob(pool, store, data, content_type=content_type)
    await pool.execute(
        "INSERT INTO room_blobs (room_key, sha256, display_name, content_type, size_bytes, created_by) "
        "VALUES ($1, $2, $3, $4, $5, $6) "
        "ON CONFLICT (room_key, sha256) DO UPDATE SET content_type = excluded.content_type",
        room_id,
        stored["sha256"],
        "",
        content_type[:200],
        int(stored["size"]),
        "kernel",
    )
    return {
        "uri": f"bb:sha256/{stored['sha256']}",
        "sha256": stored["sha256"],
        "digest": stored["sha256"],
        "size": stored["size"],
        "content_type": content_type,
    }
