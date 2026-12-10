"""Self-serve ads API (docs/blinkit/slice09spec.md).

Campaign CRUD + prepaid funding, and the billable-event endpoint. The SSRF check on an external
`target_url`, the hourly dedupe and the budget are all in `app/services/ads.py`.
"""
from __future__ import annotations

import os
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.deps import AuthenticatedPrincipal, require_authenticated_user
from app.services import ads as ads_service

router = APIRouter(prefix="/v1/ads", tags=["ads"])


async def get_pool(request: Request):
    return request.app.state.pool


class CampaignBody(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    body: str = ""
    target_kind: str = "procedure"
    target_id: Optional[str] = None
    target_url: Optional[str] = None
    cta_label: str = "Open"
    target_goal_ids: list[str] = Field(default_factory=list)
    bid_cpm_paise: int = Field(default=0, ge=0)
    bid_cpc_paise: int = Field(default=0, ge=0)
    daily_cap_paise: Optional[int] = Field(default=None, ge=0)
    pacing_mode: str = Field(default="even", pattern="^(even|asap)$")
    hourly_cap_paise: Optional[int] = Field(default=None, ge=0)
    frequency_cap_per_24h: int = Field(default=3, ge=1, le=50)
    creative_headline: Optional[str] = None
    creative_body: Optional[str] = None
    creative_cta: Optional[str] = None
    starts_at: Optional[str] = None
    ends_at: Optional[str] = None


class PatchBody(BaseModel):
    title: Optional[str] = None
    body: Optional[str] = None
    cta_label: Optional[str] = None
    status: Optional[str] = None
    target_url: Optional[str] = None
    bid_cpm_paise: Optional[int] = Field(default=None, ge=0)
    bid_cpc_paise: Optional[int] = Field(default=None, ge=0)
    daily_cap_paise: Optional[int] = Field(default=None, ge=0)
    pacing_mode: Optional[str] = Field(default=None, pattern="^(even|asap)$")
    hourly_cap_paise: Optional[int] = Field(default=None, ge=0)
    frequency_cap_per_24h: Optional[int] = Field(default=None, ge=1, le=50)
    creative_headline: Optional[str] = None
    creative_body: Optional[str] = None
    creative_cta: Optional[str] = None
    starts_at: Optional[str] = None
    ends_at: Optional[str] = None


class FundBody(BaseModel):
    amount_paise: int = Field(gt=0)
    payment_id: Optional[str] = None      # the captured Razorpay payment this budget comes from


class AdEventBody(BaseModel):
    campaign_id: str
    kind: str = Field(pattern="^(impression|click)$")
    room_id: Optional[str] = None


def _guard_feature() -> None:
    if (os.environ.get("ADS_ENABLED") or "off").strip().lower() not in ("1", "on", "true", "yes"):
        raise HTTPException(404, "ads are not enabled on this deployment")


@router.post("/campaigns", status_code=201)
async def create_campaign(
    body: CampaignBody,
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
):
    _guard_feature()
    try:
        return await ads_service.create_campaign(
            pool, advertiser_sub=principal.subject, title=body.title, body=body.body,
            target_kind=body.target_kind, target_id=body.target_id, target_url=body.target_url,
            cta_label=body.cta_label, target_goal_ids=body.target_goal_ids,
            bid_cpm_paise=body.bid_cpm_paise, bid_cpc_paise=body.bid_cpc_paise,
            daily_cap_paise=body.daily_cap_paise, pacing_mode=body.pacing_mode,
            hourly_cap_paise=body.hourly_cap_paise, frequency_cap_per_24h=body.frequency_cap_per_24h,
            creative_headline=body.creative_headline, creative_body=body.creative_body,
            creative_cta=body.creative_cta, starts_at=body.starts_at, ends_at=body.ends_at)
    except ads_service.AdError as exc:
        raise HTTPException(exc.status_code, str(exc))


@router.get("/campaigns")
async def my_campaigns(pool=Depends(get_pool),
                       principal: AuthenticatedPrincipal = Depends(require_authenticated_user)):
    _guard_feature()
    return {"campaigns": await ads_service.list_campaigns(pool, advertiser_sub=principal.subject)}


@router.get("/wallet")
async def advertiser_wallet(pool=Depends(get_pool),
                            principal: AuthenticatedPrincipal = Depends(require_authenticated_user)):
    _guard_feature()
    return await ads_service.wallet_balance(pool, principal.subject)


class TopupBody(BaseModel):
    amount_paise: int = Field(gt=0)
    payment_id: str


@router.post("/wallet/topup")
async def topup_wallet(body: TopupBody, pool=Depends(get_pool),
                       principal: AuthenticatedPrincipal = Depends(require_authenticated_user)):
    _guard_feature()
    try:
        return await ads_service.topup_wallet(
            pool, advertiser_sub=principal.subject, amount_paise=body.amount_paise,
            payment_id=body.payment_id)
    except ads_service.AdError as exc:
        raise HTTPException(exc.status_code, str(exc))


class WalletCheckoutBody(BaseModel):
    amount_paise: int = Field(gt=0)


@router.post("/wallet/checkout")
async def wallet_checkout(body: WalletCheckoutBody, pool=Depends(get_pool),
                          principal: AuthenticatedPrincipal = Depends(require_authenticated_user)):
    """Open a hosted checkout that funds the prepaid balance (S09 3.8C).

    The response carries the URL only; no payment-processor name appears in the copy the person sees.
    """
    _guard_feature()
    if int(body.amount_paise) < 100:
        raise HTTPException(422, "the smallest top-up is 100 paise")
    import uuid as _uuid

    from app.services import procedure_billing

    reference = f"adwallet:{str(principal.subject)[:20]}:{_uuid.uuid4().hex[:8]}"[:40]
    try:
        link = await procedure_billing.create_payment_link(
            amount_paise=int(body.amount_paise), description="Advertising balance",
            reference_id=reference, callback_url="https://www.kell.org.in/account/billing",
            notes={"kind": "advertiser_wallet", "advertiser": str(principal.subject)})
    except Exception as exc:  # noqa: BLE001 -- a refused checkout is a 502, never a 500
        raise HTTPException(502, str(exc)) from exc
    return {"checkout_url": link["short_url"], "reference_id": reference,
            "amount_paise": int(body.amount_paise)}


@router.post("/campaigns/{campaign_id}/fund")
async def fund_campaign(
    campaign_id: str,
    body: FundBody,
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
):
    """Book a captured prepaid payment against the campaign's budget."""
    _guard_feature()
    try:
        return await ads_service.fund_campaign(
            pool, campaign_id=campaign_id, advertiser_sub=principal.subject,
            amount_paise=body.amount_paise, payment_id=body.payment_id)
    except ads_service.AdError as exc:
        raise HTTPException(exc.status_code, str(exc))


@router.patch("/campaigns/{campaign_id}")
async def patch_campaign(
    campaign_id: str,
    body: PatchBody,
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
):
    _guard_feature()
    try:
        return await ads_service.update_campaign(
            pool, campaign_id=campaign_id, advertiser_sub=principal.subject, **body.model_dump())
    except ads_service.AdError as exc:
        raise HTTPException(exc.status_code, str(exc))


@router.post("/events", status_code=202)
async def record_ad_event(
    body: AdEventBody,
    pool=Depends(get_pool),
    principal: AuthenticatedPrincipal = Depends(require_authenticated_user),
):
    """One billable event. Hourly dedupe and the budget are enforced in the database."""
    _guard_feature()
    try:
        return await ads_service.record_event(
            pool, campaign_id=body.campaign_id, viewer_sub=principal.subject,
            kind=body.kind, room_id=body.room_id)
    except ads_service.AdError as exc:
        raise HTTPException(exc.status_code, str(exc))
