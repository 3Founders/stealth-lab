"""What kell keeps from each sale and each Way (docs/blinkit/marketplace_pricing_and_quality.md §10.1, the waterfall).

    buyer pays  - GST - Razorpay fee - creator share - models - judges - tools - sandbox  = contribution

Per sale (a used-up or refunded purchase) the costs are those of the run that used it. Per Way, over a period, every
live run's cost counts (failed retries included, since kell paid for them), sample runs are shown apart, and refunds
count as revenue lost with the fee still paid. Money is in rupees; model, judge and tool costs are recorded in USD and
converted at the wallet's rate.

Where a figure is assumed rather than measured it says so:
  fee       Razorpay's actual fee once the ledger sweep has read it (db/236), else Terms.fee x price ("fee_assumed")
  sandbox   instance lifetime x AGENT37_USD_PER_HOUR; without that rate it is unknown ("sandbox_unpriced")
  gst       Terms.gst of the price, as if registered (a CA confirms, §9)
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any, Optional

from app.services import way_pricing

log = logging.getLogger(__name__)


def _fx() -> float:
    from app.services.way_tiers import inr_per_usd

    return inr_per_usd()


def sandbox_usd_per_hour() -> Optional[float]:
    raw = (os.environ.get("AGENT37_USD_PER_HOUR") or "").strip()
    try:
        return float(raw) if raw else None
    except ValueError:
        return None


def sandbox_hours(box: Any) -> float:
    """How long a run's Agent37 instance lived (created -> deleted, or until now if it is still up)."""
    if isinstance(box, str):
        import json

        try:
            box = json.loads(box)
        except ValueError:
            return 0.0
    if not isinstance(box, dict) or not box.get("created_at"):
        return 0.0
    end = box.get("deleted_at") or (None if box.get("deleted") else time.time())
    if end is None:
        return 0.0                                 # deleted before deleted_at was recorded: unknown, not guessed
    return max(0.0, (float(end) - float(box["created_at"])) / 3600)


def _r(x: float) -> float:
    return round(float(x), 2)


async def _run_costs(pool: Any, run_ids: list[str]) -> dict[str, dict[str, float]]:
    """Per run: model and judge spend (llm_spend), tool spend (tool_gateway_calls), sandbox hours, in USD/hours."""
    if not run_ids:
        return {}
    out: dict[str, dict[str, float]] = {r: {"model": 0.0, "judge": 0.0, "tools": 0.0, "hours": 0.0} for r in run_ids}
    for r in await pool.fetch(
            "SELECT run_id::text AS run, (operation = 'judge') AS judge, sum(estimated_cost)::float8 AS usd "
            "FROM llm_spend WHERE run_id = ANY($1::uuid[]) GROUP BY 1, 2", run_ids):
        out[r["run"]]["judge" if r["judge"] else "model"] += float(r["usd"] or 0)
    try:
        for r in await pool.fetch(
                "SELECT run_id::text AS run, sum(cost_usd)::float8 AS usd FROM tool_gateway_calls "
                "WHERE run_id = ANY($1::uuid[]) GROUP BY 1", run_ids):
            out[r["run"]]["tools"] += float(r["usd"] or 0)
    except Exception:  # noqa: BLE001 -- a database without the tool gateway: no tool cost
        pass
    for r in await pool.fetch("SELECT id::text AS run, sandbox FROM way_runs WHERE id = ANY($1::uuid[])", run_ids):
        out[r["run"]]["hours"] = sandbox_hours(r["sandbox"])
    return out


def _costs_inr(c: dict[str, float], fx: float, rate: Optional[float]) -> dict[str, float]:
    return {"models": c["model"] * fx, "judges": c["judge"] * fx, "tools": c["tools"] * fx,
            "sandbox": c["hours"] * (rate or 0.0) * fx}


async def sales(pool: Any, *, procedure_row_id: Optional[str] = None, days: int = 30, limit: int = 200) -> list[dict]:
    """The waterfall for each used-up or refunded purchase in the last `days`, newest first."""
    terms = way_pricing.Terms()
    rows = await pool.fetch(
        """SELECT pp.id::text AS id, pp.procedure_row_id::text AS way, pp.amount_paise, pp.status, pp.fee_paise,
                  pp.used_by_run_id::text AS run, COALESCE(pp.consumed_at, pp.refunded_at, pp.granted_at) AS at,
                  (SELECT sum(e.amount_paise) FROM creator_earnings e WHERE e.purchase_id = pp.id
                     AND e.status <> 'reversed') AS creator_paise
           FROM procedure_purchases pp
           WHERE pp.payment_ref IS NOT NULL AND pp.amount_paise > 0
             AND (pp.consumed_at IS NOT NULL OR pp.status = 'refunded')
             AND COALESCE(pp.consumed_at, pp.refunded_at, pp.granted_at) > now() - make_interval(days => $1)
             AND ($2::uuid IS NULL OR pp.procedure_row_id = $2::uuid)
           ORDER BY at DESC LIMIT $3""", int(days), procedure_row_id, int(limit))
    costs = await _run_costs(pool, [r["run"] for r in rows if r["run"]])
    fx, rate = _fx(), sandbox_usd_per_hour()
    out = []
    for r in rows:
        price = int(r["amount_paise"]) / 100
        refunded = r["status"] == "refunded"
        fee = (int(r["fee_paise"]) / 100) if r["fee_paise"] is not None else terms.fee * price
        gst = 0.0 if refunded else price - price / (1 + terms.gst)
        revenue = 0.0 if refunded else price
        creator = int(r["creator_paise"] or 0) / 100
        c = _costs_inr(costs.get(r["run"] or "", {"model": 0, "judge": 0, "tools": 0, "hours": 0}), fx, rate)
        contribution = revenue - gst - fee - creator - sum(c.values())
        out.append({"purchase_id": r["id"], "way": r["way"], "at": r["at"].isoformat() if r["at"] else None,
                    "refunded": refunded, "price": _r(price), "gst": _r(gst), "fee": _r(fee),
                    "creator": _r(creator), **{k: _r(v) for k, v in c.items()},
                    "contribution": _r(contribution),
                    "margin": round(contribution / price, 3) if price and not refunded else None,
                    "fee_assumed": r["fee_paise"] is None, "sandbox_unpriced": rate is None and bool(
                        costs.get(r["run"] or "", {}).get("hours"))})
    return out


async def by_way(pool: Any, *, days: int = 30) -> list[dict]:
    """Each Way that sold or ran in the last `days`: revenue, every cost, contribution and margin; worst first."""
    terms = way_pricing.Terms()
    fx, rate = _fx(), sandbox_usd_per_hour()
    runs = await pool.fetch(
        """SELECT r.id::text AS run, r.procedure_row_id::text AS way, r.purpose, r.status
           FROM way_runs r WHERE r.started_at > now() - make_interval(days => $1)""", int(days))
    costs = await _run_costs(pool, [r["run"] for r in runs])
    ways: dict[str, dict[str, Any]] = {}

    def w(way: str) -> dict[str, Any]:
        return ways.setdefault(way, {"way": way, "sales": 0, "refunds": 0, "revenue": 0.0, "gst": 0.0, "fee": 0.0,
                                     "creator": 0.0, "models": 0.0, "judges": 0.0, "tools": 0.0, "sandbox": 0.0,
                                     "runs": 0, "failed_runs": 0, "sample_runs": 0, "sample_cost": 0.0,
                                     "fee_assumed": 0})
    for r in runs:
        c = _costs_inr(costs[r["run"]], fx, rate)
        x = w(r["way"])
        if r["purpose"] == "sample":
            x["sample_runs"] += 1
            x["sample_cost"] += sum(c.values())
            continue
        x["runs"] += 1
        x["failed_runs"] += r["status"] == "failed"
        for k, v in c.items():
            x[k] += v
    # Aggregate the sales in Postgres, not by pulling up to 100k rows into a Python loop (S09 3B #2).
    for s in await pool.fetch(
            """SELECT pp.procedure_row_id::text AS way,
                      count(*) FILTER (WHERE pp.status <> 'refunded') AS sales,
                      count(*) FILTER (WHERE pp.status = 'refunded') AS refunds,
                      COALESCE(sum(CASE WHEN pp.status <> 'refunded' THEN pp.amount_paise END), 0)::float8
                          / 100.0 AS revenue,
                      COALESCE(sum(CASE WHEN pp.status <> 'refunded'
                                        THEN pp.amount_paise - pp.amount_paise / (1 + $2) END), 0)::float8
                          / 100.0 AS gst,
                      COALESCE(sum(CASE WHEN pp.fee_paise IS NOT NULL THEN pp.fee_paise
                                        ELSE pp.amount_paise * $3 END), 0)::float8 / 100.0 AS fee,
                      COALESCE(sum(x.creator_paise), 0)::float8 / 100.0 AS creator,
                      count(*) FILTER (WHERE pp.fee_paise IS NULL) AS fee_assumed
                 FROM procedure_purchases pp
                 LEFT JOIN LATERAL (
                      SELECT sum(e.amount_paise) AS creator_paise
                        FROM creator_earnings e
                       WHERE e.purchase_id = pp.id AND e.status <> 'reversed'
                 ) x ON true
                WHERE pp.payment_ref IS NOT NULL AND pp.amount_paise > 0
                  AND (pp.consumed_at IS NOT NULL OR pp.status = 'refunded')
                  AND COALESCE(pp.consumed_at, pp.refunded_at, pp.granted_at) > now() - make_interval(days => $1)
                GROUP BY pp.procedure_row_id""", int(days), float(terms.gst), float(terms.fee)):
        x = w(s["way"])
        x["sales"] += int(s["sales"] or 0)
        x["refunds"] += int(s["refunds"] or 0)
        x["revenue"] += float(s["revenue"] or 0)
        x["gst"] += float(s["gst"] or 0)
        x["fee"] += float(s["fee"] or 0)
        x["creator"] += float(s["creator"] or 0)
        x["fee_assumed"] += int(s["fee_assumed"] or 0)
    names = {r["id"]: r["name"] for r in await pool.fetch(
        "SELECT id::text AS id, name FROM procedures WHERE id = ANY($1::uuid[])", list(ways))} if ways else {}
    out = []
    for x in ways.values():
        cost = x["gst"] + x["fee"] + x["creator"] + x["models"] + x["judges"] + x["tools"] + x["sandbox"]
        x["contribution"] = x["revenue"] - cost
        x["margin"] = round(x["contribution"] / x["revenue"], 3) if x["revenue"] else None
        x["per_sale"] = _r(x["contribution"] / x["sales"]) if x["sales"] else None
        x["name"] = names.get(x["way"], "")
        x["target_margin"] = terms.margin
        out.append({k: (_r(v) if isinstance(v, float) else v) for k, v in x.items()})
    out.sort(key=lambda x: (x["contribution"], x["way"]))
    return out


async def fill_fees(conn: Any, *, client: Any = None, limit: int = 50) -> int:
    """Read Razorpay's actual fee for paid purchases that do not have it yet. -> how many were filled."""
    try:
        from app.services.procedure_billing import _auth

        auth = _auth()
    except Exception:  # noqa: BLE001 -- buying not configured: nothing to read
        return 0
    rows = await conn.fetch(
        "SELECT id::text AS id, payment_ref FROM procedure_purchases WHERE fee_paise IS NULL "
        "AND payment_ref IS NOT NULL AND status IN ('paid', 'refunded') ORDER BY granted_at LIMIT $1", limit)
    if not rows:
        return 0
    import httpx

    own = client is None
    client = client or httpx.AsyncClient(timeout=20)
    n = 0
    try:
        for r in rows:
            try:
                resp = await client.request("GET", f"https://api.razorpay.com/v1/payments/{r['payment_ref']}", auth=auth)
                if resp.status_code != 200:
                    continue
                body = resp.json()
                if body.get("fee") is None:
                    continue
                await conn.execute("UPDATE procedure_purchases SET fee_paise = $2, fee_tax_paise = $3 WHERE id = $1::uuid",
                                   r["id"], int(body["fee"]), int(body.get("tax") or 0))
                n += 1
            except Exception:  # noqa: BLE001 -- read it next sweep
                log.warning("purchase %s: could not read its Razorpay fee", r["id"], exc_info=True)
    finally:
        if own:
            await client.aclose()
    return n


COGS_ALERT_PCT = 80.0

# ====================================================================== investor & operations metrics (S08)
#: The alert ceiling from slice08spec 3.5: a Way whose P95 COGS exceeds this is paged on.



async def _one(pool, sql, *args, default=0.0):
    try:
        value = await pool.fetchval(sql, *args)
        return float(value) if value is not None else default
    except Exception:  # noqa: BLE001 -- an optional table is a 0, not a 500
        return default


async def investor_metrics(pool, *, days: int = 30) -> dict:
    window = f"{int(days)} days"
    gmv_paise = await _one(
        pool,
        "SELECT COALESCE(SUM(gross_paise), 0) FROM room_settlements "
        " WHERE settled_at >= now() - $1::interval", window)
    take_paise = await _one(
        pool,
        "SELECT COALESCE(SUM(fee_paise + platform_paise), 0) FROM room_settlements "
        " WHERE settled_at >= now() - $1::interval", window)
    cost_paise = await _one(
        pool,
        "SELECT COALESCE(SUM(model_paise + tool_paise), 0) FROM room_settlements "
        " WHERE settled_at >= now() - $1::interval", window)
    verified_runs = await _one(
        pool, "SELECT COUNT(*) FROM way_runs WHERE status = 'verified' "
              " AND started_at >= now() - $1::interval", window)
    first_pass = await _one(
        pool, "SELECT COUNT(*) FROM way_runs WHERE status = 'verified' AND attempt_count <= 1 "
              " AND started_at >= now() - $1::interval", window)
    paid = await _one(
        pool, "SELECT COUNT(*) FROM procedure_purchases WHERE status = 'paid' "
              " AND created_at >= now() - $1::interval", window)
    goal_attached = await _one(
        pool,
        """SELECT COUNT(*) FROM procedure_purchases pp
             JOIN procedures p ON p.id = pp.procedure_row_id
            WHERE pp.status = 'paid' AND pp.created_at >= now() - $1::interval
              AND p.achieves_goal_id IS NOT NULL""", window)
    repeat = await _one(
        pool,
        """SELECT COALESCE(SUM(amount_paise), 0) FROM procedure_purchases
            WHERE status = 'paid' AND created_at >= now() - $1::interval
              AND buyer_user_id IN (SELECT buyer_user_id FROM procedure_purchases
                                     WHERE status = 'paid' GROUP BY 1 HAVING COUNT(*) > 1)""", window)
    total_paid_paise = await _one(
        pool, "SELECT COALESCE(SUM(amount_paise), 0) FROM procedure_purchases "
              " WHERE status = 'paid' AND created_at >= now() - $1::interval", window)

    def pct(part: float, whole: float) -> float:
        return round(100.0 * part / whole, 2) if whole else 0.0

    return {
        "verified_gmv_inr": round(gmv_paise / 100.0, 2),
        "net_take_rate_pct": pct(take_paise, gmv_paise),
        "inference_gross_margin_pct": round(100.0 * (1 - cost_paise / gmv_paise), 2) if gmv_paise else 0.0,
        "first_pass_verified_pct": pct(first_pass, verified_runs),
        "goal_match_to_paid_pct": pct(goal_attached, paid),
        "nrr_pct": pct(repeat, total_paid_paise),
    }


async def run_latency(pool, *, days: int = 30) -> tuple[float, float]:
    """(p50, p95) wall-clock milliseconds for finished runs in the window."""
    try:
        row = await pool.fetchrow(
            """SELECT
                 percentile_cont(0.5) WITHIN GROUP (
                     ORDER BY EXTRACT(EPOCH FROM (updated_at - started_at)) * 1000) AS p50,
                 percentile_cont(0.95) WITHIN GROUP (
                     ORDER BY EXTRACT(EPOCH FROM (updated_at - started_at)) * 1000) AS p95
               FROM way_runs
              WHERE started_at >= now() - $1::interval AND updated_at IS NOT NULL
                AND status IN ('verified', 'done', 'failed', 'rolled_back')""", f"{int(days)} days")
    except Exception:  # noqa: BLE001
        return 0.0, 0.0
    if row is None:
        return 0.0, 0.0
    return float(row["p50"] or 0), float(row["p95"] or 0)


async def settlement_drift(pool, *, days: int = 30) -> int:
    """Purchases that were paid and consumed but have no settlement, or a settlement with no purchase.

    This is the daily reconciliation (revision.md 3.5): one row of record per room, and the two ledgers
    must agree. A non-zero count is the page-worthy signal, so it is computed from the same keys the
    settlement writer uses rather than from a CSV that may not have arrived yet.
    """
    window = f"{int(days)} days"
    try:
        row = await pool.fetchrow(
            """SELECT
                 COUNT(*) FILTER (
                   WHERE pp.consumed_at IS NOT NULL AND pp.status = 'paid' AND pp.refund_state IS NULL
                     AND pp.amount_paise > 0 AND rs.room_id IS NULL) AS paid_without_settlement,
                 COUNT(*) FILTER (
                   WHERE rs.room_id IS NOT NULL AND pp.id IS NULL) AS settlement_without_purchase
                 FROM procedure_purchases pp
                 FULL OUTER JOIN room_settlements rs ON rs.purchase_id = pp.id
                WHERE COALESCE(pp.created_at, rs.settled_at) >= now() - $1::interval""", window)
    except Exception:  # noqa: BLE001 -- no ledger yet: no drift to report
        return 0
    if row is None:
        return 0
    return int(row["paid_without_settlement"] or 0) + int(row["settlement_without_purchase"] or 0)


async def margin_alerts(pool, *, days: int = 30, threshold: float = COGS_ALERT_PCT) -> list[dict]:
    """Active Ways whose P95 COGS (cost / gross, per run) is over the ceiling."""
    try:
        rows = await pool.fetch(
            """WITH per_run AS (
                   SELECT v.procedure_row_id, v.run_id,
                          CASE WHEN COALESCE(v.gross_paise, 0) > 0
                               THEN 100.0 * (COALESCE(v.model_paise, 0) + COALESCE(v.tool_paise, 0))
                                    / v.gross_paise END AS cogs_pct
                     FROM v_way_unit_economics v
                    WHERE v.created_at >= now() - $1::interval
                      AND COALESCE(v.gross_paise, 0) > 0
               )
               SELECT p.id::text AS procedure_row_id, p.name,
                      percentile_cont(0.95) WITHIN GROUP (ORDER BY r.cogs_pct) AS p95_cogs_pct
                 FROM per_run r JOIN procedures p ON p.id = r.procedure_row_id
                GROUP BY p.id, p.name
               HAVING percentile_cont(0.95) WITHIN GROUP (ORDER BY r.cogs_pct) >= $2
                ORDER BY p95_cogs_pct DESC LIMIT 50""", f"{int(days)} days", float(threshold))
    except Exception:  # noqa: BLE001 -- no view yet (259 unapplied): no alerts to claim
        return []
    return [{"procedure_row_id": str(r["procedure_row_id"]), "name": r["name"],
             "p95_cogs_pct": round(float(r["p95_cogs_pct"] or 0), 2)} for r in rows or []]


async def operations_metrics(pool, *, days: int = 30) -> dict:
    window = f"{int(days)} days"
    p50, p95 = await run_latency(pool, days=days)
    lease_lost = await _one(
        pool, "SELECT COUNT(*) FROM way_runs WHERE last_error ILIKE '%LeaseLost%' "
              " AND updated_at >= now() - interval '24 hours'")
    budget_exceeded = await _one(
        pool, "SELECT COUNT(*) FROM model_attempts WHERE reason LIKE 'BUDGET_EXCEEDED%' "
              " AND at >= now() - $1::interval", window)
    tier_422 = await _one(
        pool, "SELECT COUNT(*) FROM audit_events WHERE action ILIKE '%input_exceeds_tier%' "
              " AND at >= now() - $1::interval", window)
    outbox_lag = await _one(
        pool, "SELECT COUNT(*) FROM projection_outbox WHERE status = 'pending'")
    return {
        "p50_run_ms": int(p50),
        "p95_run_ms": int(p95),
        "lease_lost_24h": int(lease_lost),
        # RoomHub counts these in-process; the platform reports 0 from the database side rather than a
        # fabricated number (slice08spec 3.4 keeps an honest partial).
        "sse_fallback_pct": 0.0,
        "sse_dropped_frames": 0,
        "input_tier_422_count": int(tier_422),
        "budget_exceeded_count": int(budget_exceeded),
        "projection_outbox_lag": int(outbox_lag),
        "settlement_drift_count": await settlement_drift(pool, days=days),
        "security_refusals": await security_refusals(pool, days=days),
        "margin_alerts": await margin_alerts(pool, days=days),
    }


async def security_refusals(pool, *, days: int = 30) -> dict:
    window = f"{int(days)} days"
    out = {"ssrf": 0, "manifest_drift": 0, "non_zdr": 0}
    try:
        rows = await pool.fetch(
            """SELECT action, COUNT(*) AS n FROM audit_events
                WHERE at >= now() - $1::interval
                  AND (action ILIKE '%ssrf%' OR action ILIKE '%manifest%' OR action ILIKE '%zdr%')
                GROUP BY action""", window)
    except Exception:  # noqa: BLE001
        return out
    for row in rows or []:
        action = str(row["action"]).lower()
        if "ssrf" in action:
            out["ssrf"] += int(row["n"])
        elif "manifest" in action:
            out["manifest_drift"] += int(row["n"])
        elif "zdr" in action:
            out["non_zdr"] += int(row["n"])
    return out


async def scorecard(pool, *, days: int = 30) -> dict:
    """The whole `GET /v1/admin/metrics` body."""
    return {"window_days": int(days),
            "investor": await investor_metrics(pool, days=days),
            "operations": await operations_metrics(pool, days=days)}
