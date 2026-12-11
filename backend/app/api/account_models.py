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

from app.api.deps import require_authenticated_user
from app.services import user_models
from app.services.auth_context import AuthContext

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


class ModelIn(BaseModel):
    model: str = Field(min_length=1, max_length=200)
    display_name: str = Field(default="", max_length=120)
    context_tokens: Optional[int] = Field(default=None, gt=0)
    input_per_mtok: Optional[float] = Field(default=None, ge=0)
    output_per_mtok: Optional[float] = Field(default=None, ge=0)
    provider_key: Optional[str] = Field(default=None, max_length=64)
    visibility: str = Field(default="private", max_length=16)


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
async def models_catalog(request: Request, q: str = "", limit: int = 25):
    """Public searchable model catalog for Studio and external LLM assistants (ChatGPT, Gemini, Claude).

    Serves Kell's built-in `auto` alias, the curated `model_catalog` entries, public creator-listed
    models from `custom_model_listings`, and non-OpenRouter OpenAI-compatible provider presets.
    """
    from app.providers import model_catalog, presets

    query = (q or "").strip().lower()
    lim = max(1, min(int(limit or 25), 50))

    items: list[dict[str, Any]] = [
        {
            "id": "auto",
            "name": "Kell Auto (Default)",
            "family": "kell",
            "tier": "default",
            "origin": "PLATFORM",
            "context_tokens": None,
            "handle": "[model][auto]",
            "notes": "Uses Kell's default managed model; buyers need zero API keys.",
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
            "context_tokens": entry.context_tokens,
            "handle": f"[model][{entry.model}]",
            "notes": entry.notes,
        })

    pool = getattr(request.app.state, "pool", None) if request is not None else None
    if pool is not None and hasattr(pool, "fetch"):
        try:
            pub_models = await pool.fetch(
                """SELECT model, display_name, context_tokens
                     FROM custom_model_listings
                    WHERE visibility = 'public' AND revoked_at IS NULL
                    ORDER BY created_at DESC
                    LIMIT 50"""
            )
            for pm in pub_models:
                mid = str(pm["model"] or "").strip()
                if not mid or mid in seen_ids:
                    continue
                seen_ids.add(mid)
                items.append({
                    "id": mid,
                    "name": str(pm.get("display_name") or mid),
                    "family": "creator",
                    "tier": "custom",
                    "origin": "CREATOR",
                    "context_tokens": int(pm["context_tokens"]) if pm.get("context_tokens") is not None else None,
                    "handle": f"[model][{mid}]",
                    "notes": "Creator-published OpenAI-compatible model endpoint.",
                })
        except Exception:  # noqa: BLE001 -- catalog stays available even without DB pool
            pass

    if query:
        items = [
            m for m in items
            if query in m["id"].lower()
            or query in m["name"].lower()
            or query in m["family"].lower()
            or query in str(m["tier"]).lower()
            or query in str(m["notes"]).lower()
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
    return {"models": items[:lim], "providers": providers, "harnesses": harnesses, "total": len(items)}


@probe_router.post("/probe")
async def probe_models(body: ProbeIn, principal: AuthContext = Depends(require_authenticated_user)):
    """`{base_url}` -> `{base_url, destination_host, models, auth_required}` (S10 3.6).

    Unauthenticated upstream: the probe's job is to tell a person whether the endpoint speaks the OpenAI model
    list and whether it will need a key, before they paste one. The SSRF guard, redirect refusal, and 5 s deadline
    are in `user_models.probe_models`.
    """
    try:
        return await user_models.probe_models(body.base_url)
    except user_models.UserModelError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.delete("/keys/{key_id}")
async def delete_key(key_id: str, request: Request, principal: AuthContext = Depends(require_authenticated_user)):
    if not await user_models.revoke_key(_pool(request), owner_id=principal.subject, key_id=key_id):
        raise HTTPException(status_code=404, detail="no such key of yours")
    return {"revoked": key_id}


@router.post("/listings")
async def add_model(body: ModelIn, request: Request, principal: AuthContext = Depends(require_authenticated_user)):
    try:
        return await user_models.put_model(
            _pool(request), owner_id=principal.subject, model=body.model, display_name=body.display_name,
            context_tokens=body.context_tokens, input_per_mtok=body.input_per_mtok,
            output_per_mtok=body.output_per_mtok, provider_key=body.provider_key,
            visibility=body.visibility)
    except user_models.UserModelError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.delete("/listings/{model_row_id}")
async def delete_model(model_row_id: str, request: Request,
                       principal: AuthContext = Depends(require_authenticated_user)):
    if not await user_models.revoke_model(_pool(request), owner_id=principal.subject, model_row_id=model_row_id):
        raise HTTPException(status_code=404, detail="no such model of yours")
    return {"revoked": model_row_id}
