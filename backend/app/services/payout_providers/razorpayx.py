"""RazorpayX payout provider adapter (Slice 14 §6.1)."""
from __future__ import annotations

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
    name_match_score,
)

RAZORPAY_API = "https://api.razorpay.com/v1"
VALID_STATUSES = ("created", "queued", "pending", "processing", "processed", "reversed", "cancelled", "failed", "rejected")


class RazorpayXProvider:
    name = "razorpayx"

    def _auth(self) -> tuple[str, str]:
        return (
            os.environ.get("RAZORPAYX_KEY_ID") or os.environ.get("RAZORPAY_KEY_ID") or "",
            os.environ.get("RAZORPAYX_KEY_SECRET") or os.environ.get("RAZORPAY_KEY_SECRET") or "",
        )

    def _account_number(self) -> str:
        return (os.environ.get("RAZORPAYX_ACCOUNT_NUMBER") or "").strip()

    def is_configured(self) -> bool:
        return bool(self._account_number()) and all(self._auth())

    async def _req(self, method: str, path: str, *, json_body: Any = None, headers: Any = None, client: Any = None) -> dict:
        import httpx

        own = client is None
        client = client or httpx.AsyncClient(timeout=30)
        try:
            r = await client.request(method, f"{RAZORPAY_API}{path}", json=json_body, headers=headers or {}, auth=self._auth())
        finally:
            if own:
                await client.aclose()
        if r.status_code >= 400:
            try:
                desc = (r.json().get("error") or {}).get("description") or r.text
            except Exception:  # noqa: BLE001
                desc = r.text
            raise ProviderError(f"RazorpayX refused it: {str(desc)[:200]}", 502)
        return r.json()

    async def register_and_verify_account(
        self, *, creator_id: str, account: PayoutAccountInput, client: Any = None
    ) -> VerifiedAccount:
        name = " ".join(str(account.legal_name or "").split())[:120]
        if len(name) < 3:
            raise ProviderError("give the account holder's name", 400)
        vpa = str(account.vpa or "").strip()
        ifsc = str(account.ifsc or "").strip().upper()
        acct_no = re.sub(r"\s", "", str(account.account_number or ""))
        if vpa:
            if not VPA_RE.match(vpa):
                raise ProviderError("that does not look like a UPI id (name@bank)", 400)
            kind, rail = "vpa", "upi"
            fund = {"account_type": "vpa", "vpa": {"address": vpa}}
            label = mask_vpa(vpa)
        else:
            if not IFSC_RE.match(ifsc) or not ACCOUNT_RE.match(acct_no):
                raise ProviderError("give a UPI id, or an IFSC code and a bank account number", 400)
            kind = "bank_account"
            rail = "neft" if account.rail == "neft" else "imps"
            fund = {"account_type": "bank_account", "bank_account": {"name": name, "ifsc": ifsc, "account_number": acct_no}}
            label = f"{ifsc} ****{acct_no[-4:]}"

        contact = await self._req(
            "POST", "/contacts",
            json_body={"name": name, "type": "vendor", "reference_id": str(creator_id)[:40]},
            client=client,
        )
        fa = await self._req(
            "POST", "/fund_accounts",
            json_body={"contact_id": contact["id"], **fund},
            client=client,
        )

        # Optional penny-drop / VPA validation when RAZORPAYX_VERIFY_ACCOUNTS=on
        verif_status = "verified"
        verified_name = name
        score = 100
        if (os.environ.get("RAZORPAYX_VERIFY_ACCOUNTS") or "off").strip().lower() == "on":
            try:
                val = await self._req(
                    "POST", "/fund_accounts/validations",
                    json_body={"account_number": self._account_number(), "fund_account": {"id": fa["id"]},
                               "amount": 100, "currency": "INR"},
                    client=client,
                )
                reg_name = str((val.get("results") or {}).get("registered_name") or "").strip()
                if reg_name:
                    verified_name = reg_name
                    score = name_match_score(name, reg_name)
                    if score < 75:
                        raise ProviderError(
                            f"bank/UPI beneficiary name ({reg_name}) did not match your legal name ({name})", 422
                        )
            except ProviderError:
                raise
            except Exception:  # noqa: BLE001
                verif_status = "pending"

        return VerifiedAccount(
            provider=self.name,
            rail=rail,
            kind=kind,
            contact_id=str(contact["id"]),
            fund_account_id=str(fa["id"]),
            label=label,
            verification_status=verif_status,
            verified_name=verified_name,
            name_match_score=score,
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
        mode = "UPI" if rail == "upi" else ("NEFT" if rail == "neft" else "IMPS")
        body = {
            "account_number": self._account_number(),
            "fund_account_id": fund_account_id,
            "amount": int(net_amount_paise),
            "currency": currency,
            "mode": mode,
            "purpose": "payout",
            "queue_if_low_balance": True,
            "reference_id": payout_id[:40],
            "narration": narration[:30],
        }
        out = await self._req("POST", "/payouts", json_body=body, headers={"X-Payout-Idempotency": payout_id}, client=client)
        status = out.get("status") if out.get("status") in VALID_STATUSES else "pending"
        return DisbursementReceipt(provider=self.name, provider_payout_id=str(out.get("id") or ""), status=status, raw=out)

    async def fetch_status(self, *, provider_payout_id: str, client: Any = None) -> DisbursementReceipt:
        out = await self._req("GET", f"/payouts/{provider_payout_id}", client=client)
        status = out.get("status") if out.get("status") in VALID_STATUSES else "pending"
        return DisbursementReceipt(provider=self.name, provider_payout_id=provider_payout_id, status=status, raw=out)

    def verify_webhook(self, *, raw_body: bytes, headers: Mapping[str, str]) -> WebhookEvent:
        secret = (os.environ.get("RAZORPAYX_WEBHOOK_SECRET") or os.environ.get("RAZORPAY_WEBHOOK_SECRET") or "").strip()
        sig = (headers.get("x-razorpay-signature") or headers.get("X-Razorpay-Signature") or "").strip()
        if not secret or not sig:
            raise ProviderError("missing RazorpayX webhook secret or signature", 401)
        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, sig):
            raise ProviderError("invalid RazorpayX webhook signature", 401)
        data = json.loads(raw_body.decode("utf-8"))
        entity = ((data.get("payload") or {}).get("payout") or {}).get("entity") or {}
        status = entity.get("status") if entity.get("status") in VALID_STATUSES else "pending"
        reason = str((entity.get("status_details") or {}).get("description") or entity.get("failure_reason") or "")
        return WebhookEvent(
            provider=self.name,
            provider_payout_id=str(entity.get("id") or ""),
            payout_id=str(entity.get("reference_id") or "") or None,
            status=status,
            reason=reason,
            raw=data,
        )
