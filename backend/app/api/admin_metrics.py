"""`GET /v1/admin/metrics` (docs/blinkit/slice08spec.md 3.3).

Gated exactly like the rest of the billing console: `billing_admin` (the `admin:ops` scope, plus
`aal2` MFA when `ADMIN_REQUIRE_MFA` is on). A missing scope or MFA is a 403, no credential a 401.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from app.api.admin_billing import billing_admin
from app.services import way_margins

router = APIRouter(prefix="/v1/admin", tags=["admin-metrics"])


async def get_pool(request: Request):
    return request.app.state.pool


@router.post("/ads/reconcile")
async def reconcile_ads(
    period_month: str = Query(default="", description="YYYY-MM; defaults to last month"),
    ctx=Depends(billing_admin),
    pool=Depends(get_pool),
) -> dict:
    """Monthly sponsorship close: strip IVT, pay verified creators, lock the period (S09 3.8B)."""
    import datetime as _dt

    from app.services import ads as ads_service

    month = (period_month or "").strip()
    if not month:
        first = _dt.date.today().replace(day=1)
        month = (first - _dt.timedelta(days=1)).strftime("%Y-%m")
    try:
        return await ads_service.reconcile_settlement_period(pool, month)
    except ads_service.AdError as exc:
        from fastapi import HTTPException

        raise HTTPException(exc.status_code, str(exc))
async def metrics(
    days: int = Query(default=30, ge=1, le=90),
    ctx=Depends(billing_admin),
    pool=Depends(get_pool),
) -> dict:
    """The investor + operations scorecard. `days` is bounded: a 90-day window is the most the
    view's indexes are asked to carry (slice08spec 3.4)."""
    return await way_margins.scorecard(pool, days=days)
