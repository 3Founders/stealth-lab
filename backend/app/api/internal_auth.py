"""Shared-secret checks for kernel -> gateway internal routes.

`HTN_INTERNAL_TOKEN` accepts `current,previous`. A rotation can therefore deploy the new secret to
both services, swap which one is current, and only then retire the old value - without a window in
which one side refuses the other (S09 3B/3C).
"""
from __future__ import annotations

import hmac
import os
from typing import Optional


def internal_tokens() -> list[str]:
    return [part.strip() for part in (os.environ.get("HTN_INTERNAL_TOKEN") or "").split(",") if part.strip()]


def current_internal_token() -> Optional[str]:
    """What this service SENDS: the first (current) key."""
    tokens = internal_tokens()
    return tokens[0] if tokens else None


def token_matches(presented: Optional[str]) -> bool:
    """True when `presented` equals any configured key, compared in constant time."""
    if not presented:
        return False
    return any(hmac.compare_digest(presented, key) for key in internal_tokens())
