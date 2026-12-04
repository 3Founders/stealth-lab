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
    for s in await sales(pool, days=days, limit=100000):
        x = w(s["way"])
        x["sales" if not s["refunded"] else "refunds"] += 1
        x["revenue"] += 0 if s["refunded"] else s["price"]
        x["gst"] += s["gst"]
        x["fee"] += s["fee"]
        x["creator"] += s["creator"]
        x["fee_assumed"] += s["fee_assumed"]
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
