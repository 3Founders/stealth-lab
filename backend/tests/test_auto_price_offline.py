"""Pricing a Way the moment it is approved: sample it, then price what was measured.

Offline: the database is an AsyncMock with the row the service would see, and the two writers
(`way_tiers.recompute`, `procedure_billing.set_price`) are replaced so the assertions are about the
GUARDS, which are the part that protects money:

  * a Way that has never run stays unpriced by measurement (pricing_discussions.md D6),
  * an explicit operator/admin positive price is preserved,
  * a creator-set price or zero price is ALWAYS overwritten by platform pricing,
  * no tier means no price,
  * `AUTO_PRICE=off` does nothing at all.
"""
from __future__ import annotations

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.services import auto_price, procedure_billing, way_tiers

ROW = str(uuid4())


def pool(row):
    async def fetchrow(sql, *args):
        if "FROM procedures" in sql:
            return row
        return None

    p = AsyncMock()
    p.fetchrow = AsyncMock(side_effect=fetchrow)
    p.execute = AsyncMock(return_value="UPDATE 1")
    return p


def never_called(name, record):
    async def fn(*args, **kwargs):
        record.append(name)
        raise AssertionError(f"{name} should not have been called")

    return fn


@pytest.mark.asyncio
async def test_a_way_that_never_ran_stays_free(monkeypatch):
    """D6: an unmeasured price is a guess with a currency symbol on it."""
    seen: list[str] = []
    monkeypatch.setattr(way_tiers, "recompute", never_called("recompute", seen))
    monkeypatch.setattr(procedure_billing, "set_price", never_called("set_price", seen))

    p = pool({"id": ROW, "measured_runs": 0, "price_paise": None})
    assert await auto_price.price_from_measurement(p, ROW) is None
    assert seen == []


@pytest.mark.asyncio
async def test_operator_override_is_preserved(monkeypatch):
    seen: list[str] = []
    monkeypatch.setattr(way_tiers, "recompute", never_called("recompute", seen))
    monkeypatch.setattr(procedure_billing, "set_price", never_called("set_price", seen))

    p = pool({"id": ROW, "measured_runs": 9, "price_paise": 15000, "priced_by": "operator"})
    assert await auto_price.price_from_measurement(p, ROW) is None
    assert seen == []


@pytest.mark.asyncio
async def test_creator_price_does_not_win_and_is_overwritten(monkeypatch):
    calls: dict[str, object] = {}

    async def recompute(pool_, row_id, **kwargs):
        calls["recompute"] = row_id
        return {"tiers": [{"price_paise": 4900}]}

    async def set_price(pool_, *, procedure_row_id, price_paise, priced_by="operator", **kwargs):
        calls["set_price"] = (procedure_row_id, price_paise, priced_by)
        return {}

    monkeypatch.setattr(way_tiers, "recompute", recompute)
    monkeypatch.setattr(procedure_billing, "set_price", set_price)

    # Creator set price_paise=0 (or any creator UUID): platform pricing MUST overwrite it.
    p = pool({"id": ROW, "measured_runs": 3, "price_paise": 0, "priced_by": "0ab77705-35b4-4886-abba-5088f3ec215e"})
    assert await auto_price.price_from_measurement(p, ROW) == 4900
    assert calls["set_price"] == (ROW, 4900, "auto:sample")


@pytest.mark.asyncio
async def test_set_price_rejects_creator_priced_by():
    p = pool({"id": ROW, "name": "Test Way", "version": 1, "measured_runs": 3, "measured_cost_paise": 100})
    with pytest.raises(procedure_billing.PurchaseError) as exc:
        await procedure_billing.set_price(
            p,
            procedure_row_id=ROW,
            price_paise=0,
            priced_by="0ab77705-35b4-4886-abba-5088f3ec215e",
        )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_a_measured_way_is_priced_from_its_smallest_tier(monkeypatch):
    calls: dict[str, object] = {}

    async def recompute(pool_, row_id, **kwargs):
        calls["recompute"] = row_id
        return {"tiers": [{"price_paise": 2900}, {"price_paise": 5000}]}

    async def set_price(pool_, *, procedure_row_id, price_paise, priced_by="operator", **kwargs):
        calls["set_price"] = (procedure_row_id, price_paise, priced_by)
        return {}

    monkeypatch.setattr(way_tiers, "recompute", recompute)
    monkeypatch.setattr(procedure_billing, "set_price", set_price)

    p = pool({"id": ROW, "measured_runs": 3, "price_paise": None})
    assert await auto_price.price_from_measurement(p, ROW) == 2900
    assert calls["recompute"] == ROW
    assert calls["set_price"] == (ROW, 2900, "auto:sample")


@pytest.mark.asyncio
async def test_no_tier_means_no_price(monkeypatch):
    async def recompute(pool_, row_id, **kwargs):
        return {"tiers": []}

    seen: list[str] = []
    monkeypatch.setattr(way_tiers, "recompute", recompute)
    monkeypatch.setattr(procedure_billing, "set_price", never_called("set_price", seen))

    p = pool({"id": ROW, "measured_runs": 4, "price_paise": None})
    assert await auto_price.price_from_measurement(p, ROW) is None
    assert seen == []


@pytest.mark.asyncio
async def test_a_tier_priced_at_zero_is_not_written(monkeypatch):
    async def recompute(pool_, row_id, **kwargs):
        return {"tiers": [{"price_paise": 0}]}

    seen: list[str] = []
    monkeypatch.setattr(way_tiers, "recompute", recompute)
    monkeypatch.setattr(procedure_billing, "set_price", never_called("set_price", seen))

    p = pool({"id": ROW, "measured_runs": 2, "price_paise": None})
    assert await auto_price.price_from_measurement(p, ROW) is None
    assert seen == []


@pytest.mark.asyncio
async def test_auto_price_off_does_nothing(monkeypatch):
    monkeypatch.setenv("AUTO_PRICE", "off")
    assert auto_price.enabled() is False

    p = pool({"id": ROW, "measured_runs": 5, "price_paise": None})
    out = await auto_price.sample_and_price(p, ROW)
    assert out == {"priced": None, "skipped": "AUTO_PRICE=off"}


def test_the_ceiling_is_readable_and_clamped(monkeypatch):
    monkeypatch.setenv("AUTO_PRICE_BUDGET_RUPEES", "12.5")
    assert auto_price.budget_ceiling() == 12.5
    monkeypatch.setenv("AUTO_PRICE_BUDGET_RUPEES", "not a number")
    assert auto_price.budget_ceiling() == auto_price.DEFAULT_BUDGET_CEILING_RUPEES
    monkeypatch.setenv("AUTO_PRICE_BUDGET_RUPEES", "-3")
    assert auto_price.budget_ceiling() == 1.0
    monkeypatch.delenv("AUTO_PRICE_BUDGET_RUPEES", raising=False)
    assert auto_price.budget_ceiling() == auto_price.DEFAULT_BUDGET_CEILING_RUPEES


@pytest.mark.asyncio
async def test_the_budget_scales_with_the_way(monkeypatch):
    """A Way worth 500-1,000 rupees cannot be sampled on the 300 that is right for a 12-rupee Way."""
    monkeypatch.delenv("AUTO_PRICE_BUDGET_RUPEES", raising=False)
    p = pool({"id": ROW, "measured_runs": 0, "price_paise": None})

    monkeypatch.setattr(way_tiers, "estimate_high", AsyncMock(return_value=120.0))
    assert await auto_price.budget_for(p, ROW) == 480.0          # 4 x 120

    monkeypatch.setattr(way_tiers, "estimate_high", AsyncMock(return_value=10.0))
    assert await auto_price.budget_for(p, ROW) == auto_price.SAMPLE_FLOOR_RUPEES

    monkeypatch.setattr(way_tiers, "estimate_high", AsyncMock(return_value=None))
    p.fetchrow = AsyncMock(return_value={"measured_cost_paise": 50000})
    assert await auto_price.budget_for(p, ROW) == 2000.0          # 4 x 500 measured


@pytest.mark.asyncio
async def test_an_operator_ceiling_wins(monkeypatch):
    monkeypatch.setenv("AUTO_PRICE_BUDGET_RUPEES", "250")
    monkeypatch.setattr(way_tiers, "estimate_high", AsyncMock(return_value=120.0))
    p = pool({"id": ROW, "measured_runs": 0, "price_paise": None})
    assert await auto_price.budget_for(p, ROW) == 250.0


def test_the_author_sees_one_of_three_pricing_states():
    """`pricing` is the honest state while the sample runs are still going: the Way is free then."""
    from app.submissions import api as submissions_api

    assert submissions_api._pricing_view(None, 0)["state"] == "pricing"
    assert submissions_api._pricing_view(None, 3)["state"] == "pricing"
    assert submissions_api._pricing_view(0, 5)["state"] == "free"
    priced = submissions_api._pricing_view(29900, 5)
    assert priced["state"] == "priced" and priced["price_paise"] == 29900
