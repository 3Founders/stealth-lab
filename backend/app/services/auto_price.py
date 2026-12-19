"""Price a Way the moment it is approved: sample it, then price what was measured.

Today a Way is free from the moment it is approved until somebody runs
`app.services.sample_runs` by hand and then sets a price. This closes that gap without breaking the
one rule that protects money: `procedure_billing.set_price` refuses to price a Way that has never
run (docs/blinkit/pricing_discussions.md D6), because an unmeasured price is a guess with a currency
symbol on it. The order is therefore fixed:

    approved -> sample (bounded) -> measured_runs > 0 -> tiers -> price from the smallest tier

What this enforces:

* The platform owns the price floor and margin — creators never set or override a Way's price.
  Any zero, sub-floor, or non-platform/creator-supplied price is replaced by platform pricing.
  Only an explicit platform operator override (`priced_by` in `operator`/`admin` with a positive price)
  is preserved.
* It never sets a measured-tier price for a Way with no measured run (D6).
* Until sampling completes, `price_from_estimate` seeds a provisional cost-floor estimate
  (`>= way_pricing.MIN_PRICE_PAISE`) so approved Ways are never stuck unpriced or free.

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


def _is_operator_override(price_paise: Any, priced_by: Any) -> bool:
    """Only an explicit positive platform operator/admin price is preserved from auto-pricing.

    Creator-set prices, zero prices, and provisional estimates never block platform cost-floor pricing.
    """
    if price_paise is None:
        return False
    try:
        if int(price_paise) <= 0:
            return False
    except (TypeError, ValueError):
        return False
    return str(priced_by or "").strip().lower() in ("operator", "admin")


def _is_platform_measured(price_paise: Any, priced_by: Any) -> bool:
    """True when the platform already set a positive measured price (not a provisional estimate)."""
    if price_paise is None:
        return False
    try:
        if int(price_paise) <= 0:
            return False
    except (TypeError, ValueError):
        return False
    by = str(priced_by or "").strip().lower()
    return by.startswith("auto:") and not by.endswith("estimate")


def _is_platform_priced(price_paise: Any, priced_by: Any) -> bool:
    """True when the platform (auto:* or operator/admin) already set a positive price."""
    if price_paise is None:
        return False
    try:
        if int(price_paise) <= 0:
            return False
    except (TypeError, ValueError):
        return False
    by = str(priced_by or "").strip().lower()
    return by in ("operator", "admin") or by.startswith("auto:")


async def price_from_measurement(
    pool: Any, procedure_row_id: str, *, priced_by: str = "auto:sample", overwrite_estimate: bool = False
) -> Optional[int]:
    """Recompute the Way's tiers and set its price from the smallest tier. `None` means "not priced".

    Guards checked before anything is written:

    * no row, or a row that has never run -> no price (D6: an unmeasured price loses money silently)
    * an explicit positive operator/admin override -> preserved
    * an existing platform measured price -> left alone unless `overwrite_estimate=True`
    * creator-set prices, zero prices, and provisional estimates -> overwritten by measured platform pricing
    * no tier, or a tier that prices at zero -> no price

    Returns the price in paise when it set one.
    """
    from app.services import procedure_billing, way_tiers

    row = await pool.fetchrow(
        "SELECT id::text AS id, measured_runs, price_paise, priced_by FROM procedures "
        "WHERE id::text = $1 AND t_invalid IS NULL",
        str(procedure_row_id),
    )
    if row is None:
        return None
    if int(row["measured_runs"] or 0) <= 0:
        # D6: a Way that has never run cannot take a measured price. `set_price` would refuse anyway;
        # refusing here means no tier computation is spent on a Way that cannot use it.
        return None
    if _is_operator_override(row["price_paise"], row.get("priced_by")):
        return None
    if _is_platform_measured(row["price_paise"], row.get("priced_by")) and not overwrite_estimate:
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


async def price_from_estimate(
    pool: Any, procedure_row_id: str, *, priced_by: str = "auto:estimate"
) -> Optional[int]:
    """Provisional platform cost-floor price from `cost_estimate` until measured sampling finishes.

    Preserves positive prices already set by platform auto-pricing or an operator/admin, while
    overwriting NULL, zero, or creator-supplied prices. Always respects `way_pricing.MIN_PRICE_PAISE`
    (Rs 29 = 2900 paise) so estimated prices match tier/checkout floors.
    """
    from app.services import way_pricing
    from app.submissions import cost_estimate, feed_projection

    row = await pool.fetchrow(
        """SELECT p.id::text AS id, p.price_paise, p.priced_by, g.id::text AS sub_id
             FROM procedures p
             LEFT JOIN goal_submissions g ON g.parent_procedure_id = p.id
            WHERE p.id::text = $1 AND p.t_invalid IS NULL
            LIMIT 1""",
        str(procedure_row_id),
    )
    if row is None or _is_platform_priced(row["price_paise"], row.get("priced_by")):
        return None
    steps: list[dict[str, Any]] = []
    if row.get("sub_id"):
        step_rows = await pool.fetch(
            """SELECT step_order AS "order", kind, title, prompt, description, locator
                 FROM goal_submission_steps
                WHERE submission_id = $1::uuid
                ORDER BY step_order""",
            str(row["sub_id"]),
        )
        steps = [dict(r) for r in step_rows]
    est_paise = 0
    if steps:
        try:
            est = cost_estimate.estimate_cost(steps)
            est_paise = int(est.price_high_paise or 0)
        except Exception:  # noqa: BLE001 -- never leave an approved Way stuck at NULL
            est_paise = 0
    if est_paise <= way_pricing.MIN_PRICE_PAISE:
        rounded_paise = way_pricing.MIN_PRICE_PAISE
    else:
        rounded_paise = min(1_000_000, ((est_paise + 499) // 500) * 500)
    await pool.execute(
        "UPDATE procedures "
        "SET price_paise = $2, price_currency = COALESCE(price_currency, 'INR'), "
        "    priced_by = $3, priced_at = now() "
        "WHERE id = $1::uuid AND t_invalid IS NULL",
        str(procedure_row_id),
        int(rounded_paise),
        str(priced_by),
    )
    try:
        await pool.execute(
            "UPDATE procedure_signatures SET price_paise = $2 WHERE procedure_row_id = $1::uuid",
            str(procedure_row_id),
            int(rounded_paise),
        )
    except Exception:  # noqa: BLE001
        pass
    await feed_projection.sync_for_procedure(pool, str(procedure_row_id))
    log.info("auto-price %s: seeded estimated price %d paise (%s)", str(procedure_row_id)[:8], rounded_paise, priced_by)
    return int(rounded_paise)


async def record_kernel_run_cost(
    pool: Any, *, procedure_row_id: str, cost_inr: float
) -> Optional[int]:
    """Record a verified kernel run's measured cost into `procedures` and price if still unpriced."""
    if not procedure_row_id or cost_inr < 0:
        return None
    cost_paise = max(1, round(float(cost_inr) * 100.0))
    await pool.execute(
        """UPDATE procedures
              SET measured_runs = COALESCE(measured_runs, 0) + 1,
                  measured_cost_paise = CASE
                      WHEN COALESCE(measured_runs, 0) = 0 OR measured_cost_paise IS NULL THEN $2
                      ELSE ROUND((measured_cost_paise * measured_runs + $2)::numeric / (measured_runs + 1))::integer
                  END
            WHERE id = $1::uuid AND t_invalid IS NULL""",
        str(procedure_row_id),
        int(cost_paise),
    )
    priced = await price_from_measurement(pool, str(procedure_row_id), priced_by="auto:kernel")
    if priced is None:
        priced = await price_from_estimate(pool, str(procedure_row_id), priced_by="auto:kernel_estimate")
    return priced


async def sample_and_price(
    pool: Any, procedure_row_id: str, *, budget: Optional[float] = None
) -> dict[str, Any]:
    """Seed an immediate provisional estimate price so the Way never sits stuck at 'Measuring…',
    then run the 2-pass example/pricing pipeline and upgrade the price from real measurements."""
    from app.services import sample_runs

    if not enabled():
        return {"priced": None, "skipped": "AUTO_PRICE=off"}
    spend = budget if budget is not None else await budget_for(pool, str(procedure_row_id))
    seeded: Optional[int] = None
    try:
        seeded = await price_from_estimate(pool, str(procedure_row_id))
    except Exception:  # noqa: BLE001 -- estimate is best-effort
        seeded = None
    report: Any = None
    sample_error: Optional[str] = None
    try:
        report = await sample_runs.run(pool, str(procedure_row_id), budget_rupees=spend)
    except Exception as exc:  # noqa: BLE001 -- keep the estimate if sampling cannot supply real file/OAuth
        sample_error = f"{type(exc).__name__}: {str(exc)[:200]}"
        log.warning("auto-price %s: sampling failed: %s", str(procedure_row_id)[:8], sample_error, exc_info=True)
    measured = await price_from_measurement(
        pool, str(procedure_row_id), overwrite_estimate=(seeded is not None)
    )
    price = measured if measured is not None else seeded
    if price is None:
        price = await price_from_estimate(pool, str(procedure_row_id))
    return {
        "priced": price,
        "spent_rupees": report.get("spent_rupees") if isinstance(report, dict) else None,
        "runs": len(report.get("runs") or []) if isinstance(report, dict) else None,
        **({"error": sample_error} if sample_error else {}),
    }


def _auto_sample_runs_enabled() -> bool:
    """Boot-time / 30-min background `sample_runs` backfill is opt-in (`KELL_AUTO_SAMPLE_RUNS=1`).
    By default `sweep_unpriced()` seeds instant `$0` `price_from_estimate()` prices without spawning
    legacy `run_sandbox` VMs on every Railway deploy/restart."""
    return (os.environ.get("KELL_AUTO_SAMPLE_RUNS") or "0").strip().lower() in ("1", "true", "yes", "on")


async def sweep_unpriced(pool: Any, *, stale_minutes: int = 20) -> dict[str, Any]:
    """Self-heal Ways left stuck in 'Measuring…' after a deploy/restart:
    1. Cancel orphaned `kell-sample-runs` rows stuck in `running` past `stale_minutes`.
    2. Seed immediate provisional estimate prices for any active approved Way with `price_paise IS NULL`
       and schedule background example/pricing runs for those without a completed sample run.
    """
    cancelled = 0
    seeded_ids: list[str] = []
    try:
        res = await pool.execute(
            """UPDATE way_runs
                  SET status = 'cancelled',
                      finished_at = now(),
                      error = 'sample run: abandoned after restart'
                WHERE owner_id = 'kell-sample-runs'
                  AND status IN ('running', 'queued')
                  AND COALESCE(updated_at, started_at) < now() - ($1::int * interval '1 minute')""",
            int(stale_minutes),
        )
        if isinstance(res, str) and res.startswith("UPDATE "):
            cancelled = int(res.split()[-1])
    except Exception:  # noqa: BLE001
        log.debug("auto-price sweep: could not cancel stale sample runs", exc_info=True)
    try:
        rows = await pool.fetch(
            """SELECT p.id::text AS id
                 FROM procedures p
                 JOIN goal_submissions g ON g.parent_procedure_id = p.id
                WHERE p.t_invalid IS NULL
                  AND p.availability = 'active'
                  AND p.approval_status IN ('approved', 'ai_approved')
                  AND (
                      p.price_paise IS NULL
                      OR p.price_paise <= 0
                      OR (
                          COALESCE(p.priced_by, '') NOT IN ('operator', 'admin')
                          AND COALESCE(p.priced_by, '') NOT LIKE 'auto:%'
                      )
                  )
                ORDER BY p.created_at DESC
                LIMIT 50"""
        )
    except Exception:  # noqa: BLE001
        rows = []
    for r in rows or []:
        pid = str(r["id"])
        try:
            p = await price_from_estimate(pool, pid)
            if p is not None:
                seeded_ids.append(pid)
            if _auto_sample_runs_enabled():
                ensure_soon(pool, pid)
        except Exception:  # noqa: BLE001
            log.debug("auto-price sweep: skipped %s", pid[:8], exc_info=True)
    # Opt-in only: backfilling 0-sample Ways on every boot spawned up to 5 legacy Agent37 VMs per replica.
    backfilled_ids: list[str] = []
    if not _auto_sample_runs_enabled():
        return {"cancelled_stale": cancelled, "seeded": seeded_ids, "backfilled": backfilled_ids}
    try:
        missing = await pool.fetch(
            """SELECT p.id::text AS id
                 FROM procedures p
                 JOIN goal_submissions g ON g.parent_procedure_id = p.id
                WHERE p.t_invalid IS NULL
                  AND p.availability = 'active'
                  AND p.approval_status IN ('approved', 'ai_approved')
                  AND g.status IN ('approved', 'ai_approved')
                  AND NOT EXISTS (
                      SELECT 1 FROM way_runs wr
                       WHERE wr.procedure_row_id = p.id
                         AND wr.status IN ('done', 'verified')
                         AND (wr.owner_id = 'kell-sample-runs' OR wr.purpose = 'sample' OR wr.owner_id = g.owner_id)
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM way_runs wr
                       WHERE wr.procedure_row_id = p.id
                         AND (wr.owner_id = 'kell-sample-runs' OR wr.purpose = 'sample')
                         AND wr.started_at > now() - interval '30 minutes'
                  )
                ORDER BY p.created_at DESC
                LIMIT 5"""
        )
    except Exception:  # noqa: BLE001
        missing = []
    for r in missing or []:
        pid = str(r["id"])
        if pid in seeded_ids:
            continue
        try:
            ensure_soon(pool, pid)
            backfilled_ids.append(pid)
        except Exception:  # noqa: BLE001
            log.debug("auto-price sweep: backfill skipped %s", pid[:8], exc_info=True)
    return {"cancelled_stale": cancelled, "seeded": seeded_ids, "backfilled": backfilled_ids}


def ensure_soon(pool: Any, procedure_row_id: str) -> None:
    """Price a Way in the background after it is approved. Never blocks the caller; one per Way at a time.
    Slice 33 P0-3: Strictly gated by `KELL_AUTO_SAMPLE_RUNS=1` (`_auto_sample_runs_enabled()`) so approvals
    and unpriced GETs never silently launch 2 full sample runs + VMs when `price_from_estimate()` already priced the Way."""
    if not enabled() or not _auto_sample_runs_enabled() or not procedure_row_id:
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
