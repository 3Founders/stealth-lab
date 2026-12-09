"""The intake size meter's limit: what the buyer paid for, in the unit the Way is sold in.

`WayRunPanel` shows "14 / 25 pages" against a purchased tier (slice02spec §3.8 #1). The limit lives on
`procedure_purchases` (`measure`, `size_limit`) and is read once per room open, in the same `gather` as
the rest of `readiness`. A free Way has no purchase, so it has no limit and the meter shows the count
alone — never a made-up denominator.
"""

from __future__ import annotations

import asyncio
from typing import Any

from app.services import room_runs as rr


class _Pool:
    def __init__(self, row: Any = None) -> None:
        self.row = row
        self.queries: list[tuple[str, tuple[Any, ...]]] = []

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        self.queries.append((sql, args))
        return self.row


def test_a_paid_tier_reports_its_measure_and_limit():
    pool = _Pool({"measure": "pages", "size_limit": 25})

    tier = asyncio.run(rr._tier_of(pool, submission_id="sub-1", owner_id="buyer-1"))

    assert tier == {"measure": "pages", "limit": 25.0}
    assert "procedure_purchases" in pool.queries[0][0]
    assert "consumed_at IS NULL" in pool.queries[0][0], "an already-spent purchase no longer sets the size"


def test_a_free_way_has_no_tier():
    pool = _Pool(None)

    assert asyncio.run(rr._tier_of(pool, submission_id="sub-1", owner_id="buyer-1")) is None
    assert pool.queries, "a signed-in buyer is looked up once; the answer is 'nothing bought'"


def test_nobody_signed_in_costs_no_query():
    pool = _Pool({"measure": "pages", "size_limit": 25})

    assert asyncio.run(rr._tier_of(pool, submission_id="sub-1", owner_id=None)) is None
    assert pool.queries == []


def test_a_purchase_with_no_measure_is_not_a_tier():
    pool = _Pool({"measure": None, "size_limit": 10})

    assert asyncio.run(rr._tier_of(pool, submission_id="sub-1", owner_id="buyer-1")) is None
