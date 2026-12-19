"""Per-procedure billing: a one-off licence to run one pinned Way version.

The design is docs/procedure_billing.md. The short version:

  * A price lives on the procedure VERSION (`procedures.price_paise`). NULL is unpriced (free);
    0 is a deliberate free listing (also free). Bounds: 0..100000 paise.
  * A licence is one row per (version, buyer). `UNIQUE (procedure_row_id, buyer_user_id)` makes
    paying twice for the same version impossible by construction.
  * The gateway is Razorpay Payment Links: fixed amount, one-time, hosted `short_url`. A Payment
    Link is the right primitive here because the Way page already redirects to a URL and because
    a one-off charge avoids the RBI recurring-mandate framework entirely.
  * Nothing is granted by the browser returning from checkout. The licence becomes `paid` only
    from a `payment_link.paid` webhook (or an explicit reconcile against the gateway), and the
    payment id is the idempotency key.
  * The gate is `check_entitlement`, called from `way_runs.start` (the common path for the
    website run, the MCP `run_way` tool and `submissions.start_run`).

Identity: the buyer is the Supabase subject (`who.actor_id`), because that is the `owner_id`
the submission and run paths already use. It is a UUID for a real signed-in person; the local
single-user operator (`local-user`) cannot buy, which is correct: there is no account to charge.
"""
from __future__ import annotations

import contextlib

import argparse
import asyncio
import json
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

import asyncpg

log = logging.getLogger(__name__)

RAZORPAY_LINKS = "https://api.razorpay.com/v1/payment_links"
MAX_PRICE_PAISE = 1_000_000         # Rs 10,000 (db/249); derived, never typed
DEFAULT_CALLBACK = "https://www.kell.org.in"


class ProcedureBillingError(Exception):
    """A refusal safe to show the buyer. `status_code` is the HTTP answer."""
    status_code = 400


class ProcedureNotPurchased(ProcedureBillingError):
    """A paid Way was run without a purchase. The named refusal the gate raises."""
    status_code = 402

    def __init__(self, price_paise: int, currency: str = "INR"):
        self.price_paise = int(price_paise)
        self.currency = currency or "INR"
        amount = f"{self.price_paise / 100:.2f}"
        super().__init__(f"this Way costs {self.currency} {amount} for one output; buy it before running it")


class ProcedureAlreadyUsed(ProcedureBillingError):
    """The buyer already received this Way's output; another output is another purchase."""
    status_code = 402

    def __init__(self, price_paise: int, currency: str = "INR"):
        self.price_paise = int(price_paise)
        self.currency = currency or "INR"
        amount = f"{self.price_paise / 100:.2f}"
        super().__init__(f"you already received this Way's output; buy another output for {self.currency} {amount}")


class ProcedureInUse(ProcedureBillingError):
    """A purchase is already bound to a run that is producing the output."""
    status_code = 409

    def __init__(self, message: str = "this purchase is already producing an output; wait for that run or cancel it"):
        super().__init__(message)


class PurchaseError(ProcedureBillingError):
    def __init__(self, message: str, status_code: int = 400):
        self.status_code = status_code
        super().__init__(message)


# ------------------------------------------------------------------ helpers

def _uuid(value: Any) -> Optional[str]:
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        return None


def _auth() -> tuple[str, str]:
    key = (os.environ.get("RAZORPAY_KEY_ID") or "").strip()
    secret = (os.environ.get("RAZORPAY_KEY_SECRET") or "").strip()
    if not key or not secret:
        raise PurchaseError("buying is not switched on yet", 503)
    return key, secret


def _callback(url: Optional[str]) -> str:
    """Only an http(s) URL we would send a buyer back to; anything else gets the public site."""
    if isinstance(url, str) and url.startswith(("https://", "http://")):
        return url[:2000]
    return DEFAULT_CALLBACK


async def procedure_row(pool: Any, ref: str) -> Optional[dict[str, Any]]:
    """One active procedure version by row id, stable procedure_id, or a goal submission id.

    When the ref is a submission, the submission id is carried on the answer so the purchase can
    return the buyer to that Way's own page rather than to whatever page the browser came from.
    """
    text = str(ref or "")
    sub = await pool.fetchrow(
        "SELECT id::text AS submission_id, parent_procedure_id::text AS parent "
        "FROM goal_submissions WHERE id::text = $1", text)
    if sub is not None and sub.get("parent"):
        text = str(sub["parent"])
    row = await pool.fetchrow(
        """SELECT id::text AS id, procedure_id::text AS procedure_id, version, name, goal,
                  price_paise, price_currency, availability::text AS availability,
                  visibility::text AS visibility, owner_id
           FROM procedures
           WHERE (id::text = $1 OR procedure_id::text = $1) AND t_invalid IS NULL AND availability = 'active'
           ORDER BY (id::text = $1) DESC, version DESC LIMIT 1""", text)
    if row is None:
        return None
    out = dict(row)
    out["submission_id"] = (sub or {}).get("submission_id")
    if out["submission_id"] is None:
        # Bought by procedure row rather than by Way: return the newest published Way of this version,
        # so the buyer still lands on a paid page instead of the bare site.
        latest = await pool.fetchrow(
            "SELECT id::text AS submission_id FROM goal_submissions "
            "WHERE parent_procedure_id = $1::uuid AND status IN ('approved', 'ai_approved') "
            "ORDER BY created_at DESC LIMIT 1", out["id"])
        out["submission_id"] = latest["submission_id"] if latest else None
    return out


def _comp_subjects() -> frozenset[str]:
    """Optional comma-separated subjects granted complimentary access on paid Ways via `KELL_FREE_SUBJECTS`."""
    raw = (os.environ.get("KELL_FREE_SUBJECTS") or "").strip()
    if not raw:
        return frozenset()
    return frozenset(s.strip() for s in raw.split(",") if s.strip())


async def runs_remaining(pool: Any, *, procedure_row_id: Any, buyer_user_id: Optional[str]) -> int:
    """Count how many paid, unconsumed, non-expired runs this buyer currently holds for this Way version."""
    if buyer_user_id and str(buyer_user_id).strip() in _comp_subjects():
        return 999
    buyer = _uuid(buyer_user_id)
    row_id = _uuid(procedure_row_id)
    if buyer is None or row_id is None:
        return 0
    val = await pool.fetchval(
        "SELECT count(*) FROM procedure_purchases "
        "WHERE procedure_row_id = $1::uuid AND buyer_user_id = $2::uuid "
        "AND status = 'paid' AND consumed_at IS NULL AND refund_state IS NULL "
        "AND (expires_at IS NULL OR expires_at > now())",
        row_id, buyer,
    )
    try:
        return int(val or 0)
    except (TypeError, ValueError):
        return 0


async def purchase_status(pool: Any, *, procedure_row_id: Any, buyer_user_id: Optional[str]) -> str:
    """'none' | 'paid' | 'used' | 'refund_pending' | 'refunded' for this buyer and this exact version.

    'paid' means at least one output is bought and not yet produced. 'used' means every paid
    output was already produced; producing another one needs another purchase. A buyer may hold
    several paid, unconsumed purchases at once (a prepaid batch or an operator comp), so the
    answer is "is there any unconsumed paid row", not "what does the newest row say".
    """
    if buyer_user_id and str(buyer_user_id).strip() in _comp_subjects():
        return "paid"
    buyer = _uuid(buyer_user_id)
    row_id = _uuid(procedure_row_id)
    if buyer is None or row_id is None:
        return "none"
    rows = await pool.fetch(
        "SELECT status, consumed_at, expires_at, refund_state FROM procedure_purchases "
        "WHERE procedure_row_id = $1::uuid AND buyer_user_id = $2::uuid ORDER BY created_at DESC",
        row_id, buyer)
    now = datetime.now(timezone.utc)
    paid_unconsumed = False
    paid_consumed = False
    refunded = False
    refund_pending = False
    for r in rows:
        if r["status"] == "paid" and r.get("refund_state") is not None:
            refund_pending = True               # failed twice (db/232): owed back, can never run again
        elif r["status"] == "paid":
            if r["consumed_at"] is not None:
                paid_consumed = True
            elif r["expires_at"] is None or r["expires_at"] > now:
                paid_unconsumed = True
        elif r["status"] == "refunded":
            refunded = True
    if paid_unconsumed:
        return "paid"
    if paid_consumed:
        return "used"
    if refund_pending:
        return "refund_pending"
    if refunded:
        return "refunded"
    return "none"


async def licence_status(pool: Any, *, procedure_row_id: Any, buyer_user_id: Optional[str]) -> str:
    """Compatibility for the old field: a paid, unconsumed purchase reads as 'purchased'."""
    status = await purchase_status(pool, procedure_row_id=procedure_row_id, buyer_user_id=buyer_user_id)
    return "purchased" if status == "paid" else ("refunded" if status == "refunded" else "none")


async def check_entitlement(pool: Any, *, procedure_row_id: Any,
                            buyer_user_id: Optional[str]) -> Optional[dict[str, Any]]:
    """The gate: return the paid, unconsumed purchase for this version, or raise the named refusal.

    A free version (price NULL or 0) returns None and never queries a purchase. A paid version with
    no purchase raises ProcedureNotPurchased; a purchase already used raises ProcedureAlreadyUsed;
    one already bound to a running output raises ProcedureInUse. The returned row is what
    `way_runs.start` binds to the run so one purchase produces exactly one output.
    """
    if buyer_user_id and str(buyer_user_id).strip() in _comp_subjects():
        return None
    row = await pool.fetchrow(
        "SELECT price_paise, price_currency FROM procedures WHERE id::text = $1 AND t_invalid IS NULL",
        str(procedure_row_id))
    if row is None:
        return None                             # the caller's own loader owns "no such Way"
    price = row["price_paise"]
    if price is None or int(price) <= 0:
        return None
    currency = row["price_currency"] or "INR"
    buyer = _uuid(buyer_user_id)
    row_id = _uuid(procedure_row_id)
    if buyer is None or row_id is None:
        raise ProcedureNotPurchased(int(price), currency)
    # Prefer a row no run has claimed yet; if every one is bound, the selected row
    # still triggers ProcedureInUse below, which is the honest refusal.
    purchase = await pool.fetchrow(
        "SELECT id::text AS id, status, consumed_at, used_by_run_id, tier, size_limit, cap_rupees FROM procedure_purchases "
        "WHERE procedure_row_id = $1::uuid AND buyer_user_id = $2::uuid AND status = 'paid' "
        "AND consumed_at IS NULL AND refund_state IS NULL AND (expires_at IS NULL OR expires_at > now()) "
        "ORDER BY (used_by_run_id IS NULL) DESC, created_at DESC LIMIT 1", row_id, buyer)
    if purchase is None:
        used = await pool.fetchval(
            "SELECT 1 FROM procedure_purchases WHERE procedure_row_id = $1::uuid AND buyer_user_id = $2::uuid "
            "AND status = 'paid' AND consumed_at IS NOT NULL LIMIT 1", row_id, buyer)
        if used:
            raise ProcedureAlreadyUsed(int(price), currency)
        raise ProcedureNotPurchased(int(price), currency)
    if purchase["used_by_run_id"] is not None:
        raise ProcedureInUse()
    return dict(purchase)


async def bind_purchase(pool: Any, *, purchase_id: str, run_id: str) -> None:
    """Bind one purchase to the run that will produce its output; a second run is refused."""
    done = await pool.fetchval(
        "UPDATE procedure_purchases SET used_by_run_id = $2::uuid "
        "WHERE id = $1::uuid AND status = 'paid' AND consumed_at IS NULL "
        "AND (used_by_run_id IS NULL OR used_by_run_id = $2::uuid) RETURNING 1",
        str(purchase_id), str(run_id))
    if not done:
        raise ProcedureInUse()


async def consume_run(pool: Any, run_id: str) -> None:
    """The run reached done: its output was produced, so the purchase is spent."""
    await pool.execute(
        "UPDATE procedure_purchases SET consumed_at = now() "
        "WHERE used_by_run_id = $1::uuid AND consumed_at IS NULL", str(run_id))


async def release_run(pool: Any, run_id: str) -> None:
    """Give the purchase back without counting anything (a cancel before any output)."""
    await pool.execute(
        "UPDATE procedure_purchases SET used_by_run_id = NULL "
        "WHERE used_by_run_id = $1::uuid AND consumed_at IS NULL", str(run_id))


# ------------------------------------------------------------------ one purchase, one room (db/255)

async def room_for_purchase(pool: Any, purchase_id: str) -> Optional[str]:
    """The room a purchase already started, if any."""
    try:
        return await pool.fetchval(
            "SELECT id::text FROM way_runs WHERE purchase_id = $1::uuid", str(purchase_id))
    except Exception:  # noqa: BLE001 -- before 255 is applied a purchase simply has no keyed room
        return None


@contextlib.asynccontextmanager
async def purchase_lock(pool: Any, purchase_id: str):
    """Serialize "look up or create the room for this purchase" (docs/blinkit/slice05spec.md 3.2).

    The unique index `uq_way_run_purchase` is the backstop, but the kernel creates the row and this
    lane cannot change the kernel, so the product side serializes on the purchase id: the second
    concurrent Start blocks here until the first has created and claimed its room, then finds it and
    answers 200 with the same room. A retry of the same Start therefore never leaves an orphan room
    holding a lease.
    """
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"purchase:{purchase_id}")
            yield


async def claim_room_for_purchase(pool: Any, purchase_id: str, run_id: str) -> bool:
    """Attach a run to its purchase. False means another run already did, so that one is the room."""
    try:
        got = await pool.fetchval(
            "UPDATE way_runs SET purchase_id = $1::uuid WHERE id = $2::uuid AND purchase_id IS NULL "
            "RETURNING 1", str(purchase_id), str(run_id))
    except Exception as exc:  # noqa: BLE001 -- the unique index is the backstop for a lost race
        if "uq_way_run_purchase" in str(exc) or "duplicate key" in str(exc):
            return False
        raise
    return bool(got)


async def paid_purchase_id(pool: Any, *, procedure_row_id: Any, buyer_user_id: Optional[str]) -> Optional[str]:
    """The unbought paid output this buyer holds on this version, if any."""
    if not buyer_user_id:
        return None
    return await pool.fetchval(
        """SELECT id::text FROM procedure_purchases
            WHERE procedure_row_id = $1::uuid AND buyer_user_id::text = $2 AND status = 'paid'
              AND consumed_at IS NULL AND refund_state IS NULL AND used_by_run_id IS NULL
            ORDER BY granted_at DESC NULLS LAST, created_at DESC LIMIT 1""",
        str(procedure_row_id), str(buyer_user_id))


# ------------------------------------------------------------------ settlement (db/255)

#: How long a creator's earning is held before it is payable (matching creator_earnings.HOLD_DAYS).
_EARN_HOLD_DAYS = 7


def _usd_to_paise(value: Any) -> int:
    """Provider billing is in USD; the ledger is paise. Uses canonical services/fx.py."""
    from app.services import fx
    return fx.usd_to_paise(value)


async def settle_run(pool: Any, run_id: str) -> Optional[dict[str, Any]]:
    """Record a done run's money exactly once, and accrue multi-actor earnings (S05 + Slice 14).

    The row of record is `room_settlements`, keyed by the room: a retried call inserts nothing and
    accrues nothing. In Slice 14 this also attributes earnings to:
      * Parent Way author (`sale`) + creator-referred UTM boost (`referral_bonus`)
      * Nested Sub-Way authors (`subway_usage`)
      * Public custom model hosts (`model_usage`) — including turns run inside Slice 13 harnesses
      * Commercial tool / hosted-repo owners (`tool_usage`)
      * Commercial harness / external A2A agent owners (`harness_usage`)
      * Quality verifiers (`verifier`) & upstream OSS licensors (`upstream`)
    and posts one balanced double-entry `ledger_journals` transaction.
    """
    from app.services import ledger, way_pricing
    from app.services.access import TenantScope, tenant_transaction

    async with tenant_transaction(pool, TenantScope.unrestricted()) as conn:
        purchase = await conn.fetchrow(
            """SELECT id::text AS id, procedure_row_id::text AS way, amount_paise, fee_paise,
                      buyer_user_id::text AS buyer
                 FROM procedure_purchases
                WHERE used_by_run_id = $1::uuid AND status = 'paid' AND consumed_at IS NOT NULL
                  AND refund_state IS NULL AND amount_paise > 0""", str(run_id))
        if purchase is None:
            return None

        run = await conn.fetchrow(
            "SELECT cost_usd, procedure_row_id::text AS way, room_key FROM way_runs WHERE id = $1::uuid",
            str(run_id))
        way = (run["way"] if run else None) or purchase["way"]
        buyer_id = str(purchase.get("buyer") or "").strip()
        creator = await conn.fetchval("SELECT owner_id FROM procedures WHERE id = $1::uuid", way)
        creator_id = str(creator or "").strip()
        is_self_buy = bool(creator_id and buyer_id and creator_id == buyer_id)

        # 1. Tool vs Harness/Agent metered calls
        tool_usd = await conn.fetchval(
            "SELECT COALESCE(SUM(cost_usd), 0) FROM tool_calls WHERE run_id = $1::uuid", str(run_id))
        tool_rows: list[Any] = []
        harness_rows: list[Any] = []
        try:
            all_calls = await conn.fetch(
                """SELECT tr.owner_id AS owner,
                          COALESCE(tc.actor_kind, 'tool') AS actor_kind,
                          SUM(COALESCE(tc.unit_price_paise, 0))::bigint AS amount_paise,
                          SUM(COALESCE(tc.cost_usd, 0))::float8 AS cost_usd
                     FROM tool_calls tc JOIN tool_registrations tr ON tr.id = tc.registration
                    WHERE tc.run_id = $1::uuid AND tc.outcome = 'ok'
                      AND (tc.unit_price_paise > 0 OR tc.cost_usd > 0)
                    GROUP BY tr.owner_id, COALESCE(tc.actor_kind, 'tool')""",
                str(run_id),
            )
            for row in all_calls:
                # Self-buy guard: running your own tool/agent accrues 0 wholesale payout
                if buyer_id and str(row["owner"] or "") == buyer_id:
                    continue
                if str(row["actor_kind"]) in ("agent", "harness"):
                    harness_rows.append(row)
                else:
                    tool_rows.append(row)
        except Exception:  # noqa: BLE001 -- pre-273 fallback
            tool_rows = list(await conn.fetch(
                """SELECT tr.owner_id AS owner,
                          SUM(COALESCE(tc.unit_price_paise, 0))::bigint AS amount_paise,
                          SUM(COALESCE(tc.cost_usd, 0))::float8 AS cost_usd
                     FROM tool_calls tc JOIN tool_registrations tr ON tr.id = tc.registration
                    WHERE tc.run_id = $1::uuid AND tc.outcome = 'ok'
                      AND (tc.unit_price_paise > 0 OR tc.cost_usd > 0)
                    GROUP BY tr.owner_id""",
                str(run_id),
            ))

        tool_creator_gross = sum(
            int(r["amount_paise"] or 0) if int(r["amount_paise"] or 0) > 0 else _usd_to_paise(r["cost_usd"])
            for r in tool_rows
        )
        harness_agent_gross = sum(
            int(r["amount_paise"] or 0) if int(r["amount_paise"] or 0) > 0 else _usd_to_paise(r["cost_usd"])
            for r in harness_rows
        )
        tool_platform_paise = max(0, _usd_to_paise(tool_usd) - tool_creator_gross - harness_agent_gross)

        # 2. Public custom model host calls (`tier = 'creator'`, including turns inside Slice 13 harnesses)
        from app.services import fx
        paise_per_usd = fx.inr_per_usd() * 100.0
        model_creator_rows: list[Any] = []
        try:
            raw_models = await conn.fetch(
                """SELECT cml.owner_id AS owner,
                          SUM(CASE WHEN ma.cost_paise > 0 THEN ma.cost_paise
                                   ELSE ROUND(COALESCE(ma.cost_usd, 0) * $2)::bigint END)::bigint AS cost_paise
                     FROM model_attempts ma
                     JOIN custom_model_listings cml ON cml.id = ma.listing_id
                    WHERE ma.run_id = $1::uuid AND ma.tier = 'creator' AND ma.outcome = 'ok'
                    GROUP BY cml.owner_id""",
                str(run_id), paise_per_usd,
            )
            model_creator_rows = [
                r for r in raw_models if not (buyer_id and str(r["owner"] or "") == buyer_id) and int(r["cost_paise"] or 0) > 0
            ]
        except Exception:  # noqa: BLE001 -- pre-273 fallback
            model_creator_rows = []
        model_creator_gross = sum(int(r["cost_paise"] or 0) for r in model_creator_rows)
        total_model_paise = _usd_to_paise(run["cost_usd"] if run else 0)
        model_platform_paise = max(0, total_model_paise - model_creator_gross)

        # 3. Nested Sub-Way authors (`way_runs.parent_room_key`)
        subway_owners: list[tuple[str, int]] = []
        subway_wholesale_req = 0
        try:
            rkey = run["room_key"] if run else None
            if rkey:
                child_rows = await conn.fetch(
                    """SELECT p.owner_id AS owner, COALESCE(p.price_paise, 0)::bigint AS child_price
                         FROM way_runs c
                         JOIN procedures p ON p.id = c.procedure_row_id
                        WHERE c.parent_room_key = $1
                          AND c.status IN ('done', 'verified')""",
                    str(rkey),
                )
                for cr in child_rows:
                    co = str(cr["owner"] or "").strip()
                    if not co or co == creator_id or co == buyer_id:
                        continue  # self-nesting merges into parent sale; self-buy earns 0
                    c_price = int(cr["child_price"] or 0)
                    # Wholesale Sub-Way royalty = 20% of child's gross price (min 100 paise if unpriced)
                    royalty = max(100, int(round(c_price * 0.20))) if c_price > 0 else 100
                    subway_owners.append((co, royalty))
                    subway_wholesale_req += royalty
        except Exception:  # noqa: BLE001
            subway_owners = []
            subway_wholesale_req = 0

        # 4. Verifier & upstream OSS license
        verifier = await conn.fetchrow(
            """SELECT id::text AS id, verifier_user_id, (payout_cap_paise - earned_paise) AS room_left
                 FROM way_verifications
                WHERE run_id = $1::uuid AND procedure_row_id = $2::uuid AND payout_cap_paise > earned_paise
                LIMIT 1""", str(run_id), way)
        upstream_bps = 0
        upstream_owner = None
        try:
            ul = await conn.fetchrow(
                """SELECT ul.royalty_bps, ul.owner_id
                     FROM upstream_licences ul
                     JOIN procedures p ON p.source_key = ul.github_repo
                    WHERE p.id = $1::uuid LIMIT 1""", way)
            if ul:
                upstream_bps = int(ul["royalty_bps"] or 0)
                upstream_owner = str(ul.get("owner_id") or "").strip() or None
        except Exception:  # noqa: BLE001
            upstream_bps = 0

        # 5. Creator-referred traffic attribution boost (`user_attribution`, db/271, 30-day window)
        creator_referred = False
        if creator_id and buyer_id and not is_self_buy:
            try:
                attr = await conn.fetchrow(
                    """SELECT first_ref, last_ref, last_touched_at
                         FROM user_attribution
                        WHERE subject = $1
                          AND last_touched_at > now() - interval '30 days'""",
                    buyer_id,
                )
                if attr:
                    refs = {str(attr.get("first_ref") or "").strip(), str(attr.get("last_ref") or "").strip()}
                    creator_referred = creator_id in refs or f"creator:{creator_id}" in refs
            except Exception:  # noqa: BLE001
                creator_referred = False

        net_estimate = max(0, int(purchase["amount_paise"]) - int(purchase["fee_paise"] or 0))
        verifier_request = (net_estimate * 5) // 100 if verifier is not None else 0
        if verifier is not None:
            verifier_request = min(verifier_request, int(verifier["room_left"] or 0))

        split = way_pricing.compositional_settlement_split(
            int(purchase["amount_paise"]),
            model_platform_paise=model_platform_paise,
            model_creator_gross_paise=model_creator_gross,
            tool_platform_paise=tool_platform_paise,
            tool_creator_gross_paise=tool_creator_gross,
            harness_agent_gross_paise=harness_agent_gross,
            subway_wholesale_paise=subway_wholesale_req,
            verifier_request_paise=verifier_request,
            upstream_bps=upstream_bps,
            creator_referred=creator_referred,
            actual_pg_fee_paise=int(purchase["fee_paise"]) if purchase.get("fee_paise") else None,
        )
        if is_self_buy:
            # Self-buy: zero creator sale & referral bonus; redirect into platform
            split["platform"] += split["creator"] + split["referral_bonus"]
            split["creator"] = 0
            split["referral_bonus"] = 0

        # Persist room_settlements (with pre-273 fallback if new columns aren't migrated yet)
        try:
            inserted = await conn.fetchrow(
                """INSERT INTO room_settlements
                     (room_id, purchase_id, gross_paise, fee_paise, creator_paise, subway_paise,
                      verifier_paise, upstream_paise, referral_bonus_paise,
                      model_paise, model_creator_paise, tool_paise, tool_creator_paise,
                      harness_agent_paise, sandbox_paise, reviewer_paise, platform_paise, cogs_clamped)
                   VALUES ($1::uuid, $2::uuid, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18)
                   ON CONFLICT (room_id) DO NOTHING
                   RETURNING room_id::text AS room_id""",
                str(run_id), purchase["id"], split["gross"], split["fee"], split["creator"], split["subway"],
                split["verifier"], split["upstream"], split["referral_bonus"],
                split["model_platform"], split["model_creator"], split["tool_platform"], split["tool_creator"],
                split["harness_agent"], split["sandbox"], split["reviewer"], split["platform"],
                bool(split["cogs_clamped"]))
        except Exception:  # noqa: BLE001 -- pre-273 schema fallback
            inserted = await conn.fetchrow(
                """INSERT INTO room_settlements
                     (room_id, purchase_id, gross_paise, fee_paise, creator_paise, verifier_paise,
                      upstream_paise, model_paise, tool_paise, reviewer_paise, platform_paise)
                   VALUES ($1::uuid, $2::uuid, $3, $4, $5, $6, $7, $8, $9, $10, $11)
                   ON CONFLICT (room_id) DO NOTHING
                   RETURNING room_id::text AS room_id""",
                str(run_id), purchase["id"], split["gross"], split["fee"], split["creator"], split["verifier"],
                split["upstream"], split["model_platform"] + split["model_creator"],
                split["tool_platform"] + split["tool_creator"] + split["harness_agent"],
                split["reviewer"], split["platform"] + split["subway"] + split["referral_bonus"] + split["sandbox"])
        if inserted is None:
            return None                     # already settled: retry is a no-op

        await conn.execute(
            "UPDATE procedure_purchases SET room_id = $1::uuid WHERE id = $2::uuid AND room_id IS NULL",
            str(run_id), purchase["id"])

        actor_credits: list[tuple[str, int]] = []

        async def _accrue(kind: str, uid: str, amount: int) -> None:
            if not uid or amount <= 0:
                return
            await conn.execute(
                """INSERT INTO creator_earnings
                     (purchase_id, kind, creator_user_id, procedure_row_id, gross_paise, amount_paise,
                      status, available_at)
                   VALUES ($1::uuid, $2, $3, $4::uuid, $5, $6, 'held', now() + make_interval(days => $7))
                   ON CONFLICT (purchase_id, kind, creator_user_id) DO NOTHING""",
                purchase["id"], kind, uid, way, split["gross"], int(amount), _EARN_HOLD_DAYS)
            actor_credits.append((uid, int(amount)))

        if creator_id and split["creator"] > 0:
            await _accrue("sale", creator_id, split["creator"])
        if creator_id and split["referral_bonus"] > 0:
            await _accrue("referral_bonus", creator_id, split["referral_bonus"])
        if verifier is not None and split["verifier"] > 0:
            await _accrue("verifier", str(verifier["verifier_user_id"]), split["verifier"])
            await conn.execute(
                "UPDATE way_verifications SET earned_paise = earned_paise + $2 WHERE id = $1::uuid",
                verifier["id"], split["verifier"])
        if upstream_owner and split["upstream"] > 0:
            await _accrue("upstream", upstream_owner, split["upstream"])
        if split["subway"] > 0 and subway_owners:
            for uid, share in way_pricing.hamilton_allocate(split["subway"], subway_owners).items():
                await _accrue("subway_usage", uid, share)
        if split["model_creator"] > 0 and model_creator_rows:
            weights = [(str(r["owner"]), int(r["cost_paise"] or 0)) for r in model_creator_rows]
            for uid, share in way_pricing.hamilton_allocate(split["model_creator"], weights).items():
                await _accrue("model_usage", uid, share)
        if split["tool_creator"] > 0 and tool_rows:
            weights = [
                (str(r["owner"]), int(r["amount_paise"] or 0) or _usd_to_paise(r["cost_usd"]))
                for r in tool_rows
            ]
            for uid, share in way_pricing.hamilton_allocate(split["tool_creator"], weights).items():
                await _accrue("tool_usage", uid, share)
        if split["harness_agent"] > 0 and harness_rows:
            weights = [
                (str(r["owner"]), int(r["amount_paise"] or 0) or _usd_to_paise(r["cost_usd"]))
                for r in harness_rows
            ]
            for uid, share in way_pricing.hamilton_allocate(split["harness_agent"], weights).items():
                await _accrue("harness_usage", uid, share)

        # Post balanced double-entry ledger journal (best-effort on pre-273 DBs, exact on 273+)
        try:
            platform_cogs = (
                split["model_platform"] + split["tool_platform"] + split["sandbox"] + split["reviewer"]
                + (split["upstream"] if not upstream_owner else 0)
            )
            entries = ledger.build_settlement_entries(
                gross_paise=split["gross"],
                fee_paise=split["fee"],
                platform_paise=split["platform"],
                cogs_paise=platform_cogs,
                actor_credits=actor_credits,
            )
            if entries:
                await ledger.post_journal(
                    conn,
                    idempotency_key=f"settlement:{run_id}",
                    event_type="settlement",
                    reference_id=str(run_id),
                    entries=entries,
                    metadata={"purchase_id": purchase["id"], "way": way},
                )
        except Exception:  # noqa: BLE001 -- pre-273 DB fallback
            log.debug("double-entry journal skipped for run %s (pre-273 or test stub)", run_id)

    # Preserve legacy keys (`model`, `tool`) alongside the new compositional keys for S05/S08 callers
    return {
        "room_id": str(run_id),
        "purchase_id": purchase["id"],
        **split,
        "model": split["model_platform"] + split["model_creator"],
        "tool": split["tool_platform"] + split["tool_creator"] + split["harness_agent"],
    }


# ------------------------------------------------------------------ failures, cancels, refunds (db/232)

# How many failed runs one purchase pays for before kell stops retrying and owes the money back
# (docs/blinkit/marketplace_pricing_and_quality.md §1.1, §10.5).
MAX_FAILED_ATTEMPTS = 2


async def fail_run(pool: Any, run_id: str, *, reason: str = "") -> Optional[dict[str, Any]]:
    """The run failed. Count it on its purchase: below the cap, give the purchase back for a retry; at the cap, keep it
    bound (it can never run again) and mark the payment owed back. -> {"attempts", "refund"} or None (no purchase,
    i.e. a free Way). The refund itself is `request_refund`, called by the caller after this returns."""
    row = await pool.fetchrow(
        "UPDATE procedure_purchases SET failed_attempts = failed_attempts + 1, "
        "  used_by_run_id = CASE WHEN failed_attempts + 1 >= $2 THEN used_by_run_id ELSE NULL END, "
        "  refund_state = CASE WHEN failed_attempts + 1 >= $2 THEN 'due' ELSE refund_state END, "
        "  refund_reason = CASE WHEN failed_attempts + 1 >= $2 THEN $3 ELSE refund_reason END "
        "WHERE used_by_run_id = $1::uuid AND consumed_at IS NULL AND status = 'paid' AND refund_state IS NULL "
        "RETURNING id::text AS id, failed_attempts, refund_state",
        str(run_id), MAX_FAILED_ATTEMPTS,
        f"failed {MAX_FAILED_ATTEMPTS} times; last: {(reason or 'no reason given')[:300]}")
    if row is None:
        return None
    return {"purchase_id": row["id"], "attempts": row["failed_attempts"], "refund": row["refund_state"] == "due"}


async def cancel_run(pool: Any, run_id: str, *, produced_output: bool) -> str:
    """The person cancelled. Before any output the purchase comes back; after output it is used, or a person could run
    to near the end, keep the files, cancel and run again for free. -> 'released' | 'used'."""
    if produced_output:
        await pool.execute(
            "UPDATE procedure_purchases SET consumed_at = now(), consumed_reason = 'cancelled_after_output' "
            "WHERE used_by_run_id = $1::uuid AND consumed_at IS NULL AND refund_state IS NULL", str(run_id))
        return "used"
    await release_run(pool, run_id)
    return "released"


def auto_refund_on() -> bool:
    """Refunds move money, so the automatic path is opt-in: off, an owed refund is emailed to the team instead."""
    return (os.environ.get("WAY_AUTO_REFUND") or "").strip().lower() in ("1", "on", "true", "yes")


async def request_refund(pool: Any, purchase_id: str, *, client: Any = None) -> str:
    """Ask Razorpay to refund an owed purchase in full. -> the purchase's refund_state afterwards.

    Exactly one caller can move a purchase from 'due' to 'requested' (the UPDATE is the lock), so a retried call never
    refunds twice. The purchase only becomes status='refunded' when Razorpay's verified refund webhook arrives
    (refund_by_payment), as for any refund. With WAY_AUTO_REFUND off, or no payment id, it stays 'due' and the team
    is emailed."""
    row = await pool.fetchrow(
        "SELECT id::text AS id, payment_ref, amount_paise, refund_state, refund_reason, buyer_user_id::text AS buyer, "
        "procedure_row_id::text AS way FROM procedure_purchases WHERE id = $1::uuid", str(purchase_id))
    if row is None or row["refund_state"] != "due":
        return row["refund_state"] if row else "missing"
    if not auto_refund_on() or not row["payment_ref"]:
        await notify_refund_owed(dict(row))
        return "due"
    claimed = await pool.fetchval(
        "UPDATE procedure_purchases SET refund_state = 'requested' WHERE id = $1::uuid AND refund_state = 'due' "
        "RETURNING 1", str(purchase_id))
    if not claimed:
        return await pool.fetchval("SELECT refund_state FROM procedure_purchases WHERE id = $1::uuid", str(purchase_id))
    try:
        refund = await _razorpay_refund(row["payment_ref"], int(row["amount_paise"]),
                                        notes={"purchase_id": row["id"], "reason": (row["refund_reason"] or "")[:200]},
                                        client=client)
    except Exception as exc:  # noqa: BLE001 -- a refused refund is a person's job, never a lost one
        await pool.execute(
            "UPDATE procedure_purchases SET refund_state = 'failed', refund_error = $2 WHERE id = $1::uuid",
            str(purchase_id), str(exc)[:500])
        await notify_refund_owed({**dict(row), "refund_state": "failed", "error": str(exc)[:300]})
        return "failed"
    await pool.execute("UPDATE procedure_purchases SET refund_ref = $2 WHERE id = $1::uuid",
                       str(purchase_id), str(refund.get("id") or ""))
    return "requested"


async def _razorpay_refund(payment_id: str, amount_paise: int, *, notes: dict[str, str],
                           client: Any = None) -> dict[str, Any]:
    """POST /v1/payments/{id}/refund for the full amount. Raises on any refusal."""
    from app.providers.adapters import http_client

    key, secret = _auth()
    body = {"amount": int(amount_paise), "speed": "normal", "notes": {str(k): str(v) for k, v in notes.items()}}
    url = f"https://api.razorpay.com/v1/payments/{payment_id}/refund"
    if client is not None:
        r = await client.post(url, auth=(key, secret), json=body)
    else:
        async with http_client(timeout=20.0) as c:
            r = await c.post(url, auth=(key, secret), json=body)
    if r.status_code >= 300:
        raise PurchaseError(f"razorpay refused the refund: {r.status_code} {r.text[:200]}", 502)
    return r.json()


async def notify_refund_owed(info: dict[str, Any]) -> bool:
    """One email to the team: a buyer is owed their money back and the code did not (or could not) refund it."""
    import httpx

    from app.config import settings
    from app.services.way_objections import _site, _team_address
    from app.submissions.notify import RESEND_URL

    key, sender, to = settings.resend_api_key, (os.environ.get("SUBMISSION_NOTIFY_FROM")
                                                or settings.contact_notify_from), _team_address()
    if not (key and sender and to):
        log.warning("purchase %s: refund owed but the team email is not configured", info.get("id"))
        return False
    state = info.get("refund_state") or "due"
    lines = [
        "A buyer is owed a refund." if state == "due" else "An automatic refund FAILED; refund this by hand.",
        "",
        f"Purchase: {info.get('id')}",
        f"Payment (Razorpay): {info.get('payment_ref') or '(none recorded)'}",
        f"Amount: Rs {int(info.get('amount_paise') or 0) / 100:.2f}",
        f"Way version: {info.get('way')}",
        f"Why: {info.get('refund_reason') or ''}",
    ]
    if info.get("error"):
        lines += [f"Razorpay said: {info['error']}"]
    lines += ["", "Refund it in the Razorpay dashboard; the refund webhook marks the purchase refunded.",
              f"(Automatic refunds: set WAY_AUTO_REFUND=on.)  {_site()}"]
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.post(RESEND_URL, headers={"Authorization": f"Bearer {key}"}, json={
                "from": sender, "to": [to], "subject": f"Refund owed: purchase {str(info.get('id'))[:8]}",
                "text": "\n".join(lines)})
        return 200 <= r.status_code < 300
    except httpx.HTTPError:
        return False


async def may_download(pool: Any, *, procedure_row_id: Any, buyer_user_id: Optional[str],
                       run_id: str) -> bool:
    """Can this person download a finished run's files?

    Deliberately NOT `check_entitlement`: that gate wants an *unconsumed* purchase, and by the time a buyer
    downloads, the run has consumed it. The rule here is the inverse — a purchase this person paid for, whose
    output was produced by *this* run. A free Way (NULL or 0) is open to anyone, same as its page.
    """
    row = await pool.fetchrow(
        "SELECT price_paise FROM procedures WHERE id::text = $1 AND t_invalid IS NULL", str(procedure_row_id))
    if row is None or row["price_paise"] is None or int(row["price_paise"]) <= 0:
        return True
    buyer = _uuid(buyer_user_id)
    row_id = _uuid(procedure_row_id)
    if buyer is None or row_id is None:
        return False
    return bool(await pool.fetchval(
        "SELECT 1 FROM procedure_purchases WHERE procedure_row_id = $1::uuid AND buyer_user_id = $2::uuid "
        "AND status = 'paid' AND consumed_at IS NOT NULL AND used_by_run_id = $3::uuid LIMIT 1",
        row_id, buyer, str(run_id)))


# ------------------------------------------------------------------ gateway

async def create_payment_link(*, amount_paise: int, description: str, reference_id: str,
                              callback_url: str, notes: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """POST /v1/payment_links. Fixed amount, one-time; the response carries `short_url`."""
    from app.providers.adapters import http_client

    key, secret = _auth()
    body = {
        "amount": int(amount_paise),
        "currency": "INR",
        "description": str(description)[:2048],
        "reference_id": str(reference_id)[:40],
        "callback_url": _callback(callback_url),
        "callback_method": "get",
        "reminder_enable": False,
        "notes": {str(k): str(v) for k, v in (notes or {}).items()},
    }
    async with http_client(timeout=20.0) as client:
        r = await client.post(RAZORPAY_LINKS, auth=(key, secret), json=body)
    if r.status_code >= 300:
        log.warning("razorpay refused a payment link: %s %s", r.status_code, r.text[:300])
        raise PurchaseError("the payment provider refused to open the checkout", 502)
    data = r.json()
    if not data.get("short_url") or not data.get("id"):
        raise PurchaseError("the payment provider returned no checkout URL", 502)
    return data


async def fetch_payment_link(payment_link_id: str) -> Optional[dict[str, Any]]:
    """GET /v1/payment_links/{id}. None when the link is gone or the gateway cannot be asked."""
    from app.providers.adapters import http_client

    key, secret = _auth()
    async with http_client(timeout=6.0) as client:
        r = await client.get(f"{RAZORPAY_LINKS}/{payment_link_id}", auth=(key, secret))
    if r.status_code == 404:
        return None
    if r.status_code >= 300:
        log.warning("razorpay could not fetch payment link %s: %s", payment_link_id, r.status_code)
        return None
    return r.json()


# ------------------------------------------------------------------ purchase

async def tier_price(pool: Any, row_id: str, *, inputs: Optional[dict] = None,
                     tier: Optional[int] = None) -> Optional[dict[str, Any]]:
    """What one purchase of a tiered Way covers (app/services/way_tiers.py): with the buyer's inputs, the tier they fit
    (preflight); without them, the smallest tier, whose limit is then checked when the run starts. None when the Way
    has no tiers yet (it keeps its single price). `tier` (no inputs) is a size the buyer picked on the Way page: that
    tier's price and limit, checked when the run starts. Raises PurchaseError when the inputs fit no tier or the tier
    does not exist."""
    from app.execution.run_additions import split_start
    from app.services import way_tiers

    priced = await way_tiers.tiers_of(pool, row_id)
    if priced is None or not priced["tiers"]:
        return None
    if inputs:
        step_inputs, text, files = split_start(dict(inputs))
        q = await way_tiers.quote(pool, row_id, task=text, files=files, step_inputs=step_inputs)
        if q is None:
            return None
        if q.get("refused"):
            raise PurchaseError(q["refused"], 413)
        return {"tier": q["tier"], "price_paise": q["price_paise"], "measure": q["measure"], "size_limit": q["limit"],
                "input_size": q["size"], "input_hash": q["hash"], "cap_rupees": q["cap_rupees"],
                "limit_text": q["limit_text"]}
    idx = 0
    if tier is not None:
        if not 0 <= int(tier) < len(priced["tiers"]):
            raise PurchaseError("that size is not offered for this Way; reload the page", 400)
        idx = int(tier)
    t = priced["tiers"][idx]
    return {"tier": idx, "price_paise": int(t["price_paise"]), "measure": priced["measure"], "size_limit": t.get("size_max"),
            "input_size": None, "input_hash": None, "cap_rupees": float(t["cap_rupees"]) if t.get("cap_rupees") is not None else None,
            "limit_text": way_tiers.describe_limit(priced["measure"], t.get("size_max"))}


async def _cancel_link(payment_link_id: str) -> bool:
    """Cancel an unpaid Payment Link at Razorpay, so a stale amount can never be paid. True when it is cancelled."""
    import httpx

    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post(f"{RAZORPAY_LINKS}/{payment_link_id}/cancel", auth=_auth())
        return r.status_code < 300
    except Exception:  # noqa: BLE001
        log.warning("payment link %s: cancel failed", payment_link_id, exc_info=True)
        return False


async def create_purchase(pool: Any, *, procedure_row_id: str, buyer_user_id: str,
                          callback_url: Optional[str] = None, inputs: Optional[dict] = None,
                          tier: Optional[int] = None, runs: int = 1, buy_more: bool = False) -> dict[str, Any]:
    """Open (or reuse) a hosted checkout for ONE output of one version.

    A tiered Way (way_price_tiers) is priced by the tier the buyer's `inputs` fit (the same `0.task` / `0.fileN` /
    step-input shape a run starts with), or by its smallest tier when no inputs are given; the purchase records the
    tier's size limit and spending cap, and the run is held to them.

    One active purchase at a time (the partial unique index). A paid, unconsumed purchase is already
    the output the buyer asked for; a used or refunded purchase does not block buying another output
    later, which is why this inserts a new row instead of reusing the old one.
    """
    row = await procedure_row(pool, procedure_row_id)
    if row is None:
        raise PurchaseError("no such Way", 404)
    price = row["price_paise"]
    if price is None or int(price) <= 0:
        raise PurchaseError("this Way is free; no purchase is needed", 400)
    buyer = _uuid(buyer_user_id)
    if buyer is None:
        raise PurchaseError("sign in with a kell account to buy", 401)
    # The return page is explicit, never the Referer: a purchase made from /route used to send the
    # buyer back to /route. The Way's paid page offers the two ways to produce the output.
    submission_id = row.get("submission_id")
    if callback_url:
        callback = _callback(callback_url)
    elif submission_id:
        callback = f"https://www.kell.org.in/way/{submission_id}/paid"
    else:
        callback = DEFAULT_CALLBACK
    currency = row["price_currency"] or "INR"
    tier = await tier_price(pool, row["id"], inputs=inputs, tier=tier)
    if tier is not None:
        price = tier["price_paise"]             # measured, never typed (docs/blinkit/marketplace_pricing_and_quality.md §3)
    from app.services import way_pricing

    unit_price = way_pricing.at_least_min(int(price))   # Rs 29 minimum, a single typed price included
    try:
        run_count = int(runs)
    except (TypeError, ValueError):
        run_count = 1
    if run_count < 1 or run_count > 100:
        raise PurchaseError("choose between 1 and 100 runs", 400)
    total_price = unit_price * run_count

    active = await pool.fetchrow(
        "SELECT id::text AS id, status, payment_link_id, checkout_url, amount_paise, procedure_version "
        "FROM procedure_purchases WHERE procedure_row_id = $1::uuid AND buyer_user_id = $2::uuid "
        "AND status IN ('pending', 'paid') AND consumed_at IS NULL AND refund_state IS NULL "
        "ORDER BY (status = 'pending') DESC, created_at DESC LIMIT 1", row["id"], buyer)
    purchase_id: Optional[str] = None
    if active is not None:
        if active["status"] == "paid" and not buy_more and run_count == 1:
            rem = max(1, await runs_remaining(pool, procedure_row_id=row["id"], buyer_user_id=buyer_user_id))
            return {"checkout_url": callback, "already": True, "purchase_status": "paid",
                    "licence_status": "purchased", "purchase_id": active["id"],
                    "runs_remaining": rem,
                    "price_paise": int(active["amount_paise"] or unit_price), "currency": currency,
                    "version": int(active["procedure_version"] or row["version"])}
        if active["status"] == "pending":
            purchase_id = active["id"]
            if int(active["amount_paise"] or 0) != int(total_price):
                # An open checkout for another size or run count: cancel its link first, then open a new one.
                if active.get("payment_link_id") and not await _cancel_link(str(active["payment_link_id"])):
                    raise PurchaseError("a checkout for another size is still open; finish it or try again in a minute", 409)
                await pool.execute("UPDATE procedure_purchases SET status = 'expired' WHERE id = $1::uuid "
                                   "AND status = 'pending'", active["id"])
                purchase_id = None
            elif active.get("checkout_url"):
                return {"checkout_url": active["checkout_url"], "purchase_id": active["id"],
                        "purchase_status": "pending", "price_paise": int(total_price),
                        "unit_price_paise": int(unit_price), "runs": run_count,
                        "currency": currency, "version": int(row["version"])}
            if purchase_id is not None and active.get("payment_link_id"):
                link = await fetch_payment_link(str(active["payment_link_id"]))
                if link is not None:
                    if link.get("status") in ("created", "partially_paid") and link.get("short_url"):
                        await pool.execute(
                            "UPDATE procedure_purchases SET checkout_url = $2 WHERE id = $1::uuid",
                            active["id"], link["short_url"])
                        return {"checkout_url": link["short_url"], "purchase_id": active["id"],
                                "purchase_status": "pending", "price_paise": int(total_price),
                                "unit_price_paise": int(unit_price), "runs": run_count,
                                "currency": currency, "version": int(row["version"])}
                    if link.get("status") == "paid":
                        paid = next((p for p in (link.get("payments") or []) if p.get("status") == "captured"), None)
                        if paid is not None:
                            await activate_by_link(pool, payment_link_id=str(link.get("id") or ""),
                                                   payment_id=str(paid.get("payment_id") or ""),
                                                   amount_paise=int(paid.get("amount") or 0),
                                                   purchase_id=active["id"])
                            rem = await runs_remaining(pool, procedure_row_id=row["id"], buyer_user_id=buyer_user_id)
                            return {"checkout_url": callback, "already": True, "purchase_status": "paid",
                                    "licence_status": "purchased", "purchase_id": active["id"],
                                    "runs_remaining": rem,
                                    "price_paise": int(total_price), "currency": currency,
                                    "version": int(row["version"])}

    if purchase_id is None:
        try:
            purchase_id = await pool.fetchval(
                """INSERT INTO procedure_purchases
                       (procedure_id, procedure_row_id, procedure_version, buyer_user_id, amount_paise, currency,
                        submission_id, tier, measure, size_limit, input_size, input_hash, cap_rupees)
                   VALUES ($1::uuid, $2::uuid, $3, $4::uuid, $5, $6, $7::uuid, $8, $9, $10, $11, $12, $13)
                   RETURNING id::text""",
                row["procedure_id"], row["id"], int(row["version"]), buyer, int(total_price), currency,
                submission_id, *((tier["tier"], tier["measure"], tier["size_limit"], tier["input_size"],
                                  tier["input_hash"], tier["cap_rupees"]) if tier else (None,) * 6))
        except asyncpg.UniqueViolationError:
            active = await pool.fetchrow(
                "SELECT id::text AS id, status, payment_link_id, checkout_url, amount_paise, procedure_version "
                "FROM procedure_purchases WHERE procedure_row_id = $1::uuid AND buyer_user_id = $2::uuid "
                "AND status IN ('pending', 'paid') AND consumed_at IS NULL AND refund_state IS NULL "
                "ORDER BY created_at DESC LIMIT 1", row["id"], buyer)
            if active is not None and active["status"] == "paid" and not buy_more and run_count == 1:
                return {"checkout_url": callback, "already": True, "purchase_status": "paid",
                        "licence_status": "purchased", "purchase_id": active["id"],
                        "price_paise": int(active["amount_paise"] or unit_price), "currency": currency,
                        "version": int(active["procedure_version"] or row["version"])}
            raise PurchaseError("a purchase is already open for this Way; try again", 409)

    runs_label = "one run" if run_count == 1 else f"{run_count} runs"
    link = await create_payment_link(
        amount_paise=int(total_price), description=f"{row['name']} (v{row['version']}) - {runs_label}"
                                                 + (f", {tier['limit_text']}" if tier else ""),
        reference_id=purchase_id, callback_url=callback,
        notes={"purchase_id": purchase_id, "procedure_row_id": row["id"], "buyer_user_id": buyer,
               "runs": str(run_count), "unit_price_paise": str(unit_price)})
    await pool.execute(
        "UPDATE procedure_purchases SET payment_link_id = $2, order_id = $3, checkout_url = $4 WHERE id = $1::uuid",
        purchase_id, str(link["id"]), (str(link["order_id"]) if link.get("order_id") else None),
        str(link["short_url"]))
    return {"checkout_url": link["short_url"], "purchase_id": purchase_id, "purchase_status": "pending",
            "price_paise": int(total_price), "unit_price_paise": int(unit_price), "runs": run_count,
            "currency": currency, "version": int(row["version"]),
            **({"tier": tier["tier"], "covers": tier["limit_text"]} if tier else {})}


# ------------------------------------------------------------------ activation / refund

async def activate_by_link(pool: Any, *, payment_link_id: str, payment_id: str, amount_paise: int,
                           purchase_id: Optional[str] = None) -> bool:
    """A verified `payment_link.paid`. Idempotent on the payment id; the amount must match.

    Only a PENDING purchase becomes paid. A used or refunded one is never reactivated by a late
    payment on an old link.
    """
    if not payment_link_id and not purchase_id:
        return False
    row = None
    if payment_link_id:
        row = await pool.fetchrow(
            "SELECT id::text AS id, procedure_id, procedure_row_id, procedure_version, buyer_user_id, "
            "amount_paise, currency, submission_id, tier, measure, size_limit, input_size, input_hash, cap_rupees, status "
            "FROM procedure_purchases WHERE payment_link_id = $1",
            str(payment_link_id))
    if row is None and purchase_id:
        row = await pool.fetchrow(
            "SELECT id::text AS id, procedure_id, procedure_row_id, procedure_version, buyer_user_id, "
            "amount_paise, currency, submission_id, tier, measure, size_limit, input_size, input_hash, cap_rupees, status "
            "FROM procedure_purchases WHERE id = $1::uuid",
            str(purchase_id))
    if row is None:
        return False
    if int(row["amount_paise"]) != int(amount_paise):
        log.error("procedure purchase %s: paid %s paise, expected %s; left pending",
                  row["id"], amount_paise, row["amount_paise"])
        return False
    if row["status"] != "pending":
        return False
    # Determine if this checkout purchased multiple runs (only for base/un-tiered checkouts;
    # higher size tiers have a tier-specific price and must never be divided by the base price).
    n_runs = 1
    unit_paise = int(amount_paise)
    tier_val = row.get("tier")
    is_higher_tier = tier_val is not None and str(tier_val).strip() not in ("", "0")
    if not is_higher_tier:
        try:
            proc_row = await pool.fetchrow(
                "SELECT price_paise FROM procedures WHERE id = $1::uuid", row["procedure_row_id"]
            )
            if proc_row and proc_row.get("price_paise"):
                from app.services import way_pricing
                base_u = way_pricing.at_least_min(int(proc_row["price_paise"]))
                if base_u > 0 and int(amount_paise) > base_u and int(amount_paise) % base_u == 0:
                    candidate = int(amount_paise) // base_u
                    if 2 <= candidate <= 100:
                        n_runs = candidate
                        unit_paise = base_u
        except Exception:  # noqa: BLE001 -- fallback to single run on test fakes
            pass
    try:
        done = await pool.fetchval(
            "UPDATE procedure_purchases SET status = 'paid', payment_ref = $2, amount_paise = $3, granted_at = now(), "
            "expires_at = NULL, refunded_at = NULL WHERE id = $1::uuid AND status = 'pending' RETURNING 1",
            row["id"], str(payment_id), int(unit_paise))
    except asyncpg.UniqueViolationError:
        return False                                  # the same payment id already paid a purchase
    if not done:
        return False
    # Mint the remaining (n_runs - 1) individual paid run rows so each run tracks consumption & refunds independently.
    for idx in range(2, n_runs + 1):
        try:
            await pool.execute(
                """INSERT INTO procedure_purchases
                       (procedure_id, procedure_row_id, procedure_version, buyer_user_id, amount_paise, currency,
                        submission_id, tier, measure, size_limit, input_size, input_hash, cap_rupees,
                        status, payment_ref, granted_at)
                   VALUES ($1::uuid, $2::uuid, $3, $4::uuid, $5, $6, $7::uuid, $8, $9, $10, $11, $12, $13,
                           'paid', $14, now())""",
                row["procedure_id"], row["procedure_row_id"], row["procedure_version"], row["buyer_user_id"],
                int(unit_paise), row["currency"], row["submission_id"], row["tier"], row["measure"],
                row["size_limit"], row["input_size"], row["input_hash"], row["cap_rupees"],
                f"{payment_id}:run-{idx}",
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("procedure purchase %s: failed minting extra run %s/%s: %s", row["id"], idx, n_runs, exc)
    return True


async def activate_by_order(pool: Any, *, order_id: str, payment_id: str, amount_paise: int) -> bool:
    """A `payment.captured` whose order belongs to a purchase (when the gateway gives us the order id)."""
    row = await pool.fetchrow(
        "SELECT id::text AS id, amount_paise, status FROM procedure_purchases WHERE order_id = $1", str(order_id))
    if row is None:
        return False
    return await activate_by_link(pool, payment_link_id="", payment_id=payment_id,
                                  amount_paise=amount_paise, purchase_id=row["id"])


async def close_link(pool: Any, *, payment_link_id: str, status: str) -> None:
    """`payment_link.cancelled` / `payment_link.expired`: the pending attempt is over."""
    if status not in ("expired", "failed"):
        return
    await pool.execute(
        "UPDATE procedure_purchases SET status = $2 WHERE payment_link_id = $1 AND status = 'pending'",
        str(payment_link_id), status)


async def refund_by_payment(pool: Any, *, payment_id: str) -> Optional[str]:
    """A verified refund: the licence becomes refunded and the gate refuses future runs."""
    return await pool.fetchval(
        "UPDATE procedure_purchases SET status = 'refunded', refunded_at = now(), "
        "refund_state = CASE WHEN refund_state IS NULL THEN NULL ELSE 'done' END "
        "WHERE payment_ref = $1 AND status = 'paid' RETURNING id::text", str(payment_id))


# ------------------------------------------------------------------ price administration

def _is_platform_pricer(priced_by: str) -> bool:
    actor = str(priced_by or "").strip().lower()
    return actor in ("operator", "admin") or actor.startswith("auto:")


async def set_price(pool: Any, *, procedure_row_id: str, price_paise: Optional[int],
                    currency: str = "INR", priced_by: str = "operator") -> dict[str, Any]:
    """Price one exact version. Only platform auto-pricing (`auto:*`) or an operator/admin may set prices.

    Creators cannot set or override a Way's price. A Way that has never run cannot be priced above
    free by measurement (docs/blinkit/pricing_discussions.md D6).
    """
    if not _is_platform_pricer(priced_by):
        raise PurchaseError("only platform auto-pricing or an operator may set a Way's price", 403)
    if price_paise is not None:
        price_paise = int(price_paise)
        if not 0 <= price_paise <= MAX_PRICE_PAISE:
            raise PurchaseError(f"price_paise must be between 0 and {MAX_PRICE_PAISE}")
    if currency not in ("INR", "USD"):
        raise PurchaseError("currency must be INR or USD")
    row = await pool.fetchrow(
        """SELECT id::text AS id, name, version, measured_runs, measured_cost_paise
           FROM procedures WHERE id::text = $1 AND t_invalid IS NULL""",
        str(procedure_row_id))
    if row is None:
        raise PurchaseError("no such Way", 404)
    if price_paise is not None and price_paise > 0 and not int(row["measured_runs"] or 0):
        # Named, actionable, and it says what to do rather than only what went wrong.
        raise PurchaseError(
            f"{row['name']!r} v{row['version']} has not been run, so its cost is unknown; run it once, then price it",
            409)
    row = await pool.fetchrow(
        """UPDATE procedures
           SET price_paise = $2, price_currency = $3, priced_by = $4, priced_at = now()
           WHERE id::text = $1 AND t_invalid IS NULL
           RETURNING id::text AS id, procedure_id::text AS procedure_id, version, name,
                     price_paise, price_currency""",
        str(procedure_row_id), price_paise, currency, str(priced_by))
    if row is None:
        raise PurchaseError("no such Way", 404)
    try:
        await pool.execute(
            "UPDATE procedure_signatures SET price_paise = $2 WHERE procedure_row_id = $1::uuid",
            str(procedure_row_id), price_paise,
        )
    except Exception:  # noqa: BLE001 -- best-effort step_library sync
        pass
    try:
        from app.submissions import feed_projection
        await feed_projection.sync_for_procedure(pool, str(procedure_row_id))
    except Exception:  # noqa: BLE001 -- best-effort projection sync
        pass
    return dict(row)


# ------------------------------------------------------------------ reconcile

async def reconcile_link(pool: Any, *, licence_id: str) -> dict[str, Any]:
    """Ask the gateway about one pending licence. The fallback for a webhook that never arrived."""
    row = await pool.fetchrow(
        "SELECT id::text AS id, payment_link_id, amount_paise, status FROM procedure_purchases WHERE id = $1::uuid",
        str(licence_id))
    if row is None:
        raise PurchaseError("no such licence", 404)
    if row["status"] == "paid" or not row.get("payment_link_id"):
        return {"licence_id": row["id"], "status": row["status"], "changed": False}
    link = await fetch_payment_link(str(row["payment_link_id"]))
    if link is None:
        return {"licence_id": row["id"], "status": row["status"], "changed": False}
    if link.get("status") == "paid":
        paid = next((p for p in (link.get("payments") or []) if p.get("status") == "captured"), None)
        if paid is not None:
            changed = await activate_by_link(pool, payment_link_id=str(link.get("id") or ""),
                                             payment_id=str(paid.get("payment_id") or ""),
                                             amount_paise=int(paid.get("amount") or 0))
            return {"licence_id": row["id"], "status": "paid" if changed else row["status"], "changed": changed}
    return {"licence_id": row["id"], "status": row["status"], "changed": False}


# ------------------------------------------------------------------ CLI

async def _main_async(args: argparse.Namespace) -> None:
    from app.db.session import create_pool
    from app.config import settings

    dsn = args.dsn or settings.database_url or os.environ.get("DATABASE_URL")
    if not dsn:
        raise SystemExit("set DATABASE_URL (or pass --dsn)")
    pool = await create_pool(dsn)
    try:
        if args.command == "set-price":
            print(json.dumps(await set_price(pool, procedure_row_id=args.row,
                                             price_paise=None if args.unprice else args.paise,
                                             currency=args.currency, priced_by=args.by), indent=2, default=str))
        elif args.command == "show":
            print(json.dumps(await procedure_row(pool, args.row), indent=2, default=str))
            print(json.dumps(await licence_status(pool, procedure_row_id=args.row, buyer_user_id=args.buyer)
                             if args.buyer else "pass --buyer for licence status", indent=2, default=str))
        elif args.command == "reconcile":
            print(json.dumps(await reconcile_link(pool, licence_id=args.licence), indent=2, default=str))
    finally:
        await pool.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Price a Way version and reconcile procedure licences.")
    parser.add_argument("--dsn", default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("set-price", help="price one exact procedure version")
    p.add_argument("--row", required=True, help="procedures.id (the version row)")
    p.add_argument("--paise", type=int, default=15000)
    p.add_argument("--unprice", action="store_true", help="set NULL (free)")
    p.add_argument("--currency", default="INR")
    p.add_argument("--by", default="operator")
    s = sub.add_parser("show", help="show a version's price and a buyer's licence")
    s.add_argument("--row", required=True)
    s.add_argument("--buyer", default=None)
    r = sub.add_parser("reconcile", help="ask the gateway about one pending licence")
    r.add_argument("--licence", required=True)
    asyncio.run(_main_async(parser.parse_args()))


if __name__ == "__main__":
    main()
