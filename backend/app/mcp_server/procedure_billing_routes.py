"""The purchase endpoint for per-procedure one-run purchases (docs/procedure_billing.md §7.1).

  POST /v1/procedures/{procedure_id}/purchase  {"procedure_row_id": "<version row or submission id>"}
       -> {"checkout_url": "<Razorpay Payment Link>"}   (the Way page redirects there)
       -> 401 no sign-in, 404 no such Way, 400 free/already, 503 buying off, 502 gateway refused

The path id is the `parent_procedure_id` the Way page already has (a procedures row id or the
stable procedure_id); the body is the submission id the page has as `way.id`. Both are resolved
to the exact version row before anything is priced or charged.

The return page is derived from the purchase's submission (`/way/{id}/paid`), never from the
Referer: a purchase made from /route used to return the buyer to /route.
"""
from __future__ import annotations

from typing import Optional, Any, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.mcp_server.chat_routes import BY_ADDRESS, client_address, cors_headers as _cors, resolve_identity
from app.services import procedure_billing


def _cors_headers(request: Request) -> dict[str, str]:
    h = _cors(request)
    if "Access-Control-Allow-Origin" in h:
        h["Access-Control-Allow-Methods"] = "POST, OPTIONS"
    return h


def _json(request: Request, body: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers={**_cors_headers(request), "Cache-Control": "no-store"})


def _err(request: Request, status: int, message: str) -> JSONResponse:
    return _json(request, {"error": {"message": message}}, status)


def register(server: Any, verifier: Any, pool_getter: Callable[[], Any], is_local: Callable[[Request], bool]) -> None:
    async def buyer(request: Request):
        """(who, None) or (None, an error response). A purchase needs a signed-in person."""
        if not BY_ADDRESS.allow(client_address(request)):
            return None, _err(request, 429, "too many payment attempts; try again in a moment")
        who, refusal = await resolve_identity(verifier, pool_getter(), request, is_local)
        if refusal is not None:
            return None, _err(request, refusal[1], refusal[0])
        if who is None or not getattr(who, "actor_id", None):
            return None, _err(request, 401, "sign in to kell to buy this Way")
        return who, None

    async def creator(request: Request):
        """(who, None) or (None, an error response) for a creator's own earnings."""
        who, refusal = await resolve_identity(verifier, pool_getter(), request, is_local)
        if refusal is not None:
            return None, _err(request, refusal[1], refusal[0])
        if who is None or not getattr(who, "actor_id", None):
            return None, _err(request, 401, "sign in to kell to see your earnings")
        return who, None

    @server.custom_route("/v1/admin/margins", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def margins(request: Request) -> Response:
        """Moderators (KELL_MODERATORS): what kell keeps, per Way (?days=30), or per sale of one Way (?way=<row id>)."""
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=_cors_headers(request))
        from app.services import way_margins, way_objections

        who, bad = await creator(request)
        if bad is not None:
            return bad
        pool = pool_getter()
        if not await way_objections.is_moderator(pool, str(who.actor_id)):
            return _err(request, 403, "only kell's moderators can see margins")
        try:
            days = max(1, min(int(request.query_params.get("days") or 30), 365))
        except ValueError:
            days = 30
        way = (request.query_params.get("way") or "").strip()
        if way:
            import uuid as _uuid

            try:
                way = str(_uuid.UUID(way))
            except ValueError:
                return _err(request, 400, "way must be a procedure row id")
            return _json(request, {"days": days, "sales": await way_margins.sales(pool, procedure_row_id=way, days=days)})
        return _json(request, {"days": days, "ways": await way_margins.by_way(pool, days=days),
                               "sandbox_priced": way_margins.sandbox_usd_per_hour() is not None})

    @server.custom_route("/v1/creator/earnings", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def creator_earnings_view(request: Request) -> Response:
        """A creator's ledger: held (in the 7-day hold), payable, in a payout, paid; their payout account; payouts."""
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=_cors_headers(request))
        from app.services import creator_earnings

        who, bad = await creator(request)
        if bad is not None:
            return bad
        return _json(request, await creator_earnings.summary(pool_getter(), str(who.actor_id)))

    @server.custom_route("/v1/creator/payout-account", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def creator_payout_account(request: Request) -> Response:
        """Where a creator is paid: {"name", "vpa"} or {"name", "ifsc", "account_number"}. Verified by RazorpayX;
        kell keeps only RazorpayX's ids and a masked label. 503 until CREATOR_PAYOUTS is on."""
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=_cors_headers(request))
        from app.services import creator_earnings

        if not BY_ADDRESS.allow(client_address(request)):
            return _err(request, 429, "too many attempts; try again in a moment")
        who, bad = await creator(request)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except ValueError:
            return _err(request, 400, "the request body must be JSON")
        if not isinstance(body, dict):
            return _err(request, 400, "the request body must be a JSON object")
        try:
            out = await creator_earnings.set_account(
                pool_getter(), str(who.actor_id), name=str(body.get("name") or ""), vpa=str(body.get("vpa") or ""),
                ifsc=str(body.get("ifsc") or ""), account_number=str(body.get("account_number") or ""))
        except creator_earnings.PayoutError as exc:
            return _err(request, exc.status_code, str(exc))
        return _json(request, out)

    @server.custom_route("/v1/creator/earnings/ledger", methods=["GET", "OPTIONS"], include_in_schema=False)
    async def creator_earnings_ledger(request: Request) -> Response:
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=_cors_headers(request))
        from app.services import creator_earnings

        who, bad = await creator(request)
        if bad is not None:
            return bad
        kind = request.query_params.get("kind")
        try:
            limit = int(request.query_params.get("limit") or 50)
        except ValueError:
            limit = 50
        rows = await creator_earnings.ledger_feed(pool_getter(), str(who.actor_id), kind=kind, limit=limit)
        return _json(request, {"entries": rows})

    @server.custom_route("/v1/creator/tax-profile", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def creator_tax_profile(request: Request) -> Response:
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=_cors_headers(request))
        from app.services import tax_engine

        if not BY_ADDRESS.allow(client_address(request)):
            return _err(request, 429, "too many attempts; try again in a moment")
        who, bad = await creator(request)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except ValueError:
            return _err(request, 400, "the request body must be JSON")
        if not isinstance(body, dict):
            return _err(request, 400, "the request body must be a JSON object")
        try:
            out = await tax_engine.upsert_tax_profile(
                pool_getter(),
                str(who.actor_id),
                country_iso2=str(body.get("country_iso2") or "IN"),
                entity_type=str(body.get("entity_type") or "individual_huf"),
                legal_name=str(body.get("legal_name") or ""),
                pan=str(body.get("pan") or ""),
                gstin=str(body.get("gstin") or ""),
            )
        except ValueError as exc:
            return _err(request, 400, str(exc))
        return _json(request, out)

    @server.custom_route("/v1/creator/withdraw", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def creator_withdraw(request: Request) -> Response:
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=_cors_headers(request))
        from app.services import creator_earnings

        if not BY_ADDRESS.allow(client_address(request)):
            return _err(request, 429, "too many attempts; try again in a moment")
        who, bad = await creator(request)
        if bad is not None:
            return bad
        try:
            out = await creator_earnings.withdraw_now(pool_getter(), str(who.actor_id))
        except creator_earnings.PayoutError as exc:
            return _err(request, exc.status_code, str(exc))
        return _json(request, out)

    @server.custom_route("/v1/creator/convert-credits", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def creator_convert_credits(request: Request) -> Response:
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=_cors_headers(request))
        from app.services import creator_earnings

        if not BY_ADDRESS.allow(client_address(request)):
            return _err(request, 429, "too many attempts; try again in a moment")
        who, bad = await creator(request)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except ValueError:
            return _err(request, 400, "the request body must be JSON")
        if not isinstance(body, dict):
            return _err(request, 400, "the request body must be a JSON object")
        try:
            amount_paise = int(body.get("amount_paise") or 0)
        except (TypeError, ValueError):
            return _err(request, 400, "amount_paise must be an integer")
        try:
            out = await creator_earnings.convert_to_credits(
                pool_getter(),
                str(who.actor_id),
                amount_paise=amount_paise,
                idempotency_key=str(body.get("idempotency_key") or ""),
            )
        except creator_earnings.PayoutError as exc:
            return _err(request, exc.status_code, str(exc))
        return _json(request, out)

    @server.custom_route("/v1/webhooks/payouts/{provider}", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def payout_provider_webhook(request: Request) -> Response:
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=_cors_headers(request))
        from app.services import creator_earnings

        provider_name = str(request.path_params.get("provider") or "").strip().lower()
        raw_body = await request.body()
        try:
            out = await creator_earnings.handle_provider_webhook(
                pool_getter(), provider_name=provider_name, raw_body=raw_body, headers=request.headers
            )
        except creator_earnings.PayoutError as exc:
            return _err(request, exc.status_code, str(exc))
        return _json(request, out)

    @server.custom_route("/v1/procedures/{procedure_id}/purchase", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def purchase(request: Request) -> Response:
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=_cors_headers(request))
        who, bad = await buyer(request)
        if bad is not None:
            return bad
        try:
            body = await request.json()
        except ValueError:
            return _err(request, 400, "the request body must be JSON")
        if not isinstance(body, dict):
            return _err(request, 400, "the request body must be a JSON object")
        ref = body.get("procedure_row_id") or request.path_params.get("procedure_id")
        if not isinstance(ref, str) or not ref.strip():
            return _err(request, 400, "give the procedure version to buy")
        try:
            # No callback from the request: create_purchase sends the buyer to the Way's own paid page
            # (derived from the submission), never to whatever page the browser came from.
            inputs = body.get("inputs") if isinstance(body.get("inputs"), dict) else None
            # A size picked on the Way page before any input exists (ignored when inputs are given).
            tier = body.get("tier") if isinstance(body.get("tier"), int) and not isinstance(body.get("tier"), bool) else None
            runs = body.get("runs", 1)
            if not isinstance(runs, int) or isinstance(runs, bool):
                runs = 1
            buy_more = bool(body.get("buy_more", False))
            result = await procedure_billing.create_purchase(
                pool_getter(), procedure_row_id=ref.strip(),
                buyer_user_id=str(who.actor_id), inputs=inputs, tier=None if inputs else tier,
                runs=runs, buy_more=buy_more)
        except procedure_billing.ProcedureBillingError as exc:
            return _err(request, exc.status_code, str(exc))
        return _json(request, result)

    async def _scope(row: dict, inputs: Optional[dict]) -> dict:
        """{"scope": {...}} when the buyer's task clearly does not fit the Way (a warning before paying), else {}."""
        if not inputs:
            return {}
        from app.execution.run_additions import split_start
        from app.services import way_scope

        try:
            _, text, files = split_start(dict(inputs))
            way = await pool_getter().fetchrow("SELECT name, goal, steps FROM procedures WHERE id = $1::uuid", row["id"])
            got = await way_scope.check(dict(way) if way else row, text,
                                        file_names=[str(f.get("name") or "") for f in files if isinstance(f, dict)])
        except Exception:  # noqa: BLE001 -- a broken check never blocks a price
            return {}
        return {"scope": {"fits": got["fits"], "reason": got["reason"], "suggest": got["suggest"]}}             if got["fits"] == "no" else {}

    @server.custom_route("/v1/procedures/{procedure_id}/quote", methods=["POST", "OPTIONS"], include_in_schema=False)
    async def quote(request: Request) -> Response:
        """Preflight before paying (docs/blinkit/marketplace_pricing_and_quality.md §4 steps 2-3): measure the inputs
        the person means to give, and answer the tier and price they fit. Writes nothing; no sign-in needed to see a
        price, but it is rate limited like a purchase.

          {"procedure_row_id": "...", "inputs": {"0.task": "...", "0.file1": {"name", "b64"}, ...}}
          -> {"price_paise", "tier", "covers", "size", "measure", "tiers": [{covers, price_paise}]}
          -> {"price_paise"} for a Way with one price; 413 {"error"} when the inputs fit no tier
        """
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=_cors_headers(request))
        if not BY_ADDRESS.allow(client_address(request)):
            return _err(request, 429, "too many requests; try again in a moment")
        try:
            body = await request.json()
        except ValueError:
            return _err(request, 400, "the request body must be JSON")
        if not isinstance(body, dict):
            return _err(request, 400, "the request body must be a JSON object")
        ref = body.get("procedure_row_id") or request.path_params.get("procedure_id")
        pool = pool_getter()
        row = await procedure_billing.procedure_row(pool, str(ref or "").strip())
        if row is None:
            return _err(request, 404, "no such Way")
        price = row.get("price_paise")
        if price is None or int(price) <= 0:
            return _json(request, {"price_paise": 0, "free": True})
        inputs = body.get("inputs") if isinstance(body.get("inputs"), dict) else None
        try:
            t = await procedure_billing.tier_price(pool, row["id"], inputs=inputs)
        except procedure_billing.ProcedureBillingError as exc:
            return _err(request, exc.status_code, str(exc))
        except Exception:  # noqa: BLE001 -- an unreadable input is a refusal, not a 500
            return _err(request, 400, "kell could not read those inputs")
        scope = await _scope(row, inputs)
        if t is None:
            from app.services import way_pricing

            return _json(request, {"price_paise": way_pricing.at_least_min(int(price)),
                                   "currency": row.get("price_currency") or "INR", **scope})
        from app.services import way_tiers

        priced = await way_tiers.tiers_of(pool, row["id"]) or {"tiers": [], "measure": t["measure"]}
        return _json(request, {
            "price_paise": t["price_paise"], "currency": row.get("price_currency") or "INR", "tier": t["tier"],
            "covers": t["limit_text"], "size": t["input_size"], "measure": t["measure"],
            "tiers": [{"covers": way_tiers.describe_limit(priced["measure"], x.get("size_max")),
                       "price_paise": int(x["price_paise"]),
                       "desktop_price_paise": int(x.get("desktop_price_paise") or x["price_paise"])}
                      for x in priced["tiers"]], **scope})
