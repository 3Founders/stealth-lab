"""One purchase, one room (docs/blinkit/slice05spec.md 3.2, exit tests 1-3).

The kernel mints a room's id and this lane may not change the kernel, so the product side serializes
on the purchase id (`pg_advisory_xact_lock`) and claims the room with
`UPDATE way_runs SET purchase_id ... WHERE purchase_id IS NULL`; `uq_way_run_purchase` is the
backstop. These pin the three answers that decides: reuse, claim, and lose the race.
"""
from __future__ import annotations

import pytest

from app.services import procedure_billing as pb


class _Pool:
    def __init__(self, *, existing=None, claimed=True, duplicate=False):
        self.existing = existing
        self.claimed = claimed
        self.duplicate = duplicate
        self.executed: list[tuple[str, tuple]] = []

    async def fetchval(self, sql, *args):
        if "FROM way_runs WHERE purchase_id" in sql:
            return self.existing
        if "UPDATE way_runs SET purchase_id" in sql:
            if self.duplicate:
                raise RuntimeError('duplicate key value violates unique constraint "uq_way_run_purchase"')
            return 1 if self.claimed else None
        if "FROM procedure_purchases" in sql:
            return "purchase-1"
        return None


@pytest.mark.asyncio
async def test_a_retry_finds_the_room_the_first_start_made():
    pool = _Pool(existing="run-1")
    assert await pb.room_for_purchase(pool, "purchase-1") == "run-1"


@pytest.mark.asyncio
async def test_the_first_start_claims_the_purchase():
    pool = _Pool(claimed=True)
    assert await pb.claim_room_for_purchase(pool, "purchase-1", "run-1") is True


@pytest.mark.asyncio
async def test_losing_the_race_is_not_an_error_and_not_a_second_room():
    # Another run claimed the purchase between our lookup and our update: the update matches nothing...
    assert await pb.claim_room_for_purchase(_Pool(claimed=False), "purchase-1", "run-2") is False
    # ... and the unique index is the backstop when two claims really do collide.
    assert await pb.claim_room_for_purchase(_Pool(duplicate=True), "purchase-1", "run-2") is False


@pytest.mark.asyncio
async def test_a_buyer_with_no_purchase_has_no_key():
    assert await pb.paid_purchase_id(_Pool(), procedure_row_id="p", buyer_user_id=None) is None
