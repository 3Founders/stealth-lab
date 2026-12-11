"""Registry of pluggable creator payout providers (Slice 14 §6.1)."""
from __future__ import annotations

import os
from typing import Optional

from app.services.payout_providers.base import (
    DisbursementReceipt,
    PayoutAccountInput,
    PayoutProvider,
    ProviderError,
    VerifiedAccount,
    WebhookEvent,
    min_threshold_paise,
    name_match_score,
)
from app.services.payout_providers.cashfree import CashfreePayoutsProvider
from app.services.payout_providers.global_rails import DotsProvider
from app.services.payout_providers.razorpayx import RazorpayXProvider

_PROVIDERS: dict[str, PayoutProvider] = {
    "razorpayx": RazorpayXProvider(),
    "cashfree": CashfreePayoutsProvider(),
    "dots": DotsProvider(),
}


def get_provider(name: Optional[str] = None) -> PayoutProvider:
    chosen = (name or os.environ.get("CREATOR_PAYOUT_PROVIDER") or "razorpayx").strip().lower()
    prov = _PROVIDERS.get(chosen)
    if prov is None:
        raise ProviderError(f"unsupported payout provider {chosen!r}", 400)
    return prov


def any_provider_configured() -> bool:
    return any(p.is_configured() for p in _PROVIDERS.values())


__all__ = [
    "CashfreePayoutsProvider",
    "DisbursementReceipt",
    "DotsProvider",
    "PayoutAccountInput",
    "PayoutProvider",
    "ProviderError",
    "RazorpayXProvider",
    "VerifiedAccount",
    "WebhookEvent",
    "any_provider_configured",
    "get_provider",
    "min_threshold_paise",
    "name_match_score",
]
