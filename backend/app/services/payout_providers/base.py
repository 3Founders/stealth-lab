"""Base protocol and types for pluggable creator payout providers (Slice 14 §6.1)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Protocol

IFSC_RE = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
ACCOUNT_RE = re.compile(r"^[0-9]{9,18}$")
VPA_RE = re.compile(r"^[A-Za-z0-9.\-_]{2,256}@[A-Za-z]{2,64}$")

RAIL_THRESHOLDS_PAISE: dict[str, int] = {
    "kel_credits": 1_000,    # Rs 10
    "upi": 20_000,           # Rs 200
    "imps": 50_000,          # Rs 500
    "neft": 50_000,          # Rs 500
    "ach": 220_000,          # ~$25
    "sepa": 220_000,         # ~$25
    "local_bank": 220_000,   # ~$25
    "paypal": 220_000,       # ~$25
    "usdc": 220_000,         # ~$25
}


class ProviderError(Exception):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


def min_threshold_paise(rail: str) -> int:
    return RAIL_THRESHOLDS_PAISE.get(str(rail or "upi").strip().lower(), 50_000)


def mask_vpa(vpa: str) -> str:
    name, _, bank = vpa.partition("@")
    return f"{name[:1]}***@{bank}"


def name_match_score(declared: str, verified: str) -> int:
    """Token-overlap similarity score (0..100) for penny-drop / VPA beneficiary verification."""
    a = {t for t in re.findall(r"[a-z0-9]+", str(declared or "").lower()) if len(t) > 1}
    b = {t for t in re.findall(r"[a-z0-9]+", str(verified or "").lower()) if len(t) > 1}
    if not a or not b:
        return 100 if (not verified.strip()) else 0
    inter = len(a & b)
    union = len(a | b)
    return int(round(100 * inter / max(1, union)))


@dataclass(frozen=True)
class PayoutAccountInput:
    legal_name: str
    rail: str = "upi"  # upi | imps | neft | local_bank | ach | sepa | paypal | usdc
    vpa: str = ""
    ifsc: str = ""
    account_number: str = ""
    country_iso2: str = "IN"
    currency: str = "INR"
    auto_payout_cadence: str = "weekly"


@dataclass(frozen=True)
class VerifiedAccount:
    provider: str
    rail: str
    kind: str  # "vpa" | "bank_account"
    contact_id: str
    fund_account_id: str
    label: str
    verification_status: str  # "verified" | "pending" | "unverified" | "failed"
    verified_name: str = ""
    name_match_score: int = 100


@dataclass(frozen=True)
class DisbursementReceipt:
    provider: str
    provider_payout_id: str
    status: str  # created | queued | pending | processing | processed | failed | reversed | cancelled | rejected
    raw: Mapping[str, Any]


@dataclass(frozen=True)
class WebhookEvent:
    provider: str
    provider_payout_id: str
    payout_id: Optional[str]
    status: str
    reason: str = ""
    raw: Mapping[str, Any] = None  # type: ignore[assignment]


class PayoutProvider(Protocol):
    name: str

    def is_configured(self) -> bool: ...

    async def register_and_verify_account(
        self, *, creator_id: str, account: PayoutAccountInput, client: Any = None
    ) -> VerifiedAccount: ...

    async def disburse(
        self,
        *,
        payout_id: str,
        fund_account_id: str,
        rail: str,
        net_amount_paise: int,
        currency: str = "INR",
        narration: str = "kell creator payout",
        client: Any = None,
    ) -> DisbursementReceipt: ...

    async def fetch_status(self, *, provider_payout_id: str, client: Any = None) -> DisbursementReceipt: ...

    def verify_webhook(self, *, raw_body: bytes, headers: Mapping[str, str]) -> WebhookEvent: ...
