"""The kernel's authenticated door to a stored Way's `.procedure.md` (S10 §3.10).

Authors reference a nested Way with its normal HTTPS URL (`https://kell.org.in/way/<id>`), or legacy
`db://procedures/<id>`. Serving raw `procedure.md` publicly on `kell.org.in/way/<id>` would let anyone
scrape paid creator prompts; instead, `kell-kernel` resolves Kell Way URLs through this internal route
authenticated by `X-HTN-Internal-Token` and scoped to the caller in `X-HTN-Subject`.

Visibility is enforced here: a caller may only fetch a Way that is approved and public, or one they own.
Private or non-existent Ways both answer 404 so a document cannot enumerate another creator's private Ways.
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse

from app.api.internal_auth import internal_tokens, token_matches
from app.services import room_runs

router = APIRouter(prefix="/v1/internal/ways", tags=["internal"])


def _require_token(presented: Optional[str]) -> None:
    if not internal_tokens():
        raise HTTPException(
            status_code=503,
            detail={
                "code": "WAY_BRIDGE_CLOSED",
                "message": "HTN_INTERNAL_TOKEN is not set, so this endpoint refuses every call",
            },
        )
    if not token_matches(presented):
        raise HTTPException(
            status_code=401,
            detail={
                "code": "WAY_BRIDGE_UNAUTHORIZED",
                "message": "a valid internal token is required",
            },
        )


def _pool(request: Request) -> Any:
    pool = getattr(request.app.state, "pool", None)
    if pool is None:
        raise HTTPException(
            status_code=503,
            detail={"code": "WAY_BRIDGE_CLOSED", "message": "the server is starting"},
        )
    return pool


@router.get("/{way_id}/procedure.md")
async def get_way_procedure(
    way_id: str,
    request: Request,
    x_htn_internal_token: Optional[str] = Header(default=None, alias="X-HTN-Internal-Token"),
    x_htn_subject: Optional[str] = Header(default=None, alias="X-HTN-Subject"),
) -> PlainTextResponse:
    _require_token(x_htn_internal_token)
    pool = _pool(request)
    target = (way_id or "").strip()
    if not target:
        raise HTTPException(status_code=404, detail={"code": "WAY_NOT_FOUND", "message": "empty way id"})
    caller = (x_htn_subject or "").strip() or None

    row = await pool.fetchrow(
        """SELECT g.id::text AS submission_id,
                  g.parent_procedure_id::text AS parent_id
             FROM goal_submissions g
             JOIN procedures p ON p.id = g.parent_procedure_id
            WHERE (g.id::text = $1 OR g.parent_procedure_id::text = $1)
              AND g.status IN ('approved', 'ai_approved')
              AND g.hidden_at IS NULL
              AND p.t_invalid IS NULL
              AND p.availability = 'active'
              AND (p.visibility = 'public'
                   OR ($2::text IS NOT NULL AND (g.owner_id = $2 OR p.owner_id = $2)))
            ORDER BY (g.id::text = $1) DESC, g.created_at DESC
            LIMIT 1""",
        target,
        caller,
    )
    if row is not None:
        doc = await room_runs._kernel_document(
            pool,
            submission_id=str(row["submission_id"]),
            parent=str(row["parent_id"]),
        )
        return PlainTextResponse(doc, media_type="text/markdown; charset=utf-8")

    # Fallback: a procedure row with a stored body_md that was not created via goal_submissions.
    body = await pool.fetchval(
        """SELECT body_md
             FROM procedures
            WHERE id::text = $1
              AND t_invalid IS NULL
              AND availability = 'active'
              AND approval_status IN ('approved', 'ai_approved')
              AND (visibility = 'public' OR ($2::text IS NOT NULL AND owner_id = $2))
              AND body_md IS NOT NULL
              AND btrim(body_md) <> ''
            LIMIT 1""",
        target,
        caller,
    )
    if body:
        return PlainTextResponse(str(body), media_type="text/markdown; charset=utf-8")

    raise HTTPException(
        status_code=404,
        detail={"code": "WAY_NOT_AVAILABLE", "message": f"way {target} is not available to this run"},
    )


public_router = APIRouter(prefix="/v1/ways", tags=["ways"])


@public_router.get("/{way_id}/procedure.md")
async def get_public_way_procedure(way_id: str, request: Request) -> PlainTextResponse:
    """Open-web `.procedure.md` endpoint for free, public Ways (S10 §3.10 Option 2).

    - Free + public + approved Way -> 200 `text/markdown; charset=utf-8` (usable by curl, external
      agents, and external kernels).
    - Paid + public + approved Way -> 402 Payment Required (protects creator IP; still runnable as
      a nested Way inside Kell via `/v1/internal/ways/{way_id}/procedure.md`).
    - Private, unapproved, hidden, or unknown Way -> 404 Not Found (no enumeration).
    """
    pool = _pool(request)
    target = (way_id or "").strip()
    if not target:
        raise HTTPException(status_code=404, detail={"code": "WAY_NOT_FOUND", "message": "empty way id"})

    row = await pool.fetchrow(
        """SELECT g.id::text AS submission_id,
                  g.parent_procedure_id::text AS parent_id,
                  COALESCE(p.price_paise, 0) AS price_paise
             FROM goal_submissions g
             JOIN procedures p ON p.id = g.parent_procedure_id
            WHERE (g.id::text = $1 OR g.parent_procedure_id::text = $1)
              AND g.status IN ('approved', 'ai_approved')
              AND g.hidden_at IS NULL
              AND p.t_invalid IS NULL
              AND p.availability = 'active'
              AND p.visibility = 'public'
            ORDER BY (g.id::text = $1) DESC, g.created_at DESC
            LIMIT 1""",
        target,
    )
    if row is not None:
        if int(row["price_paise"] or 0) > 0:
            raise HTTPException(
                status_code=402,
                detail={
                    "code": "WAY_PAID_SOURCE_PROTECTED",
                    "message": (
                        "This is a paid Way, so its raw procedure.md is not publicly downloadable. "
                        f"Reference https://kell.org.in/way/{target} inside a Kell workflow to run it."
                    ),
                },
            )
        doc = await room_runs._kernel_document(
            pool,
            submission_id=str(row["submission_id"]),
            parent=str(row["parent_id"]),
        )
        return PlainTextResponse(
            doc,
            media_type="text/markdown; charset=utf-8",
            headers={"Cache-Control": "public, max-age=60"},
        )

    proc = await pool.fetchrow(
        """SELECT body_md, COALESCE(price_paise, 0) AS price_paise
             FROM procedures
            WHERE id::text = $1
              AND t_invalid IS NULL
              AND availability = 'active'
              AND approval_status IN ('approved', 'ai_approved')
              AND visibility = 'public'
              AND body_md IS NOT NULL
              AND btrim(body_md) <> ''
            LIMIT 1""",
        target,
    )
    if proc is not None:
        if int(proc["price_paise"] or 0) > 0:
            raise HTTPException(
                status_code=402,
                detail={
                    "code": "WAY_PAID_SOURCE_PROTECTED",
                    "message": (
                        "This is a paid Way, so its raw procedure.md is not publicly downloadable. "
                        f"Reference https://kell.org.in/way/{target} inside a Kell workflow to run it."
                    ),
                },
            )
        return PlainTextResponse(
            str(proc["body_md"]),
            media_type="text/markdown; charset=utf-8",
            headers={"Cache-Control": "public, max-age=60"},
        )

    raise HTTPException(
        status_code=404,
        detail={"code": "WAY_NOT_FOUND", "message": f"way {target} was not found"},
    )
