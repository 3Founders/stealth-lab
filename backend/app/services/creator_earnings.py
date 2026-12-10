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
MIN_PAYOUT_PAISE = 50000            # Rs 500
SWEEP_SECONDS = 15 * 60
LOCK_KEY = 2350001                  # pg advisory lock for the sweep
RAZORPAY_API = "https://api.razorpay.com/v1"
OPEN = ("created", "queued", "pending", "processing")
DONE_BAD = ("reversed", "cancelled", "failed", "rejected")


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

    Every accrual that came from the purchase is reversed - the sale, a verifier's 5%, and a tool's
    wholesale cut - because a refund undoes what the purchase paid for (S05 3.9).
    """
    n1 = await conn.execute(
        """UPDATE creator_earnings e SET status = 'reversed'
           FROM procedure_purchases pp
           WHERE e.purchase_id = pp.id AND e.kind IN ('sale', 'verifier', 'tool_usage') AND pp.status = 'refunded'
             AND e.status IN ('held', 'payable') AND e.payout_id IS NULL""")
    n2 = await conn.execute(
        """INSERT INTO creator_earnings (purchase_id, kind, creator_user_id, procedure_row_id, gross_paise,
                                         amount_paise, status, available_at)
           SELECT e.purchase_id, 'refund_debit', e.creator_user_id,
                  (array_agg(e.procedure_row_id) FILTER (WHERE e.procedure_row_id IS NOT NULL))[1],
                  sum(e.gross_paise), -sum(e.amount_paise),
                  'payable', now()
           FROM creator_earnings e JOIN procedure_purchases pp ON pp.id = e.purchase_id
           WHERE e.kind IN ('sale', 'verifier', 'tool_usage') AND e.status = 'paid'
             AND pp.status = 'refunded'
           GROUP BY e.purchase_id, e.creator_user_id
           ON CONFLICT (purchase_id, kind, creator_user_id) DO NOTHING""")
    return int(n1.split()[-1]) + int(n2.split()[-1])


async def summary(pool: Any, creator_user_id: str) -> dict[str, Any]:
    """What one creator has earned, is owed and has been paid, in paise."""
    rows = await pool.fetch(
        "SELECT status, (payout_id IS NOT NULL) AS in_payout, sum(amount_paise)::bigint AS paise, count(*) AS n "
        "FROM creator_earnings WHERE creator_user_id = $1 AND status <> 'reversed' GROUP BY 1, 2", str(creator_user_id))
    by = {(r["status"], r["in_payout"]): int(r["paise"] or 0) for r in rows}
    sales = sum(int(r["n"]) for r in rows)
    acct = await pool.fetchrow("SELECT kind, label FROM creator_payout_accounts WHERE creator_user_id = $1",
                               str(creator_user_id))
    payouts = await pool.fetch(
        "SELECT id::text AS id, amount_paise, status, created_at FROM creator_payouts WHERE creator_user_id = $1 "
        "ORDER BY created_at DESC LIMIT 20", str(creator_user_id))
    return {"held_paise": by.get(("held", False), 0),
            "payable_paise": by.get(("payable", False), 0),
            "in_payout_paise": by.get(("payable", True), 0),
            "paid_paise": by.get(("paid", True), 0) + by.get(("paid", False), 0),
            "entries": sales, "hold_days": HOLD_DAYS, "min_payout_paise": MIN_PAYOUT_PAISE,
            "payouts_on": payouts_on(),
            "account": dict(acct) if acct else None,
            "payouts": [{**dict(p), "created_at": p["created_at"].isoformat()} for p in payouts]}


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


async def pay(conn: Any, *, client: Any = None) -> list[dict]:
    """One payout per creator whose payable balance reaches the minimum, and retry payouts whose request never got an
    answer (same idempotency key). -> what was sent."""
    sent = []
    # Creators due a payout: gather their payable, unassigned earnings into a new payout row.
    due = await conn.fetch(
        """SELECT e.creator_user_id AS creator, sum(e.amount_paise)::bigint AS paise
           FROM creator_earnings e JOIN creator_payout_accounts a ON a.creator_user_id = e.creator_user_id
           WHERE e.status = 'payable' AND e.payout_id IS NULL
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
    """The whole cycle once. None when another replica holds the lock."""
    async with pool.acquire() as conn:
        if not await conn.fetchval("SELECT pg_try_advisory_lock($1)", LOCK_KEY):
            return None
        try:
            from app.services import way_margins

            out: dict[str, Any] = {"accrued": await accrue(conn), "reversed": await reverse_refunded(conn),
                                   "released": await release(conn), "fees": await way_margins.fill_fees(conn)}
            if payouts_on():
                out["settled"] = await settle(conn, client=client)
                out["paid"] = await pay(conn, client=client)
            return out
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", LOCK_KEY)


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
