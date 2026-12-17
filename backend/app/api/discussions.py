"""Slice 28 — Discriminated discussion HTTP API (`/v1/discussions/...`).

Automatically uses `PostgresDiscussionStore(request.app.state.pool)` in production/staging
and `InMemoryDiscussionStore` when running against isolated local test fixtures.
"""
from __future__ import annotations

import os
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.api.deps import AuthenticatedPrincipal, optional_authenticated_user, require_authenticated_user
from app.services.discussions import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    DiscussionError,
    InMemoryDiscussionStore,
    SortMode,
    SubjectType,
)
from app.services.discussions_pg import PostgresDiscussionStore

router = APIRouter(prefix="/v1/discussions", tags=["discussions"])

_FALLBACK_STORE = InMemoryDiscussionStore()


def discussions_enabled() -> bool:
    return os.environ.get("FEATURE_SLICE28_DISCUSSIONS", "1").strip().lower() not in ("0", "false", "no")


def _backend(request: Request) -> tuple[bool, Any]:
    """Return `(is_async_pg, store)` — prefers explicit test store override, else live Postgres pool."""
    override = getattr(request.app.state, "discussion_store", None)
    if isinstance(override, InMemoryDiscussionStore):
        return False, override
    pool = getattr(request.app.state, "pool", None)
    if pool is not None:
        return True, PostgresDiscussionStore(pool)
    return False, _FALLBACK_STORE


def _handle_err(exc: DiscussionError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail={"code": exc.code, "message": exc.message})


class CreateCommentIn(BaseModel):
    body: str = Field(min_length=1, max_length=8000)
    parent_id: Optional[str] = None
    procedure_version_id: Optional[str] = None
    idempotency_key: Optional[str] = Field(default=None, max_length=120)


class ReportIn(BaseModel):
    reason: str = Field(min_length=2, max_length=500)


@router.get("/{subject_type}/{subject_id}/roots")
async def list_thread_roots(
    subject_type: SubjectType,
    subject_id: str,
    request: Request,
    sort: SortMode = Query(default="best"),
    limit: int = Query(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    cursor: Optional[str] = Query(default=None),
    principal: Optional[AuthenticatedPrincipal] = Depends(optional_authenticated_user),
) -> dict[str, Any]:
    if not discussions_enabled():
        raise HTTPException(status_code=503, detail={"code": "DISCUSSIONS_DISABLED", "message": "discussions flag is off"})
    viewer = principal.subject if principal else None
    is_pg, store = _backend(request)
    try:
        kwargs = dict(subject_type=subject_type, subject_id=subject_id, viewer_id=viewer, sort=sort, limit=limit, cursor=cursor)
        return await store.list_roots(**kwargs) if is_pg else store.list_roots(**kwargs)
    except DiscussionError as exc:
        raise _handle_err(exc) from exc


@router.get("/{subject_type}/{subject_id}/roots/{root_id}/replies")
async def list_root_replies(
    subject_type: SubjectType,
    subject_id: str,
    root_id: str,
    request: Request,
    limit: int = Query(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    principal: Optional[AuthenticatedPrincipal] = Depends(optional_authenticated_user),
) -> dict[str, Any]:
    viewer = principal.subject if principal else None
    is_pg, store = _backend(request)
    try:
        kwargs = dict(subject_type=subject_type, subject_id=subject_id, root_id=root_id, viewer_id=viewer, limit=limit)
        return await store.list_children(**kwargs) if is_pg else store.list_children(**kwargs)
    except DiscussionError as exc:
        raise _handle_err(exc) from exc


@router.post("/{subject_type}/{subject_id}/comments", status_code=201)
async def create_comment(
    subject_type: SubjectType,
    subject_id: str,
    body: CreateCommentIn,
    request: Request,
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
) -> dict[str, Any]:
    if not discussions_enabled():
        raise HTTPException(status_code=503, detail={"code": "DISCUSSIONS_DISABLED", "message": "discussions flag is off"})
    is_pg, store = _backend(request)
    try:
        kwargs = dict(
            subject_type=subject_type,
            subject_id=subject_id,
            author_user_id=principal.subject,
            author_name=getattr(principal, "display_name", None) or "kell member",
            body=body.body,
            parent_id=body.parent_id,
            procedure_version_id=body.procedure_version_id,
            idempotency_key=body.idempotency_key,
        )
        return await store.create_comment(**kwargs) if is_pg else store.create_comment(**kwargs)
    except DiscussionError as exc:
        raise _handle_err(exc) from exc


@router.delete("/comments/{comment_id}")
async def delete_comment(
    comment_id: str,
    request: Request,
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
) -> dict[str, Any]:
    is_pg, store = _backend(request)
    try:
        return await store.delete_comment(comment_id, principal.subject) if is_pg else store.delete_comment(comment_id, principal.subject)
    except DiscussionError as exc:
        raise _handle_err(exc) from exc


@router.post("/comments/{comment_id}/vote")
async def vote_comment(
    comment_id: str,
    request: Request,
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
) -> dict[str, Any]:
    is_pg, store = _backend(request)
    try:
        return await store.toggle_helpful_vote(comment_id, principal.subject) if is_pg else store.toggle_helpful_vote(comment_id, principal.subject)
    except DiscussionError as exc:
        raise _handle_err(exc) from exc


@router.post("/comments/{comment_id}/report", status_code=202)
async def report_comment(
    comment_id: str,
    body: ReportIn,
    request: Request,
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
) -> dict[str, Any]:
    is_pg, store = _backend(request)
    try:
        return await store.report_comment(comment_id, principal.subject, body.reason) if is_pg else store.report_comment(comment_id, principal.subject, body.reason)
    except DiscussionError as exc:
        raise _handle_err(exc) from exc
