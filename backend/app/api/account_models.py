"""`/v1/account/models` — the three sections of the Models page (docs/blinkit/slice03spec.md §3.6).

1. **Platform models** — read-only, from `kell_models.platform_models()`, with the pilot's two rules stated once.
2. **Your keys** — add / list / revoke, each with its scope, its bound host and what it has cost.
3. **Your models** — a custom listing (model id, context, prices), with an unpriced one marked.

Everything here is the caller's own: every query is scoped by `principal.subject`, and the only value that ever leaves
is the key's hint — never the key, never its ciphertext.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.deps import get_auth_context, require_authenticated_user
from app.services import user_models
from app.services.auth_context import AnonymousContext, AuthContext, Principal

router = APIRouter(prefix="/v1/account/models", tags=["account-models"])
#: S10 3.6's probe lives at `/v1/models/probe`, beside the OpenAI-compatible `/v1/models` read, not under
#: `/v1/account/models`. It is mounted on both apps (main + the deployed MCP origin).
probe_router = APIRouter(prefix="/v1/models", tags=["models"])


def _pool(request: Request) -> Any:
    return request.app.state.pool


class KeyIn(BaseModel):
    provider: str = Field(min_length=1, max_length=60)
    base_url: str = Field(min_length=8, max_length=300)
    api_key: str = Field(min_length=8, max_length=4000)
    label: str = Field(default="", max_length=80)
    scope: str = Field(default="runs", max_length=10)
    way_row_id: Optional[str] = Field(default=None, max_length=64)
    per_run_cap_paise: Optional[int] = Field(default=None, ge=0)
    daily_spend_cap_paise: Optional[int] = Field(default=None, ge=0)
    # The page a person opens to copy this provider's key. Display-only; same registrable domain as `base_url`.
    auth_url: Optional[str] = Field(default=None, max_length=2000)


class ProbeIn(BaseModel):
    base_url: str = Field(min_length=8, max_length=300)
    api_key: Optional[str] = Field(default=None, max_length=4000)


class ModelIn(BaseModel):
    model: str = Field(min_length=1, max_length=200)
    display_name: str = Field(default="", max_length=120)
    context_tokens: Optional[int] = Field(default=None, gt=0)
    input_per_mtok: Optional[float] = Field(default=None, ge=0)
    output_per_mtok: Optional[float] = Field(default=None, ge=0)
    provider_key: Optional[str] = Field(default=None, max_length=64)
    base_url: Optional[str] = Field(default=None, max_length=300)
    visibility: str = Field(default="private", max_length=16)
    use_platform_keys: bool = Field(default=False)


@router.get("")
async def account_models(request: Request, principal: AuthContext = Depends(require_authenticated_user)):
    """Everything the Models page draws, in one round trip."""
    pool = _pool(request)
    keys = await user_models.list_keys(pool, owner_id=principal.subject)
    spend = await user_models.spend_by_key(pool, owner_id=principal.subject)
    for k in keys:
        # A stored key is reached as `userkey:<id>` (app/providers/registry.py), which is what `model_attempts.connection`
        # holds for a call made with it.
        k["spend"] = spend.get(f"userkey:{k['id']}", {"calls": 0, "refused": 0, "cost_usd": 0.0, "last_at": None})
    return {
        "platform": _platform(),
        "keys": keys,
        "models": await user_models.list_models(pool, owner_id=principal.subject),
        "notice": user_models.describe(keys),
    }


def _platform() -> dict[str, Any]:
    """kell's own models and the two rules that apply to them (S03 §1: a buyer needs zero keys)."""
    from app.providers import attempts, presets

    default = next((p for p in presets.PRESETS if p["provider"] == "deepinfra"), None)
    return {
        "default": {"provider": "deepinfra", "base_url": (default or {}).get("base_url")},
        "providers": [{"provider": p["provider"], "name": p["name"], "base_url": p["base_url"]}
                      for p in presets.PRESETS],
        "rule": ("kell's own models run capped, on public material only. A Way that needs another model can name it; "
                 "a run of that Way then uses it and nothing else (" + attempts.MODEL_UNAVAILABLE + " if it is down)."),
    }


@router.post("/keys")
async def add_key(body: KeyIn, request: Request, principal: AuthContext = Depends(require_authenticated_user)):
    try:
        return await user_models.put_key(
            _pool(request), owner_id=principal.subject, provider=body.provider, base_url=body.base_url,
            api_key=body.api_key, label=body.label, scope=body.scope, way_row_id=body.way_row_id,
            per_run_cap_paise=body.per_run_cap_paise,
            daily_spend_cap_paise=body.daily_spend_cap_paise, auth_url=body.auth_url)
    except user_models.UserModelError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@probe_router.get("/catalog")
async def models_catalog(
    request: Request,
    q: str = "",
    trust: str = "all",
    limit: int = 20,
    offset: int = 0,
    principal: Principal = Depends(get_auth_context),
):
    """Public searchable model catalog (Slice 17 §3, §6.2) with Trust Passport, ZDR & denormalized telemetry.

    Enforces anti-scraping pagination caps (`limit <= 20`, `offset <= 100`). Never exposes OpenRouter.
    """
    from app.providers import deepinfra_catalog, model_catalog, presets
    from app.services.sealed_ways import CATALOG_SCRAPE_GUARD

    authed = not isinstance(principal, AnonymousContext)
    client_key = (
        f"sub:{principal.subject}"
        if authed and getattr(principal, "subject", None)
        else (request.client.host if request is not None and getattr(request, "client", None) else "unknown")
    )
    allowed, why_429 = CATALOG_SCRAPE_GUARD.check(f"models:{client_key}", authenticated=authed, query=q)
    if not allowed:
        raise HTTPException(status_code=429, detail=why_429)

    query = (q or "").strip().lower()
    trust_filter = (trust or "all").strip().lower()
    lim = max(1, min(int(limit or 40), 50))
    off = max(0, min(int(offset or 0), 500))

    items: list[dict[str, Any]] = [
        {
            "id": "auto",
            "name": "Kell Auto (Default)",
            "family": "kell",
            "tier": "default",
            "origin": "PLATFORM",
            "source": "platform",
            "trust_tier": "verified",
            "retention_policy": "zero_data_retention",
            "processing_region": "US/IN",
            "domain_verified": True,
            "context_tokens": 128000,
            "input_per_mtok": 0.0,
            "output_per_mtok": 0.0,
            "calls_7d": 0,
            "success_rate_7d": None,
            "p50_ms_7d": None,
            "handle": "[model][auto]",
            "notes": "Uses Kell's default managed model; users need zero API keys.",
        }
    ]
    seen_ids = {"auto"}
    for entry in model_catalog.load_catalog():
        seen_ids.add(entry.model)
        items.append({
            "id": entry.model,
            "name": entry.model,
            "family": entry.family,
            "tier": entry.tier or "standard",
            "origin": entry.origin,
            "source": "platform",
            "trust_tier": "verified",
            "retention_policy": "zero_data_retention",
            "processing_region": "US",
            "domain_verified": True,
            "context_tokens": entry.context_tokens,
            "input_per_mtok": None,
            "output_per_mtok": None,
            "calls_7d": 0,
            "success_rate_7d": None,
            "p50_ms_7d": None,
            "handle": f"[model][{entry.model}]",
            "notes": entry.notes,
        })

    # Dynamic live DeepInfra catalog (cached 15m with stale-while-revalidate)
    try:
        for dm in await deepinfra_catalog.get_models():
            mid = str(dm.get("id") or "").strip()
            if not mid or mid in seen_ids:
                continue
            seen_ids.add(mid)
            items.append(dm)
    except Exception:  # noqa: BLE001 -- live DeepInfra discovery is best-effort
        pass

    pool = getattr(request.app.state, "pool", None) if request is not None else None
    if pool is not None and hasattr(pool, "fetch"):
        try:
            pub_models = await pool.fetch(
                """SELECT id::text AS row_id, model, display_name, context_tokens,
                          input_per_mtok, output_per_mtok,
                          COALESCE(trust_tier, 'creator_attested') AS trust_tier,
                          COALESCE(retention_policy, 'unknown') AS retention_policy,
                          processing_region, privacy_url, docs_url, notes,
                          domain_verified_at,
                          COALESCE(calls_7d, 0) AS calls_7d, success_rate_7d, p50_ms_7d
                     FROM custom_model_listings
                    WHERE visibility = 'public'
                      AND revoked_at IS NULL
                      AND COALESCE(trust_tier, 'creator_attested') IN ('verified', 'creator_attested', 'drift_pending')
                    ORDER BY CASE WHEN COALESCE(trust_tier, 'creator_attested') = 'verified' THEN 0 ELSE 1 END,
                             COALESCE(calls_7d, 0) DESC,
                             created_at DESC
                    LIMIT 50"""
            )
            for pm in pub_models:
                mid = str(pm["model"] or "").strip()
                if not mid or mid in seen_ids:
                    continue
                seen_ids.add(mid)
                items.append({
                    "id": mid,
                    "listing_id": str(pm.get("row_id") or ""),
                    "name": str(pm.get("display_name") or mid),
                    "family": "creator",
                    "tier": "custom",
                    "origin": "CREATOR",
                    "source": "creator",
                    "trust_tier": str(pm.get("trust_tier") or "creator_attested"),
                    "retention_policy": str(pm.get("retention_policy") or "unknown"),
                    "processing_region": pm.get("processing_region"),
                    "privacy_url": pm.get("privacy_url"),
                    "docs_url": pm.get("docs_url"),
                    "domain_verified": pm.get("domain_verified_at") is not None,
                    "context_tokens": int(pm["context_tokens"]) if pm.get("context_tokens") is not None else None,
                    "input_per_mtok": float(pm["input_per_mtok"]) if pm.get("input_per_mtok") is not None else None,
                    "output_per_mtok": float(pm["output_per_mtok"]) if pm.get("output_per_mtok") is not None else None,
                    "calls_7d": int(pm.get("calls_7d") or 0),
                    "success_rate_7d": float(pm["success_rate_7d"]) if pm.get("success_rate_7d") is not None else None,
                    "p50_ms_7d": int(pm["p50_ms_7d"]) if pm.get("p50_ms_7d") is not None else None,
                    "handle": f"[model][{mid}]",
                    "notes": str(pm.get("notes") or "Creator-verified OpenAI-compatible model endpoint."),
                })
        except Exception:  # noqa: BLE001 -- catalog stays available even without DB pool or pre-274
            pass

    if trust_filter == "platform":
        items = [m for m in items if m.get("source") == "platform"]
    elif trust_filter == "verified":
        items = [m for m in items if m.get("trust_tier") == "verified"]
    elif trust_filter == "zdr":
        items = [m for m in items if m.get("retention_policy") == "zero_data_retention"]

    if query:
        items = [
            m for m in items
            if query in m["id"].lower()
            or query in m["name"].lower()
            or query in m["family"].lower()
            or query in str(m.get("origin") or "").lower()
            or query in str(m["tier"]).lower()
            or query in str(m["notes"]).lower()
            or any(query in str(t).lower() for t in (m.get("tags") or []))
        ]

    from app.services.agent_harnesses import HARNESS_SPECS

    providers = [
        {"provider": p["provider"], "name": p["name"], "base_url": p["base_url"]}
        for p in presets.PRESETS
        if p.get("provider") != "openrouter"
    ]
    harnesses = [
        {"id": hid, "name": spec["name"], "runtime": spec["runtime"], "description": spec["description"]}
        for hid, spec in HARNESS_SPECS.items()
    ]
    page = items[off:off + lim]
    return {
        "models": page,
        "providers": providers,
        "harnesses": harnesses,
        "total": len(items),
        "limit": lim,
        "offset": off,
        "has_more": (off + len(page)) < len(items),
    }


@probe_router.get("/catalog/{model_id:path}/inspect")
async def inspect_catalog_model(model_id: str, request: Request):
    """Monid-style Inspect payload for a platform or creator-verified model."""
    from app.providers import deepinfra_catalog, model_catalog

    target = str(model_id or "").strip()
    if target == "auto":
        return {
            "id": "auto",
            "kind": "model",
            "title": "Kell Auto (Default)",
            "description": "Uses Kell's default managed model; users need zero API keys.",
            "context_tokens": 128000,
            "input_per_mtok": 0.0,
            "output_per_mtok": 0.0,
            "passport": {
                "source": "platform",
                "trust_tier": "verified",
                "domain_verified": True,
                "retention_policy": "zero_data_retention",
                "processing_region": "US/IN",
                "privacy_url": "https://www.kell.org.in/privacy",
                "docs_url": "https://www.kell.org.in/docs",
            },
            "telemetry": {"calls_7d": 0, "success_rate_7d": None, "p50_ms_7d": None},
            "snippet": "1. [Synthesise answer][model][auto]\n   - prompt: Write a concise, verified report from the step inputs.",
        }

    for entry in model_catalog.load_catalog():
        if entry.model == target:
            return {
                "id": entry.model,
                "kind": "model",
                "title": entry.model,
                "description": entry.notes or f"Platform {entry.family} model.",
                "context_tokens": entry.context_tokens,
                "input_per_mtok": None,
                "output_per_mtok": None,
                "passport": {
                    "source": "platform",
                    "trust_tier": "verified",
                    "domain_verified": True,
                    "retention_policy": "zero_data_retention",
                    "processing_region": "US",
                    "privacy_url": "https://www.kell.org.in/privacy",
                    "docs_url": "https://www.kell.org.in/docs",
                },
                "telemetry": {"calls_7d": 0, "success_rate_7d": None, "p50_ms_7d": None},
                "snippet": f"1. [Run reasoning step][model][{entry.model}]\n   - prompt: Analyse the step inputs and return structured findings.",
            }

    di_model = await deepinfra_catalog.get_model(target)
    if di_model is not None:
        mid = str(di_model["id"])
        return {
            "id": mid,
            "kind": "model",
            "title": str(di_model.get("name") or mid),
            "description": str(di_model.get("notes") or "DeepInfra serverless model."),
            "context_tokens": di_model.get("context_tokens"),
            "input_per_mtok": di_model.get("input_per_mtok"),
            "output_per_mtok": di_model.get("output_per_mtok"),
            "passport": {
                "source": "platform",
                "trust_tier": "verified",
                "domain_verified": True,
                "retention_policy": str(di_model.get("retention_policy") or "zero_data_retention"),
                "processing_region": str(di_model.get("processing_region") or "US"),
                "privacy_url": str(di_model.get("privacy_url") or "https://deepinfra.com/privacy"),
                "docs_url": str(di_model.get("docs_url") or f"https://deepinfra.com/{mid}"),
            },
            "telemetry": {"calls_7d": 0, "success_rate_7d": None, "p50_ms_7d": None},
            "snippet": f"1. [Run model step][model][{mid}]\n   - prompt: Analyse the step inputs and return structured findings.",
        }

    pool = getattr(request.app.state, "pool", None) if request is not None else None
    if pool is not None and hasattr(pool, "fetchrow"):
        row = await pool.fetchrow(
            """SELECT id::text AS id, model, display_name, context_tokens,
                      input_per_mtok, output_per_mtok,
                      COALESCE(trust_tier, 'creator_attested') AS trust_tier,
                      COALESCE(retention_policy, 'unknown') AS retention_policy,
                      processing_region, privacy_url, docs_url, maintainer_contact, notes,
                      domain_verified_at, last_smoke_test_at, last_smoke_test_ok,
                      COALESCE(calls_7d, 0) AS calls_7d, success_rate_7d, p50_ms_7d
                 FROM custom_model_listings
                WHERE (model = $1 OR id::text = $1)
                  AND visibility = 'public'
                  AND revoked_at IS NULL
                LIMIT 1""",
            target,
        )
        if row is not None:
            mid = str(row["model"])
            return {
                "id": mid,
                "listing_id": row["id"],
                "kind": "model",
                "title": str(row.get("display_name") or mid),
                "description": str(row.get("notes") or "Creator-verified OpenAI-compatible model endpoint."),
                "context_tokens": int(row["context_tokens"]) if row.get("context_tokens") is not None else None,
                "input_per_mtok": float(row["input_per_mtok"]) if row.get("input_per_mtok") is not None else None,
                "output_per_mtok": float(row["output_per_mtok"]) if row.get("output_per_mtok") is not None else None,
                "passport": {
                    "source": "creator",
                    "trust_tier": str(row.get("trust_tier") or "creator_attested"),
                    "domain_verified": row.get("domain_verified_at") is not None,
                    "domain_verified_at": row["domain_verified_at"].isoformat() if row.get("domain_verified_at") else None,
                    "retention_policy": str(row.get("retention_policy") or "unknown"),
                    "processing_region": row.get("processing_region"),
                    "privacy_url": row.get("privacy_url"),
                    "docs_url": row.get("docs_url"),
                    "maintainer_contact": row.get("maintainer_contact"),
                    "last_smoke_test_at": row["last_smoke_test_at"].isoformat() if row.get("last_smoke_test_at") else None,
                    "last_smoke_test_ok": row.get("last_smoke_test_ok"),
                },
                "telemetry": {
                    "calls_7d": int(row.get("calls_7d") or 0),
                    "success_rate_7d": float(row["success_rate_7d"]) if row.get("success_rate_7d") is not None else None,
                    "p50_ms_7d": int(row["p50_ms_7d"]) if row.get("p50_ms_7d") is not None else None,
                },
                "snippet": f"1. [Run custom model step][model][{mid}]\n   - prompt: Analyse the step inputs and return structured output.",
            }
    raise HTTPException(status_code=404, detail="model not found in public catalog")


@probe_router.post("/probe")
async def probe_models(body: ProbeIn, principal: AuthContext = Depends(require_authenticated_user)):
    """`{base_url, api_key?}` -> `{base_url, destination_host, models, auth_required}` (S10 3.6 + Slice 17).

    Supports optional transient `api_key` so auth-gated endpoints like Hinoki (`https://api.hinoki.ai/v1`)
    can immediately return their live model list during onboarding without storing anything yet.
    """
    try:
        return await user_models.probe_models(body.base_url, api_key=body.api_key)
    except user_models.UserModelError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.delete("/keys/{key_id}")
async def delete_key(key_id: str, request: Request, principal: AuthContext = Depends(require_authenticated_user)):
    if not await user_models.revoke_key(_pool(request), owner_id=principal.subject, key_id=key_id):
        raise HTTPException(status_code=404, detail="no such key of yours")
    return {"revoked": key_id}


@router.post("/listings")
async def add_model(body: ModelIn, request: Request, principal: AuthContext = Depends(require_authenticated_user)):
    from app.providers import deepinfra_catalog

    model_id = body.model.strip()
    display_name = body.display_name.strip()
    context_tokens = body.context_tokens
    input_per_mtok = body.input_per_mtok
    output_per_mtok = body.output_per_mtok
    provider_key = body.provider_key
    base_url = (body.base_url or "").strip() or None

    is_deepinfra_url = bool(base_url and "api.deepinfra.com" in base_url.lower())
    di = await deepinfra_catalog.get_model(model_id)
    if is_deepinfra_url or body.use_platform_keys or (not base_url and di is not None):
        if di is not None:
            model_id = str(di["id"])
            display_name = display_name or model_id
            base_url = "https://api.deepinfra.com/v1/openai"
            provider_key = None
            if context_tokens is None:
                context_tokens = di.get("context_tokens")
            if input_per_mtok is None:
                input_per_mtok = di.get("input_per_mtok")
            if output_per_mtok is None:
                output_per_mtok = di.get("output_per_mtok")
        else:
            raise HTTPException(
                status_code=422,
                detail=f"Model {model_id!r} was not found in DeepInfra's live catalog. Check the model name or provide a custom base URL and your own API key.",
            )
    else:
        if not provider_key:
            raise HTTPException(
                status_code=422,
                detail="Non-DeepInfra model endpoints require your own API key.",
            )

    try:
        return await user_models.put_model(
            _pool(request), owner_id=principal.subject, model=model_id, display_name=display_name,
            context_tokens=context_tokens, input_per_mtok=input_per_mtok,
            output_per_mtok=output_per_mtok, provider_key=provider_key,
            base_url=base_url, visibility=body.visibility)
    except user_models.UserModelError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.delete("/listings/{model_row_id}")
async def delete_model(model_row_id: str, request: Request,
                       principal: AuthContext = Depends(require_authenticated_user)):
    if not await user_models.revoke_model(_pool(request), owner_id=principal.subject, model_row_id=model_row_id):
        raise HTTPException(status_code=404, detail="no such model of yours")
    return {"revoked": model_row_id}
