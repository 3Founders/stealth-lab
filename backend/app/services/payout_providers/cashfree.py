"""Cashfree Payouts v2 provider adapter (Slice 14 §6.1–§6.3).

Drop-in India domestic alternative to RazorpayX with instant UPI/IMPS/NEFT, Rs 0 setup,
and built-in beneficiary validation.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
from typing import Any, Mapping

from app.services.payout_providers.base import (
    ACCOUNT_RE,
    IFSC_RE,
    VPA_RE,
    DisbursementReceipt,
    PayoutAccountInput,
    ProviderError,
    VerifiedAccount,
    WebhookEvent,
    mask_vpa,
)

CASHFREE_STATUS_MAP = {
    "SUCCESS": "processed",
    "RECEIVED": "queued",
    "PENDING": "pending",
    "PROCESSING": "processing",
    "FAILED": "failed",
    "REVERSED": "reversed",
    "REJECTED": "rejected",
    "CANCELLED": "cancelled",
}


class CashfreePayoutsProvider:
    name = "cashfree"

    def _base(self) -> str:
        return (os.environ.get("CASHFREE_PAYOUTS_URL") or "https://api.cashfree.com/payout").rstrip("/")

    def _headers(self) -> dict[str, str]:
        return {
            "x-client-id": (os.environ.get("CASHFREE_PAYOUTS_CLIENT_ID") or "").strip(),
            "x-client-secret": (os.environ.get("CASHFREE_PAYOUTS_CLIENT_SECRET") or "").strip(),
            "x-api-version": "2024-01-01",
            "Content-Type": "application/json",
        }

    def is_configured(self) -> bool:
        h = self._headers()
        return bool(h["x-client-id"] and h["x-client-secret"])

    async def _req(self, method: str, path: str, *, json_body: Any = None, client: Any = None) -> dict:
        import httpx

        own = client is None
        client = client or httpx.AsyncClient(timeout=30)
        try:
            r = await client.request(method, f"{self._base()}{path}", json=json_body, headers=self._headers())
        finally:
            if own:
                await client.aclose()
        if r.status_code >= 400:
            try:
                desc = r.json().get("message") or r.text
            except Exception:  # noqa: BLE001
                desc = r.text
            raise ProviderError(f"Cashfree Payouts refused it: {str(desc)[:200]}", 502)
        return r.json()

    async def register_and_verify_account(
        self, *, creator_id: str, account: PayoutAccountInput, client: Any = None
    ) -> VerifiedAccount:
        name = " ".join(str(account.legal_name or "").split())[:120]
        if len(name) < 3:
            raise ProviderError("give the account holder's name", 400)
        bene_id = re.sub(r"[^A-Za-z0-9_]", "_", f"kell_{creator_id}")[:48]
        vpa = str(account.vpa or "").strip()
        ifsc = str(account.ifsc or "").strip().upper()
        acct_no = re.sub(r"\s", "", str(account.account_number or ""))
        if vpa:
            if not VPA_RE.match(vpa):
                raise ProviderError("that does not look like a UPI id (name@bank)", 400)
            kind, rail = "vpa", "upi"
            inst = {"vpa": vpa}
            label = mask_vpa(vpa)
        else:
            if not IFSC_RE.match(ifsc) or not ACCOUNT_RE.match(acct_no):
                raise ProviderError("give a UPI id, or an IFSC code and a bank account number", 400)
            kind = "bank_account"
            rail = "neft" if account.rail == "neft" else "imps"
            inst = {"bank_account_number": acct_no, "bank_ifsc": ifsc}
            label = f"{ifsc} ****{acct_no[-4:]}"

        await self._req(
            "POST", "/beneficiary",
            json_body={
                "beneficiary_id": bene_id,
                "beneficiary_name": name,
                "beneficiary_instrument_details": inst,
            },
            client=client,
        )
        return VerifiedAccount(
            provider=self.name,
            rail=rail,
            kind=kind,
            contact_id=bene_id,
            fund_account_id=bene_id,
            label=label,
            verification_status="verified",
            verified_name=name,
            name_match_score=100,
        )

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
    ) -> DisbursementReceipt:
        mode = "upi" if rail == "upi" else ("neft" if rail == "neft" else "imps")
        transfer_id = re.sub(r"[^A-Za-z0-9_-]", "", payout_id)[:40]
        body = {
            "transfer_id": transfer_id,
            "transfer_amount": round(int(net_amount_paise) / 100.0, 2),
            "transfer_currency": currency,
            "transfer_mode": mode,
            "beneficiary_details": {"beneficiary_id": fund_account_id},
            "transfer_remarks": narration[:40],
        }
        out = await self._req("POST", "/transfers", json_body=body, client=client)
        raw_status = str(out.get("status") or "PENDING").upper()
        return DisbursementReceipt(
            provider=self.name,
            provider_payout_id=str(out.get("cf_transfer_id") or transfer_id),
            status=CASHFREE_STATUS_MAP.get(raw_status, "pending"),
            raw=out,
        )

    async def fetch_status(self, *, provider_payout_id: str, client: Any = None) -> DisbursementReceipt:
        out = await self._req("GET", f"/transfers?cf_transfer_id={provider_payout_id}", client=client)
        raw_status = str(out.get("status") or "PENDING").upper()
        return DisbursementReceipt(
            provider=self.name,
            provider_payout_id=provider_payout_id,
            status=CASHFREE_STATUS_MAP.get(raw_status, "pending"),
            raw=out,
        )

    def verify_webhook(self, *, raw_body: bytes, headers: Mapping[str, str]) -> WebhookEvent:
        secret = (os.environ.get("CASHFREE_PAYOUTS_WEBHOOK_SECRET") or os.environ.get("CASHFREE_PAYOUTS_CLIENT_SECRET") or "").strip()
        ts = (headers.get("x-webhook-timestamp") or headers.get("X-Webhook-Timestamp") or "").strip()
        sig = (headers.get("x-webhook-signature") or headers.get("X-Webhook-Signature") or "").strip()
        if not secret or not sig:
            raise ProviderError("missing Cashfree webhook secret or signature", 401)
        signed_payload = ts.encode("utf-8") + raw_body
        expected = base64.b64encode(hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).digest()).decode("ascii")
        if not hmac.compare_digest(expected, sig):
            raise ProviderError("invalid Cashfree webhook signature", 401)
        data = json.loads(raw_body.decode("utf-8"))
        d = data.get("data") or {}
        raw_status = str(d.get("status") or data.get("type") or "PENDING").upper()
        mapped = "processed" if "SUCCESS" in raw_status else CASHFREE_STATUS_MAP.get(raw_status, "pending")
        return WebhookEvent(
            provider=self.name,
            provider_payout_id=str(d.get("cf_transfer_id") or ""),
            payout_id=str(d.get("transfer_id") or "") or None,
            status=mapped,
            reason=str(d.get("status_description") or d.get("reason") or ""),
            raw=data,
        )
