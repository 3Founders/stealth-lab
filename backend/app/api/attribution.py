"""First-party Channel & UTM Attribution API.

Tracks incoming traffic across platforms (Hacker News, X, YouTube, Reddit, LinkedIn, Substack, etc.):
- `POST /v1/attribution/visit`  (public): logs a tagged/referred landing visit (`utm_*`, `?ref=`, external `Referer`).
- `POST /v1/attribution/claim`  (signed-in): links stored first-touch & last-touch attribution to the user's account.
- `GET  /v1/attribution/summary` (admin): returns visits, first-touch & last-touch signups, and activated Way runners by channel.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.api.deps import AuthContext, require_authenticated_user

router = APIRouter(prefix="/v1/attribution", tags=["attribution"])


def _clean(val: Optional[str], limit: int = 120) -> Optional[str]:
    if not val:
        return None
    s = str(val).strip()
    return s[:limit] if s else None


def _parse_ts(val: Optional[str]) -> datetime:
    if val:
        try:
            return datetime.fromisoformat(val.replace("Z", "+00:00"))
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def _pool(request: Request) -> Any:
    pool = getattr(request.app.state, "pool", None)
    if pool is None:
        raise HTTPException(status_code=503, detail="server starting")
    return pool


class TouchPayload(BaseModel):
    utm_source: Optional[str] = Field(default=None, max_length=120)
    utm_medium: Optional[str] = Field(default=None, max_length=120)
    utm_campaign: Optional[str] = Field(default=None, max_length=160)
    utm_content: Optional[str] = Field(default=None, max_length=160)
    utm_term: Optional[str] = Field(default=None, max_length=160)
    ref: Optional[str] = Field(default=None, max_length=120)
    referrer_host: Optional[str] = Field(default=None, max_length=160)
    landing_path: Optional[str] = Field(default="/", max_length=300)
    touched_at: Optional[str] = Field(default=None, max_length=64)


class VisitBody(TouchPayload):
    visitor_id: str = Field(min_length=4, max_length=120)


class ClaimBody(BaseModel):
    visitor_id: Optional[str] = Field(default=None, max_length=120)
    first_touch: Optional[TouchPayload] = None
    last_touch: Optional[TouchPayload] = None


@router.post("/visit")
async def record_visit(body: VisitBody, request: Request) -> dict[str, Any]:
    pool = _pool(request)
    source = _clean(body.utm_source) or _clean(body.ref) or _clean(body.referrer_host)
    if not source and not _clean(body.utm_campaign):
        return {"ok": True, "recorded": False}
    await pool.execute(
        """INSERT INTO attribution_visits
               (visitor_id, utm_source, utm_medium, utm_campaign, utm_content, utm_term,
                ref_code, referrer_host, landing_path)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)""",
        body.visitor_id.strip()[:120],
        _clean(body.utm_source),
        _clean(body.utm_medium),
        _clean(body.utm_campaign, 160),
        _clean(body.utm_content, 160),
        _clean(body.utm_term, 160),
        _clean(body.ref),
        _clean(body.referrer_host, 160),
        _clean(body.landing_path, 300) or "/",
    )
    return {"ok": True, "recorded": True}


@router.post("/claim")
async def claim_attribution(
    body: ClaimBody,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
) -> dict[str, Any]:
    pool = _pool(request)
    subject = str(principal.subject)
    ft = body.first_touch or body.last_touch
    lt = body.last_touch or body.first_touch
    if ft is None and lt is None:
        return {"ok": True, "claimed": False}
    ft = ft or TouchPayload()
    lt = lt or ft

    await pool.execute(
        """INSERT INTO user_attribution (
               subject, visitor_id,
               first_source, first_medium, first_campaign, first_content, first_term,
               first_ref, first_referrer_host, first_landing_path, first_touched_at,
               last_source, last_medium, last_campaign, last_content, last_term,
               last_ref, last_referrer_host, last_landing_path, last_touched_at,
               updated_at
           )
           VALUES ($1, $2,
                   $3, $4, $5, $6, $7, $8, $9, $10, $11,
                   $12, $13, $14, $15, $16, $17, $18, $19, $20,
                   now())
           ON CONFLICT (subject) DO UPDATE SET
               visitor_id          = COALESCE(user_attribution.visitor_id, EXCLUDED.visitor_id),
               last_source         = COALESCE(EXCLUDED.last_source, user_attribution.last_source),
               last_medium         = COALESCE(EXCLUDED.last_medium, user_attribution.last_medium),
               last_campaign       = COALESCE(EXCLUDED.last_campaign, user_attribution.last_campaign),
               last_content        = COALESCE(EXCLUDED.last_content, user_attribution.last_content),
               last_term           = COALESCE(EXCLUDED.last_term, user_attribution.last_term),
               last_ref            = COALESCE(EXCLUDED.last_ref, user_attribution.last_ref),
               last_referrer_host  = COALESCE(EXCLUDED.last_referrer_host, user_attribution.last_referrer_host),
               last_landing_path   = COALESCE(EXCLUDED.last_landing_path, user_attribution.last_landing_path),
               last_touched_at     = GREATEST(user_attribution.last_touched_at, EXCLUDED.last_touched_at),
               updated_at          = now()""",
        subject,
        _clean(body.visitor_id),
        _clean(ft.utm_source),
        _clean(ft.utm_medium),
        _clean(ft.utm_campaign, 160),
        _clean(ft.utm_content, 160),
        _clean(ft.utm_term, 160),
        _clean(ft.ref),
        _clean(ft.referrer_host, 160),
        _clean(ft.landing_path, 300) or "/",
        _parse_ts(ft.touched_at),
        _clean(lt.utm_source),
        _clean(lt.utm_medium),
        _clean(lt.utm_campaign, 160),
        _clean(lt.utm_content, 160),
        _clean(lt.utm_term, 160),
        _clean(lt.ref),
        _clean(lt.referrer_host, 160),
        _clean(lt.landing_path, 300) or "/",
        _parse_ts(lt.touched_at),
    )
    if body.visitor_id:
        await pool.execute(
            "UPDATE attribution_visits SET user_subject = $1 WHERE visitor_id = $2 AND user_subject IS NULL",
            subject,
            body.visitor_id.strip()[:120],
        )
    return {"ok": True, "claimed": True}


@router.get("/summary")
async def attribution_summary(
    request: Request,
    days: int = Query(default=30, ge=1, le=365),
    principal: AuthContext = Depends(require_authenticated_user),
) -> dict[str, Any]:
    """Channel attribution breakdown (visits, first-touch & last-touch signups, activated Way runners)."""
    from app.api.admin_metrics import _require_admin

    _require_admin(principal)
    pool = _pool(request)
    visits = await pool.fetch(
        """SELECT COALESCE(NULLIF(utm_source, ''), NULLIF(ref_code, ''), NULLIF(referrer_host, ''), 'direct') AS channel,
                  COALESCE(NULLIF(utm_medium, ''), '') AS medium,
                  COALESCE(NULLIF(utm_campaign, ''), '') AS campaign,
                  COALESCE(NULLIF(utm_content, ''), '') AS content,
                  count(*) AS visits,
                  count(DISTINCT visitor_id) AS unique_visitors,
                  count(DISTINCT user_subject) AS converted_users
             FROM attribution_visits
            WHERE created_at >= now() - ($1::int || ' days')::interval
            GROUP BY 1, 2, 3, 4
            ORDER BY visits DESC
            LIMIT 100""",
        days,
    )
    first_touch = await pool.fetch(
        """SELECT COALESCE(NULLIF(u.first_source, ''), NULLIF(u.first_ref, ''), NULLIF(u.first_referrer_host, ''), 'direct') AS channel,
                  COALESCE(NULLIF(u.first_campaign, ''), '') AS campaign,
                  count(DISTINCT u.subject) AS signups,
                  count(DISTINCT w.owner_id) AS activated_runners,
                  count(w.id) AS total_runs
             FROM user_attribution u
             LEFT JOIN way_runs w ON w.owner_id = u.subject
            WHERE u.created_at >= now() - ($1::int || ' days')::interval
            GROUP BY 1, 2
            ORDER BY signups DESC
            LIMIT 50""",
        days,
    )
    last_touch = await pool.fetch(
        """SELECT COALESCE(NULLIF(u.last_source, ''), NULLIF(u.last_ref, ''), NULLIF(u.last_referrer_host, ''), 'direct') AS channel,
                  COALESCE(NULLIF(u.last_campaign, ''), '') AS campaign,
                  count(DISTINCT u.subject) AS signups
             FROM user_attribution u
            WHERE u.created_at >= now() - ($1::int || ' days')::interval
            GROUP BY 1, 2
            ORDER BY signups DESC
            LIMIT 50""",
        days,
    )
    return {
        "window_days": days,
        "visits": [dict(r) for r in visits],
        "first_touch": [dict(r) for r in first_touch],
        "last_touch": [dict(r) for r in last_touch],
    }
