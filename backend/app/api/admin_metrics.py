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


@router.get("/metrics")
async def metrics(
    days: int = Query(default=30, ge=1, le=90),
    ctx=Depends(billing_admin),
    pool=Depends(get_pool),
) -> dict:
    """The investor + operations scorecard. `days` is bounded: a 90-day window is the most the
    view's indexes are asked to carry (slice08spec 3.4)."""
    return await way_margins.scorecard(pool, days=days)
