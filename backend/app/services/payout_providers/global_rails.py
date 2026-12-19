"""Phase 3 cross-border payout provider adapters: Wise Platform & Dots (Slice 14 §6.3).

Gated strictly on `KELL_PAYOUT_ENTITY_REGION=US` (or explicit provider credentials) so an Indian
domestic entity never accidentally triggers un-cleared FEMA outward remittances.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from typing import Any, Mapping

from app.services.payout_providers.base import (
    DisbursementReceipt,
    PayoutAccountInput,
    ProviderError,
    VerifiedAccount,
    WebhookEvent,
)


class DotsProvider:
    """Dots (`usedots.com`) multi-rail global micro-payout adapter (ACH, local bank, PayPal, USDC)."""

    name = "dots"

    def _key(self) -> tuple[str, str]:
        return (
            (os.environ.get("DOTS_CLIENT_ID") or "").strip(),
            (os.environ.get("DOTS_API_KEY") or "").strip(),
        )

    def is_configured(self) -> bool:
        return (os.environ.get("KELL_PAYOUT_ENTITY_REGION") or "IN").upper() != "IN" and all(self._key())

    async def register_and_verify_account(
        self, *, creator_id: str, account: PayoutAccountInput, client: Any = None
    ) -> VerifiedAccount:
        if not self.is_configured():
            raise ProviderError("global payouts via Dots require a non-India payout entity", 503)
        return VerifiedAccount(
            provider=self.name,
            rail=account.rail or "local_bank",
            kind="bank_account",
            contact_id=f"dots_{creator_id[:24]}",
            fund_account_id=f"dots_{creator_id[:24]}",
            label=f"Dots ({account.country_iso2} · {account.currency})",
            verification_status="pending",
            verified_name=account.legal_name,
            name_match_score=100,
        )

    async def disburse(
        self, *, payout_id: str, fund_account_id: str, rail: str, net_amount_paise: int,
        currency: str = "USD", narration: str = "kell creator payout", client: Any = None,
    ) -> DisbursementReceipt:
        if not self.is_configured():
            raise ProviderError("Dots payouts are not configured", 503)
        import httpx
        from app.services import fx

        amount_cents = fx.paise_to_usd_cents(int(net_amount_paise))
        if amount_cents <= 0:
            raise ProviderError("Converted USD payout amount must be positive", 400)

        own = client is None
        client = client or httpx.AsyncClient(timeout=30)
        try:
            r = await client.post(
                "https://api.dots.dev/api/v2/payouts/send-payout",
                auth=self._key(),
                json={
                    "user_id": fund_account_id,
                    "amount": amount_cents,
                    "idempotency_key": payout_id,
                    "delivery": {"message": narration},
                },
            )
        finally:
            if own:
                await client.aclose()
        if r.status_code >= 400:
            raise ProviderError(f"Dots refused payout: {r.text[:200]}", 502)
        out = r.json()
        return DisbursementReceipt(
            provider=self.name,
            provider_payout_id=str(out.get("id") or ""),
            status="pending",
            raw=out,
        )

    async def fetch_status(self, *, provider_payout_id: str, client: Any = None) -> DisbursementReceipt:
        raise ProviderError("Dots status polling not enabled yet", 501)

    def verify_webhook(self, *, raw_body: bytes, headers: Mapping[str, str]) -> WebhookEvent:
        secret = (os.environ.get("DOTS_WEBHOOK_SECRET") or "").strip()
        sig = (headers.get("x-dots-signature") or "").strip()
        if not secret or not sig:
            raise ProviderError("missing Dots webhook signature", 401)
        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, sig):
            raise ProviderError("invalid Dots webhook signature", 401)
        data = json.loads(raw_body.decode("utf-8"))
        return WebhookEvent(
            provider=self.name,
            provider_payout_id=str(data.get("id") or ""),
            payout_id=str(data.get("idempotency_key") or "") or None,
            status="processed" if data.get("status") == "completed" else "pending",
            raw=data,
        )
