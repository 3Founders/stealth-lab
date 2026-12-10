"""Discovery cards API (docs/blinkit/slice09spec.md).

HTTP only. The ranking lives in `app/services/recommendations.py`; this is the 500 ms budget, the
room-membership check and the event shape.
"""
from __future__ import annotations

import asyncio
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.api.deps import AuthenticatedPrincipal, require_authenticated_user
from app.services import ads as ads_service
from app.services import recommendations as recs

router = APIRouter(prefix="/v1", tags=["recommendations"])

#: The room-open budget. A recommendation list is an enhancement: past 500 ms the pane draws without
#: it rather than waiting.
BUDGET_MS = 500


async def get_pool(request: Request):
    return request.app.state.pool


class EventBody(BaseModel):
    event_kind: str = Field(pattern="^(shown|clicked|started)$")
    recommended_id: Optional[str] = None
    source_room_id: Optional[str] = None
    source_goal_id: Optional[str] = None
    creator_user_id: Optional[str] = None
    reason_tag: str = ""
    position: int = 0
    exploration_slot: bool = False


@router.get("/rooms/{room_id}/recommendations")
async def room_recommendations(
    room_id: str,
    request: Request,
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
    limit: int = Query(default=recs.DEFAULT_LIMIT, ge=1, le=12),
):
    """Cards for one room, within a hard 500 ms budget."""
    from app.api import room_canvas

    room = await room_canvas._room_for_caller(pool, room_id, principal.subject)

    async def compute() -> dict[str, Any]:
        return await recs.for_room(
            pool, room=room, viewer_sub=principal.subject, limit=limit,
            ads_enabled=ads_service.ads_enabled(),
            ad_free=bool(getattr(principal, "ad_free", False)))

    try:
        return await asyncio.wait_for(compute(), timeout=BUDGET_MS / 1000.0)
    except (asyncio.TimeoutError, Exception):  # noqa: BLE001 -- a suggestion must never break the room
        return {"items": [], "sponsored": None}


@router.post("/recommendations/events", status_code=202)
async def recommendation_event(
    body: EventBody,
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
):
    try:
        await recs.record_event(
            pool, event_kind=body.event_kind, viewer_sub=principal.subject,
            recommended_id=body.recommended_id, source_room_id=body.source_room_id,
            source_goal_id=body.source_goal_id, creator_user_id=body.creator_user_id,
            reason_tag=body.reason_tag, position=body.position, exploration_slot=body.exploration_slot)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"recorded": True}
