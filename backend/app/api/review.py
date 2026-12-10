"""The Human Review Queue API (docs/blinkit/slice06spec.md).

HTTP only: identity, status codes and the shape of each answer. The decisions live in
`app/services/human_jobs.py`, which is where they can be tested without a request.
"""
from __future__ import annotations

from typing import Any, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.api.deps import AuthenticatedPrincipal, require_authenticated_user, require_scopes
from app.services import auth_context as _ac
from app.services import human_jobs

router = APIRouter(prefix="/v1/review", tags=["review"])


async def get_pool(request: Request):
    return request.app.state.pool

admin = APIRouter(prefix="/v1/admin", tags=["admin"])


class AnswerBody(BaseModel):
    payload: dict[str, Any] = Field(default_factory=dict)
    note: str = ""


class ReviewerBody(BaseModel):
    subject: str = Field(min_length=1)
    display_name: str = ""
    max_tier: str = "normal"


async def _deliver_to_kernel(request: Request, principal: AuthenticatedPrincipal):
    """Resume the room's suspended step as the reviewer.

    The reviewer does not own the room; they are allowed because `claim` granted them a
    `way_run_acl` row. The gateway still forwards their subject, so the kernel's own ACL is the
    second line rather than being bypassed.
    """
    from app.api import room_canvas

    async def deliver(answer: dict[str, Any]) -> bool:
        job = answer["job"]
        run_id = str(job["run_id"])
        coord = str(job["coord"])
        body = {"callback_id": job.get("callback_id") or "", "payload": answer["payload"]}
        try:
            response = await room_canvas._kernel_call(
                "POST", f"/api/rooms/{quote(run_id)}/steps/{quote(coord)}/human-callback",
                json_body=body, subject=principal.subject,
                tenant=principal.tenant_id or principal.subject)
        except Exception:  # noqa: BLE001 -- unreachable kernel is a retryable refusal, not a 500
            raise HTTPException(502, "the execution kernel is unreachable; the job is still yours to retry")
        if response.status_code in (200, 202):
            return True
        if response.status_code in (409, 401, 403):
            detail = (response.text or "")[:300]
            raise HTTPException(409, f"the kernel refused this answer: {detail}")
        raise HTTPException(502, f"the kernel answered {response.status_code}; the job is still yours")

    return deliver


@router.get("/jobs")
async def open_jobs(
    request: Request,
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
    limit: int = Query(default=25, ge=1, le=100),
):
    tier = await human_jobs.tier_for(pool, principal.subject)
    return {"jobs": await human_jobs.list_open(pool, limit=limit, max_tier=tier), "tier": tier}


@router.get("/mine")
async def my_jobs(
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
    limit: int = Query(default=25, ge=1, le=100),
):
    return {"jobs": await human_jobs.mine(pool, subject=principal.subject, limit=limit)}


@router.get("/jobs/{job_id}")
async def one_job(
    job_id: str,
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
):
    job = await human_jobs.get(pool, job_id)
    if job is None:
        raise HTTPException(404, "no such job")
    if job.get("claimed_by") not in (None, principal.subject) and job["status"] == "claimed":
        # An open or answered job is readable; somebody else's live claim is not.
        raise HTTPException(403, "another reviewer is working this job")
    return job


@router.post("/jobs/{job_id}/claim")
async def claim_job(
    job_id: str,
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
):
    tier = await human_jobs.tier_for(pool, principal.subject)
    try:
        return await human_jobs.claim(pool, job_id=job_id, subject=principal.subject, max_tier=tier)
    except human_jobs.ReviewError as exc:
        raise HTTPException(exc.status_code, str(exc))


@router.post("/jobs/{job_id}/release")
async def release_job(
    job_id: str,
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
):
    job = await human_jobs.get(pool, job_id)
    if job is None:
        raise HTTPException(404, "no such job")
    if job["status"] != "claimed" or job.get("claimed_by") != principal.subject:
        raise HTTPException(409, "this job is not claimed by you")
    await pool.execute(
        """UPDATE human_jobs SET status = 'open', claimed_by = NULL, claimed_at = NULL,
                  claim_expires_at = NULL, updated_at = now()
            WHERE id = $1::uuid AND claimed_by = $2""", str(job_id), principal.subject)
    return {"job_id": job_id, "status": "open"}


@router.post("/jobs/{job_id}/answer")
async def answer_job(
    job_id: str,
    body: AnswerBody,
    request: Request,
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
):
    try:
        return await human_jobs.answer(
            pool, job_id=job_id, subject=principal.subject, payload=body.payload, note=body.note,
            deliver=await _deliver_to_kernel(request, principal))
    except human_jobs.ReviewError as exc:
        raise HTTPException(exc.status_code, str(exc))


@router.get("/verifications")
async def verifications(
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
    limit: int = Query(default=25, ge=1, le=100),
):
    return {"ways": await human_jobs.list_verifications(pool, limit=limit)}


@router.post("/verifications/{procedure_row_id}/claim")
async def claim_verification(
    procedure_row_id: str,
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
    payout_cap_paise: Optional[int] = Query(default=None, ge=0),
):
    try:
        return await human_jobs.claim_verification(
            pool, procedure_row_id=procedure_row_id, subject=principal.subject,
            payout_cap_paise=payout_cap_paise)
    except human_jobs.ReviewError as exc:
        raise HTTPException(exc.status_code, str(exc))


@admin.post("/reviewers", dependencies=[Depends(require_scopes(_ac.ADMIN_OPS))])
async def add_reviewer(body: ReviewerBody, pool=Depends(get_pool)):
    try:
        return await human_jobs.register_reviewer(
            pool, subject=body.subject, display_name=body.display_name, max_tier=body.max_tier)
    except human_jobs.ReviewError as exc:
        raise HTTPException(exc.status_code, str(exc))
