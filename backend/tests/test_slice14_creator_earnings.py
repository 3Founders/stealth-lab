"""Offline tests for Slice 14: compositional multi-actor settlement, double-entry ledger,
India 194-O/194-J tax engine, and pluggable payout providers."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import random
from datetime import datetime, timezone

import pytest

from app.services import ledger, tax_engine, way_pricing
from app.services.payout_providers import (
    CashfreePayoutsProvider,
    ProviderError,
    RazorpayXProvider,
    get_provider,
    min_threshold_paise,
    name_match_score,
)


def test_compositional_settlement_exact_paisa_conservation_10000_cases() -> None:
    rng = random.Random(14_2026)
    for _ in range(10_000):
        gross = rng.choice([0, 100, 1000, 2900, 4900, 9900, 49900, rng.randint(1, 500_000)])
        split = way_pricing.compositional_settlement_split(
            gross,
            model_platform_paise=rng.randint(0, max(1, gross // 2)),
            model_creator_gross_paise=rng.randint(0, max(1, gross // 2)),
            tool_platform_paise=rng.randint(0, max(1, gross // 4)),
            tool_creator_gross_paise=rng.randint(0, max(1, gross // 2)),
            harness_agent_gross_paise=rng.randint(0, max(1, gross // 3)),
            sandbox_paise=rng.randint(0, max(1, gross // 5)),
            subway_wholesale_paise=rng.randint(0, max(1, gross // 4)),
            subway_pool_mode=rng.choice([True, False]),
            subway_pool_weight_bps=rng.randint(0, 10_000),
            reviewer_paise=rng.randint(0, max(1, gross // 5)),
            verifier_request_paise=rng.randint(0, max(1, gross // 10)),
            upstream_bps=rng.choice([0, 250, 500, 1000]),
            creator_referred=rng.choice([True, False]),
        )
        keys = (
            "fee", "creator", "subway", "verifier", "upstream", "referral_bonus",
            "model_platform", "model_creator", "tool_platform", "tool_creator",
            "harness_agent", "sandbox", "reviewer", "platform",
        )
        for k in keys:
            assert split[k] >= 0, f"negative bucket {k}: {split}"
        assert sum(split[k] for k in keys) == split["gross"]


def test_referral_bonus_respects_platform_floor() -> None:
    split = way_pricing.compositional_settlement_split(
        10_000,
        model_platform_paise=1_000,
        creator_referred=True,
        min_platform_floor_bps=1500,
    )
    net = split["gross"] - split["fee"]
    assert split["referral_bonus"] > 0
    assert split["platform"] >= (net * 1500) // 10_000


def test_hamilton_allocator_exact_and_deterministic() -> None:
    # 100 paise split equally across 3 owners -> 34, 33, 33 (tie-broken by owner_id)
    out = way_pricing.hamilton_allocate(100, [("c", 1), ("a", 1), ("b", 1)])
    assert sum(out.values()) == 100
    assert out == {"a": 34, "b": 33, "c": 33}

    # Duplicate owner entries merge cleanly
    merged = way_pricing.hamilton_allocate(100, [("a", 2), ("a", 1), ("b", 1)])
    assert merged == {"a": 75, "b": 25}
    assert way_pricing.hamilton_allocate(0, [("a", 5)]) == {}


def test_double_entry_ledger_balance_and_rejection() -> None:
    entries = ledger.build_settlement_entries(
        gross_paise=10_000,
        fee_paise=1_762,
        platform_paise=3_238,
        cogs_paise=2_000,
        actor_credits=[("creator-1", 2_000), ("model-host-1", 600), ("tool-owner-1", 400)],
    )
    assert ledger.verify_balanced(entries) == 10_000

    with pytest.raises(ledger.LedgerError):
        ledger.verify_balanced([ledger.debit("a", 100), ledger.credit("b", 99)])
    with pytest.raises(ledger.LedgerError):
        ledger.debit("a", 0)


def test_india_194o_and_194j_tax_boundaries() -> None:
    assert tax_engine.fy_label_for(datetime(2026, 4, 1, tzinfo=timezone.utc)) == "FY2026-27"
    assert tax_engine.fy_label_for(datetime(2026, 3, 31, tzinfo=timezone.utc)) == "FY2025-26"

    # Resident individual with verified PAN under Rs 5L FY threshold -> 0% TDS
    q1 = tax_engine.compute_tds_paise(100_000, regime="194o", entity_type="individual_huf",
                                      pan_verified=True, fy_gross_so_far_paise=40_000_000)
    assert q1.tds_paise == 0
    assert q1.exempt_remaining_paise == 9_900_000

    # Crossing Rs 5L threshold: only the excess Rs 10,000 (1,000,000 paise) is taxed at 0.1% = 1,000 paise (Rs 10)
    q2 = tax_engine.compute_tds_paise(2_000_000, regime="194o", entity_type="individual_huf",
                                      pan_verified=True, fy_gross_so_far_paise=49_000_000)
    assert q2.taxable_paise == 1_000_000
    assert q2.tds_paise == 1_000
    assert q2.effective_bps == 10

    # Missing PAN -> 5% (Section 206AA) from Rs 1
    q3 = tax_engine.compute_tds_paise(100_000, regime="194o", entity_type="individual_huf", pan_verified=False)
    assert q3.tds_paise == 5_000
    assert q3.effective_bps == 500

    # Company / LLP with verified PAN -> 0.1% from Rs 1
    q4 = tax_engine.compute_tds_paise(1_000_000, regime="194o", entity_type="company_llp_firm", pan_verified=True)
    assert q4.tds_paise == 1_000

    # 194-J technical (2%) above Rs 30k
    q5 = tax_engine.compute_tds_paise(4_000_000, regime="194j_tech", entity_type="individual_huf", pan_verified=True)
    assert q5.tds_paise == 80_000


def test_payout_providers_thresholds_and_webhooks(monkeypatch: pytest.MonkeyPatch) -> None:
    assert min_threshold_paise("kel_credits") == 1_000
    assert min_threshold_paise("upi") == 20_000
    assert min_threshold_paise("imps") == 50_000
    assert min_threshold_paise("local_bank") == 220_000

    assert name_match_score("Anuj Bhadbhade", "ANUJ S BHADBHADE") >= 66
    assert name_match_score("Anuj Bhadbhade", "Anuj Bhadbhade") == 100
    assert name_match_score("Anuj Bhadbhade", "Completely Different") == 0

    assert isinstance(get_provider("razorpayx"), RazorpayXProvider)
    assert isinstance(get_provider("cashfree"), CashfreePayoutsProvider)

    # RazorpayX HMAC webhook verification
    monkeypatch.setenv("RAZORPAYX_WEBHOOK_SECRET", "rzp_test_sec")
    payload = json.dumps({"payload": {"payout": {"entity": {"id": "pout_1", "reference_id": "pid_1", "status": "processed"}}}}).encode()
    sig = hmac.new(b"rzp_test_sec", payload, hashlib.sha256).hexdigest()
    ev = get_provider("razorpayx").verify_webhook(raw_body=payload, headers={"x-razorpay-signature": sig})
    assert ev.status == "processed"
    assert ev.provider_payout_id == "pout_1"
    with pytest.raises(ProviderError):
        get_provider("razorpayx").verify_webhook(raw_body=payload, headers={"x-razorpay-signature": "bad"})

    # Cashfree HMAC webhook verification
    monkeypatch.setenv("CASHFREE_PAYOUTS_WEBHOOK_SECRET", "cf_test_sec")
    ts = "1733900000"
    cf_body = json.dumps({"type": "TRANSFER_SUCCESS", "data": {"cf_transfer_id": "cf_1", "transfer_id": "pid_2", "status": "SUCCESS"}}).encode()
    cf_sig = base64.b64encode(hmac.new(b"cf_test_sec", ts.encode() + cf_body, hashlib.sha256).digest()).decode()
    cf_ev = get_provider("cashfree").verify_webhook(raw_body=cf_body, headers={"x-webhook-timestamp": ts, "x-webhook-signature": cf_sig})
    assert cf_ev.status == "processed"
    assert cf_ev.provider_payout_id == "cf_1"
