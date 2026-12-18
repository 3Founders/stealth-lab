"""Dynamic DeepInfra model catalog with in-memory TTL + stale-while-revalidate caching.

Merges DeepInfra's full model directory (`https://api.deepinfra.com/models/list`,
which includes text-generation, vision, embeddings, rerankers, image, video, speech,
ASR, and music models plus real per-model `zdr` and `deprecated` flags) with its
OpenAI-compatible endpoint (`https://api.deepinfra.com/v1/openai/models`, which
includes partner models), excluding deprecated entries.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Optional

import httpx

log = logging.getLogger(__name__)

DEEPINFRA_LIST_URL = "https://api.deepinfra.com/models/list"
DEEPINFRA_OPENAI_MODELS_URL = "https://api.deepinfra.com/v1/openai/models"
CACHE_TTL_SECONDS = 900.0      # 15 min fresh window
STALE_TTL_SECONDS = 86_400.0   # 24 h stale-if-error window
FETCH_TIMEOUT = httpx.Timeout(8.0, connect=4.0)
USD_TO_INR = float(os.environ.get("KELL_USD_TO_INR", "86.0") or "86.0")

_CACHE_ITEMS: list[dict[str, Any]] = []
_CACHE_BY_ID: dict[str, dict[str, Any]] = {}
_CACHE_FETCHED_AT: float = 0.0
_IN_FLIGHT: Optional[asyncio.Task[list[dict[str, Any]]]] = None


def enabled() -> bool:
    return os.environ.get("DEEPINFRA_CATALOG", "on").strip().lower() not in ("off", "0", "false")


def clear_cache() -> None:
    """Reset the in-memory cache (for tests or manual refresh)."""
    global _CACHE_ITEMS, _CACHE_BY_ID, _CACHE_FETCHED_AT, _IN_FLIGHT
    _CACHE_ITEMS = []
    _CACHE_BY_ID = {}
    _CACHE_FETCHED_AT = 0.0
    _IN_FLIGHT = None


def _infer_tier(tags: list[str], model_type: str = "") -> str:
    mt = model_type.strip().lower()
    if mt == "text-to-video":
        return "video"
    if mt in ("text-to-image", "zero-shot-image-classification"):
        return "image"
    if mt == "embeddings":
        return "embeddings"
    if mt == "reranker":
        return "reranker"
    if mt in ("text-to-speech", "automatic-speech-recognition", "text-to-music"):
        return "audio"
    lower = {t.lower() for t in tags}
    if "video" in lower:
        return "video"
    if "image-gen" in lower or "image" in lower:
        return "image"
    if "embeddings" in lower or "embedding" in lower:
        return "embeddings"
    if "rerank" in lower or "reranker" in lower:
        return "reranker"
    if "asr" in lower or "tts" in lower or "audio" in lower or "speech" in lower:
        return "audio"
    if "reasoning" in lower:
        return "reasoning"
    if "vlm" in lower or "vision" in lower or "multimodal" in lower:
        return "vision"
    return "chat"


def _usd_to_inr_per_mtok(usd_per_mtok: Any) -> Optional[float]:
    if usd_per_mtok is None:
        return None
    try:
        val = float(usd_per_mtok)
    except (TypeError, ValueError):
        return None
    if val < 0:
        return None
    return round(val * USD_TO_INR, 2)


def _cents_per_tok_to_inr_per_mtok(cents_per_token: Any) -> Optional[float]:
    """DeepInfra `/models/list` reports `cents_per_input_token` (1e-2 USD per token).
    USD per 1M tokens = cents_per_token * 1_000_000 / 100 = cents_per_token * 10_000.
    """
    if cents_per_token is None:
        return None
    try:
        usd_per_mtok = float(cents_per_token) * 10_000.0
    except (TypeError, ValueError):
        return None
    return _usd_to_inr_per_mtok(usd_per_mtok)


def normalize_deepinfra_list_model(raw: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Convert one active entry from `GET https://api.deepinfra.com/models/list`."""
    if raw.get("deprecated") or raw.get("private"):
        return None
    mid = str(raw.get("model_name") or "").strip()
    if not mid:
        return None
    model_type = str(raw.get("type") or raw.get("reported_type") or "").strip()
    raw_tags = raw.get("tags") if isinstance(raw.get("tags"), list) else []
    tags = [str(t).strip() for t in raw_tags if str(t).strip()]
    if model_type and model_type not in tags:
        tags.append(model_type)
    pricing = raw.get("pricing") if isinstance(raw.get("pricing"), dict) else {}

    ctx_raw = raw.get("max_tokens")
    try:
        ctx_tokens = int(ctx_raw) if ctx_raw is not None and int(ctx_raw) > 0 else None
    except (TypeError, ValueError):
        ctx_tokens = None

    in_inr = _cents_per_tok_to_inr_per_mtok(pricing.get("cents_per_input_token"))
    out_inr = _cents_per_tok_to_inr_per_mtok(pricing.get("cents_per_output_token"))
    family = mid.split("/", 1)[0].lower() if "/" in mid else "deepinfra"
    tier = _infer_tier(tags, model_type=model_type)
    zdr = raw.get("zdr")
    retention = "zero_data_retention" if zdr is True else ("standard" if zdr is False else "zero_data_retention")

    desc = " ".join(str(raw.get("description") or "").split()).strip()
    if len(desc) > 220:
        desc = desc[:217].rstrip() + "…"
    if not desc:
        desc = f"DeepInfra serverless {model_type or tier} model."

    return {
        "id": mid,
        "name": mid,
        "family": family,
        "tier": tier,
        "origin": "DEEPINFRA",
        "source": "platform",
        "trust_tier": "verified",
        "retention_policy": retention,
        "processing_region": "US",
        "privacy_url": "https://deepinfra.com/privacy",
        "docs_url": f"https://deepinfra.com/{mid}",
        "domain_verified": True,
        "context_tokens": ctx_tokens,
        "input_per_mtok": in_inr,
        "output_per_mtok": out_inr,
        "calls_7d": 0,
        "success_rate_7d": None,
        "p50_ms_7d": None,
        "handle": f"[model][{mid}]",
        "notes": desc,
        "tags": tags,
        "featured": "featured" in {t.lower() for t in tags},
    }


def normalize_deepinfra_model(raw: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Convert one item from `GET https://api.deepinfra.com/v1/openai/models` into a Kell catalog entry."""
    mid = str(raw.get("id") or "").strip()
    if not mid:
        return None
    meta = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
    raw_tags = meta.get("tags") if isinstance(meta.get("tags"), list) else []
    tags = [str(t).strip() for t in raw_tags if str(t).strip()]
    pricing = meta.get("pricing") if isinstance(meta.get("pricing"), dict) else {}

    ctx_raw = meta.get("context_length") or meta.get("max_tokens")
    try:
        ctx_tokens = int(ctx_raw) if ctx_raw is not None and int(ctx_raw) > 0 else None
    except (TypeError, ValueError):
        ctx_tokens = None

    in_inr = _usd_to_inr_per_mtok(pricing.get("input_tokens"))
    out_inr = _usd_to_inr_per_mtok(pricing.get("output_tokens"))
    family = mid.split("/", 1)[0].lower() if "/" in mid else "deepinfra"
    tier = _infer_tier(tags)

    desc = " ".join(str(meta.get("description") or "").split()).strip()
    if len(desc) > 220:
        desc = desc[:217].rstrip() + "…"
    if not desc:
        tag_str = ", ".join(tags[:4]) if tags else tier
        desc = f"DeepInfra serverless {tag_str} model."

    return {
        "id": mid,
        "name": mid,
        "family": family,
        "tier": tier,
        "origin": "DEEPINFRA",
        "source": "platform",
        "trust_tier": "verified",
        "retention_policy": "zero_data_retention",
        "processing_region": "US",
        "privacy_url": "https://deepinfra.com/privacy",
        "docs_url": f"https://deepinfra.com/{mid}",
        "domain_verified": True,
        "context_tokens": ctx_tokens,
        "input_per_mtok": in_inr,
        "output_per_mtok": out_inr,
        "calls_7d": 0,
        "success_rate_7d": None,
        "p50_ms_7d": None,
        "handle": f"[model][{mid}]",
        "notes": desc,
        "tags": tags,
        "featured": False,
    }


async def _fetch_json(client: httpx.AsyncClient, url: str) -> Any:
    try:
        resp = await client.get(url, headers={"Accept": "application/json"})
        resp.raise_for_status()
        return resp.json()
    except Exception as exc:  # noqa: BLE001
        log.warning("deepinfra_catalog: fetch %s failed: %s", url, exc)
        return None


async def _fetch_live() -> list[dict[str, Any]]:
    global _CACHE_ITEMS, _CACHE_BY_ID, _CACHE_FETCHED_AT
    async with httpx.AsyncClient(timeout=FETCH_TIMEOUT, follow_redirects=True) as client:
        list_payload, openai_payload = await asyncio.gather(
            _fetch_json(client, DEEPINFRA_LIST_URL),
            _fetch_json(client, DEEPINFRA_OPENAI_MODELS_URL),
        )

    by_id: dict[str, dict[str, Any]] = {}
    deprecated_ids: set[str] = set()

    # 1. Primary: /models/list (all 218+ active models across text, vision, image, video, audio, embeddings, rerankers)
    if isinstance(list_payload, list):
        for entry in list_payload:
            if not isinstance(entry, dict):
                continue
            mid = str(entry.get("model_name") or "").strip()
            if entry.get("deprecated"):
                if mid:
                    deprecated_ids.add(mid)
                continue
            item = normalize_deepinfra_list_model(entry)
            if item is not None and item["id"] not in by_id:
                by_id[item["id"]] = item

    # 2. Supplement: /v1/openai/models (adds any OpenAI-compatible/partner models not in /models/list)
    raw_openai = openai_payload.get("data") if isinstance(openai_payload, dict) else []
    if isinstance(raw_openai, list):
        for entry in raw_openai:
            if not isinstance(entry, dict):
                continue
            item = normalize_deepinfra_model(entry)
            if item is None or item["id"] in deprecated_ids:
                continue
            existing = by_id.get(item["id"])
            if existing is None:
                by_id[item["id"]] = item
            else:
                # Backfill missing context_tokens or pricing if /models/list omitted them
                if existing.get("context_tokens") is None and item.get("context_tokens") is not None:
                    existing["context_tokens"] = item["context_tokens"]
                if existing.get("input_per_mtok") is None and item.get("input_per_mtok") is not None:
                    existing["input_per_mtok"] = item["input_per_mtok"]
                if existing.get("output_per_mtok") is None and item.get("output_per_mtok") is not None:
                    existing["output_per_mtok"] = item["output_per_mtok"]

    normalized = list(by_id.values())
    priority = {
        "reasoning": 0,
        "chat": 1,
        "vision": 2,
        "embeddings": 3,
        "reranker": 4,
        "image": 5,
        "video": 6,
        "audio": 7,
    }
    normalized.sort(
        key=lambda m: (
            0 if m.get("featured") else 1,
            priority.get(str(m.get("tier")), 9),
            m["id"].lower(),
        )
    )

    if normalized:
        _CACHE_ITEMS = normalized
        _CACHE_BY_ID = by_id
        _CACHE_FETCHED_AT = time.monotonic()
    return _CACHE_ITEMS


async def get_models(*, force_refresh: bool = False) -> list[dict[str, Any]]:
    """Return cached DeepInfra models, refreshing live with singleflight + stale-while-revalidate."""
    global _IN_FLIGHT
    if not enabled():
        return []

    now = time.monotonic()
    age = now - _CACHE_FETCHED_AT if _CACHE_FETCHED_AT > 0 else float("inf")
    if not force_refresh and _CACHE_ITEMS and age < CACHE_TTL_SECONDS:
        return list(_CACHE_ITEMS)

    # Stale-while-revalidate: serve cached list immediately and refresh in background
    if not force_refresh and _CACHE_ITEMS and age < STALE_TTL_SECONDS:
        if _IN_FLIGHT is None or _IN_FLIGHT.done():
            _IN_FLIGHT = asyncio.create_task(_fetch_live())
        return list(_CACHE_ITEMS)

    if _IN_FLIGHT is None or _IN_FLIGHT.done():
        _IN_FLIGHT = asyncio.create_task(_fetch_live())
    try:
        items = await _IN_FLIGHT
        return list(items)
    except Exception:  # noqa: BLE001
        return list(_CACHE_ITEMS)


async def get_model(model_id: str) -> Optional[dict[str, Any]]:
    """Look up a single DeepInfra model by ID (case-insensitive exact match, then unique suffix match)."""
    target = str(model_id or "").strip()
    if not target or not enabled():
        return None
    if not _CACHE_BY_ID:
        await get_models()
    exact = _CACHE_BY_ID.get(target)
    if exact is not None:
        return dict(exact)
    low = target.lower()
    for mid, item in _CACHE_BY_ID.items():
        if mid.lower() == low:
            return dict(item)
    # Unique case-insensitive suffix match (e.g. "glm-5.3-flash" -> "zai-org/GLM-5.3-Flash")
    suffix = f"/{low}"
    suffix_matches = [item for mid, item in _CACHE_BY_ID.items() if mid.lower().endswith(suffix)]
    if len(suffix_matches) == 1:
        return dict(suffix_matches[0])
    return None
