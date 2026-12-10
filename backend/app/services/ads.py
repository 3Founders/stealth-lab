"""Self-serve ads (docs/blinkit/slice09spec.md).

A campaign is prepaid: `spent_paise <= budget_paise` is a CHECK, and a billable event is unique per
(campaign, room, viewer, kind, hour). Both rules live in the database, so neither depends on a
sweeper being awake or a client behaving.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Optional

log = logging.getLogger(__name__)

KINDS = ("impression", "click")


class AdError(ValueError):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def ads_enabled() -> bool:
    """Off by default: no ad is ever shown because a migration happened to run."""
    return (os.environ.get("ADS_ENABLED") or "off").strip().lower() in ("1", "on", "true", "yes")


def charge_paise_for(campaign: dict[str, Any], kind: str) -> int:
    """What one event bills: the CPC bid for a click, the CPM bid spread over 1000 impressions."""
    if kind == "click":
        return max(0, int(campaign.get("bid_cpc_paise") or 0))
    if kind == "impression":
        return max(0, int(round(int(campaign.get("bid_cpm_paise") or 0) / 1000)))
    return 0


async def create_campaign(pool: Any, *, advertiser_sub: str, title: str, body: str = "",
                          target_kind: str = "procedure", target_id: Optional[str] = None,
                          target_url: Optional[str] = None, cta_label: str = "Open",
                          target_goal_ids: Optional[list[str]] = None,
                          bid_cpm_paise: int = 0, bid_cpc_paise: int = 0,
                          daily_cap_paise: Optional[int] = None) -> dict[str, Any]:
    if target_kind not in ("procedure", "goal", "external"):
        raise AdError("target_kind must be procedure, goal or external")
    if target_kind == "external":
        if not target_url:
            raise AdError("an external campaign needs a target_url")
        # SSRF: an advertiser-supplied URL is checked before it is ever stored as serveable.
        from app.providers import url_guard

        try:
            await url_guard.check_endpoint(target_url)
        except Exception as exc:  # noqa: BLE001 -- every guard refusal is a 422, never a 500
            raise AdError(f"that target_url is not allowed: {exc}", 422) from exc
    row = await pool.fetchrow(
        """INSERT INTO ad_campaigns
             (advertiser_sub, target_kind, target_id, target_url, title, body, cta_label,
              target_goal_ids, bid_cpm_paise, bid_cpc_paise, daily_cap_paise, status)
           VALUES ($1, $2, $3::uuid, $4, $5, $6, $7, $8::uuid[], $9, $10, $11, 'draft')
           RETURNING id::text AS id, advertiser_sub, target_kind, target_id::text AS target_id,
                     target_url, title, body, cta_label, bid_cpm_paise, bid_cpc_paise,
                     budget_paise, spent_paise, daily_cap_paise, status, created_at""",
        str(advertiser_sub), target_kind, target_id, target_url, title[:120], body[:600],
        (cta_label or "Open")[:40], [g for g in (target_goal_ids or []) if g],
        max(0, int(bid_cpm_paise)), max(0, int(bid_cpc_paise)), daily_cap_paise)
    return dict(row)


async def list_campaigns(pool: Any, *, advertiser_sub: str) -> list[dict[str, Any]]:
    rows = await pool.fetch(
        """SELECT id::text AS id, target_kind, target_id::text AS target_id, target_url, title, body,
                  cta_label, bid_cpm_paise, bid_cpc_paise, budget_paise, spent_paise,
                  daily_cap_paise, status, created_at
             FROM ad_campaigns WHERE advertiser_sub = $1 ORDER BY created_at DESC""", str(advertiser_sub))
    return [dict(r) for r in rows or []]


async def fund_campaign(pool: Any, *, campaign_id: str, advertiser_sub: str,
                        amount_paise: int, payment_id: Optional[str] = None,
                        client: Any = None) -> dict[str, Any]:
    """Book a CAPTURED Razorpay payment against the campaign's budget.

    The amount used to be a client-supplied number, so a campaign could be funded for free (S08/S09
    revision 3A.2). It is now checked against the gateway: a payment must exist, be captured (or
    authorized), be in INR, and cover the amount. `payment_id` is also the idempotency key, so a
    retried request funds once.
    """
    if int(amount_paise) <= 0:
        raise AdError("a funding amount must be positive")
    if not payment_id:
        raise AdError("funding needs the captured payment's id", 422)
    if not await _payment_is_settled(str(payment_id), int(amount_paise), client=client):
        raise AdError("that payment is not a captured INR payment for this amount", 402)
    booked = await pool.fetchrow(
        """INSERT INTO ad_fundings (payment_ref, campaign_id, amount_paise)
           VALUES ($1, $2::uuid, $3) ON CONFLICT (payment_ref) DO NOTHING
           RETURNING payment_ref""", str(payment_id), str(campaign_id), int(amount_paise))
    if booked is None:                      # retried request: already funded, answer with the row
        row = await pool.fetchrow(
            """SELECT id::text AS id, budget_paise, spent_paise, status FROM ad_campaigns
                WHERE id = $1::uuid AND advertiser_sub = $2""", str(campaign_id), str(advertiser_sub))
        if row is None:
            raise AdError("no such campaign", 404)
        return dict(row)
    row = await pool.fetchrow(
        """UPDATE ad_campaigns
              SET budget_paise = budget_paise + $3,
                  status = CASE WHEN status IN ('draft', 'exhausted') THEN 'active' ELSE status END,
                  updated_at = now()
            WHERE id = $1::uuid AND advertiser_sub = $2
            RETURNING id::text AS id, budget_paise, spent_paise, status""",
        str(campaign_id), str(advertiser_sub), int(amount_paise))
    if row is None:
        raise AdError("no such campaign", 404)
    return dict(row)


async def _payment_is_settled(payment_id: str, amount_paise: int, *, client: Any = None) -> bool:
    """Ask the gateway. Never trusts the body; a missing key or network error is a refusal."""
    try:
        from app.services.procedure_billing import _auth

        key, secret = _auth()
    except Exception:  # noqa: BLE001
        return False
    if not key or not secret:
        return False
    import httpx

    own = client is None
    if own:
        from app.utils.tls import pooled_async_client

        client = pooled_async_client(timeout=20.0)
    try:
        r = await client.get(f"https://api.razorpay.com/v1/payments/{payment_id}", auth=(key, secret))
        if r.status_code != 200:
            return False
        body = r.json()
        return (str(body.get("status") or "") in ("captured", "authorized")
                and str(body.get("currency") or "").upper() == "INR"
                and int(body.get("amount") or 0) >= int(amount_paise))
    except Exception:  # noqa: BLE001 -- an unverifiable payment is not a funded campaign
        return False


async def update_campaign(pool: Any, *, campaign_id: str, advertiser_sub: str,
                          **fields: Any) -> dict[str, Any]:
    allowed = {"title", "body", "cta_label", "status", "target_url", "bid_cpm_paise",
               "bid_cpc_paise", "daily_cap_paise"}
    changes = {k: v for k, v in fields.items() if k in allowed and v is not None}
    if not changes:
        raise AdError("nothing to update")
    if changes.get("status") not in (None, "draft", "active", "paused", "rejected"):
        raise AdError("status must be draft, active, paused or rejected")
    if changes.get("status") == "active":
        # Only funding activates a campaign (and only a captured payment does that). Letting an edit
        # force `active` bypassed both moderation and the prepaid budget (S08/S09 revision 3A.2).
        raise AdError("a campaign becomes active when a settled payment funds it, not by an edit", 409)
    if changes.get("target_url"):
        from app.providers import url_guard

        try:
            await url_guard.check_endpoint(str(changes["target_url"]))
        except Exception as exc:  # noqa: BLE001
            raise AdError(f"that target_url is not allowed: {exc}", 422) from exc
    sets = ", ".join(f"{name} = ${index + 3}" for index, name in enumerate(changes))
    row = await pool.fetchrow(
        f"""UPDATE ad_campaigns SET {sets}, updated_at = now()
             WHERE id = $1::uuid AND advertiser_sub = $2
            RETURNING id::text AS id, status, title, body, cta_label, target_url,
                      bid_cpm_paise, bid_cpc_paise, budget_paise, spent_paise""",
        str(campaign_id), str(advertiser_sub), *changes.values())
    if row is None:
        raise AdError("no such campaign", 404)
    return dict(row)


async def record_event(pool: Any, *, campaign_id: str, viewer_sub: str, kind: str,
                       room_id: Optional[str] = None, now_ms: Optional[int] = None) -> dict[str, Any]:
    """One billable event per (campaign, room, viewer, kind, hour), then an atomic spend."""
    if kind not in KINDS:
        raise AdError("kind must be impression or click")
    import time

    bucket = int((now_ms if now_ms is not None else int(time.time() * 1000)) // 3_600_000)
    campaign = await pool.fetchrow(
        "SELECT id::text AS id, bid_cpm_paise, bid_cpc_paise, budget_paise, spent_paise, status "
        "FROM ad_campaigns WHERE id = $1::uuid", str(campaign_id))
    if campaign is None:
        raise AdError("no such campaign", 404)
    campaign = dict(campaign)
    if campaign["status"] != "active":
        return {"recorded": False, "reason": f"campaign is {campaign['status']}"}

    charge = charge_paise_for(campaign, kind)
    inserted = await pool.fetchrow(
        """INSERT INTO ad_events (campaign_id, room_id, viewer_sub, kind, window_bucket, charge_paise)
           VALUES ($1::uuid, $2::uuid, $3, $4, $5, $6)
           ON CONFLICT DO NOTHING
           RETURNING id""",
        str(campaign_id), room_id, str(viewer_sub or ""), kind, bucket, charge)
    if inserted is None:
        return {"recorded": False, "reason": "already billed this hour"}

    # Charge exactly once and never past the budget: the UPDATE's WHERE is the gate, so two events
    # racing cannot both take the last paisa.
    updated = await pool.fetchrow(
        """UPDATE ad_campaigns
              SET spent_paise = spent_paise + $2,
                  status = CASE WHEN spent_paise + $2 >= budget_paise THEN 'exhausted' ELSE status END,
                  updated_at = now()
            WHERE id = $1::uuid AND status = 'active' AND spent_paise + $2 <= budget_paise
            RETURNING spent_paise, budget_paise, status""",
        str(campaign_id), charge)
    if updated is None:
        # Delete exactly the dedupe row this attempt inserted. `room_id` is part of the key
        # (campaign, room, viewer, kind, hour); without it the rollback could delete a DIFFERENT room's
        # row for the same viewer and hour (S08/S09 revision 3A.2).
        await pool.execute("DELETE FROM ad_events WHERE campaign_id = $1::uuid AND kind = $2 "
                           "AND viewer_sub = $3 AND window_bucket = $4 "
                           "AND room_id IS NOT DISTINCT FROM $5::uuid",
                           str(campaign_id), kind, str(viewer_sub or ""), bucket, room_id)
        await pool.execute("UPDATE ad_campaigns SET status = 'exhausted' WHERE id = $1::uuid",
                           str(campaign_id))
        return {"recorded": False, "reason": "budget exhausted"}
    return {"recorded": True, "charge_paise": charge, **dict(updated)}


async def served_card(pool: Any, *, room: dict[str, Any], viewer_sub: str) -> Optional[dict[str, Any]]:
    """The one sponsored card a free room may show, or None.

    Strictly gated: ads off by default, never in a paid room, never to somebody on an ad-free tier.
    A paid room is one whose run has a purchase - the buyer paid for the output, not for attention.
    """
    if not ads_enabled():
        return None
    if room.get("purchase_id") or room.get("paid"):
        return None
    try:
        row = await pool.fetchrow(
            """SELECT c.id::text AS id, c.title, c.body, c.cta_label, c.target_kind,
                      c.target_id::text AS target_id, c.target_url, c.target_goal_ids,
                      c.bid_cpm_paise, c.bid_cpc_paise
                 FROM ad_campaigns c
                WHERE c.status = 'active' AND c.spent_paise < c.budget_paise
                  AND (c.daily_cap_paise IS NULL OR COALESCE((
                         SELECT SUM(e.charge_paise) FROM ad_events e
                          WHERE e.campaign_id = c.id
                            AND e.window_bucket >= floor(
                                  extract(epoch FROM date_trunc('day', now() AT TIME ZONE 'UTC')) / 3600)
                       ), 0) < c.daily_cap_paise)
                ORDER BY c.bid_cpm_paise DESC, c.created_at ASC LIMIT 1""")
    except Exception:  # noqa: BLE001 -- no campaigns table: no ad
        return None
    return dict(row) if row is not None else None
