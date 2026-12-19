"""Single source of truth for USD <-> INR (paise / cents) FX conversion across Kell.

Previously four modules used four different hardcoded/env rates (90, 86, 84, 83) and two
different env var names (`KELL_INR_PER_USD` vs `KELL_USD_TO_INR`). Every pricing, catalog,
settlement, metered-cost header, and international payout conversion must go through here.
"""
from __future__ import annotations

import os
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Mapping, Optional

DEFAULT_INR_PER_USD = 90.0


def inr_per_usd(env: Optional[Mapping[str, str]] = None) -> float:
    """Return the configured INR per 1 USD rate (`KELL_INR_PER_USD`, fallback `KELL_USD_TO_INR`, default 90.0)."""
    src = os.environ if env is None else env
    raw = (src.get("KELL_INR_PER_USD") or src.get("KELL_USD_TO_INR") or "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return DEFAULT_INR_PER_USD


def inr_per_usd_decimal(env: Optional[Mapping[str, str]] = None) -> Decimal:
    return Decimal(str(inr_per_usd(env)))


def usd_to_paise(usd: Any, env: Optional[Mapping[str, str]] = None) -> int:
    """Convert a USD amount to integer INR paise using the canonical FX rate."""
    try:
        amt = Decimal(str(usd or 0))
    except Exception:
        return 0
    if amt <= 0:
        return 0
    paise = (amt * inr_per_usd_decimal(env) * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return max(0, int(paise))


def usd_to_inr(usd: Any, env: Optional[Mapping[str, str]] = None) -> float:
    """Convert a USD amount to float INR."""
    try:
        amt = float(usd or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, amt * inr_per_usd(env))


def paise_to_usd_cents(paise: int, env: Optional[Mapping[str, str]] = None) -> int:
    """Convert integer INR paise to integer USD cents for international payout rails (e.g. Dots)."""
    if not paise or paise <= 0:
        return 0
    rate = inr_per_usd_decimal(env)
    # paise / 100 = INR; INR / rate = USD; USD * 100 = USD cents -> simply paise / rate
    cents = (Decimal(int(paise)) / rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return max(1, int(cents))
