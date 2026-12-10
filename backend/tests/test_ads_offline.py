"""Self-serve ads (docs/blinkit/slice09spec.md): SSRF, hourly dedupe, and the budget as a CHECK."""
from __future__ import annotations

import pytest
from starlette.requests import Request

from app.services import ads as ads_service


class _Pool:
    def __init__(self, *, campaign=None, insert_row=None, update_row=None):
        self.campaign = campaign
        self.insert_row = insert_row
        self.update_row = update_row
        self.sql: list[tuple[str, tuple]] = []

    async def fetchrow(self, sql, *args):
        self.sql.append((sql, args))
        if "FROM ad_campaigns WHERE id" in sql:
            return self.campaign
        if "INSERT INTO ad_events" in sql:
            return self.insert_row
        if "UPDATE ad_campaigns" in sql:
            return self.update_row
        return None

    async def execute(self, sql, *args):
        self.sql.append((sql, args))
        return "OK"


def _campaign(**over):
    row = {"id": "c1", "bid_cpm_paise": 20000, "bid_cpc_paise": 150, "budget_paise": 100000,
           "spent_paise": 0, "status": "active"}
    row.update(over)
    return row


@pytest.mark.asyncio
async def test_an_external_campaign_url_goes_through_the_ssrf_guard():
    from app.providers import url_guard

    # A loopback target is not an advertiser's website; the guard refuses before anything is stored.
    with pytest.raises(Exception):
        await url_guard.check_endpoint("http://127.0.0.1:8080/admin")
    with pytest.raises(ads_service.AdError) as caught:
        await ads_service.create_campaign(
            _Pool(), advertiser_sub="user:ad", title="t", target_kind="external",
            target_url="http://127.0.0.1:8080/admin")
    assert caught.value.status_code == 422


@pytest.mark.asyncio
async def test_an_impression_and_a_click_are_billed_at_their_own_bid():
    assert ads_service.charge_paise_for(_campaign(), "impression") == 20      # 20000 per 1000
    assert ads_service.charge_paise_for(_campaign(), "click") == 150


@pytest.mark.asyncio
async def test_the_same_viewer_room_and_hour_is_billed_once():
    # The unique index returns no row the second time; nothing is charged and nothing is retried.
    pool = _Pool(campaign=_campaign(), insert_row=None)
    out = await ads_service.record_event(pool, campaign_id="c1", viewer_sub="u", kind="impression",
                                         room_id=None, now_ms=1_700_000_000_000)
    assert out["recorded"] is False
    assert "already billed this hour" in out["reason"]
    assert not any("UPDATE ad_campaigns" in sql for sql, _ in pool.sql)


@pytest.mark.asyncio
async def test_a_click_on_an_exhausted_campaign_is_refused_and_marked():
    pool = _Pool(campaign=_campaign(spent_paise=99_990), insert_row={"id": 1}, update_row=None)
    out = await ads_service.record_event(pool, campaign_id="c1", viewer_sub="u", kind="click")
    assert out["recorded"] is False
    assert "budget" in out["reason"]
    assert any("DELETE FROM ad_events" in sql for sql, _ in pool.sql), "the unbilled event is rolled back"
    assert any("status = 'exhausted'" in sql for sql, _ in pool.sql)


@pytest.mark.asyncio
async def test_an_inactive_campaign_bills_nothing():
    pool = _Pool(campaign=_campaign(status="paused"))
    out = await ads_service.record_event(pool, campaign_id="c1", viewer_sub="u", kind="impression")
    assert out == {"recorded": False, "reason": "campaign is paused"}


@pytest.mark.asyncio
async def test_a_served_card_is_none_when_ads_are_off(monkeypatch):
    monkeypatch.delenv("ADS_ENABLED", raising=False)
    assert await ads_service.served_card(_Pool(), room={}, viewer_sub="u") is None


@pytest.mark.asyncio
async def test_a_paid_room_is_never_served_an_ad(monkeypatch):
    monkeypatch.setenv("ADS_ENABLED", "on")

    async def card(pool, **kwargs):
        return {"id": "ad"}

    pool = _Pool(campaign=_campaign())
    assert await ads_service.served_card(pool, room={"purchase_id": "p1"}, viewer_sub="u") is None
