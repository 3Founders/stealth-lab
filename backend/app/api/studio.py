"""Creator Studio's rollout endpoints (docs/blinkit/slice07spec.md).

`procedure_rollouts` is the durable record of a shadow replay or a micro-canary: the kernel reads it,
the product writes it here, so a rollout survives a kernel restart instead of living in ephemeral
kernel SQLite.
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.deps import AuthenticatedPrincipal, require_authenticated_user

router = APIRouter(prefix="/v1/studio", tags=["studio"])

STAGES = ("shadow_replay", "micro_canary", "stable", "rolled_back")


async def get_pool(request: Request):
    return request.app.state.pool


class RolloutBody(BaseModel):
    stage: str = Field(pattern="^(shadow_replay|micro_canary|stable|rolled_back)$")
    canary_pct: int = Field(default=100, ge=0, le=100)
    shadow_report: Optional[dict[str, Any]] = None


async def _owned(pool: Any, procedure_row_id: str, subject: str) -> dict[str, Any]:
    row = await pool.fetchrow(
        "SELECT id::text AS id, owner_id, achieves_goal_id::text AS goal_id FROM procedures "
        " WHERE id = $1::uuid", str(procedure_row_id))
    if row is None:
        raise HTTPException(404, "no such Way")
    if str(row["owner_id"] or "") != str(subject):
        raise HTTPException(403, "only the Way's creator may change its rollout")
    return dict(row)


@router.get("/rollouts/{procedure_row_id}")
async def read_rollout(
    procedure_row_id: str,
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
):
    way = await _owned(pool, procedure_row_id, principal.subject)
    row = await pool.fetchrow(
        """SELECT procedure_row_id::text AS procedure_row_id, goal_id::text AS goal_id, stage,
                  canary_pct, shadow_report, updated_at
             FROM procedure_rollouts WHERE procedure_row_id = $1::uuid""", str(procedure_row_id))
    return dict(row) if row is not None else {"procedure_row_id": way["id"], "goal_id": way["goal_id"],
                                              "stage": "stable", "canary_pct": 100,
                                              "shadow_report": None}


@router.post("/rollouts/{procedure_row_id}")
@router.patch("/rollouts/{procedure_row_id}")
async def write_rollout(
    procedure_row_id: str,
    body: RolloutBody,
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
):
    way = await _owned(pool, procedure_row_id, principal.subject)
    row = await pool.fetchrow(
        """INSERT INTO procedure_rollouts (procedure_row_id, goal_id, stage, canary_pct, shadow_report)
           VALUES ($1::uuid, $2::uuid, $3, $4, $5::jsonb)
           ON CONFLICT (procedure_row_id) DO UPDATE
             SET stage = EXCLUDED.stage, canary_pct = EXCLUDED.canary_pct,
                 shadow_report = COALESCE(EXCLUDED.shadow_report, procedure_rollouts.shadow_report),
                 updated_at = now()
           RETURNING procedure_row_id::text AS procedure_row_id, stage, canary_pct,
                     shadow_report, updated_at""",
        str(procedure_row_id), way.get("goal_id"), body.stage, int(body.canary_pct),
        __import__("json").dumps(body.shadow_report) if body.shadow_report else None)
    return dict(row)


# ---------------------------------------------------------------------------
# Slice 32 — Built-In `/studio` AI Procedure Assistant (Low-Limit Free Tier)
# ---------------------------------------------------------------------------


class StudioAssistantMessage(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(min_length=1, max_length=4096)


class StudioAssistantRequest(BaseModel):
    messages: list[StudioAssistantMessage] = Field(min_length=1, max_length=6)
    procedure_md: str = Field(default="", max_length=24576)
    goal_md: Optional[str] = Field(default=None, max_length=8192)


@router.get("/assistant/quota")
async def studio_assistant_quota(
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
):
    """Return the signed-in creator's remaining daily free Studio AI Assistant turns."""
    from app.services import studio_assistant

    return await studio_assistant.get_user_quota(pool, user_id=str(principal.subject))


@router.post("/assistant")
async def studio_assistant_chat(
    body: StudioAssistantRequest,
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
):
    """Draft or edit `procedure.md` / `goal.md` with compiler-in-the-loop preflight and low free limits."""
    from app.services import studio_assistant

    return await studio_assistant.run_studio_assistant(
        pool,
        user_id=str(principal.subject),
        messages=[{"role": m.role, "content": m.content} for m in body.messages],
        procedure_md=body.procedure_md,
        goal_md=body.goal_md,
    )
