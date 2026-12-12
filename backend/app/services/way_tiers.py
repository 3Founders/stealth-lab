"""A Way's price tiers, computed from its own runs and kept current (docs/blinkit/marketplace_pricing_and_quality.md §2-§4).

way_pricing.py is the pure maths; run_preflight.py measures inputs. This module is the glue with the database:

  measure_for(pool, way)      the unit the Way's cost follows (procedures.price_measure; chosen once and stored)
  run_size(...)               what a run was given, measured in that unit (stored on way_runs.input_size at start)
  samples(pool, row_id)       (size, cost in rupees) of every finished run with a measured cost: sample and live runs
  recompute(pool, row_id)     tiers from the samples (bounded by the cost-estimate ceiling while they are few) -> stored
  tiers_of(pool, row_id)      the stored tiers, or None (the Way keeps its single price)
  quote(pool, row_id, ...)    preflight against the stored tiers: size, tier, price, limit, cap, hash

A Way is paid or free by its own price (procedures.price_paise > 0 or not); the tiers only set HOW MUCH a paid Way
costs, never whether it is paid. No price is ever typed by hand.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Optional, Sequence

from app.services import run_preflight, way_pricing

log = logging.getLogger(__name__)

#: How deep a chain of sub-Ways is followed when estimating. `way_runs.expand` uses 8 for execution;
#: the estimate only needs enough to see the work, and a cycle must stop somewhere.
MAX_EXPAND_DEPTH = 8

# Words that point at the unit a Way's cost follows, checked in order (the first unit with a hit wins).
_MEASURE_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("rows", ("csv", "spreadsheet", "xlsx", "excel", "rows", "dataset", "table of")),
    ("pages", ("pdf", "pages", "document", "paper", "report", "contract", "resume", "invoice", "deck")),
    ("items", ("each url", "list of urls", "urls", "each company", "list of companies", "each item", "one per line",
               "list of names", "each lead", "leads")),
    ("files", ("files", "images", "photos", "screenshots", "attachments")),
)


def inr_per_usd() -> float:
    from app.services.wallet import rates

    return float(rates()[0])


def choose_measure(way: dict) -> str:
    """The unit a Way's cost most plausibly follows, from its own text. Words when nothing points elsewhere: every
    input has words, and a model's cost follows the tokens it reads."""
    parts = [str(way.get("name") or ""), str(way.get("goal") or "")]
    steps = way.get("steps") or []
    if isinstance(steps, str):
        try:
            steps = json.loads(steps)
        except ValueError:
            steps = []
    for s in steps if isinstance(steps, list) else []:
        if isinstance(s, dict):
            parts += [str(s.get(k) or "") for k in ("title", "instruction", "prompt")]
            for i in s.get("inputs") or []:
                parts.append(json.dumps(i, default=str) if not isinstance(i, str) else i)
    text = " ".join(parts).lower()
    for unit, hints in _MEASURE_HINTS:
        if any(h in text for h in hints):
            return unit
    return "words"


async def measure_for(pool: Any, way: dict) -> str:
    """The Way version's stored measure; chosen and stored on first use."""
    m = await pool.fetchval("SELECT price_measure FROM procedures WHERE id = $1::uuid", str(way["id"]))
    if m:
        return str(m)
    m = choose_measure(way)
    await pool.execute("UPDATE procedures SET price_measure = $2 WHERE id = $1::uuid AND price_measure IS NULL",
                       str(way["id"]), m)
    return m


def given_files(files: Sequence[dict]) -> list[run_preflight.Given]:
    return [run_preflight.Given.from_b64(f) for f in files or [] if isinstance(f, dict) and f.get("b64")]


def step_input_text(step_inputs: Optional[dict]) -> str:
    """The text of declared step inputs (files among them are measured as files)."""
    out = []
    for v in (step_inputs or {}).values():
        if isinstance(v, str):
            out.append(v)
    return "\n".join(out)


def step_input_files(step_inputs: Optional[dict]) -> list[dict]:
    return [v for v in (step_inputs or {}).values() if isinstance(v, dict) and v.get("b64")]


def run_size(measure: str, *, task: str = "", files: Sequence[dict] = (), step_inputs: Optional[dict] = None) -> float:
    """What a run is given, in the Way's unit: the task, the declared step inputs and every attached file."""
    text = "\n".join(t for t in (task or "", step_input_text(step_inputs)) if t.strip())
    return float(run_preflight.measure(measure, text, given_files(list(files) + step_input_files(step_inputs))))


def run_hash(*, task: str = "", files: Sequence[dict] = (), step_inputs: Optional[dict] = None) -> str:
    plain = {k: v for k, v in (step_inputs or {}).items() if not (isinstance(v, dict) and v.get("b64"))}
    return run_preflight.input_hash(task or "", given_files(list(files) + step_input_files(step_inputs)), plain)


async def samples(pool: Any, row_id: str) -> tuple[list[tuple[float, float]], int]:
    """(size, cost in rupees) for every successful run of this version with both measured; and how many were samples."""
    rows = await pool.fetch(
        "SELECT input_size, cost_usd, purpose FROM way_runs WHERE procedure_row_id = $1::uuid AND status = 'done' "
        "AND cost_usd IS NOT NULL AND input_size IS NOT NULL", str(row_id))
    fx = inr_per_usd()
    pts = [(float(r["input_size"]), float(r["cost_usd"]) * fx) for r in rows]
    return pts, sum(1 for r in rows if r["purpose"] == "sample")


async def _expand_for_estimate(pool: Any, steps: list[dict], depth: int = 0) -> list[dict]:
    """Replace every `subprocedure_ref` step with the steps of the Way it points at.

    A parent Way's own steps are pointers (`{order, title, actor, subprocedure_ref}`), so feeding them
    to `cost_estimate` sees only titles and returns near zero. Expanding first is what makes the
    estimate describe the work rather than the table of contents. Depth-capped and cycle-safe: a Way
    that points at itself stops at `MAX_EXPAND_DEPTH` instead of looping.
    """
    if depth >= MAX_EXPAND_DEPTH:
        return steps
    out: list[dict] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        ref = step.get("subprocedure_ref") or {}
        pid = ref.get("procedure_id")
        if not pid:
            out.append(step)
            continue
        row = await pool.fetchrow(
            "SELECT steps FROM procedures WHERE procedure_id = $1::uuid AND version = $2 "
            "AND t_invalid IS NULL LIMIT 1",
            str(pid), int(ref.get("version") or 0),
        )
        inner = (row or {}).get("steps")
        if isinstance(inner, str):
            inner = json.loads(inner)
        if not inner:
            # A ref we cannot read still costs something: keep the pointer so the step count is right.
            out.append(step)
            continue
        out.extend(await _expand_for_estimate(pool, list(inner), depth + 1))
    return out


async def estimate_high(pool: Any, row_id: str) -> Optional[float]:
    """The cost-estimate ceiling for one run, in rupees (cost_estimate.py's token-composition bound).

    Sub-Ways are expanded first: a parent Way's steps are pointers, and an estimate over pointers is
    an estimate of nothing.
    """
    steps = await pool.fetchval("SELECT steps FROM procedures WHERE id = $1::uuid", str(row_id))
    if isinstance(steps, str):
        steps = json.loads(steps)
    if not steps:
        return None
    try:
        steps = await _expand_for_estimate(pool, list(steps))
    except Exception:  # noqa: BLE001 -- a ref we cannot read falls back to the pointer itself
        log.warning("way %s: expanding sub-Ways for the estimate failed", row_id, exc_info=True)
    from app.submissions.cost_estimate import estimate_cost

    try:
        return float(estimate_cost(steps).high_usd) * inr_per_usd()
    except Exception:  # noqa: BLE001 -- no estimate is "unknown", not an error
        log.warning("way %s: cost estimate failed", row_id, exc_info=True)
        return None


def _tier_json(t: way_pricing.Tier, *, desktop_saving_rupees: float) -> dict:
    d = t.dist
    return {"size_max": t.size_max, "price_paise": t.floor_paise,
            "desktop_price_paise": way_pricing.desktop_price_paise(t.floor_paise, desktop_saving_rupees, 0.0),
            # A cap needs a measured tail: from fewer than MIN_SAMPLES runs (or the estimate alone) it would stop
            # ordinary runs, so there is none until the Way has been measured (the global per-run limit still holds).
            "cap_rupees": round(t.cap_rupees, 4) if d.n >= way_pricing.MIN_SAMPLES else None, "n": d.n, "mean": round(d.mean, 4), "p95": round(d.p95, 4),
            "p99": round(d.p99, 4), "from_estimate": d.from_estimate}


async def recompute(pool: Any, row_id: str, *, way: Optional[dict] = None) -> Optional[dict]:
    """Tiers from this version's samples, stored in way_price_tiers. With fewer than MIN_SAMPLES runs there is one tier,
    its tail bounded by the cost-estimate ceiling; with none at all, one tier priced on the ceiling alone."""
    if way is None:
        row = await pool.fetchrow("SELECT id::text AS id, name, goal, steps FROM procedures WHERE id = $1::uuid",
                                  str(row_id))
        if row is None:
            return None
        way = dict(row)
    measure = await measure_for(pool, way)
    pts, n_sample = await samples(pool, row_id)
    high = await estimate_high(pool, row_id)
    if len(pts) >= way_pricing.MIN_SAMPLES:
        ts = way_pricing.tiers(pts)
    else:
        try:
            d = way_pricing.Distribution.of([c for _, c in pts], estimate_high=high)
        except ValueError:
            return None                          # no runs and no estimate: cannot be priced yet
        ts = [way_pricing.Tier(None, d, way_pricing.floor_paise(d), way_pricing.spending_cap_rupees(d),
                               [s for s, _ in pts])]
    # On the person's own computer kell does not pay for the models: the mean model cost is passed through (§10.7).
    out = [_tier_json(t, desktop_saving_rupees=t.dist.mean) for t in ts]
    await pool.execute(
        """INSERT INTO way_price_tiers (procedure_row_id, measure, tiers, samples, sample_runs, estimate_high, computed_at)
           VALUES ($1::uuid, $2, $3::text::jsonb, $4, $5, $6, now())
           ON CONFLICT (procedure_row_id) DO UPDATE SET measure = EXCLUDED.measure, tiers = EXCLUDED.tiers,
               samples = EXCLUDED.samples, sample_runs = EXCLUDED.sample_runs, estimate_high = EXCLUDED.estimate_high,
               computed_at = now()""",
        str(row_id), measure, json.dumps(out), len(pts), n_sample, high)
    return {"measure": measure, "tiers": out, "samples": len(pts), "sample_runs": n_sample, "estimate_high": high}


async def tiers_of(pool: Any, row_id: str) -> Optional[dict]:
    row = await pool.fetchrow(
        "SELECT measure, tiers, samples, sample_runs, estimate_high, computed_at FROM way_price_tiers "
        "WHERE procedure_row_id = $1::uuid", str(row_id))
    if row is None:
        return None
    tiers = row["tiers"]
    while isinstance(tiers, str):              # rows written before ::text::jsonb were a JSON string inside jsonb
        tiers = json.loads(tiers)
    # Rows priced before the Rs 29 minimum are raised on the way out, so no stale tier sells below it.
    tiers = [{**t, "price_paise": way_pricing.at_least_min(t.get("price_paise") or 0),
              "desktop_price_paise": way_pricing.at_least_min(t.get("desktop_price_paise") or t.get("price_paise") or 0)}
             for t in tiers if isinstance(t, dict)]
    return {"measure": row["measure"], "tiers": tiers, "samples": int(row["samples"]),
            "sample_runs": int(row["sample_runs"]),
            "estimate_high": float(row["estimate_high"]) if row["estimate_high"] is not None else None,
            "computed_at": row["computed_at"].isoformat() if row["computed_at"] else None}


def tier_index(size: float, tiers: Sequence[dict]) -> Optional[int]:
    for i, t in enumerate(tiers):
        if t.get("size_max") is None or size <= float(t["size_max"]):
            return i
    return None


def describe_limit(measure: str, size_max: Optional[float]) -> str:
    return f"any number of {measure}" if size_max is None else f"up to {size_max:g} {measure}"


async def quote(pool: Any, row_id: str, *, task: str = "", files: Sequence[dict] = (),
                step_inputs: Optional[dict] = None) -> Optional[dict]:
    """Preflight against the stored tiers. None when the Way has no tiers (it keeps its single price)."""
    t = await tiers_of(pool, row_id)
    if t is None:
        return None
    measure, tiers = t["measure"], t["tiers"]
    size = run_size(measure, task=task, files=files, step_inputs=step_inputs)
    i = tier_index(size, tiers)
    if i is None:
        return {"refused": f"this is {size:g} {measure}; this Way takes {describe_limit(measure, tiers[-1].get('size_max'))}",
                "size": size, "measure": measure}
    tier = tiers[i]
    tier_price = int(tier["price_paise"])
    tier_desktop = int(tier.get("desktop_price_paise") or tier_price)
    if tier.get("from_estimate") or int(tier.get("n") or 0) == 0:
        try:
            stored = await pool.fetchval(
                "SELECT price_paise FROM procedures WHERE id = $1::uuid AND t_invalid IS NULL",
                str(row_id),
            )
            if stored is not None and int(stored) > tier_price:
                tier_price = way_pricing.at_least_min(int(stored))
                tier_desktop = max(tier_desktop, tier_price)
        except Exception:  # noqa: BLE001
            pass
    return {"size": size, "measure": measure, "tier": i, "price_paise": tier_price,
            "desktop_price_paise": tier_desktop,
            "limit": tier.get("size_max"), "limit_text": describe_limit(measure, tier.get("size_max")),
            "cap_rupees": float(tier["cap_rupees"]) if tier.get("cap_rupees") is not None else None,
            "hash": run_hash(task=task, files=files, step_inputs=step_inputs),
            "tiers": [{"limit_text": describe_limit(measure, x.get("size_max")), "price_paise": int(x["price_paise"])}
                      for x in tiers]}


class InputExceedsTier(ValueError):
    """The measured input is bigger than the tier it would run on (docs/blinkit/slice05spec.md 3.8).

    Fail closed, before any model, embedding or sandbox call: a Rs 50 run must never ingest a
    500-page PDF, and silently truncating one would produce a plausible document from a fraction of
    the input. `as_json` is the exact body the route answers with.
    """

    def __init__(self, *, measured: float, size_limit: Optional[float], unit: str,
                 upgrade_tier: Optional[dict[str, Any]], message: str) -> None:
        super().__init__(message)
        self.measured, self.size_limit, self.unit = measured, size_limit, unit
        self.upgrade_tier = upgrade_tier
        self.message = message

    def as_json(self) -> dict[str, Any]:
        return {"code": "InputExceedsTier", "message": self.message, "measured": self.measured,
                "size_limit": self.size_limit, "unit": self.unit, "upgrade_tier": self.upgrade_tier}


async def enforce(pool: Any, row_id: str, *, task: str = "", files: Sequence[dict] = (),
                  step_inputs: Optional[dict] = None) -> Optional[dict]:
    """Preflight, or raise `InputExceedsTier`. None when the Way has no measured tiers.

    This is the ONE place a run is allowed to check the cap, so both start paths (a Room run and a
    trial run) refuse with the same body and neither can forget the check.
    """
    q = await quote(pool, row_id, task=task, files=files, step_inputs=step_inputs)
    if q is None or not q.get("refused"):
        return q
    limit = q.get("limit")
    tiers = q.get("tiers") or []
    upgrade = None
    for tier in tiers:
        text = str(tier.get("limit_text") or "")
        if text.startswith("up to "):
            try:
                cap = float(text.split()[2])
            except (IndexError, ValueError):
                continue
            if cap > float(q["size"]):
                upgrade = tier
                break
    raise InputExceedsTier(
        measured=float(q["size"]), size_limit=None if limit is None else float(limit), unit=str(q["measure"]),
        upgrade_tier=upgrade,
        message=(f"this input is {q['size']:g} {q['measure']}; this Way takes "
                 f"{describe_limit(q['measure'], limit)}" + ("" if upgrade is None else
                 f" - the next tier takes {upgrade['limit_text']}")))


async def shown_prices(pool: Any, items: list[dict], *, key: str = "parent_procedure_id") -> list[dict]:
    """Set each item's `price_paise` to what a buyer pays from: the smallest tier's price, or the Way's own price raised to
    the minimum. Free stays free. Pages showed the raw stored price (Rs 1 for the NeurIPS Way, 2026-12-04) while the
    checkout charged the tier price; one rule for both. Never raises: an item it cannot read keeps the minimum rule."""
    ids = [str(i[key]) for i in items if i.get(key) and (i.get("price_paise") or 0) > 0]
    first: dict[str, tuple[int, bool]] = {}
    if ids and pool is not None and hasattr(pool, "fetch"):
        try:
            for r in await pool.fetch("SELECT procedure_row_id::text AS id, tiers FROM way_price_tiers "
                                      "WHERE procedure_row_id = ANY($1::uuid[])", ids):
                tiers = r["tiers"]
                while isinstance(tiers, str):
                    tiers = json.loads(tiers)
                if isinstance(tiers, list) and tiers and isinstance(tiers[0], dict) and tiers[0].get("price_paise"):
                    t0 = tiers[0]
                    is_estimate = bool(t0.get("from_estimate")) or int(t0.get("n") or 0) == 0
                    first[r["id"]] = (int(t0["price_paise"]), is_estimate)
        except Exception:  # noqa: BLE001
            log.warning("could not read tier prices for a listing", exc_info=True)
    for i in items:
        price = i.get("price_paise")
        if price is None or int(price) <= 0:
            continue
        stored_price = int(price)
        hit = first.get(str(i.get(key) or ""))
        if hit is not None:
            tier_price, is_estimate = hit
            effective = max(tier_price, stored_price) if is_estimate else tier_price
        else:
            effective = stored_price
        i["price_paise"] = way_pricing.at_least_min(effective)
    return items
