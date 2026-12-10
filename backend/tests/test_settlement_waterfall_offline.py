"""The settlement waterfall (docs/blinkit/slice05spec.md 3.1, 3.3, 3.9, exit test 6).

`room_settlements` carries a CHECK that no rounding bug may violate: every column plus fee and
platform must equal the gross, and the supply pool (creator + verifier + upstream) may not exceed
25% of net receipts. These assert the split against that identity at the floor, a mid price, and the
ceiling, including a verifier, an upstream royalty, and costs that would otherwise exceed the price.
"""
from __future__ import annotations

import pytest

from app.services.way_pricing import at_least_min, settlement_split

COLUMNS = ("fee", "creator", "verifier", "upstream", "model", "tool", "reviewer", "platform")


def _balanced(split: dict) -> bool:
    return sum(split[c] for c in COLUMNS) == split["gross"]


def _pool_ok(split: dict) -> bool:
    net = split["gross"] - split["fee"]
    return split["creator"] + split["verifier"] + split["upstream"] <= (net * 25) // 100


# floor, mid, and the Rs 10,000 ceiling (db/249)
@pytest.mark.parametrize("price", [at_least_min(0), 50_000, 1_000_000])
def test_the_waterfall_balances_at_the_floor_a_mid_price_and_the_ceiling(price):
    split = settlement_split(price, model_paise=price // 10, tool_paise=100,
                             verifier_request_paise=price // 100, upstream_bps=500)
    assert _balanced(split), split
    assert _pool_ok(split), split
    assert split["platform"] >= 0


def test_costs_beyond_the_price_never_make_the_platform_negative():
    split = settlement_split(5_000, model_paise=100_000, tool_paise=100_000, reviewer_paise=100_000)
    assert _balanced(split), split
    assert split["platform"] >= 0
    assert split["model"] + split["tool"] + split["reviewer"] <= split["gross"] - split["fee"]


def test_the_pool_is_a_hard_cap_not_a_target():
    # A verifier asking for everything is clamped by the pool, so the creator is not diluted below
    # the platform's 25% supply ceiling.
    split = settlement_split(100_000, verifier_request_paise=90_000)
    assert _pool_ok(split), split
    assert split["creator"] + split["verifier"] + split["upstream"] <= (split["gross"] - split["fee"]) * 25 // 100


def test_an_upstream_royalty_is_deducted_inside_the_creators_share():
    with_upstream = settlement_split(100_000, upstream_bps=2500)
    without = settlement_split(100_000)
    assert with_upstream["upstream"] > 0
    assert with_upstream["creator"] < without["creator"]
    # The royalty comes out of the 25% pool first; the pool is the invariant (db/255, db/256).
    net = with_upstream["gross"] - with_upstream["fee"]
    assert with_upstream["creator"] + with_upstream["verifier"] + with_upstream["upstream"] <= (net * 25) // 100
    assert _balanced(with_upstream)


def test_a_free_way_settles_nothing():
    split = settlement_split(0)
    assert split == {"gross": 0, "fee": 0, "creator": 0, "verifier": 0, "upstream": 0,
                     "model": 0, "tool": 0, "reviewer": 0, "platform": 0}
