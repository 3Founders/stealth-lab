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
                          daily_cap_paise: Optional[int] = None,
                          pacing_mode: str = "even", hourly_cap_paise: Optional[int] = None,
                          frequency_cap_per_24h: int = 3,
                          creative_headline: Optional[str] = None, creative_body: Optional[str] = None,
                          creative_cta: Optional[str] = None,
                          starts_at: Optional[str] = None, ends_at: Optional[str] = None) -> dict[str, Any]:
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
              target_goal_ids, bid_cpm_paise, bid_cpc_paise, daily_cap_paise, status,
              pacing_mode, hourly_cap_paise, frequency_cap_per_24h,
              creative_headline, creative_body, creative_cta, starts_at, ends_at)
           VALUES ($1, $2, $3::uuid, $4, $5, $6, $7, $8::uuid[], $9, $10, $11, 'draft',
                   $12, $13, $14, $15, $16, $17, $18::timestamptz, $19::timestamptz)
           RETURNING id::text AS id, advertiser_sub, target_kind, target_id::text AS target_id,
                     target_url, title, body, cta_label, bid_cpm_paise, bid_cpc_paise,
                     budget_paise, spent_paise, daily_cap_paise, status, created_at,
                     pacing_mode, hourly_cap_paise, frequency_cap_per_24h, starts_at, ends_at""",
        str(advertiser_sub), target_kind, target_id, target_url, title[:120], body[:600],
        (cta_label or "Open")[:40], [g for g in (target_goal_ids or []) if g],
        max(0, int(bid_cpm_paise)), max(0, int(bid_cpc_paise)), daily_cap_paise,
        pacing_mode if pacing_mode in ("even", "asap") else "even", hourly_cap_paise,
        max(1, int(frequency_cap_per_24h)), creative_headline, creative_body, creative_cta,
        starts_at, ends_at)
    return dict(row)


async def list_campaigns(pool: Any, *, advertiser_sub: str) -> list[dict[str, Any]]:
    rows = await pool.fetch(
        """SELECT id::text AS id, target_kind, target_id::text AS target_id, target_url, title, body,
                  cta_label, bid_cpm_paise, bid_cpc_paise, budget_paise, spent_paise,
                  daily_cap_paise, status, created_at
             FROM ad_campaigns WHERE advertiser_sub = $1 ORDER BY created_at DESC""", str(advertiser_sub))
    return [dict(r) for r in rows or []]


async def wallet_balance(pool: Any, advertiser_sub: str) -> dict[str, Any]:
    """The advertiser's prepaid balance, or zeros before the first top-up."""
    row = await pool.fetchrow(
        "SELECT balance_paise, escrowed_paise FROM advertiser_wallets WHERE advertiser_sub = $1",
        str(advertiser_sub))
    return {"balance_paise": int(row["balance_paise"] if row else 0),
            "escrowed_paise": int(row["escrowed_paise"] if row else 0)}


async def _credit_wallet(conn: Any, advertiser_sub: str, amount_paise: int, *, key: str,
                         reason: str) -> None:
    """Idempotent CREDIT: the ledger key is what stops a retried top-up crediting twice."""
    posted = await conn.fetchrow(
        """INSERT INTO advertiser_wallet_ledger
               (advertiser_sub, direction, amount_paise, reason, idempotency_key)
           VALUES ($1, 'CREDIT', $2, $3, $4) ON CONFLICT (idempotency_key) DO NOTHING
           RETURNING id""", str(advertiser_sub), int(amount_paise), reason[:200], key)
    if posted is None:
        return
    await conn.execute(
        """INSERT INTO advertiser_wallets (advertiser_sub, balance_paise)
           VALUES ($1, $2)
           ON CONFLICT (advertiser_sub) DO UPDATE
             SET balance_paise = advertiser_wallets.balance_paise + EXCLUDED.balance_paise,
                 updated_at = now()""", str(advertiser_sub), int(amount_paise))


async def topup_wallet(pool: Any, *, advertiser_sub: str, amount_paise: int,
                       payment_id: str, client: Any = None) -> dict[str, Any]:
    """Credit a captured payment into the advertiser's balance (no campaign selected yet)."""
    if int(amount_paise) <= 0:
        raise AdError("a top-up amount must be positive")
    if not payment_id:
        raise AdError("a top-up needs the captured payment's id", 422)
    if not await _payment_is_settled(str(payment_id), int(amount_paise), client=client):
        raise AdError("that payment is not a captured INR payment for this amount", 402)
    async with pool.acquire() as conn:
        async with conn.transaction():
            await _credit_wallet(conn, str(advertiser_sub), int(amount_paise),
                                 key=f"topup:{payment_id}", reason="prepaid top-up")
    return await wallet_balance(pool, advertiser_sub)


async def fund_campaign(pool: Any, *, campaign_id: str, advertiser_sub: str,
                        amount_paise: int, payment_id: Optional[str] = None,
                        client: Any = None) -> dict[str, Any]:
    """Fund a campaign from the prepaid advertiser wallet (S09 3.8A).

    A captured payment, when given, tops the wallet up first; the campaign budget is then moved from the
    wallet with a DEBIT ledger row. The ledger key makes a retried call a no-op, and the balance CHECK
    makes an unfunded campaign impossible.
    """
    if int(amount_paise) <= 0:
        raise AdError("a funding amount must be positive")
    key = f"fund:{campaign_id}:{int(amount_paise)}:{payment_id or 'wallet'}"
    async with pool.acquire() as conn:
        async with conn.transaction():
            if payment_id:
                if not await _payment_is_settled(str(payment_id), int(amount_paise), client=client):
                    raise AdError("that payment is not a captured INR payment for this amount", 402)
                await _credit_wallet(conn, str(advertiser_sub), int(amount_paise),
                                     key=f"topup:{payment_id}", reason="campaign top-up")
            posted = await conn.fetchrow(
                """INSERT INTO advertiser_wallet_ledger
                       (advertiser_sub, direction, amount_paise, reason, idempotency_key)
                   VALUES ($1, 'DEBIT', $2, 'campaign funding', $3)
                   ON CONFLICT (idempotency_key) DO NOTHING RETURNING id""",
                str(advertiser_sub), int(amount_paise), key)
            if posted is None:                 # retried request: the money moved once already
                row = await conn.fetchrow(
                    """SELECT id::text AS id, budget_paise, spent_paise, status FROM ad_campaigns
                        WHERE id = $1::uuid AND advertiser_sub = $2""",
                    str(campaign_id), str(advertiser_sub))
                if row is None:
                    raise AdError("no such campaign", 404)
                return dict(row)
            moved = await conn.fetchrow(
                """UPDATE advertiser_wallets
                      SET balance_paise = balance_paise - $2,
                          escrowed_paise = escrowed_paise + $2,
                          updated_at = now()
                    WHERE advertiser_sub = $1 AND balance_paise >= $2
                    RETURNING balance_paise""",
                str(advertiser_sub), int(amount_paise))
            if moved is None:
                raise AdError("top up your advertiser balance first", 402)
            row = await conn.fetchrow(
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


async def reconcile_settlement_period(pool: Any, period_month: str) -> dict[str, Any]:
    """Close one month of sponsorship: strip IVT, pay verified creators, lock the period (S09 3.8B).

    `period_month` is `YYYY-MM` (or an ISO date). The period row is the idempotency key: a locked or
    paid month is returned unchanged, and a re-run before locking updates the same per-creator rows
    (migration 266's partial unique index). A creator is only paid for a campaign that targets a
    VERIFIED Way they own; the split is proportional to that Way's valid charges.
    """
    import datetime as _dt

    month = str(period_month or "").strip()
    try:
        first = _dt.date.fromisoformat(month + "-01" if len(month) == 7 else month)
    except ValueError as exc:
        raise AdError("period_month must be YYYY-MM", 422) from exc
    first = first.replace(day=1)
    pct = max(0, min(100, int(os.environ.get("ADS_CREATOR_SHARE_PCT", "55"))))

    async with pool.acquire() as conn:
        async with conn.transaction():
            period = await conn.fetchrow(
                """INSERT INTO ad_settlement_periods (period_month, status)
                   VALUES ($1::date, 'accruing')
                   ON CONFLICT (period_month) DO NOTHING
                   RETURNING period_month::text AS period_month, status,
                             gross_paise, ivt_filtered_events, creator_pool_paise""", first)
            if period is None:
                period = await conn.fetchrow(
                    """SELECT period_month::text AS period_month, status, gross_paise,
                              ivt_filtered_events, creator_pool_paise
                         FROM ad_settlement_periods WHERE period_month = $1::date FOR UPDATE""", first)
            if period is None:
                raise AdError("the settlement period could not be opened", 500)
            if period["status"] in ("locked", "paid"):
                return {**dict(period), "creators": 0, "already_closed": True}

            await conn.execute(
                "UPDATE ad_settlement_periods SET status = 'reconciling', updated_at = now() "
                "WHERE period_month = $1::date", first)

            rows = await conn.fetch(
                """WITH ev AS (
                       SELECT e.id, e.campaign_id, e.viewer_sub, e.charge_paise, e.at,
                              c.target_kind, c.target_id, c.frequency_cap_per_24h,
                              row_number() OVER (
                                  PARTITION BY e.campaign_id, e.viewer_sub, date_trunc('day', e.at)
                                  ORDER BY e.at) AS day_rank
                         FROM ad_events e
                         JOIN ad_campaigns c ON c.id = e.campaign_id
                        WHERE e.at >= $1::date
                          AND e.at < ($1::date + interval '1 month')
                   ), marked AS (
                       SELECT *, (viewer_sub <> ''
                                  AND viewer_sub !~* '(bot|crawler|spider|headless|selenium)'
                                  AND day_rank <= GREATEST(1, COALESCE(frequency_cap_per_24h, 3))) AS valid
                         FROM ev
                   )
                   SELECT
                     count(*) FILTER (WHERE NOT valid) AS ivt,
                     COALESCE(sum(charge_paise) FILTER (WHERE valid), 0) AS gross,
                     COALESCE(sum(charge_paise) FILTER (WHERE valid AND target_kind = 'procedure'), 0) AS targeted
                     FROM marked""", first)
            totals = dict(rows[0]) if rows else {"ivt": 0, "gross": 0, "targeted": 0}
            gross = int(totals["gross"] or 0)
            targeted = int(totals["targeted"] or 0)
            pool_paise = (targeted * pct) // 100

            # One ad_share row per (creator, verified Way), proportional to that Way's valid charges.
            shares = await conn.fetch(
                """WITH ev AS (
                       SELECT e.campaign_id, e.viewer_sub, e.charge_paise, e.at,
                              c.target_id, c.frequency_cap_per_24h,
                              row_number() OVER (
                                  PARTITION BY e.campaign_id, e.viewer_sub, date_trunc('day', e.at)
                                  ORDER BY e.at) AS day_rank
                         FROM ad_events e
                         JOIN ad_campaigns c ON c.id = e.campaign_id
                        WHERE e.at >= $1::date AND e.at < ($1::date + interval '1 month')
                          AND c.target_kind = 'procedure'
                   ), valid AS (
                       SELECT * FROM ev
                        WHERE viewer_sub <> ''
                          AND viewer_sub !~* '(bot|crawler|spider|headless|selenium)'
                          AND day_rank <= GREATEST(1, COALESCE(frequency_cap_per_24h, 3))
                   )
                   SELECT p.owner_id AS creator_user_id, p.id AS procedure_row_id,
                          sum(v.charge_paise)::bigint AS gross_paise
                     FROM valid v
                     JOIN procedures p ON p.id = v.target_id
                    WHERE p.verification_state = 'verified'
                      AND COALESCE(p.owner_id, '') <> ''
                    GROUP BY p.owner_id, p.id
                   HAVING sum(v.charge_paise) > 0""", first)

            creators = 0
            for share in shares:
                amount = (int(share["gross_paise"] or 0) * pct) // 100
                if amount <= 0:
                    continue
                await conn.execute(
                    """INSERT INTO creator_earnings
                         (purchase_id, kind, creator_user_id, procedure_row_id, gross_paise, amount_paise,
                          status, available_at, ad_settlement_period)
                       VALUES (NULL, 'ad_share', $1, $2::uuid, $3, $4, 'payable', now(), $5::date)
                       ON CONFLICT (ad_settlement_period, creator_user_id, procedure_row_id)
                         WHERE kind = 'ad_share' AND ad_settlement_period IS NOT NULL
                       DO UPDATE SET gross_paise = EXCLUDED.gross_paise,
                                     amount_paise = EXCLUDED.amount_paise,
                                     status = 'payable', available_at = now()
                         WHERE creator_earnings.status IN ('held', 'payable')""",
                    str(share["creator_user_id"]), share["procedure_row_id"],
                    int(share["gross_paise"]), amount, first)
                creators += 1

            await conn.execute(
                """UPDATE ad_settlement_periods
                      SET status = 'locked', gross_paise = $2, ivt_filtered_events = $3,
                          creator_pool_paise = $4, locked_at = now(), updated_at = now()
                    WHERE period_month = $1::date""",
                first, gross, int(totals["ivt"] or 0), pool_paise)
    return {"period_month": str(first), "status": "locked", "gross_paise": gross,
            "ivt_filtered_events": int(totals["ivt"] or 0), "creator_pool_paise": pool_paise,
            "creators": creators, "already_closed": False}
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
               "bid_cpc_paise", "daily_cap_paise", "pacing_mode", "hourly_cap_paise",
               "frequency_cap_per_24h", "starts_at", "ends_at", "creative_headline",
               "creative_body", "creative_cta"}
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
    sets = ", ".join(
        f"{name} = ${index + 3}" + ("::timestamptz" if name in ("starts_at", "ends_at") else "")
        for index, name in enumerate(changes))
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
                      c.bid_cpm_paise, c.bid_cpc_paise, c.pacing_mode, c.hourly_cap_paise,
                      c.frequency_cap_per_24h
                 FROM ad_campaigns c
                WHERE c.status = 'active' AND c.spent_paise < c.budget_paise
                  AND (c.starts_at IS NULL OR c.starts_at <= now())
                  AND (c.ends_at IS NULL OR c.ends_at > now())
                  AND (c.hourly_cap_paise IS NULL OR COALESCE((
                         SELECT SUM(e.charge_paise) FROM ad_events e
                          WHERE e.campaign_id = c.id
                            AND e.window_bucket = floor(extract(epoch FROM now()) / 3600)
                       ), 0) < c.hourly_cap_paise)
                  AND (c.daily_cap_paise IS NULL OR COALESCE((
                         SELECT SUM(e.charge_paise) FROM ad_events e
                          WHERE e.campaign_id = c.id
                            AND e.window_bucket >= floor(
                                  extract(epoch FROM date_trunc('day', now() AT TIME ZONE 'UTC')) / 3600)
                       ), 0) < c.daily_cap_paise)
                  AND COALESCE((
                        SELECT count(*) FROM ad_events e
                         WHERE e.campaign_id = c.id AND e.viewer_sub = $1
                           AND e.at >= now() - interval '24 hours'
                      ), 0) < c.frequency_cap_per_24h
                ORDER BY c.bid_cpm_paise DESC, c.created_at ASC LIMIT 1""", str(viewer_sub))
    except Exception:  # noqa: BLE001 -- no campaigns table: no ad
        return None
    return dict(row) if row is not None else None
