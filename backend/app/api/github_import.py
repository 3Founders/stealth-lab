"""Import a GitHub repository into a Trial room, and let its owner claim the royalty.

The licence gate lives in `services/github_importer.py`; this module is the HTTP edge: parse the
body, resolve the caller, call the service, and translate a refusal into the status the caller can
act on (`403 LICENSE_REQUIRED` is a real answer here, not a generic failure).
"""

from __future__ import annotations

import os
from typing import Literal, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.deps import require_authenticated_user
from app.config import settings
from app.services import github_importer as importer
from app.services import rooms as rooms_service
from app.services.auth_context import AuthContext
from app.services.object_storage import get_store, store_blob

router = APIRouter(prefix="/v1", tags=["import"])


class ImportRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2048)
    mode: Literal["trial", "publish_way"] = "trial"
    preferred_sandbox: Literal["agent37", "daytona", "docker"] = "agent37"


def _store():
    store = get_store()
    if store is None:
        raise HTTPException(
            status_code=503,
            detail="object storage is not configured, so a repository snapshot cannot be frozen",
        )
    return store


@router.post("/import/github")
async def import_github(
    body: ImportRequest,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Freeze a repository at a commit and open a Trial room on it.

    Returns `202`-shaped content but a `201`: the room exists and is addressable the moment this
    returns; nothing has executed yet, and the trial's first step waits for a person.
    """
    pool = request.app.state.pool
    store = _store()
    client = importer.HttpGithubClient(os.environ.get("GITHUB_TOKEN"))
    try:
        result = await importer.import_github(
            pool,
            client=client,
            owner_sub=principal.subject,
            url=body.url,
            mode=body.mode,
            preferred_sandbox=body.preferred_sandbox,
            store_blob=lambda p, data, content_type="text/plain": store_blob(
                p, store, data, content_type=content_type
            ),
            create_room=rooms_service.create_room,
            model_endpoint=settings.kell_model_endpoint,
            model_name=settings.kell_model_name,
        )
    except importer.ImportRefused as refused:
        raise HTTPException(
            status_code=refused.status,
            detail={"code": refused.code, "message": str(refused)},
        ) from refused
    finally:
        await client.close()

    return {
        "room_id": result.room_id,
        "room_url": f"/chat?room={result.room_id}",
        "title": result.title,
        "commit_sha": result.commit_sha,
        "spdx": result.spdx,
        "ref_script_bb": result.ref_script_bb,
        "procedure_md": result.procedure_md,
        "goal_md": result.goal_md,
        "royalty_bps": result.royalty_bps,
        "publish_allowed": result.publish_allowed,
        "reason": result.reason,
        "step_executor": result.step_executor,
        "achieves_goal_id": result.achieves_goal_id,
        "goal_decision": result.goal_decision,
        "goal_candidates": result.goal_candidates,
    }


class ClaimRequest(BaseModel):
    repo: str = Field(min_length=3, max_length=200, description="owner/repo")
    royalty_bps: int = Field(ge=0, le=10000)
    price_per_run_inr: Optional[float] = Field(default=None, ge=0)
    #: The caller's GitHub OAuth token. Verified and discarded — never stored.
    github_token: str = Field(min_length=8)


@router.post("/github/claim")
async def claim(
    body: ClaimRequest,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Attach a royalty to a repository the caller administers.

    Ownership is checked against GitHub with the caller's own token, because a claim is a promise
    to pay a specific person and "I typed the repo name" is not evidence of it. The token is used
    once and not persisted: the account connection is the place a token belongs, and this route
    must not become a second one.
    """
    repo = body.repo.strip().strip("/").lower()
    if repo.count("/") != 1:
        raise HTTPException(status_code=400, detail="repo must be `owner/repo`")

    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.get(
            f"https://api.github.com/repos/{repo}",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {body.github_token}",
                "User-Agent": "kell-claim",
            },
        )
    if response.status_code in (401, 403):
        raise HTTPException(status_code=403, detail="GitHub refused that token")
    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="GitHub has no such repository")
    if response.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"GitHub answered {response.status_code}")

    body_json = response.json()
    permissions = body_json.get("permissions") or {}
    if not (permissions.get("admin") or permissions.get("maintain")):
        raise HTTPException(
            status_code=403,
            detail="only a repository admin or maintainer may claim its royalty",
        )

    pool = request.app.state.pool
    row = await pool.fetchrow(
        "INSERT INTO upstream_licences "
        "(github_repo, owner_user_id, claimed_at, royalty_bps, price_per_run_inr) "
        "VALUES ($1, $2::uuid, now(), $3, $4) "
        "ON CONFLICT (github_repo) DO UPDATE SET owner_user_id = excluded.owner_user_id, "
        "claimed_at = now(), royalty_bps = excluded.royalty_bps, "
        "price_per_run_inr = excluded.price_per_run_inr, updated_at = now() "
        "RETURNING id, github_repo, royalty_bps, price_per_run_inr, claimed_at",
        repo,
        principal.user_id,
        body.royalty_bps,
        body.price_per_run_inr,
    )
    return {
        "id": str(row["id"]),
        "github_repo": row["github_repo"],
        "royalty_bps": row["royalty_bps"],
        "price_per_run_inr": float(row["price_per_run_inr"]) if row["price_per_run_inr"] is not None else None,
        "claimed_at": row["claimed_at"].isoformat(),
    }
