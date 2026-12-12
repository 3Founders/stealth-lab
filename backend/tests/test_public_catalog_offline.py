"""The public catalogue pages by offset, newest first, and hides unpriced Ways."""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from app.submissions import public_catalog


@pytest.fixture(autouse=True)
def _clear_catalog_cache():
    public_catalog.invalidate_cache()
    yield
    public_catalog.invalidate_cache()


@pytest.mark.asyncio
async def test_offset_reaches_the_query():
    pool = AsyncMock()
    pool.fetch.side_effect = [[{"id": "1"}], []]
    rows = await public_catalog.list_public(pool, q="refund", limit=12, offset=24)
    sql, limit, offset, term = pool.fetch.await_args_list[0].args
    assert "OFFSET $2" in sql
    assert limit == 12
    assert offset == 24
    assert term == "refund"
    assert rows[0] == {"id": "1", "thumb_url": None, "creator": {"sub": None, "name": None, "username": None}}


@pytest.mark.asyncio
async def test_a_negative_offset_is_clamped_to_zero():
    pool = AsyncMock()
    pool.fetch.return_value = []
    await public_catalog.list_public(pool, offset=-5)
    assert pool.fetch.await_args_list[0].args[2] == 0


@pytest.mark.asyncio
async def test_dates_are_serialisable_strings():
    pool = AsyncMock()
    pool.fetch.side_effect = [[{"id": "1", "created_at": datetime(2026, 11, 22, tzinfo=timezone.utc)}], []]
    rows = await public_catalog.list_public(pool)
    assert rows[0]["created_at"] == "2026-11-22T00:00:00+00:00"


@pytest.mark.asyncio
async def test_unpriced_ways_are_excluded_from_public_catalog():
    pool = AsyncMock()
    pool.fetch.return_value = []
    await public_catalog.list_public(pool, limit=12, offset=0)
    assert pool.fetch.await_count == 2
    for call in pool.fetch.await_args_list:
        sql = call.args[0]
        assert "p.price_paise IS NOT NULL" in sql


@pytest.mark.asyncio
async def test_comp_subject_gets_unlimited_runs_and_bypasses_entitlement_gate(monkeypatch):
    from app.services import procedure_billing as pb

    monkeypatch.setenv("KELL_FREE_SUBJECTS", "0ab77705-35b4-4886-abba-5088f3ec215e")
    pool = AsyncMock()
    assert await pb.runs_remaining(pool, procedure_row_id="proc-1", buyer_user_id="0ab77705-35b4-4886-abba-5088f3ec215e") == 999
    assert await pb.purchase_status(pool, procedure_row_id="proc-1", buyer_user_id="0ab77705-35b4-4886-abba-5088f3ec215e") == "paid"
    assert await pb.check_entitlement(pool, procedure_row_id="proc-1", buyer_user_id="0ab77705-35b4-4886-abba-5088f3ec215e") is None
    pool.fetchrow.assert_not_awaited()
