"""
Buying credits, on the hosted MCP service (the site calls these; Razorpay calls the webhook):

  GET  /v1/billing/wallet    the person's balance, history and what a rupee buys     (website session)
  GET  /v1/billing/plans     the plans being sold: numbers from billing_plan_rows, which the admin    (no session)
                             dashboard edits (db/167); the page falls back to its built-in copy offline
  POST /v1/billing/orders    {"amount_inr": 500} -> a Razorpay order for Checkout    (website session)
                             {"pack": "credits_1000"} -> additional credits, a fixed pack (people with an active plan)
                             {"plan": "pro"} or {"plan": "pilot", "seats": 1..10, "team_name": "..."} -> a plan order
                             {"plan": "pilot", "seats": 1, "referral_code": ...} -> the individual pilot, sold only with
                             a referral code the server recognises; the code is recorded on the order (never a price)
                             {"plan": "starter"|"pro"|"plus", "autopay": true} -> a Razorpay Subscription (auto-renew,
                             charged every period_days); the first charge is the authorisation payment
  GET  /v1/billing/plan      the buyer's latest plan: plan, seats, team_name, active_until
  GET  /v1/billing/subscription  the buyer's running auto-renew (plan, status, next charge), if any   (website session)
  POST /v1/billing/subscription/cancel  stop future auto-renew charges                                (website session)
  GET  /v1/billing/referral  the buyer's own personal referral code, if any                         (website session)
  GET  /v1/billing/referrals the buyer's own referral record: the code, how many of the 30 paid referrals it has earned
                             on, what is pending and what has been paid into their wallet (db/212)   (website session)
  POST /v1/billing/codes/check  {"code": ...} -> {"valid": true} or a 400 saying why. No session, limited per IP.
  POST /v1/billing/webhook   Razorpay's payment.captured / order.paid                (signature, no session)

The money goes to the person's own wallet account (services/accounts.py: their user id, no hidden organization), whose
policy requires a positive prepaid balance; a Pilot of two or more seats creates a real team organization instead
(services/plans.py). Plan numbers come from billing_plan_rows; the admin dashboard edits them and a change applies to
new orders only. Crediting happens only in the webhook, from a payment Razorpay signed and an order WE recorded; the
browser returning from Checkout credits nothing, so a forged "success" page changes no balance. See services/wallet.py
for the signature rule, the idempotency key and the pricing rule.

Off (503) unless RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET and KELL_WALLETS=on are set; the webhook additionally needs
RAZORPAY_WEBHOOK_SECRET. Test-mode keys work without any other change.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any, Callable, Optional

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.mcp_server.chat_routes import BY_ADDRESS, Window, client_address, cors_headers as _chat_cors, resolve_identity
from app.services import (accounts, free_credits, packs, plans, procedure_billing, referral_rewards, referrals,
                          subscriptions, wallet, wallet_refunds)

log = logging.getLogger(__name__)
RAZORPAY_ORDERS = "https://api.razorpay.com/v1/orders"
# a person starting orders over and over is a card-testing signature; a real buyer needs a handful an hour
ORDERS_PER_ACCOUNT = Window(int(os.environ.get("KELL_ORDERS_PER_HOUR", "10")), 3600.0)
# codes/check has no session: one address may try a few codes a minute and no more, so guessing is slow
CODE_CHECKS_PER_ADDRESS = Window(int(os.environ.get("KELL_CODE_CHECKS_PER_MIN", "10")), 60.0)


def cors_headers(request: Request) -> dict[str, str]:
    h = _chat_cors(request)
    if "Access-Control-Allow-Origin" in h:
        h["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return h


def _json(request: Request, body: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers={**cors_headers(request), "Cache-Control": "no-store"})


def _err(request: Request, status: int, message: str) -> JSONResponse:
    return _json(request, {"error": {"message": message}}, status)


def configured() -> bool:
    return bool(accounts.enabled() and os.environ.get("RAZORPAY_KEY_ID") and os.environ.get("RAZORPAY_KEY_SECRET"))


def parse_amount_inr(value: Any) -> int:
    """Whole rupees within the allowed range -> paise. Raises wallet.WalletError otherwise."""
    try:
        inr = int(value)
    except (TypeError, ValueError):
        raise wallet.WalletError("amount_inr must be a whole number of rupees")
    if not wallet.MIN_TOPUP_INR <= inr <= wallet.MAX_TOPUP_INR:
        raise wallet.WalletError(f"amount_inr must be between {wallet.MIN_TOPUP_INR} and {wallet.MAX_TOPUP_INR}")
    return inr * 100


def payment_from_event(body: dict[str, Any]) -> Optional[dict[str, Any]]:
    """(payment id, order id, amount in paise) from a payment.captured or order.paid event, else None."""
    event = body.get("event")
    if event not in ("payment.captured", "order.paid"):
        return None
    pay = (((body.get("payload") or {}).get("payment") or {}).get("entity")) or {}
    if not pay.get("id") or not pay.get("order_id") or pay.get("currency", "INR") != "INR":
        return None
    try:
        return {"payment_id": str(pay["id"]), "order_id": str(pay["order_id"]), "amount": int(pay["amount"])}
    except (KeyError, TypeError, ValueError):
        return None


async def _create_razorpay_order(amount_paise: int, receipt: str) -> dict[str, Any]:
    from app.providers.adapters import http_client

    auth = (os.environ["RAZORPAY_KEY_ID"], os.environ["RAZORPAY_KEY_SECRET"])
    async with http_client(timeout=30.0) as client:
        r = await client.post(RAZORPAY_ORDERS, auth=auth, json={"amount": amount_paise, "currency": "INR",
                                                                "receipt": receipt[:40]})
    if r.status_code >= 300:
        raise wallet.WalletError("the payment provider refused to create the order")
    return r.json()


def register(server: Any, verifier: Any, pool_getter: Callable[[], Any], is_local: Callable[[Request], bool]) -> None:
    async def person(request: Request):
        """(identity, billing org id, None) or (None, None, an error response)."""
        if not configured():
            return None, None, _err(request, 503, "buying credits is not switched on yet")
        if not BY_ADDRESS.allow(client_address(request)):
            return None, None, _err(request, 429, "too many requests; slow down")
        who, refusal = await resolve_identity(verifier, pool_getter(), request, is_local)
        if refusal is not None:
            return None, None, _err(request, refusal[1], refusal[0])
        if not who.user_id or not await accounts.ensure_account(pool_getter(), user_id=who.user_id):
            return None, None, _err(request, 409, "your account has no wallet yet; try again in a moment")
        return who, who.user_id, None          # a person's wallet account id is their user id (no hidden organization)

    @server.custom_route("/v1/billing/wallet", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def wallet_route(request: Request) -> Response:
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        who, org, bad = await person(request)
        if bad is not None:
            return bad
        out = await wallet.balance(pool_getter(), org)
        out["usd_per_100_inr"] = str(wallet.usd_for_paise(10_000))
        out["min_inr"], out["max_inr"] = wallet.MIN_TOPUP_INR, wallet.MAX_TOPUP_INR
        out["packs"] = packs.listing()
        out["packs_need_plan"] = packs.requires_plan()
        out["freeform_topup"] = packs.freeform_topup_enabled()
        return _json(request, out)

    @server.custom_route("/v1/billing/orders", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def order_route(request: Request) -> Response:
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        who, org, bad = await person(request)
        if bad is not None:
            return bad
        if not ORDERS_PER_ACCOUNT.allow(org):
            return _err(request, 429, "too many payment attempts; try again later or contact us")
        try:
            data = await request.json()
            if isinstance(data, dict) and "plan" in data:
                return await plan_order(request, who, org, data)
            if isinstance(data, dict) and "pack" in data:
                return await pack_order(request, who, org, data)
            if not packs.freeform_topup_enabled():
                return _err(request, 400, "buy a plan, or a credit pack with an active plan; free-form top-ups are switched off")
            paise = parse_amount_inr(data.get("amount_inr") if isinstance(data, dict) else None)
            order = await _create_razorpay_order(paise, f"kell-{org[:8]}")
            await wallet.record_order(pool_getter(), org_id=org, order_id=str(order["id"]), amount_paise=paise,
                                      created_by=who.actor_id)
        except wallet.WalletError as exc:
            return _err(request, exc.status, str(exc))
        except ValueError:
            return _err(request, 400, "the request body must be JSON")
        return _json(request, {"order_id": order["id"], "amount_paise": paise, "currency": "INR",
                               "key_id": os.environ["RAZORPAY_KEY_ID"],
                               "credit_usd": str(wallet.usd_for_paise(paise))}, 201)

    async def pack_order(request: Request, who: Any, account: str, data: dict[str, Any]) -> Response:
        """Additional credits: a fixed pack, priced here from its id; for people with an active plan unless that is switched off."""
        try:
            order = packs.parse_pack_order(data)
            await packs.check_allowed(pool_getter(), account)
            rz = await _create_razorpay_order(order.amount_paise, f"kell-{order.pack}-{account[:8]}")
            await wallet.record_order(pool_getter(), org_id=account, order_id=str(rz["id"]), amount_paise=order.amount_paise,
                                      created_by=who.actor_id, pack=order.pack, pack_usd=order.usd)
        except plans.PlanError as exc:
            return _err(request, exc.status, str(exc))
        except wallet.WalletError as exc:
            return _err(request, exc.status, str(exc))
        return _json(request, {"order_id": rz["id"], "amount_paise": order.amount_paise, "currency": "INR",
                               "key_id": os.environ["RAZORPAY_KEY_ID"], "pack": order.pack,
                               "credit_usd": str(order.usd)}, 201)

    async def plan_order(request: Request, who: Any, account: str, data: dict[str, Any]) -> Response:
        """A plan of the ladder or the Pilot: the amount is worked out here from the plan's tier row, never taken from the
        request. The one-seat Pilot (the individual pilot) is sold only with a referral code the server recognises."""
        pool = pool_getter()
        try:
            tiers = await plans.active_map(pool)
            order = plans.parse_plan_order(data, tiers, await referrals.active_codes(pool))
            if await plans.cap_reached(pool, order.plan, tiers.get(order.plan)):
                raise plans.PlanConflict("this launch has reached its limit; contact us")
            if order.plan == "pilot" and await plans.has_pilot(pool, account):
                raise plans.PlanConflict("this account has already had this plan; contact us to extend it")
            if data.get("autopay") is True:
                sub = await subscriptions.create(pool, buyer_user_id=account, plan=order.plan, seats=order.seats,
                                                 referral_code=order.referral_code)
                return _json(request, {"subscription_id": sub["subscription_id"], "key_id": os.environ["RAZORPAY_KEY_ID"],
                                       "plan": sub["plan"], "seats": sub["seats"], "period_days": sub["period_days"],
                                       "amount_paise": sub["amount_paise"], "autopay": True}, 201)
            rz = await _create_razorpay_order(order.amount_paise, f"kell-{order.plan}-{account[:8]}")
            await wallet.record_order(pool, org_id=account, order_id=str(rz["id"]), amount_paise=order.amount_paise,
                                      created_by=who.actor_id, plan=order.plan, seats=order.seats,
                                      team_name=order.team_name, buyer_user_id=account, period_days=order.period_days,
                                      referral_code=order.referral_code)
        except subscriptions.SubscriptionError as exc:
            return _err(request, exc.status, str(exc))
        except plans.PlanError as exc:
            return _err(request, exc.status, str(exc))
        except wallet.WalletError as exc:
            return _err(request, exc.status, str(exc))
        return _json(request, {"order_id": rz["id"], "amount_paise": order.amount_paise, "currency": "INR",
                               "key_id": os.environ["RAZORPAY_KEY_ID"], "plan": order.plan, "seats": order.seats,
                               "period_days": order.period_days}, 201)

    @server.custom_route("/v1/billing/plans", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def plans_route(request: Request) -> Response:
        """The plan numbers as they are being sold now, from billing_plan_rows. No session: the pricing page cannot be
        behind sign-in, and it falls back to its built-in copy when the billing surface is off."""
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        if not configured():
            return _err(request, 503, "buying credits is not switched on yet")
        pool = pool_getter()
        rows = await plans.active_map(pool)
        out = []
        for r in sorted(rows.values(), key=lambda t: t.plan):
            sold = await plans.redeemed(pool, r.plan) if r.max_redemptions is not None else None
            out.append({"plan": r.plan, "inr": r.price_paise // 100, "days": r.period_days,
                        "included_usd": str(r.included_usd), "max_redemptions": r.max_redemptions, "sold": sold})
        return _json(request, {"plans": out})

    @server.custom_route("/v1/billing/referral", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def referral_route(request: Request) -> Response:
        """The signed-in buyer's own personal code. It unlocks the one-person pilot for whoever they give it to, and
        once that person has PAID it pays the buyer credit in their own wallet (db/212)."""
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        who, account, bad = await person(request)
        if bad is not None:
            return bad
        mine = await referrals.mine(pool_getter(), account)
        return _json(request, mine or {"code": None, "kind": None})

    @server.custom_route("/v1/billing/referrals", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def referrals_route(request: Request) -> Response:
        """The buyer's own referral record: their code, the 30-per-account allowance, what is pending and what has
        been paid into their own wallet. Never anything about the people who used the code -- an opaque row id and a
        date only (docs/referral_legality_2026-11.md, data protection)."""
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        who, account, bad = await person(request)
        if bad is not None:
            return bad
        pool = pool_getter()
        mine = await referrals.mine(pool, account)
        out = await referral_rewards.summary(pool, referrer_user_id=account)
        out["code"] = mine["code"] if mine else None
        return _json(request, out)

    @server.custom_route("/v1/billing/subscription", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def subscription_route(request: Request) -> Response:
        """The buyer's running auto-renew, for /account/billing (plan, status, about when the next charge is)."""
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        who, account, bad = await person(request)
        if bad is not None:
            return bad
        got = await subscriptions.by_buyer(pool_getter(), account)
        return _json(request, got or {"plan": None, "seats": 0, "status": None, "current_end": None,
                                      "amount_paise": 0, "period_days": 0})

    @server.custom_route("/v1/billing/subscription/cancel", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def subscription_cancel_route(request: Request) -> Response:
        """Stop future charges. The plan already paid for keeps running to its end."""
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        who, account, bad = await person(request)
        if bad is not None:
            return bad
        try:
            return _json(request, await subscriptions.cancel(pool_getter(), account))
        except subscriptions.SubscriptionError as exc:
            return _err(request, exc.status, str(exc))

    @server.custom_route("/v1/billing/codes/check", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def codes_check_route(request: Request) -> Response:
        """Apply-time validation: is a referral code active? A refused code tells why, so no code is guessed blindly."""
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        if not configured():
            return _err(request, 503, "buying credits is not switched on yet")
        if not CODE_CHECKS_PER_ADDRESS.allow(client_address(request)):
            return _err(request, 429, "too many checks; wait a minute")
        try:
            data = await request.json()
        except ValueError:
            return _err(request, 400, "the request body must be JSON")
        given = data.get("code") if isinstance(data, dict) else None
        why = referrals.failure_sentence(given, await referrals.active_codes(pool_getter()))
        if why is not None:
            # not a code for the paid one-person plan: it may be a free-credit code, which has its own offer and never shows that plan
            free = await free_credits.describe(pool_getter(), given)
            if free is not None:
                return _json(request, {"valid": True, **free})
            return _err(request, 400, why)
        return _json(request, {"valid": True, "kind": "plan"})

    @server.custom_route("/v1/billing/redeem", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def redeem_route(request: Request) -> Response:
        """Redeem a free-credit code (db/183): no payment, a small credit once per person, a limited number of people."""
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        who, account, bad = await person(request)
        if bad is not None:
            return bad
        if not CODE_CHECKS_PER_ADDRESS.allow(client_address(request)):
            return _err(request, 429, "too many tries; wait a minute")
        try:
            data = await request.json()
        except ValueError:
            return _err(request, 400, "the request body must be JSON")
        try:
            out = await free_credits.redeem(pool_getter(), user_id=account, code=data.get("code") if isinstance(data, dict) else None,
                                            phone=(getattr(who, "claims", None) or {}).get("phone"))
        except free_credits.FreeCodeError as exc:
            return _err(request, exc.status, str(exc))
        out["remaining_usd"] = await free_credits.balance_after(pool_getter(), account)
        return _json(request, out, 200 if out["already"] else 201)

    @server.custom_route("/v1/billing/plan", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def plan_route(request: Request) -> Response:
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=cors_headers(request))
        who, account, bad = await person(request)
        if bad is not None:
            return bad
        got = await plans.current(pool_getter(), account)
        return _json(request, got or {"plan": None, "seats": 0, "team_name": None, "active_until": None})

    @server.custom_route("/v1/billing/webhook", methods=["POST"], include_in_schema=False)
    async def webhook_route(request: Request) -> Response:
        raw = await request.body()
        if not wallet.verify_signature(raw, request.headers.get("x-razorpay-signature"),
                                       os.environ.get("RAZORPAY_WEBHOOK_SECRET")):
            return Response(status_code=400)                       # not from Razorpay: credit nothing
        try:
            body = json.loads(raw)
        except ValueError:
            return Response(status_code=400)
        pool = pool_getter()
        event_id = request.headers.get("x-razorpay-event-id")
        if await wallet.event_seen(pool, event_id):
            return Response(status_code=200)                       # a redelivery of work already done
        event = body.get("event") if isinstance(body, dict) else None
        if not isinstance(body, dict):
            return Response(status_code=200)                       # not an object: nothing to act on
        if isinstance(event, str) and event.startswith("payment_link."):
            # A per-procedure licence is a Razorpay Payment Link (docs/procedure_billing.md §2.2).
            # Only the signed webhook grants it; the browser returning from checkout grants nothing.
            link = (((body.get("payload") or {}).get("payment_link") or {}).get("entity")) or {}
            pay = (((body.get("payload") or {}).get("payment") or {}).get("entity")) or {}
            try:
                if (event == "payment_link.paid" and link.get("id") and pay.get("id")
                        and pay.get("amount") is not None):
                    notes = link.get("notes") if isinstance(link.get("notes"), dict) else {}
                    if notes.get("kind") == "advertiser_wallet" and notes.get("advertiser"):
                        from app.services import ads as ads_service

                        await ads_service.topup_wallet(
                            pool, advertiser_sub=str(notes["advertiser"]),
                            amount_paise=int(pay["amount"]), payment_id=str(pay["id"]))
                    else:
                        await procedure_billing.activate_by_link(
                            pool, payment_link_id=str(link["id"]), payment_id=str(pay["id"]),
                            amount_paise=int(pay["amount"]),
                            purchase_id=(str(link["reference_id"]) if link.get("reference_id") else None))
                elif event in ("payment_link.cancelled", "payment_link.expired") and link.get("id"):
                    await procedure_billing.close_link(
                        pool, payment_link_id=str(link["id"]),
                        status="expired" if event.endswith("expired") else "failed")
                await wallet.mark_event(pool, event_id)
            except Exception:  # noqa: BLE001 - tell Razorpay to retry rather than lose a paid licence
                log.exception("billing webhook: payment-link event %s failed", event)
                return Response(status_code=500)
            return Response(status_code=200)
        if isinstance(event, str) and event.startswith("subscription."):
            try:
                await subscriptions.on_event(pool, event, body)
                await wallet.mark_event(pool, event_id)
            except Exception:  # noqa: BLE001 - tell Razorpay to retry rather than lose a charge
                log.exception("billing webhook: subscription event %s failed", event)
                return Response(status_code=500)
            return Response(status_code=200)
        if isinstance(event, str) and event.startswith("refund."):
            refund = wallet_refunds.refund_from_event(body)
            if refund is None:
                return Response(status_code=200)                   # failed, a speed change, or an auto-refund: no money moved
            try:
                await wallet_refunds.apply_refund(pool, **refund)
                # A refunded Way licence stops running (docs/procedure_billing.md §4); the row stays.
                await procedure_billing.refund_by_payment(pool, payment_id=refund["payment_id"])
                await wallet.mark_event(pool, event_id)
            except Exception:  # noqa: BLE001 - tell Razorpay to retry rather than lose a refund
                log.exception("billing webhook: refund event %s failed", event)
                return Response(status_code=500)
            return Response(status_code=200)
        pay = payment_from_event(body)
        if pay is None:
            return Response(status_code=200)                       # an event we do not act on
        # A Payment Link's order can also arrive as payment.captured. If it belongs to a licence,
        # grant it here; there is no billing_orders row to find, so the wallet path would drop it.
        try:
            if await procedure_billing.activate_by_order(
                    pool, order_id=pay["order_id"], payment_id=pay["payment_id"], amount_paise=pay["amount"]):
                await wallet.mark_event(pool, event_id)
                return Response(status_code=200)
        except Exception:  # noqa: BLE001 - tell Razorpay to retry rather than lose a paid licence
            log.exception("billing webhook: procedure licence payment %s failed", pay["payment_id"])
            return Response(status_code=500)
        order = await wallet.find_order(pool, pay["order_id"])
        if order is None or int(order["amount_paise"]) != pay["amount"]:
            log.warning("billing webhook: payment %s does not match a known order", pay["payment_id"])
            return Response(status_code=200)                       # acknowledged, not credited; reconcile by hand
        try:
            if order.get("plan"):
                await plans.activate(pool, order={**order, "order_id": pay["order_id"]}, payment_id=pay["payment_id"],
                                     amount_paise=pay["amount"])
                # A code on a paid order pays the person who shared it (db/212). The plan is activated first, so the
                # reward follows a real sale; a team order never pays into an organization wallet (the service refuses
                # anything that is not a personal code, see services/referral_rewards.py).
                await referral_rewards.record_paid_order(pool, order={**order, "order_id": pay["order_id"]},
                                                         payment_id=pay["payment_id"])
                await wallet.mark_event(pool, event_id)
                return Response(status_code=200)
            await wallet.credit_payment(pool, org_id=order["organization_id"], payment_ref=pay["payment_id"],
                                        amount_paise=pay["amount"], created_by="razorpay", order_id=pay["order_id"],
                                        usd=order.get("pack_usd"))
            await wallet.mark_event(pool, event_id)
        except Exception:  # noqa: BLE001 - tell Razorpay to retry rather than lose a payment
            log.exception("billing webhook: crediting payment %s failed", pay["payment_id"])
            return Response(status_code=500)
        return Response(status_code=200)
