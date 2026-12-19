"""What creators earn from their Ways, and paying it out through RazorpayX (db/235_creator_earnings.sql).

The ledger (always on):
  accrue   every used-up, paid purchase earns its Way's creator 25% of net receipts (price minus GST and the payment
           fee, way_pricing.Terms), held for HOLD_DAYS. Not the buyer's own Way, not a comp (no payment).
  release  after the hold, held -> payable.
  reverse  a purchase refunded before payout reverses its earning; refunded after payout, a negative 'refund_debit'
           nets against the creator's next payout.

Payouts (only with CREATOR_PAYOUTS=on and RazorpayX configured):
  pay      a creator whose payable balance is at least MIN_PAYOUT_PAISE and who has a payout account gets one RazorpayX
           payout of the whole balance. The payout row id is the idempotency key, so a retried request never pays twice.
  settle   open payouts are read back from RazorpayX: processed -> earnings paid; failed / reversed / cancelled /
           rejected -> earnings go back to payable for the next payout.

`sweep` does all of it, under a Postgres advisory lock so two replicas never run it at once. It is started by
kell-mcp's lifespan every SWEEP_SECONDS.

Tax: kell probably has to deduct TDS on these payouts; which section and whether PAN is required is for a CA to
confirm before CREATOR_PAYOUTS is turned on (docs/blinkit/marketplace_pricing_and_quality.md §9, §10.8).
"""
from __future__ import annotations

import asyncio
import logging
import math
import os
import re
from typing import Any, Optional

from app.services import way_pricing

log = logging.getLogger(__name__)

HOLD_DAYS = 7
MIN_PAYOUT_PAISE = 50000            # Rs 500 (bank IMPS/NEFT default; UPI is Rs 200 via payout_providers)
MIN_UPI_PAYOUT_PAISE = 20000        # Rs 200 (Slice 14 §6.2)
MIN_CREDIT_CONVERSION_PAISE = 1000  # Rs 10 (Slice 14 §6.2)
CREDIT_BONUS_BPS = 1000             # +10% bonus compute credit on closed-loop conversion
ACCOUNT_COOLDOWN_HOURS = 24
SWEEP_SECONDS = 15 * 60
LOCK_KEY = 2350001                  # pg advisory lock for the sweep
RAZORPAY_API = "https://api.razorpay.com/v1"
OPEN = ("created", "queued", "pending", "processing")
DONE_BAD = ("reversed", "cancelled", "failed", "rejected")
REVERSIBLE_KINDS = (
    "sale", "subway_usage", "tool_usage", "model_usage",
    "harness_usage", "verifier", "upstream", "referral_bonus",
)


class PayoutError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


# ------------------------------------------------------------------ the share

def share_paise(gross_paise: int, terms: way_pricing.Terms = way_pricing.Terms()) -> int:
    """The creator's share of one sale, rounded down to the paisa: 25% of (price - GST - payment fee)."""
    p = int(gross_paise)
    if p <= 0:
        return 0
    net = p / (1 + terms.gst) - terms.fee * p
    return max(0, int(math.floor(terms.creator * net)))


# ------------------------------------------------------------------ the ledger

_CREATOR = """COALESCE(
    (SELECT gs.owner_id FROM goal_submissions gs WHERE gs.id = pp.submission_id),
    (SELECT gs.owner_id FROM goal_submissions gs WHERE gs.parent_procedure_id = pp.procedure_row_id
       AND gs.status IN ('approved', 'ai_approved') ORDER BY gs.created_at DESC LIMIT 1),
    (SELECT p.owner_id FROM procedures p WHERE p.id = pp.procedure_row_id))"""


async def accrue(conn: Any, *, hold_days: int = HOLD_DAYS) -> int:
    """Earnings for used-up, paid, not refunded purchases that have none yet. -> how many were added."""
    rows = await conn.fetch(
        f"""SELECT pp.id::text AS id, pp.procedure_row_id::text AS way, pp.amount_paise, pp.consumed_at,
                   pp.buyer_user_id::text AS buyer, {_CREATOR} AS creator
            FROM procedure_purchases pp
            WHERE pp.status = 'paid' AND pp.consumed_at IS NOT NULL AND pp.payment_ref IS NOT NULL
              AND pp.amount_paise > 0
              AND NOT EXISTS (SELECT 1 FROM creator_earnings e WHERE e.purchase_id = pp.id AND e.kind = 'sale')
            ORDER BY pp.consumed_at LIMIT 500""")
    added = 0
    for r in rows:
        creator = (r["creator"] or "").strip()
        if not creator or creator == (r["buyer"] or ""):
            # Nobody to pay, or a creator buying their own Way: record a zero so it is not looked at again.
            share = 0
        else:
            share = share_paise(r["amount_paise"])
        status = "held" if share > 0 else "reversed"
        n = await conn.execute(
            "INSERT INTO creator_earnings (purchase_id, kind, creator_user_id, procedure_row_id, gross_paise, "
            "amount_paise, status, available_at) VALUES ($1::uuid, 'sale', $2, $3::uuid, $4, $5, $6, "
            "$7::timestamptz + make_interval(days => $8)) ON CONFLICT (purchase_id, kind, creator_user_id) DO NOTHING",
            r["id"], creator or "-", r["way"], int(r["amount_paise"]), share, status, r["consumed_at"], hold_days)
        added += n.endswith(" 1")
    return added


async def release(conn: Any) -> int:
    """Held earnings past their hold become payable."""
    n = await conn.execute("UPDATE creator_earnings SET status = 'payable' WHERE status = 'held' AND available_at <= now()")
    return int(n.split()[-1])


async def reverse_refunded(conn: Any) -> int:
    """Refunded purchases: an unpaid earning is reversed; a paid one gets a negative earning for the next payout.

    Every accrual that came from the purchase is reversed — sale, nested sub-Way, verifier, upstream,
    referral bonus, custom model host, tool owner, and external harness/agent — because a refund undoes
    what the purchase paid for (S05 §3.9, Slice 14 §7).
    """
    kinds_sql = ", ".join(f"'{k}'" for k in REVERSIBLE_KINDS)
    n1 = await conn.execute(
        f"""UPDATE creator_earnings e SET status = 'reversed'
           FROM procedure_purchases pp
           WHERE e.purchase_id = pp.id AND e.kind IN ({kinds_sql}) AND pp.status = 'refunded'
             AND e.status IN ('held', 'payable') AND e.payout_id IS NULL""")
    n2 = await conn.execute(
        f"""INSERT INTO creator_earnings (purchase_id, kind, creator_user_id, procedure_row_id, gross_paise,
                                         amount_paise, status, available_at)
           SELECT e.purchase_id, 'refund_debit', e.creator_user_id,
                  (array_agg(e.procedure_row_id) FILTER (WHERE e.procedure_row_id IS NOT NULL))[1],
                  sum(e.gross_paise), -sum(e.amount_paise),
                  'payable', now()
           FROM creator_earnings e JOIN procedure_purchases pp ON pp.id = e.purchase_id
           WHERE e.kind IN ({kinds_sql}) AND e.status = 'paid'
             AND pp.status = 'refunded'
           GROUP BY e.purchase_id, e.creator_user_id
           ON CONFLICT (purchase_id, kind, creator_user_id) DO NOTHING""")
    return int(n1.split()[-1]) + int(n2.split()[-1])


async def summary(pool: Any, creator_user_id: str) -> dict[str, Any]:
    """What one creator has earned, is owed and has been paid, in paise (Slice 14 unified breakdown)."""
    from app.services import tax_engine
    from app.services.payout_providers import min_threshold_paise

    uid = str(creator_user_id)
    rows = await pool.fetch(
        "SELECT status, (payout_id IS NOT NULL) AS in_payout, sum(amount_paise)::bigint AS paise, count(*) AS n "
        "FROM creator_earnings WHERE creator_user_id = $1 AND status <> 'reversed' GROUP BY 1, 2", uid)
    by = {(r["status"], r["in_payout"]): int(r["paise"] or 0) for r in rows}
    sales = sum(int(r["n"]) for r in rows)

    kind_rows = await pool.fetch(
        "SELECT kind, sum(amount_paise)::bigint AS paise, count(*) AS n "
        "FROM creator_earnings WHERE creator_user_id = $1 AND status <> 'reversed' GROUP BY 1", uid)
    by_kind = {str(r["kind"]): {"paise": int(r["paise"] or 0), "count": int(r["n"] or 0)} for r in kind_rows}

    acct = None
    try:
        acct = await pool.fetchrow(
            """SELECT kind, label, provider, rail, currency, verification_status, verified_name,
                      cooldown_until, auto_payout_cadence
                 FROM creator_payout_accounts WHERE creator_user_id = $1""", uid)
    except Exception:  # noqa: BLE001 -- pre-273 fallback
        acct = await pool.fetchrow("SELECT kind, label FROM creator_payout_accounts WHERE creator_user_id = $1", uid)

    payouts = await pool.fetch(
        "SELECT id::text AS id, amount_paise, status, created_at FROM creator_payouts WHERE creator_user_id = $1 "
        "ORDER BY created_at DESC LIMIT 20", uid)

    tax_status = None
    try:
        async with pool.acquire() as conn:
            tax_status = await tax_engine.get_tax_profile(conn, uid)
    except Exception:  # noqa: BLE001
        tax_status = None

    published_ways: list[dict[str, Any]] = []
    try:
        way_rows = await pool.fetch(
            """SELECT g.id::text AS id, g.goal_name, g.status, p.price_paise,
                      COALESCE(SUM(CASE WHEN e.status <> 'reversed' THEN e.amount_paise ELSE 0 END), 0)::bigint AS earned_paise,
                      COUNT(e.id) FILTER (WHERE e.status <> 'reversed')::int AS paid_runs
                 FROM goal_submissions g
                 LEFT JOIN procedures p ON p.id = g.parent_procedure_id AND p.t_invalid IS NULL
                 LEFT JOIN creator_earnings e
                        ON e.creator_user_id = $1 AND e.procedure_row_id = g.parent_procedure_id
                WHERE g.owner_id = $1
                  AND g.status IN ('approved', 'ai_approved', 'reviewing')
                  AND g.hidden_at IS NULL
                GROUP BY g.id, g.goal_name, g.status, p.price_paise, g.created_at
                ORDER BY earned_paise DESC, g.created_at DESC
                LIMIT 50""",
            uid,
        )
        published_ways = [
            {
                "id": str(r["id"]),
                "title": str(r["goal_name"] or "Untitled Way"),
                "status": str(r["status"] or "approved"),
                "price_paise": int(r["price_paise"]) if r["price_paise"] is not None else None,
                "earned_paise": int(r["earned_paise"] or 0),
                "paid_runs": int(r["paid_runs"] or 0),
            }
            for r in (way_rows or [])
        ]
    except Exception:  # noqa: BLE001
        published_ways = []

    acct_dict = dict(acct) if acct else None
    if acct_dict and acct_dict.get("cooldown_until") is not None:
        acct_dict["cooldown_until"] = acct_dict["cooldown_until"].isoformat()
    active_rail = (acct_dict or {}).get("rail") or ("upi" if (acct_dict or {}).get("kind") == "vpa" else "imps")
    payable_raw = by.get(("payable", False), 0)
    negative_debit = min(0, payable_raw)

    return {
        "held_paise": by.get(("held", False), 0),
        "payable_paise": max(0, payable_raw),
        "negative_debit_paise": abs(negative_debit),
        "in_payout_paise": by.get(("payable", True), 0),
        "paid_paise": by.get(("paid", True), 0) + by.get(("paid", False), 0),
        "entries": sales,
        "by_kind": by_kind,
        "published_ways": published_ways,
        "published_ways_count": len(published_ways),
        "hold_days": HOLD_DAYS,
        "min_payout_paise": min_threshold_paise(active_rail) if acct_dict else MIN_UPI_PAYOUT_PAISE,
        "thresholds": {
            "credits_paise": MIN_CREDIT_CONVERSION_PAISE,
            "upi_paise": MIN_UPI_PAYOUT_PAISE,
            "bank_paise": MIN_PAYOUT_PAISE,
            "intl_usd_cents": 2500,
        },
        "credit_bonus_bps": CREDIT_BONUS_BPS,
        "payouts_on": payouts_on(),
        "tax_status": tax_status,
        "account": acct_dict,
        "payouts": [{**dict(p), "created_at": p["created_at"].isoformat()} for p in payouts],
    }


async def ledger_feed(pool: Any, creator_user_id: str, *, kind: Optional[str] = None, limit: int = 50) -> list[dict[str, Any]]:
    """Paginated per-earning ledger rows for the /account/earnings receipt view."""
    lim = max(1, min(100, int(limit or 50)))
    params: list[Any] = [str(creator_user_id)]
    where = "WHERE creator_user_id = $1"
    if kind and kind != "all":
        params.append(str(kind).strip().lower())
        where += f" AND kind = ${len(params)}"
    params.append(lim)
    rows = await pool.fetch(
        f"""SELECT id::text AS id, purchase_id::text AS purchase_id, kind, procedure_row_id::text AS procedure_row_id,
                   gross_paise, amount_paise, status, available_at, created_at
              FROM creator_earnings {where}
             ORDER BY created_at DESC LIMIT ${len(params)}""",
        *params,
    )
    return [
        {
            "id": r["id"],
            "purchase_id": r["purchase_id"],
            "kind": r["kind"],
            "procedure_row_id": r["procedure_row_id"],
            "gross_paise": int(r["gross_paise"] or 0),
            "amount_paise": int(r["amount_paise"] or 0),
            "status": r["status"],
            "available_at": r["available_at"].isoformat() if r["available_at"] else None,
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        }
        for r in rows
    ]


async def convert_to_credits(
    pool: Any,
    creator_user_id: str,
    *,
    amount_paise: int,
    idempotency_key: str = "",
) -> dict[str, Any]:
    """Convert payable earnings (>= Rs 10) into non-withdrawable keळ Run Credits (+10% bonus).

    Constructive settlement: computes applicable TDS on the gross converted amount before crediting
    `org_wallet_credits` and posts a balanced double-entry `ledger_journals` transaction.
    """
    from app.services import ledger, tax_engine, wallet

    uid = str(creator_user_id)
    gross = int(amount_paise or 0)
    if gross < MIN_CREDIT_CONVERSION_PAISE:
        raise PayoutError(f"minimum conversion is Rs {MIN_CREDIT_CONVERSION_PAISE / 100:.0f}", 400)
    idem = str(idempotency_key or "").strip() or f"conv:{uid}:{gross}"

    async with pool.acquire() as conn:
        async with conn.transaction():
            payable = int(await conn.fetchval(
                "SELECT COALESCE(SUM(amount_paise), 0)::bigint FROM creator_earnings "
                "WHERE creator_user_id = $1 AND status = 'payable' AND payout_id IS NULL", uid) or 0)
            if payable < gross:
                raise PayoutError(
                    f"only Rs {max(0, payable) / 100:.2f} is ready to convert (requested Rs {gross / 100:.2f})", 409)

            tax_prof = await tax_engine.get_tax_profile(conn, uid)
            tds_q = tax_engine.compute_tds_paise(
                gross,
                regime=tax_prof["tds_regime"],
                entity_type=tax_prof["entity_type"],
                pan_verified=bool(tax_prof["pan_verified"]),
                fy_gross_so_far_paise=int(tax_prof["fy_gross_paise"]),
            )
            net_paise = max(1, gross - tds_q.tds_paise)
            bonus_paise = (net_paise * CREDIT_BONUS_BPS) // 10_000
            credited_paise = net_paise + bonus_paise
            credited_usd = wallet.usd_for_paise(credited_paise)

            # Find user's team org (`org_memberships`) or fall back to their personal account (`uid`).
            org_id = None
            if await conn.fetchval("SELECT to_regclass('public.org_memberships')"):
                org_id = await conn.fetchval(
                    "SELECT organization_id::text FROM org_memberships WHERE user_id::text = $1 ORDER BY created_at ASC LIMIT 1",
                    uid,
                )
            if not org_id:
                org_id = uid

            entries = [ledger.debit(f"liability:creator_payable:{uid}", gross)]
            if bonus_paise > 0:
                entries.append(ledger.debit("expense:creator_credit_bonus", bonus_paise))
            if tds_q.tds_paise > 0:
                entries.append(ledger.credit("liability:tds_payable_194o", tds_q.tds_paise))
            entries.append(ledger.credit(f"liability:wallet_credits:{org_id or uid}", credited_paise))

            journal_id = await ledger.post_journal(
                conn,
                idempotency_key=f"credit_conversion:{idem}",
                event_type="credit_conversion",
                reference_id=uid,
                entries=entries,
                metadata={"gross_paise": gross, "tds_paise": tds_q.tds_paise, "bonus_paise": bonus_paise},
            )
            if journal_id is None:
                raise PayoutError("this conversion was already processed", 409)

            conv_id = await conn.fetchval(
                """INSERT INTO creator_credit_conversions
                     (creator_user_id, org_id, gross_paise, tds_paise, net_paise, bonus_bps,
                      credited_paise, credited_usd, journal_id, non_withdrawable)
                   VALUES ($1, $2::uuid, $3, $4, $5, $6, $7, $8, $9::uuid, true)
                   RETURNING id::text""",
                uid, org_id, gross, tds_q.tds_paise, net_paise, CREDIT_BONUS_BPS,
                credited_paise, credited_usd, journal_id,
            )
            # Debit the creator's payable balance with a negative `credit_conversion` row
            await conn.execute(
                """INSERT INTO creator_earnings
                     (purchase_id, kind, creator_user_id, gross_paise, amount_paise, status,
                      available_at, tds_paise, conversion_id, source_label)
                   VALUES ($1::uuid, 'credit_conversion', $2, $3, $4, 'payable', now(), $5, $1::uuid,
                           'Converted to keळ Run Credits (non-withdrawable)')""",
                conv_id, uid, gross, -gross, tds_q.tds_paise,
            )
            await tax_engine.record_fy_withholding(conn, creator_user_id=uid, gross_paise=gross, tds_paise=tds_q.tds_paise)
            if org_id:
                await conn.execute(
                    """INSERT INTO org_wallet_credits
                         (organization_id, payment_ref, source, amount_paise, amount_usd, created_by)
                       VALUES ($1::uuid, $2, 'creator_credit_convert', $3, $4, $5)
                       ON CONFLICT (payment_ref) DO NOTHING""",
                    org_id, f"creator_conv:{conv_id}", credited_paise, credited_usd, f"creator:{uid}",
                )

    return {
        "conversion_id": conv_id,
        "gross_paise": gross,
        "tds_paise": tds_q.tds_paise,
        "net_paise": net_paise,
        "bonus_paise": bonus_paise,
        "credited_paise": credited_paise,
        "credited_usd": float(credited_usd),
        "non_withdrawable": True,
        "tds_reason": tds_q.reason,
    }


async def withdraw_now(pool: Any, creator_user_id: str, *, client: Any = None) -> dict[str, Any]:
    """Creator-initiated on-demand withdrawal via their configured PayoutProvider (Slice 14 §6.2)."""
    from app.services import ledger, tax_engine
    from app.services.payout_providers import ProviderError, get_provider, min_threshold_paise

    if not payouts_on():
        raise PayoutError("creator payouts are not switched on yet", 503)
    uid = str(creator_user_id)
    async with pool.acquire() as conn:
        acct = await conn.fetchrow(
            """SELECT fund_account_id, kind, provider, rail, currency, verification_status, cooldown_until
                 FROM creator_payout_accounts WHERE creator_user_id = $1""", uid)
        if acct is None:
            raise PayoutError("add a UPI id or bank account first", 400)
        if acct.get("cooldown_until") is not None:
            from datetime import datetime, timezone

            if acct["cooldown_until"] > datetime.now(timezone.utc):
                raise PayoutError(
                    "your payout account was recently changed; withdrawals unlock after the 24-hour security hold",
                    423,
                )
        rail = str(acct.get("rail") or ("upi" if acct["kind"] == "vpa" else "imps"))
        threshold = min_threshold_paise(rail)
        payable = int(await conn.fetchval(
            "SELECT COALESCE(SUM(amount_paise), 0)::bigint FROM creator_earnings "
            "WHERE creator_user_id = $1 AND status = 'payable' AND payout_id IS NULL", uid) or 0)
        if payable < threshold:
            raise PayoutError(
                f"minimum withdrawal for {rail.upper()} is Rs {threshold / 100:.0f} "
                f"(ready: Rs {max(0, payable) / 100:.2f})", 400)

        tax_prof = await tax_engine.get_tax_profile(conn, uid)
        tds_q = tax_engine.compute_tds_paise(
            payable,
            regime=tax_prof["tds_regime"],
            entity_type=tax_prof["entity_type"],
            pan_verified=bool(tax_prof["pan_verified"]),
            fy_gross_so_far_paise=int(tax_prof["fy_gross_paise"]),
        )
        net_paise = max(1, payable - tds_q.tds_paise)

        async with conn.transaction():
            pid = await conn.fetchval(
                """INSERT INTO creator_payouts
                     (creator_user_id, amount_paise, gross_paise, tds_paise, provider, rail, currency, trigger_mode)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, 'on_demand')
                   RETURNING id::text""",
                uid, net_paise, payable, tds_q.tds_paise,
                str(acct.get("provider") or "razorpayx"), rail, str(acct.get("currency") or "INR"),
            )
            await conn.execute(
                "UPDATE creator_earnings SET payout_id = $2::uuid "
                "WHERE creator_user_id = $1 AND status = 'payable' AND payout_id IS NULL",
                uid, pid,
            )
            await tax_engine.record_fy_withholding(conn, creator_user_id=uid, gross_paise=payable, tds_paise=tds_q.tds_paise)
            entries = [ledger.debit(f"liability:creator_payable:{uid}", payable)]
            if tds_q.tds_paise > 0:
                entries.append(ledger.credit("liability:tds_payable_194o", tds_q.tds_paise))
            entries.append(ledger.credit("asset:bank_operating", net_paise))
            jid = await ledger.post_journal(
                conn, idempotency_key=f"payout_init:{pid}", event_type="payout_init",
                reference_id=pid, entries=entries,
                metadata={"gross_paise": payable, "tds_paise": tds_q.tds_paise, "rail": rail},
            )
            if jid:
                await conn.execute("UPDATE creator_payouts SET journal_id = $2::uuid WHERE id = $1::uuid", pid, jid)

        prov = get_provider(str(acct.get("provider") or "razorpayx"))
        try:
            receipt = await prov.disburse(
                payout_id=pid,
                fund_account_id=str(acct["fund_account_id"]),
                rail=rail,
                net_amount_paise=net_paise,
                currency=str(acct.get("currency") or "INR"),
                client=client,
            )
        except ProviderError as exc:
            await _give_back(conn, pid, "failed", str(exc))
            raise PayoutError(str(exc), exc.status_code) from exc

        await conn.execute(
            "UPDATE creator_payouts SET razorpay_payout_id = $2, provider_payout_id = $2, status = $3, updated_at = now() "
            "WHERE id = $1::uuid",
            pid, receipt.provider_payout_id, receipt.status,
        )
        await _finish(conn, pid, receipt.status, dict(receipt.raw))
        return {
            "payout_id": pid,
            "gross_paise": payable,
            "tds_paise": tds_q.tds_paise,
            "net_paise": net_paise,
            "status": receipt.status,
            "provider": prov.name,
            "rail": rail,
        }


async def handle_provider_webhook(
    pool: Any, *, provider_name: str, raw_body: bytes, headers: Any
) -> dict[str, Any]:
    """Process an HMAC-verified payout status webhook from any configured PayoutProvider."""
    from app.services.payout_providers import ProviderError, get_provider

    prov = get_provider(provider_name)
    try:
        ev = prov.verify_webhook(raw_body=raw_body, headers=headers)
    except ProviderError as exc:
        raise PayoutError(str(exc), exc.status_code) from exc

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT id::text AS id, status FROM creator_payouts
                WHERE provider_payout_id = $1 OR razorpay_payout_id = $1 OR id::text = $2
                LIMIT 1""",
            ev.provider_payout_id, ev.payout_id or "",
        )
        if row is None:
            return {"matched": False, "provider": prov.name, "status": ev.status}
        if row["status"] in ("processed",) + DONE_BAD:
            return {"matched": True, "already_terminal": True, "payout_id": row["id"], "status": row["status"]}
        await conn.execute(
            "UPDATE creator_payouts SET status = $2, updated_at = now() WHERE id = $1::uuid",
            row["id"], ev.status,
        )
        await _finish(conn, row["id"], ev.status, dict(ev.raw or {}))
        return {"matched": True, "payout_id": row["id"], "status": ev.status}


# ------------------------------------------------------------------ RazorpayX

def payouts_on() -> bool:
    """Payouts move money, so they are opt-in, and need the RazorpayX account they are paid from."""
    return (os.environ.get("CREATOR_PAYOUTS") or "off").strip().lower() == "on" and bool(_account_number()) \
        and all(_auth())


def _auth() -> tuple[str, str]:
    return (os.environ.get("RAZORPAYX_KEY_ID") or os.environ.get("RAZORPAY_KEY_ID") or "",
            os.environ.get("RAZORPAYX_KEY_SECRET") or os.environ.get("RAZORPAY_KEY_SECRET") or "")


def _account_number() -> str:
    return (os.environ.get("RAZORPAYX_ACCOUNT_NUMBER") or "").strip()


async def _rzp(method: str, path: str, *, json: Optional[dict] = None, headers: Optional[dict] = None,
               client: Any = None) -> dict:
    """One RazorpayX call. Raises PayoutError(502) on a refusal; lets network errors through to the caller."""
    import httpx

    own = client is None
    client = client or httpx.AsyncClient(timeout=30)
    try:
        r = await client.request(method, f"{RAZORPAY_API}{path}", json=json, headers=headers or {}, auth=_auth())
    finally:
        if own:
            await client.aclose()
    if r.status_code >= 400:
        try:
            desc = (r.json().get("error") or {}).get("description") or r.text
        except Exception:  # noqa: BLE001
            desc = r.text
        raise PayoutError(f"RazorpayX refused it: {str(desc)[:200]}", 502)
    return r.json()


IFSC = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
ACCOUNT = re.compile(r"^[0-9]{9,18}$")
VPA = re.compile(r"^[A-Za-z0-9.\-_]{2,256}@[A-Za-z]{2,64}$")


def _mask_vpa(vpa: str) -> str:
    name, _, bank = vpa.partition("@")
    return f"{name[:1]}***@{bank}"


async def set_account(pool: Any, creator_user_id: str, *, name: str, vpa: str = "", ifsc: str = "",
                      account_number: str = "", client: Any = None) -> dict[str, Any]:
    """Register where a creator is paid: a UPI id, or a bank account (IFSC + number). Only RazorpayX's ids and a masked
    label are stored. -> {"kind", "label"}."""
    if not payouts_on():
        raise PayoutError("creator payouts are not switched on yet", 503)
    name = " ".join(str(name or "").split())[:120]
    if len(name) < 3:
        raise PayoutError("give the account holder's name")
    vpa, ifsc, account_number = str(vpa or "").strip(), str(ifsc or "").strip().upper(), \
        re.sub(r"\s", "", str(account_number or ""))
    if vpa:
        if not VPA.match(vpa):
            raise PayoutError("that does not look like a UPI id (name@bank)")
        kind, fund, label = "vpa", {"account_type": "vpa", "vpa": {"address": vpa}}, _mask_vpa(vpa)
    else:
        if not IFSC.match(ifsc) or not ACCOUNT.match(account_number):
            raise PayoutError("give a UPI id, or an IFSC code and a bank account number")
        kind = "bank_account"
        fund = {"account_type": "bank_account",
                "bank_account": {"name": name, "ifsc": ifsc, "account_number": account_number}}
        label = f"{ifsc} ****{account_number[-4:]}"
    contact = await _rzp("POST", "/contacts", json={"name": name, "type": "vendor",
                                                    "reference_id": str(creator_user_id)[:40]}, client=client)
    fa = await _rzp("POST", "/fund_accounts", json={"contact_id": contact["id"], **fund}, client=client)
    await pool.execute(
        "INSERT INTO creator_payout_accounts (creator_user_id, contact_id, fund_account_id, kind, label) "
        "VALUES ($1, $2, $3, $4, $5) ON CONFLICT (creator_user_id) DO UPDATE SET contact_id = EXCLUDED.contact_id, "
        "fund_account_id = EXCLUDED.fund_account_id, kind = EXCLUDED.kind, label = EXCLUDED.label, updated_at = now()",
        str(creator_user_id), contact["id"], fa["id"], kind, label)
    return {"kind": kind, "label": label}


async def pay(conn: Any, *, client: Any = None, pool: Any = None) -> list[dict]:
    """Disburse eligible creators via `withdraw_now()` so background sweeps enforce TDS,
    cooldown_until, per-rail thresholds, provider routing, and double-entry ledger parity."""
    sent = []
    if pool is not None:
        due = await conn.fetch(
            """SELECT e.creator_user_id AS creator, sum(e.amount_paise)::bigint AS paise,
                      COALESCE(a.rail, CASE WHEN a.kind = 'vpa' THEN 'upi' ELSE 'imps' END) AS rail
               FROM creator_earnings e JOIN creator_payout_accounts a ON a.creator_user_id = e.creator_user_id
               WHERE e.status = 'payable' AND e.payout_id IS NULL
                 AND (a.cooldown_until IS NULL OR a.cooldown_until <= now())
                 AND NOT EXISTS (SELECT 1 FROM creator_payouts p WHERE p.creator_user_id = e.creator_user_id
                                 AND p.status IN ('created', 'queued', 'pending', 'processing'))
               GROUP BY 1, 3 HAVING sum(e.amount_paise) >= $1""", MIN_UPI_PAISE)
        for d in due:
            try:
                res = await withdraw_now(pool, str(d["creator"]), client=client)
                sent.append(res)
            except PayoutError:
                continue  # below rail threshold or cooldown active; skip quietly
            except Exception:  # noqa: BLE001
                log.warning("sweep payout for %s failed; retrying next sweep", d["creator"], exc_info=True)
        return sent

    # Legacy conn-only fallback (tests calling pay(conn) directly): still respects cooldown_until.
    due = await conn.fetch(
        """SELECT e.creator_user_id AS creator, sum(e.amount_paise)::bigint AS paise
           FROM creator_earnings e JOIN creator_payout_accounts a ON a.creator_user_id = e.creator_user_id
           WHERE e.status = 'payable' AND e.payout_id IS NULL
             AND (a.cooldown_until IS NULL OR a.cooldown_until <= now())
             AND NOT EXISTS (SELECT 1 FROM creator_payouts p WHERE p.creator_user_id = e.creator_user_id
                             AND p.status IN ('created', 'queued', 'pending', 'processing'))
           GROUP BY 1 HAVING sum(e.amount_paise) >= $1""", MIN_PAYOUT_PAISE)
    for d in due:
        try:
            await _gather(conn, d["creator"])
        except Exception:  # noqa: BLE001 -- this creator waits for the next sweep; the others go on
            log.warning("payout for %s: could not gather the balance", d["creator"], exc_info=True)
    for p in await conn.fetch(
            """SELECT p.id::text AS id, p.amount_paise, a.fund_account_id, a.kind FROM creator_payouts p
               JOIN creator_payout_accounts a ON a.creator_user_id = p.creator_user_id
               WHERE p.status = 'created' AND p.razorpay_payout_id IS NULL"""):
        body = {"account_number": _account_number(), "fund_account_id": p["fund_account_id"],
                "amount": int(p["amount_paise"]), "currency": "INR",
                "mode": "UPI" if p["kind"] == "vpa" else "IMPS", "purpose": "payout",
                "queue_if_low_balance": True, "reference_id": p["id"][:40], "narration": "kell creator payout"}
        try:
            out = await _rzp("POST", "/payouts", json=body, headers={"X-Payout-Idempotency": p["id"]}, client=client)
        except PayoutError as exc:
            await _give_back(conn, p["id"], "failed", str(exc))
            continue
        except Exception:  # noqa: BLE001 -- no answer: keep 'created', the next sweep retries with the same key
            log.warning("payout %s: no answer from RazorpayX; retrying next sweep", p["id"], exc_info=True)
            continue
        status = out.get("status") if out.get("status") in OPEN + ("processed",) + DONE_BAD else "pending"
        await conn.execute("UPDATE creator_payouts SET razorpay_payout_id = $2, status = $3, updated_at = now() "
                           "WHERE id = $1::uuid", p["id"], str(out.get("id") or ""), status)
        await _finish(conn, p["id"], status, out)
        sent.append({"payout_id": p["id"], "amount_paise": int(p["amount_paise"]), "status": status})
    return sent


async def _gather(conn: Any, creator: str) -> None:
    """Put a creator's payable, unassigned earnings into one new payout row, all or nothing."""
    async with conn.transaction():
        pid = await conn.fetchval("INSERT INTO creator_payouts (creator_user_id, amount_paise) VALUES ($1, 1) "
                                  "RETURNING id::text", creator)
        total = await conn.fetchval(
            "WITH t AS (UPDATE creator_earnings SET payout_id = $2::uuid WHERE creator_user_id = $1 "
            "AND status = 'payable' AND payout_id IS NULL RETURNING amount_paise) SELECT sum(amount_paise) FROM t",
            creator, pid)
        if not total or int(total) < MIN_PAYOUT_PAISE:
            raise RuntimeError("payable balance changed while gathering it")   # rolls this creator back
        await conn.execute("UPDATE creator_payouts SET amount_paise = $2 WHERE id = $1::uuid", pid, int(total))


async def settle(conn: Any, *, client: Any = None) -> int:
    """Read open payouts back from RazorpayX and finish them."""
    n = 0
    for p in await conn.fetch("SELECT id::text AS id, razorpay_payout_id AS rid FROM creator_payouts "
                              "WHERE status IN ('created', 'queued', 'pending', 'processing') "
                              "AND razorpay_payout_id <> ''"):
        try:
            out = await _rzp("GET", f"/payouts/{p['rid']}", client=client)
        except Exception:  # noqa: BLE001 -- read it again next sweep
            log.warning("payout %s: could not read its status", p["id"], exc_info=True)
            continue
        status = out.get("status")
        if status in ("processed",) + DONE_BAD:
            await conn.execute("UPDATE creator_payouts SET status = $2, updated_at = now() WHERE id = $1::uuid",
                               p["id"], status)
            await _finish(conn, p["id"], status, out)
            n += 1
    return n


async def _finish(conn: Any, payout_id: str, status: str, out: dict) -> None:
    if status == "processed":
        await conn.execute("UPDATE creator_earnings SET status = 'paid' WHERE payout_id = $1::uuid", payout_id)
    elif status in DONE_BAD:
        reason = (out.get("status_details") or {}).get("description") or out.get("failure_reason") or status
        await _give_back(conn, payout_id, status, str(reason))


async def _give_back(conn: Any, payout_id: str, status: str, error: str) -> None:
    """A payout that did not happen: its earnings go back to payable for the next one."""
    await conn.execute("UPDATE creator_payouts SET status = $2, error = $3, updated_at = now() WHERE id = $1::uuid",
                       payout_id, status, error[:500])
    await conn.execute("UPDATE creator_earnings SET payout_id = NULL WHERE payout_id = $1::uuid AND status = 'payable'",
                       payout_id)


# ------------------------------------------------------------------ the sweep

async def sweep(pool: Any, *, client: Any = None) -> Optional[dict[str, Any]]:
    """Slice 37.9: PgBouncer-safe transactional sweep — never holds a DB connection across 30s HTTP calls.
    Phase 1 runs pure-DB accrual/release under a transaction-scoped `pg_try_advisory_xact_lock`, commits,
    and releases the connection; Phase 2 runs external RazorpayX/provider calls with short per-item DB updates."""
    from app.services import way_margins

    due_creators: list[str] = []
    open_payouts: list[dict[str, Any]] = []
    async with pool.acquire() as conn:
        async with conn.transaction():
            if not await conn.fetchval("SELECT pg_try_advisory_xact_lock($1)", LOCK_KEY):
                return None
            out: dict[str, Any] = {
                "accrued": await accrue(conn),
                "reversed": await reverse_refunded(conn),
                "released": await release(conn),
                "fees": await way_margins.fill_fees(conn),
            }
            if payouts_on():
                open_payouts = [
                    dict(r)
                    for r in await conn.fetch(
                        "SELECT id::text AS id, razorpay_payout_id AS rid FROM creator_payouts "
                        "WHERE status IN ('created', 'queued', 'pending', 'processing') "
                        "AND razorpay_payout_id <> ''"
                    )
                ]
                due_creators = [
                    str(r["creator"])
                    for r in await conn.fetch(
                        """SELECT e.creator_user_id AS creator
                           FROM creator_earnings e
                           JOIN creator_payout_accounts a ON a.creator_user_id = e.creator_user_id
                          WHERE e.status = 'payable' AND e.payout_id IS NULL
                            AND (a.cooldown_until IS NULL OR a.cooldown_until <= now())
                            AND NOT EXISTS (
                                SELECT 1 FROM creator_payouts p
                                 WHERE p.creator_user_id = e.creator_user_id
                                   AND p.status IN ('created', 'queued', 'pending', 'processing')
                            )
                          GROUP BY 1
                         HAVING sum(e.amount_paise) >= $1""",
                        MIN_UPI_PAISE,
                    )
                ]

    # DB connection is now released back to pool before any external RazorpayX/Cashfree/Dots HTTP calls!
    if payouts_on():
        settled_n = 0
        for p in open_payouts:
            try:
                resp = await _rzp("GET", f"/payouts/{p['rid']}", client=client)
            except Exception:  # noqa: BLE001
                continue
            status = resp.get("status")
            if status in OPEN + ("processed",) + DONE_BAD:
                async with pool.acquire() as conn:
                    await _finish(conn, p["id"], status, resp)
                settled_n += 1
        out["settled"] = settled_n

        paid_rows: list[dict[str, Any]] = []
        for creator_id in due_creators:
            try:
                res = await withdraw_now(pool, creator_id, client=client)
                paid_rows.append(res)
            except PayoutError:
                continue
            except Exception:  # noqa: BLE001
                log.warning("sweep payout for %s failed; retrying next sweep", creator_id, exc_info=True)
        out["paid"] = paid_rows
    return out


def start(pool: Any) -> Optional[asyncio.Task]:
    """Run the sweep in the background every SWEEP_SECONDS (CREATOR_LEDGER=off stops it)."""
    if (os.environ.get("CREATOR_LEDGER") or "on").strip().lower() == "off":
        return None

    async def loop() -> None:
        await asyncio.sleep(60)
        while True:
            try:
                got = await sweep(pool)
                if got and any(got.get(k) for k in ("accrued", "reversed", "released", "fees", "settled", "paid")):
                    log.info("creator ledger: %s", got)
            except Exception:  # noqa: BLE001 -- a bad sweep waits for the next one
                log.warning("creator ledger sweep failed", exc_info=True)
            await asyncio.sleep(SWEEP_SECONDS)

    return asyncio.get_running_loop().create_task(loop(), name="creator-ledger")
