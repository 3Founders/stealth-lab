"""Pricing from a Way's cost distribution (app/services/way_pricing.py), checked against the doc's worked numbers."""
from __future__ import annotations

import random

import pytest

from app.services import way_pricing as wp

T = wp.Terms()


def test_the_doc_waterfall_for_a_150_rupee_sale():
    rows = dict(wp.waterfall(150, {"models": 20, "sandbox": 3, "tools": 2, "judge": 1, "preflight": 0.1,
                                   "storage": 0.2, "refund allowance": 3}))
    assert rows["GST"] == -22.88 and rows["payment fee"] == -3.54 and rows["net receipts"] == 123.58
    assert rows["creator share"] == pytest.approx(-30.9, abs=0.01) and rows["contribution"] == pytest.approx(63.39, abs=0.01)


def test_a_150_rupee_price_carries_about_42_rupees_of_cost():
    assert wp.allowed_cost(150) == pytest.approx(41.8, abs=0.1)
    assert 1 / T.denominator == pytest.approx(3.59, abs=0.01)


def test_quantiles_match_numpy_linear():
    xs = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
    assert wp.quantile(xs, 0.5) == 5.5
    assert wp.quantile(xs, 0.95) == pytest.approx(9.55)


def test_the_floor_covers_the_cost_at_the_target_margin():
    costs = [random.Random(i).uniform(10, 30) for i in range(40)]
    d = wp.Distribution.of(costs)
    p = wp.floor_rupees(d)
    carried = wp.expected_cost(d, p)
    # At the floor, contribution after costs is exactly the target margin of the price excluding GST.
    net = p / 1.18 - T.fee * p
    assert (1 - T.creator) * net - carried == pytest.approx(T.margin * p / 1.18, rel=1e-3)
    assert wp.floor_paise(d) % 100 == 0 and wp.floor_paise(d) >= p * 100


def test_the_one_measured_way_is_cheap():
    d = wp.Distribution.of([0.22, 0.31, 0.40, 0.45, 0.50, 0.62, 0.28, 0.35, 0.41, 0.55])
    assert 1 <= wp.floor_rupees(d) < 4


def test_few_samples_price_higher_and_the_estimate_bounds_the_tail():
    many = wp.Distribution.of([10.0] * 25 + [20.0] * 15)
    few = wp.Distribution.of([10.0, 20.0, 12.0], estimate_high=40.0)
    assert few.from_estimate and few.p95 == 40.0
    assert wp.floor_rupees(few) > wp.floor_rupees(many)


def test_no_samples_needs_an_estimate():
    with pytest.raises(ValueError):
        wp.Distribution.of([])
    assert wp.Distribution.of([], estimate_high=5.0).from_estimate


def test_the_cap_is_set_by_the_tail_not_the_price():
    d = wp.Distribution.of([5.0] * 98 + [50.0, 60.0])
    assert wp.spending_cap_rupees(d) == pytest.approx(1.5 * d.p99)
    assert wp.spending_cap_rupees(d) > d.mean * 5


def test_desktop_passes_the_saving_through_at_cost():
    assert wp.desktop_price_paise(15000, 20.0, 3.0) == 12700
    assert wp.desktop_price_paise(500, 20.0, 3.0) == 2900                # never below the Rs 29 minimum


def test_tiers_break_where_cost_jumps():
    rng = random.Random(3)
    small = [(rng.uniform(1, 20), rng.uniform(3, 6)) for _ in range(20)]       # up to 20 pages: Rs 3-6
    large = [(rng.uniform(80, 200), rng.uniform(30, 50)) for _ in range(20)]   # 80-200 pages: Rs 30-50
    ts = wp.tiers(small + large, max_tiers=3)
    assert len(ts) == 2
    assert ts[0].size_max is not None and ts[0].size_max <= 80 and ts[-1].size_max is None
    assert ts[1].floor_paise > ts[0].floor_paise * 3
    assert wp.tier_for(10, ts) is ts[0] and wp.tier_for(150, ts) is ts[1]


def test_flat_cost_means_one_tier():
    rng = random.Random(5)
    pts = [(rng.uniform(1, 200), rng.uniform(9, 11)) for _ in range(45)]
    assert len(wp.tiers(pts)) == 1


def test_too_few_samples_is_one_tier():
    assert len(wp.tiers([(1, 2.0), (100, 50.0)])) == 1


def test_a_bigger_tier_never_costs_less():
    rng = random.Random(9)
    pts = [(rng.uniform(1, 30), rng.uniform(30, 31)) for _ in range(15)] + \
          [(rng.uniform(31, 60), rng.uniform(1, 2)) for _ in range(15)] + \
          [(rng.uniform(61, 90), rng.uniform(60, 61)) for _ in range(15)]
    ts = wp.tiers(pts)
    assert all(ts[i].floor_paise >= ts[i - 1].floor_paise for i in range(1, len(ts)))


@pytest.mark.asyncio
async def test_shown_prices_does_not_undercut_stored_price_with_unmeasured_estimate():
    from unittest.mock import AsyncMock
    from app.services import way_tiers

    pool = AsyncMock()
    pool.fetch.return_value = [
        {
            "id": "proc-299",
            "tiers": [{"n": 0, "from_estimate": True, "price_paise": 2900}],
        },
        {
            "id": "proc-measured",
            "tiers": [{"n": 12, "from_estimate": False, "price_paise": 7900}],
        },
    ]
    items = [
        {"parent_procedure_id": "proc-299", "price_paise": 29900},
        {"parent_procedure_id": "proc-measured", "price_paise": 29900},
        {"parent_procedure_id": "proc-free", "price_paise": 0},
    ]
    out = await way_tiers.shown_prices(pool, items)
    assert out[0]["price_paise"] == 29900
    assert out[1]["price_paise"] == 7900
    assert out[2]["price_paise"] == 0
