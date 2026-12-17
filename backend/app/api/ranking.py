"""Slice 28 — Typed HTTP APIs for the 4 ranking surfaces + telemetry ingestion.

Automatically reads/writes Postgres via `app.services.ranking_pg` when `request.app.state.pool`
is present (and no `ranking_catalog` test override is attached).
"""
from __future__ import annotations

import os
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.api.deps import AuthenticatedPrincipal, optional_authenticated_user
from app.services import ranking_pg
from app.services.discussions import DiscussionError
from app.services.ranking_surfaces import (
    rank_goal_directory,
    rank_goal_procedures,
    rank_social_feed,
    suggest_studio_children,
)
from app.services.ranking_telemetry import Cohort, InMemoryTelemetryStore

router = APIRouter(prefix="/v1/ranking", tags=["ranking"])

_DEFAULT_TELEMETRY = InMemoryTelemetryStore()


def _telemetry(request: Request) -> InMemoryTelemetryStore:
    s = getattr(request.app.state, "ranking_telemetry", None)
    return s if isinstance(s, InMemoryTelemetryStore) else _DEFAULT_TELEMETRY


def _pool(request: Request) -> Any:
    if getattr(request.app.state, "ranking_catalog", None) is not None:
        return None
    return getattr(request.app.state, "pool", None)


def _catalog(request: Request) -> dict[str, Any]:
    return getattr(request.app.state, "ranking_catalog", None) or {}


class StudioSuggestIn(BaseModel):
    parent_procedure_id: str = Field(min_length=1, max_length=120)
    draft_revision: int = Field(ge=0)
    step_intent: str = Field(default="", max_length=1000)
    upstream_guaranteed_inputs: dict[str, str] = Field(default_factory=dict)
    upstream_conditional_inputs: dict[str, str] = Field(default_factory=dict)
    downstream_needed_outputs: list[str] = Field(default_factory=list)
    parent_price_paise: int = Field(default=0, ge=0)
    parent_depth: int = Field(default=1, ge=1, le=10)
    sweep_fanout: int = Field(default=1, ge=1, le=100)
    locator_scheme: Literal["proc", "way"] = "proc"
    limit: int = Field(default=10, ge=1, le=30)


class TelemetryEventIn(BaseModel):
    event_id: str = Field(min_length=1, max_length=120)
    request_id: str = Field(min_length=1, max_length=120)
    surface: str = Field(min_length=1, max_length=60)
    subject_type: str = Field(min_length=1, max_length=40)
    subject_id: str = Field(min_length=1, max_length=120)
    event_kind: str = Field(min_length=1, max_length=60)
    viewer_pseudo_id: str = Field(min_length=1, max_length=120)
    policy_version: str = Field(default="slice28.v1", max_length=40)
    experiment_flag: Optional[str] = Field(default=None, max_length=80)
    position: Optional[int] = Field(default=None, ge=0, le=500)
    cohort: Cohort = "customer"
    propensity: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    metadata: dict[str, Any] = Field(default_factory=dict)


@router.get("/feed")
async def get_feed(
    request: Request,
    q: str = Query(default="", max_length=300),
    limit: int = Query(default=20, ge=1, le=50),
    cursor: Optional[str] = Query(default=None),
    principal: Optional[AuthenticatedPrincipal] = Depends(optional_authenticated_user),
) -> dict[str, Any]:
    if os.environ.get("FEATURE_SLICE28_FEED", "1").strip().lower() in ("0", "false", "no"):
        raise HTTPException(503, detail={"code": "FEED_DISABLED", "message": "feed ranking flag is off"})
    pool = _pool(request)
    posts = await ranking_pg.fetch_feed_posts_pg(pool) if pool is not None else list(_catalog(request).get("posts") or [])
    try:
        return rank_social_feed(
            posts,
            viewer_id=principal.subject if principal else None,
            session_query=q,
            limit=limit,
            cursor=cursor,
        )
    except DiscussionError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code, "message": exc.message}) from exc


@router.get("/directory")
async def get_directory(
    request: Request,
    q: str = Query(default="", max_length=300),
    unresolved_only: bool = Query(default=False),
    limit: int = Query(default=20, ge=1, le=50),
    cursor: Optional[str] = Query(default=None),
) -> dict[str, Any]:
    pool = _pool(request)
    goals = await ranking_pg.fetch_goal_directory_pg(pool) if pool is not None else list(_catalog(request).get("goals") or [])
    try:
        return rank_goal_directory(
            goals,
            query=q,
            builder_filter_unresolved=unresolved_only,
            limit=limit,
            cursor=cursor,
        )
    except DiscussionError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code, "message": exc.message}) from exc


@router.get("/goals/{goal_id}/procedures")
async def get_goal_procedures(
    goal_id: str,
    request: Request,
    preset: Literal["default", "reliability", "cheapest", "fastest"] = Query(default="default"),
    exclude_procedure_id: Optional[str] = Query(default=None),
    limit: int = Query(default=20, ge=1, le=50),
    cursor: Optional[str] = Query(default=None),
) -> dict[str, Any]:
    pool = _pool(request)
    if pool is not None:
        goal, candidates = await ranking_pg.fetch_goal_procedures_pg(pool, goal_id)
    else:
        cat = _catalog(request)
        goal = (cat.get("goals_by_id") or {}).get(goal_id) or {"goal_id": goal_id, "mandatory_outputs": []}
        candidates = [p for p in (cat.get("procedures") or []) if p.get("goal_id") == goal_id]
    try:
        return rank_goal_procedures(
            goal,
            candidates,
            preset=preset,
            exclude_procedure_id=exclude_procedure_id,
            limit=limit,
            cursor=cursor,
        )
    except DiscussionError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code, "message": exc.message}) from exc


@router.post("/studio/suggest-children")
async def post_studio_suggest_children(
    body: StudioSuggestIn,
    request: Request,
) -> dict[str, Any]:
    pool = _pool(request)
    if pool is not None:
        candidates, dep_graph = await ranking_pg.fetch_studio_candidates_pg(pool)
    else:
        cat = _catalog(request)
        candidates = list(cat.get("procedures") or [])
        dep_graph = dict(cat.get("dep_graph") or {})
    return suggest_studio_children(
        parent_procedure_id=body.parent_procedure_id,
        draft_revision=body.draft_revision,
        step_intent=body.step_intent,
        upstream_guaranteed_inputs=body.upstream_guaranteed_inputs,
        upstream_conditional_inputs=body.upstream_conditional_inputs,
        downstream_needed_outputs=set(body.downstream_needed_outputs),
        parent_price_paise=body.parent_price_paise,
        parent_depth=body.parent_depth,
        sweep_fanout=body.sweep_fanout,
        candidates=candidates,
        dep_graph=dep_graph,
        locator_scheme=body.locator_scheme,
        limit=body.limit,
    )


@router.post("/events", status_code=202)
async def post_ranking_event(
    body: TelemetryEventIn,
    request: Request,
) -> dict[str, Any]:
    pool = _pool(request)
    if pool is not None:
        return await ranking_pg.ingest_ranking_event_pg(pool, body.model_dump())
    try:
        return _telemetry(request).ingest(**body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, detail={"code": "INVALID_EVENT", "message": str(exc)}) from exc
