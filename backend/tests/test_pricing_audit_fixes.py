"""Offline unit tests verifying P0 pricing & billing audit fixes."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
import pytest

from app.services import fx, procedure_billing
from app.services.payout_providers.global_rails import DotsProvider
from app.api import chat_completions


def test_fx_canonical_rates():
    assert fx.inr_per_usd({}) == 90.0
    assert fx.inr_per_usd({"KELL_INR_PER_USD": "85"}) == 85.0
    assert fx.inr_per_usd({"KELL_USD_TO_INR": "88"}) == 88.0
    assert fx.usd_to_paise(1.0, {"KELL_INR_PER_USD": "90"}) == 9000
    assert fx.usd_to_inr(2.0, {"KELL_INR_PER_USD": "90"}) == 180.0
    # 900,000 paise = ₹9,000 = $100 = 10,000 USD cents at ₹90/USD
    assert fx.paise_to_usd_cents(900_000, {"KELL_INR_PER_USD": "90"}) == 10_000
    assert fx.paise_to_usd_cents(0) == 0


def test_procedure_billing_uses_canonical_fx(monkeypatch):
    monkeypatch.setenv("KELL_INR_PER_USD", "90")
    assert procedure_billing._usd_to_paise(1.0) == 9000


def test_chat_completions_emits_htn_metered_cost_inr(monkeypatch):
    monkeypatch.setenv("KELL_INR_PER_USD", "90")
    outcome = SimpleNamespace(
        unit="deepseek-flash",
        connection_id="conn-1",
        fell_back=[],
        usage={"cost_usd": 0.05},
    )
    h = chat_completions._headers(outcome, stream=False)
    assert h["x-stealthlab-cost-usd"] == "0.050000"
    assert h["x-htn-metered-cost-inr"] == "4.500000"


def test_dots_provider_converts_paise_to_usd_cents(monkeypatch):
    monkeypatch.setenv("KELL_PAYOUT_ENTITY_REGION", "US")
    monkeypatch.setenv("DOTS_CLIENT_ID", "cid")
    monkeypatch.setenv("DOTS_API_KEY", "secret")
    monkeypatch.setenv("KELL_INR_PER_USD", "90")

    captured = {}

    class FakeResp:
        status_code = 200
        text = '{"id": "dots_pay_1"}'

        def json(self):
            return {"id": "dots_pay_1"}

    class FakeClient:
        async def post(self, url, *, auth=None, json=None):
            captured["url"] = url
            captured["json"] = json
            return FakeResp()

    provider = DotsProvider()
    receipt = asyncio.run(
        provider.disburse(
            payout_id="p-1",
            fund_account_id="dots_user_1",
            rail="ach",
            net_amount_paise=900_000,  # ₹9,000 -> should be 10,000 USD cents ($100), NOT 900,000!
            client=FakeClient(),
        )
    )
    assert receipt.provider_payout_id == "dots_pay_1"
    assert captured["json"]["amount"] == 10_000
