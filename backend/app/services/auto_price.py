"""Price a Way the moment it is approved: sample it, then price what was measured.

Today a Way is free from the moment it is approved until somebody runs
`app.services.sample_runs` by hand and then sets a price. This closes that gap without breaking the
one rule that protects money: `procedure_billing.set_price` refuses to price a Way that has never
run (docs/blinkit/pricing_discussions.md D6), because an unmeasured price is a guess with a currency
symbol on it. The order is therefore fixed:

    approved -> sample (bounded) -> measured_runs > 0 -> tiers -> price from the smallest tier

What this does NOT do:

* It never overwrites a price a person set. A creator's number wins, always.
* It never prices a Way with no measured run. That is D6, and the refusal is the feature.
* It does not price from the estimate alone. The estimate is a ceiling for the *tail* of a measured
  distribution (`way_tiers.estimate_high`); on its own it would put every Way at the minimum.

A Way with a human step still samples: `sample_runs.person_reply` answers the person with a model,
so the run completes and records a cost. That cost is the model's approximation of a person, not a
measurement of one - which is why the human-review term is a separate line in the price and not
hidden inside the sample.
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Optional

log = logging.getLogger(__name__)

_TASKS: set[asyncio.Task] = set()
_IN_FLIGHT: set[str] = set()

#: The sampler's own default, and the floor for an unattended run: a cheap Way still gets sampled.
SAMPLE_FLOOR_RUPEES = 300.0
#: The most an unattended pricing run may spend on one Way unless the deployment says otherwise.
#: A ₹1,100 Way whose runs cost ₹120 cannot be sampled on the ₹300 that is right for a ₹12 Way.
DEFAULT_BUDGET_CEILING_RUPEES = 5_000.0
#: One run at each of the sampler's four sizes, so the floor is spent on a representative set.
SIZES_PER_WAY = 4


def enabled() -> bool:
    return os.environ.get("AUTO_PRICE", "on").strip().lower() != "off"


def budget_ceiling() -> float:
    """The operator's cap on sampling spend per Way."""
    raw = os.environ.get("AUTO_PRICE_BUDGET_RUPEES")
    try:
        return max(1.0, float(raw)) if raw else DEFAULT_BUDGET_CEILING_RUPEES
    except (TypeError, ValueError):
        return DEFAULT_BUDGET_CEILING_RUPEES


async def budget_for(pool: Any, procedure_row_id: str) -> float:
    """How much to spend sampling this Way, scaled to what one of its runs costs.

    Order of evidence: an operator's explicit cap wins; then the cost-estimate ceiling (which now
    expands sub-Ways, so a composed Way is not estimated at zero); then the last measured mean; then
    the sampler's own floor. The result is never below the floor and never above the ceiling.
    """
    ceiling = budget_ceiling()
    if os.environ.get("AUTO_PRICE_BUDGET_RUPEES"):
        return ceiling
    from app.services import way_tiers

    per_run: Optional[float] = None
    try:
        per_run = await way_tiers.estimate_high(pool, str(procedure_row_id))
    except Exception:  # noqa: BLE001 -- an estimate is a convenience, not a requirement
        log.warning("auto-price %s: estimate failed", str(procedure_row_id)[:8], exc_info=True)
    if per_run is None:
        row = await pool.fetchrow(
            "SELECT measured_cost_paise FROM procedures WHERE id::text = $1 AND t_invalid IS NULL",
            str(procedure_row_id),
        )
        paise = (row or {}).get("measured_cost_paise")
        per_run = float(paise) / 100.0 if paise else None
    if per_run is None or per_run <= 0:
        return min(ceiling, SAMPLE_FLOOR_RUPEES)
    return min(ceiling, max(SAMPLE_FLOOR_RUPEES, per_run * SIZES_PER_WAY))


async def price_from_measurement(
    pool: Any, procedure_row_id: str, *, priced_by: str = "auto:sample"
) -> Optional[int]:
    """Recompute the Way's tiers and set its price from the smallest tier. `None` means "not priced".

    The guards are the whole point, and they are checked before anything is written:

    * no row, or a row that has never run -> no price (D6: an unmeasured price loses money silently)
    * a price already set, by anyone -> left alone
    * no tier, or a tier that prices at zero -> no price

    Returns the price in paise when it set one.
    """
    from app.services import procedure_billing, way_tiers

    row = await pool.fetchrow(
        "SELECT id::text AS id, measured_runs, price_paise FROM procedures "
        "WHERE id::text = $1 AND t_invalid IS NULL",
        str(procedure_row_id),
    )
    if row is None:
        return None
    if int(row["measured_runs"] or 0) <= 0:
        # D6: a Way that has never run stays free. `set_price` would refuse anyway; refusing here
        # means no tier computation is spent on a Way that cannot use it.
        return None
    if row["price_paise"] is not None:
        return None

    priced = await way_tiers.recompute(pool, str(procedure_row_id))
    if not priced or not priced.get("tiers"):
        return None
    first = priced["tiers"][0]
    price = int(first.get("price_paise") or 0)
    if price <= 0:
        return None
    await procedure_billing.set_price(
        pool, procedure_row_id=str(procedure_row_id), price_paise=price, priced_by=priced_by
    )
    return price


async def sample_and_price(
    pool: Any, procedure_row_id: str, *, budget: Optional[float] = None
) -> dict[str, Any]:
    """Sample the Way within a budget, then price it. Returns what happened, for the log and tests."""
    from app.services import sample_runs

    if not enabled():
        return {"priced": None, "skipped": "AUTO_PRICE=off"}
    spend = budget if budget is not None else await budget_for(pool, str(procedure_row_id))
    try:
        report = await sample_runs.run(pool, str(procedure_row_id), budget_rupees=spend)
    except Exception as exc:  # noqa: BLE001 -- a Way that cannot be sampled stays free, and says why
        log.warning("auto-price %s: sampling failed: %s", str(procedure_row_id)[:8], exc, exc_info=True)
        return {"priced": None, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    price = await price_from_measurement(pool, str(procedure_row_id))
    return {
        "priced": price,
        "spent_rupees": report.get("spent_rupees") if isinstance(report, dict) else None,
        "runs": len(report.get("runs") or []) if isinstance(report, dict) else None,
    }


def ensure_soon(pool: Any, procedure_row_id: str) -> None:
    """Price a Way in the background after it is approved. Never blocks the caller; one per Way at a time."""
    if not enabled() or not procedure_row_id:
        return
    key = str(procedure_row_id)
    if key in _IN_FLIGHT:
        return
    _IN_FLIGHT.add(key)

    async def run() -> None:
        try:
            await sample_and_price(pool, key)
        except Exception:  # noqa: BLE001 -- logged inside; an unpriced Way is free, not broken
            log.warning("auto-price %s: failed", key[:8], exc_info=True)
        finally:
            _IN_FLIGHT.discard(key)

    try:
        task = asyncio.get_running_loop().create_task(run())
    except RuntimeError:
        _IN_FLIGHT.discard(key)
        return
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def main() -> None:
    """Price one Way by hand, the same path approval takes: sample it, then price what was measured.

        python -m app.services.auto_price --way <procedure row id> [--budget 50] [--price-only]

    `--price-only` skips sampling and prices what has already been measured, which is what to use
    when a Way was run before this existed.
    """
    import argparse
    import json

    ap = argparse.ArgumentParser()
    ap.add_argument("--way", required=True, help="the parent procedure row id")
    ap.add_argument("--budget", type=float, default=None, help="rupees; default scales with the Way")
    ap.add_argument("--price-only", action="store_true", help="skip sampling; price what is measured")
    args = ap.parse_args()

    async def go() -> None:
        from app.db.session import create_pool  # the server's pool: JSON codec, pooler-safe statements

        pool = await create_pool(os.environ["DATABASE_URL"], min_size=0, max_size=4,
                                 max_inactive_connection_lifetime=20)
        try:
            if args.price_only:
                out = {"priced": await price_from_measurement(pool, args.way)}
            else:
                out = await sample_and_price(pool, args.way, budget=args.budget)
            print(json.dumps(out, indent=2, default=str), flush=True)
        finally:
            await pool.close()

    asyncio.run(go())


if __name__ == "__main__":
    main()
