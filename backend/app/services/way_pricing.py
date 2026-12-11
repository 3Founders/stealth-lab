"""Price a Way from its measured cost distribution, never by hand (docs/blinkit/marketplace_pricing_and_quality.md §2, §3, §10).

Pure functions, no I/O: the caller hands in cost samples (from sample runs and live runs, `way_runs.cost_usd`) and gets
back quantiles, a price floor, a per-run spending cap, size tiers and the money breakdown of a sale. All money is in
paise (integers) so nothing is lost to float rounding at the edges; costs come in as rupees (floats) from measurement.

The floor, with P the GST-inclusive price (§10.2):
    net receipts  N = P/(1+g) - f*P
    contribution    = (1-s)*N - C            C = mean + k*(p95 - mean) + refund allowance
    floor       P   = C / ((1-s)*(1/(1+g) - f) - m/(1+g))
Price on the mean plus a loading, not on p95: over many runs kell pays the mean. The tail sets the spending CAP, not the
price. With few samples the loading k is larger, and below MIN_SAMPLES the cost-estimate ceiling is used instead.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, Optional, Sequence

MIN_SAMPLES = 10            # below this a band is priced from the estimate ceiling (open_questions.md Q2)
STEADY_SAMPLES = 30         # from here the loading drops to its steady value (§10.6)
MIN_PRICE_PAISE = 2900      # no paid run sells for less than Rs 29, cloud or desktop (owner, 2026-12-04)


def at_least_min(paise: int) -> int:
    """A paid price, raised to the minimum. Free (0) stays free."""
    return 0 if int(paise) <= 0 else max(MIN_PRICE_PAISE, int(paise))


@dataclass(frozen=True)
class Terms:
    gst: float = 0.18             # on the buyer's price (to confirm with a CA, §10)
    fee: float = 0.0236           # Razorpay 2% + 18% GST on the fee, charged on the GST-inclusive price
    creator: float = 0.25         # share of net receipts (owner, 2026-12-03)
    margin: float = 0.40          # kell's target contribution, as a share of the price excluding GST
    refund_rate: float = 0.03     # expected share of runs refunded, until a Way's own rate is known
    cap_multiple: float = 1.5     # hard per-run spending cap = this x p99

    @property
    def denominator(self) -> float:
        return (1 - self.creator) * (1 / (1 + self.gst) - self.fee) - self.margin / (1 + self.gst)


def quantile(xs: Sequence[float], q: float) -> float:
    """Linear-interpolated quantile (numpy's default), q in [0, 1]."""
    if not xs:
        raise ValueError("no samples")
    s = sorted(xs)
    pos = (len(s) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def loading(n: int) -> float:
    """How much of the p95 - mean gap is priced in: 1.0 while samples are few, 0.5 once steady."""
    if n >= STEADY_SAMPLES:
        return 0.5
    return 1.0


@dataclass
class Distribution:
    n: int
    mean: float
    p50: float
    p95: float
    p99: float
    from_estimate: bool = False       # too few samples: the estimate ceiling stands in for the tail

    @classmethod
    def of(cls, costs: Sequence[float], *, estimate_high: Optional[float] = None) -> "Distribution":
        costs = [float(c) for c in costs if c is not None and c >= 0]
        if not costs:
            if estimate_high is None:
                raise ValueError("no samples and no estimate: this Way cannot be priced yet")
            return cls(0, estimate_high, estimate_high, estimate_high, estimate_high, from_estimate=True)
        d = cls(len(costs), sum(costs) / len(costs), quantile(costs, 0.5), quantile(costs, 0.95), quantile(costs, 0.99))
        if d.n < MIN_SAMPLES and estimate_high is not None and estimate_high > d.p95:
            # Too few runs to trust the tail: the estimate's ceiling bounds it (and the mean is pulled up halfway).
            d.p95 = d.p99 = estimate_high
            d.mean = (d.mean + estimate_high) / 2
            d.from_estimate = True
        return d


def expected_cost(d: Distribution, price_guess: float, terms: Terms = Terms()) -> float:
    """C: the cost a price has to carry per run = mean + loading x (p95 - mean) + refund allowance (§10.5)."""
    tail = d.mean + loading(d.n) * (d.p95 - d.mean)
    refunds = terms.refund_rate * (price_guess + 2 * tail)     # the price back, and both attempts' cost
    return tail + refunds


def floor_rupees(d: Distribution, terms: Terms = Terms()) -> float:
    """The lowest GST-inclusive price that carries this Way's costs at the target margin. The refund allowance depends
    on the price, so it is solved by fixed point (it converges in a few steps: the refund rate is small)."""
    if terms.denominator <= 0:
        raise ValueError("these terms leave nothing to cover costs: lower the margin or the creator share")
    price = (d.mean + loading(d.n) * (d.p95 - d.mean)) / terms.denominator
    for _ in range(20):
        nxt = expected_cost(d, price, terms) / terms.denominator
        if abs(nxt - price) < 0.005:
            return nxt
        price = nxt
    return price


def floor_paise(d: Distribution, terms: Terms = Terms()) -> int:
    """The floor rounded UP to the next whole rupee, in paise, and never below MIN_PRICE_PAISE."""
    return at_least_min(int(math.ceil(floor_rupees(d, terms))) * 100)


def spending_cap_rupees(d: Distribution, terms: Terms = Terms()) -> float:
    """The hard per-run ceiling the gateway enforces: cap_multiple x p99."""
    return terms.cap_multiple * d.p99


def allowed_cost(price_rupees: float, terms: Terms = Terms()) -> float:
    """Read the other way: what a GST-inclusive price can carry per run at the target margin (§10.2)."""
    return price_rupees * terms.denominator


def waterfall(price_rupees: float, costs: dict[str, float], terms: Terms = Terms()) -> list[tuple[str, float]]:
    """Where one sale's money goes (§10.1): the buyer's price down to kell's contribution, line by line."""
    gst = price_rupees - price_rupees / (1 + terms.gst)
    fee = terms.fee * price_rupees
    net = price_rupees - gst - fee
    creator = terms.creator * net
    rows = [("buyer pays", price_rupees), ("GST", -gst), ("payment fee", -fee), ("net receipts", net),
            ("creator share", -creator)]
    left = net - creator
    for name, c in costs.items():
        rows.append((name, -c))
        left -= c
    rows.append(("contribution", left))
    return [(k, round(v, 2)) for k, v in rows]


def settlement_split(
    price_paise: int,
    *,
    model_paise: int = 0,
    tool_paise: int = 0,
    reviewer_paise: int = 0,
    verifier_request_paise: int = 0,
    upstream_bps: int = 0,
    terms: Terms = Terms(),
) -> dict[str, int]:
    """The exact integer split `room_settlements` stores (docs/blinkit/slice05spec.md 3.1, 3.9).

    Every paisa is accounted for, once, and the sum equals the price:

        fee + creator + verifier + upstream + model + tool + reviewer + platform = gross

    `fee` is everything the buyer's price loses before anyone is paid - GST and the payment
    processor's cut - because the table has no separate GST column and the identity has to balance.

    The supply pool is `terms.creator * net`, capped at 25% of net receipts, and it is the TOTAL of
    creator + verifier + upstream. Within it, precedence is deterministic:

      1. `upstream_bps` of net is deducted from the pool first (a parent repo's royalty comes out of
         the creator's share, never on top of it);
      2. an external verifier's 5% is added only while the pool has room, so the creator is never
         diluted and the pool never overflows the CHECK (`<= 25% of net receipts`);
      3. the creator takes whatever is left.

    Costs that would push the platform's share negative are clamped: a settlement can never exceed
    the price the buyer paid (the boundaries are `at_least_min` / `MAX_PRICE_PAISE`).
    """
    gross = max(0, int(price_paise))
    if gross == 0:
        return {"gross": 0, "fee": 0, "creator": 0, "verifier": 0, "upstream": 0, "model": 0,
                "tool": 0, "reviewer": 0, "platform": 0}
    gst = gross - int(round(gross / (1 + terms.gst)))
    payment = int(round(terms.fee * gross))
    fee = gst + payment
    net = max(0, gross - fee)
    pool_cap = (net * 25) // 100
    pool = min(int(math.floor(terms.creator * net)), pool_cap)

    upstream = min(max(0, int(upstream_bps)) * net // 10_000, pool)
    verifier = min(max(0, int(verifier_request_paise)), max(0, pool - upstream))
    creator = max(0, pool - upstream - verifier)

    # The costs come out of what is left, and only out of what is left: a cost bigger than the price
    # cannot make the platform's share negative, because the table would reject the row.
    remaining = gross - fee - creator - verifier - upstream
    model = min(max(0, int(model_paise)), remaining)
    remaining -= model
    tool = min(max(0, int(tool_paise)), remaining)
    remaining -= tool
    reviewer = min(max(0, int(reviewer_paise)), remaining)
    remaining -= reviewer
    platform = remaining
    return {"gross": gross, "fee": fee, "creator": creator, "verifier": verifier,
            "upstream": upstream, "model": model, "tool": tool, "reviewer": reviewer,
            "platform": platform}


def hamilton_allocate(bucket_paise: int, weights: Sequence[tuple[str, int]]) -> dict[str, int]:
    """Deterministic largest-remainder (Hamilton) integer distribution across owners.

    Guarantees `sum(out.values()) == bucket_paise` whenever `bucket_paise > 0` and at least one
    positive weight exists, with zero last-element distortion bias and deterministic tie-breaking
    on `(-remainder, owner_id)`.
    """
    budget = max(0, int(bucket_paise))
    if budget <= 0 or not weights:
        return {}
    merged: dict[str, int] = {}
    for owner_id, raw_w in weights:
        oid = str(owner_id or "").strip()
        w = max(0, int(raw_w))
        if oid and w > 0:
            merged[oid] = merged.get(oid, 0) + w
    total_w = sum(merged.values())
    if total_w <= 0:
        return {}
    floors: dict[str, int] = {}
    remainders: list[tuple[int, str]] = []
    allocated = 0
    for oid, w in merged.items():
        num = budget * w
        q = num // total_w
        r = num % total_w
        floors[oid] = q
        allocated += q
        remainders.append((-r, oid))
    leftover = budget - allocated
    remainders.sort()
    for _, oid in remainders[:leftover]:
        floors[oid] += 1
    return {oid: amt for oid, amt in floors.items() if amt > 0}


def compositional_settlement_split(
    price_paise: int,
    *,
    actual_pg_fee_paise: Optional[int] = None,
    model_platform_paise: int = 0,
    model_creator_gross_paise: int = 0,
    tool_platform_paise: int = 0,
    tool_creator_gross_paise: int = 0,
    harness_agent_gross_paise: int = 0,
    sandbox_paise: int = 0,
    subway_wholesale_paise: int = 0,
    subway_pool_mode: bool = False,
    subway_pool_weight_bps: int = 0,
    reviewer_paise: int = 0,
    verifier_request_paise: int = 0,
    upstream_bps: int = 0,
    creator_referred: bool = False,
    model_owner_share: float = 0.90,
    tool_owner_share: float = 0.90,
    harness_owner_share: float = 0.90,
    min_platform_floor_bps: int = 1500,
    terms: Terms = Terms(),
) -> dict[str, Any]:
    """Slice 14 exact-integer multi-actor settlement waterfall (§4.2).

    Balances identically:
      fee + creator + subway + verifier + upstream + referral_bonus
      + model_platform + model_creator + tool_platform + tool_creator
      + harness_agent + sandbox + reviewer + platform == gross
    """
    gross = max(0, int(price_paise))
    if gross == 0:
        return {
            "gross": 0, "fee": 0, "creator": 0, "subway": 0, "verifier": 0, "upstream": 0,
            "referral_bonus": 0, "model_platform": 0, "model_creator": 0, "tool_platform": 0,
            "tool_creator": 0, "harness_agent": 0, "sandbox": 0, "reviewer": 0, "platform": 0,
            "cogs_clamped": False,
        }

    gst = gross - int(round(gross / (1 + terms.gst)))
    pg_fee = max(0, int(actual_pg_fee_paise)) if actual_pg_fee_paise is not None else int(round(terms.fee * gross))
    fee = min(gross, gst + pg_fee)
    net = max(0, gross - fee)

    pool_cap = (net * 25) // 100
    pool = min(int(math.floor(terms.creator * net)), pool_cap)

    upstream = min((max(0, int(upstream_bps)) * net) // 10_000, pool)
    verifier = min(max(0, int(verifier_request_paise)), max(0, pool - upstream))
    c_rem = max(0, pool - upstream - verifier)

    subway_from_pool = 0
    if subway_pool_mode and c_rem > 0 and subway_pool_weight_bps > 0:
        # Parent Way author always retains at least 40% orchestrator floor of the remaining creator pool.
        parent_floor = (c_rem * 40 + 99) // 100
        max_subway = max(0, c_rem - parent_floor)
        req_subway = (c_rem * min(10_000, max(0, int(subway_pool_weight_bps)))) // 10_000
        subway_from_pool = min(req_subway, max_subway)
    creator = max(0, c_rem - subway_from_pool)

    remaining = gross - fee - creator - subway_from_pool - verifier - upstream
    clamped = False

    def _take(req: int) -> int:
        nonlocal remaining, clamped
        want = max(0, int(req))
        if want > remaining:
            clamped = True
            got = remaining
        else:
            got = want
        remaining -= got
        return got

    model_platform = _take(model_platform_paise)
    sandbox = _take(sandbox_paise)
    tool_platform = _take(tool_platform_paise)
    model_creator = _take(int(math.floor(max(0, int(model_creator_gross_paise)) * model_owner_share)))
    tool_creator = _take(int(math.floor(max(0, int(tool_creator_gross_paise)) * tool_owner_share)))
    harness_agent = _take(int(math.floor(max(0, int(harness_agent_gross_paise)) * harness_owner_share)))
    subway_wholesale = _take(0 if subway_pool_mode else subway_wholesale_paise)
    reviewer = _take(reviewer_paise)

    subway = subway_from_pool + subway_wholesale

    referral_bonus = 0
    if creator_referred and remaining > 0:
        min_floor = (net * max(0, int(min_platform_floor_bps))) // 10_000
        surplus = max(0, remaining - min_floor)
        max_bonus = (net * 25) // 100
        referral_bonus = min(max_bonus, surplus)
        remaining -= referral_bonus

    platform = remaining
    return {
        "gross": gross,
        "fee": fee,
        "creator": creator,
        "subway": subway,
        "verifier": verifier,
        "upstream": upstream,
        "referral_bonus": referral_bonus,
        "model_platform": model_platform,
        "model_creator": model_creator,
        "tool_platform": tool_platform,
        "tool_creator": tool_creator,
        "harness_agent": harness_agent,
        "sandbox": sandbox,
        "reviewer": reviewer,
        "platform": platform,
        "cogs_clamped": clamped,
    }


def desktop_price_paise(cloud_paise: int, d_model_mean: float, sandbox_mean: float) -> int:
    """On the person's own computer kell saves the models and the sandbox: pass that through at cost, not grossed up
    (§10.7). Never below MIN_PRICE_PAISE."""
    saved = int(round((d_model_mean + sandbox_mean) * 100))
    return max(MIN_PRICE_PAISE, cloud_paise - saved)


# --------------------------------------------------------------------------------------------------- tiers

@dataclass
class Tier:
    size_max: Optional[float]           # the input measure's upper bound for this tier; None = no bound (last tier)
    dist: Distribution
    floor_paise: int
    cap_rupees: float
    sizes: list[float] = field(default_factory=list)


def tiers(samples: Iterable[tuple[float, float]], *, max_tiers: int = 3, min_per_tier: int = MIN_SAMPLES,
          merge_within: float = 0.25, terms: Terms = Terms()) -> list[Tier]:
    """Split (input size, cost) samples into at most `max_tiers` size bands, breaking where cost jumps: candidate cuts at
    the size terciles, and two neighbouring bands whose floors differ by less than `merge_within` are merged. A band
    needs `min_per_tier` samples of its own, or it is merged into its neighbour. Customers see the bands as limits in
    their own terms ("up to 20 pages"); the caller names the measure."""
    pts = sorted((float(s), float(c)) for s, c in samples)
    if len(pts) < min_per_tier:
        d = Distribution.of([c for _, c in pts])
        return [Tier(None, d, floor_paise(d, terms), spending_cap_rupees(d, terms), [s for s, _ in pts])]
    cuts = [quantile([s for s, _ in pts], q) for q in [i / max_tiers for i in range(1, max_tiers)]]
    groups: list[list[tuple[float, float]]] = [[] for _ in range(len(cuts) + 1)]
    for s, c in pts:
        groups[sum(1 for x in cuts if s > x)].append((s, c))
    # Too-small bands join the next (or previous) one.
    merged: list[list[tuple[float, float]]] = []
    for g in groups:
        if merged and (len(merged[-1]) < min_per_tier):
            merged[-1].extend(g)
        else:
            merged.append(list(g))
    if len(merged) > 1 and len(merged[-1]) < min_per_tier:
        merged[-2].extend(merged.pop())
    # Bands whose prices barely differ are one tier: a tier must mean a different price.
    out: list[list[tuple[float, float]]] = [merged[0]]
    for g in merged[1:]:
        a = floor_rupees(Distribution.of([c for _, c in out[-1]]), terms)
        b = floor_rupees(Distribution.of([c for _, c in g]), terms)
        if b <= a * (1 + merge_within):
            out[-1].extend(g)
        else:
            out.append(g)
    result = []
    for i, g in enumerate(out):
        d = Distribution.of([c for _, c in g])
        result.append(Tier(None if i == len(out) - 1 else max(s for s, _ in g), d, floor_paise(d, terms),
                           spending_cap_rupees(d, terms), [s for s, _ in g]))
    # A later tier never costs less than an earlier one (a bigger input does not get cheaper).
    for i in range(1, len(result)):
        result[i].floor_paise = max(result[i].floor_paise, result[i - 1].floor_paise)
    return result


def tier_for(size: float, ts: Sequence[Tier]) -> Optional[Tier]:
    """The tier an input of this size belongs to (preflight, §4 step 2-3)."""
    for t in ts:
        if t.size_max is None or size <= t.size_max:
            return t
    return None
