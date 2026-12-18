"""Offline unit tests for dynamic DeepInfra model catalog and /v1/models/catalog integration."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.api import account_models
from app.providers import deepinfra_catalog


def test_normalize_deepinfra_model_maps_pricing_context_and_tags():
    raw = {
        "id": "Qwen/Qwen3.6-27B",
        "object": "model",
        "owned_by": "deepinfra",
        "metadata": {
            "description": "Fast reasoning vision-language model.",
            "context_length": 262144,
            "pricing": {"input_tokens": 0.32, "output_tokens": 3.2},
            "tags": ["chat", "vlm", "vision", "reasoning"],
        },
    }
    item = deepinfra_catalog.normalize_deepinfra_model(raw)
    assert item is not None
    assert item["id"] == "Qwen/Qwen3.6-27B"
    assert item["family"] == "qwen"
    assert item["tier"] == "reasoning"
    assert item["origin"] == "DEEPINFRA"
    assert item["source"] == "platform"
    assert item["trust_tier"] == "verified"
    assert item["retention_policy"] == "zero_data_retention"
    assert item["context_tokens"] == 262144
    assert item["handle"] == "[model][Qwen/Qwen3.6-27B]"
    assert item["input_per_mtok"] == round(0.32 * deepinfra_catalog.USD_TO_INR, 2)
    assert item["output_per_mtok"] == round(3.2 * deepinfra_catalog.USD_TO_INR, 2)


@pytest.mark.asyncio
async def test_models_catalog_includes_dynamic_deepinfra_and_inspect(monkeypatch):
    deepinfra_catalog.clear_cache()
    sample = deepinfra_catalog.normalize_deepinfra_model(
        {
            "id": "deepseek-ai/DeepSeek-V4.1-Flash-1214",
            "metadata": {
                "description": "Upgraded DeepSeek-V4.1-Flash with parallel tool calling.",
                "context_length": 1048576,
                "pricing": {"input_tokens": 0.2, "output_tokens": 0.6},
                "tags": ["chat", "reasoning"],
            },
        }
    )
    assert sample is not None

    monkeypatch.setattr(deepinfra_catalog, "get_models", AsyncMock(return_value=[sample]))
    monkeypatch.setattr(deepinfra_catalog, "get_model", AsyncMock(return_value=sample))

    req = MagicMock()
    req.app.state.pool = None
    req.client.host = "127.0.0.1"

    res = await account_models.models_catalog(
        request=req, q="DeepSeek-V4.1-Flash-1214", trust="all", limit=40, offset=0, principal=account_models.AnonymousContext()
    )
    ids = [m["id"] for m in res["models"]]
    assert "deepseek-ai/DeepSeek-V4.1-Flash-1214" in ids
    assert res["total"] >= 1
    assert res["has_more"] is False

    inspected = await account_models.inspect_catalog_model("deepseek-ai/DeepSeek-V4.1-Flash-1214", req)
    assert inspected["id"] == "deepseek-ai/DeepSeek-V4.1-Flash-1214"
    assert inspected["passport"]["source"] == "platform"
    assert inspected["passport"]["docs_url"] == "https://deepinfra.com/deepseek-ai/DeepSeek-V4.1-Flash-1214"
    assert "[model][deepseek-ai/DeepSeek-V4.1-Flash-1214]" in inspected["snippet"]


@pytest.mark.asyncio
async def test_add_deepinfra_model_with_platform_keys_autofills_pricing(monkeypatch):
    sample = deepinfra_catalog.normalize_deepinfra_list_model(
        {
            "model_name": "Qwen/Qwen3.6-27B",
            "type": "text-generation",
            "description": "Fast Qwen reasoning model.",
            "max_tokens": 262144,
            "zdr": True,
            "tags": ["openai", "reasoning"],
            "pricing": {"cents_per_input_token": 0.000032, "cents_per_output_token": 0.00032},
        }
    )
    assert sample is not None
    captured: dict[str, object] = {}

    async def fake_put_model(pool, **kwargs):
        captured.update(kwargs)
        return {"id": "m-1", **kwargs}

    monkeypatch.setattr(deepinfra_catalog, "get_model", AsyncMock(return_value=sample))
    monkeypatch.setattr(account_models.user_models, "put_model", fake_put_model)

    req = MagicMock()
    req.app.state.pool = object()
    principal = MagicMock()
    principal.subject = "user-123"

    body = account_models.ModelIn(model="qwen/qwen3.6-27b", visibility="public", use_platform_keys=True)
    out = await account_models.add_model(body, req, principal)
    assert out["model"] == "Qwen/Qwen3.6-27B"
    assert captured["base_url"] == "https://api.deepinfra.com/v1/openai"
    assert captured["provider_key"] is None
    assert captured["context_tokens"] == 262144
    assert captured["input_per_mtok"] == sample["input_per_mtok"]
    assert captured["output_per_mtok"] == sample["output_per_mtok"]


@pytest.mark.asyncio
async def test_deepinfra_url_auto_points_to_platform_and_non_deepinfra_requires_key(monkeypatch):
    from fastapi import HTTPException

    sample = deepinfra_catalog.normalize_deepinfra_list_model(
        {
            "model_name": "zai-org/GLM-5.3-Flash",
            "type": "text-generation",
            "description": "GLM 5.3 Flash",
            "max_tokens": 1048576,
            "zdr": True,
            "tags": ["openai", "reasoning"],
            "pricing": {"cents_per_input_token": 0.000015, "cents_per_output_token": 0.00005},
        }
    )
    assert sample is not None

    async def fake_get_model(mid: str):
        if mid.lower() in ("zai-org/glm-5.3-flash", "glm-5.3-flash"):
            return sample
        return None

    captured: dict[str, object] = {}

    async def fake_put_model(pool, **kwargs):
        captured.update(kwargs)
        return {"id": "m-2", **kwargs}

    monkeypatch.setattr(deepinfra_catalog, "get_model", fake_get_model)
    monkeypatch.setattr(account_models.user_models, "put_model", fake_put_model)

    req = MagicMock()
    req.app.state.pool = object()
    principal = MagicMock()
    principal.subject = "user-123"

    # 1. DeepInfra URL with different casing + caller key -> auto-points to us (provider_key=None)
    body_di = account_models.ModelIn(
        model="GLM-5.3-FLASH",
        base_url="https://API.DEEPINFRA.COM/v1/openai",
        provider_key="user-key-should-be-ignored",
        visibility="public",
    )
    out = await account_models.add_model(body_di, req, principal)
    assert out["model"] == "zai-org/GLM-5.3-Flash"
    assert captured["base_url"] == "https://api.deepinfra.com/v1/openai"
    assert captured["provider_key"] is None

    # 2. Non-DeepInfra endpoint without their own key -> refused with 422
    body_ext = account_models.ModelIn(
        model="my-private-model",
        base_url="https://inference.example.com/v1",
        provider_key=None,
        visibility="private",
    )
    with pytest.raises(HTTPException) as exc:
        await account_models.add_model(body_ext, req, principal)
    assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_deepinfra_url_uses_platform_key_directly_at_runtime(monkeypatch):
    from app.services import user_models

    assert user_models.is_deepinfra_url("https://api.deepinfra.com/v1/openai") is True
    assert user_models.is_deepinfra_url("https://API.DEEPINFRA.COM/v1/openai") is True
    assert user_models.is_deepinfra_url("https://evil.com/?x=api.deepinfra.com") is False
    assert user_models.is_deepinfra_url("https://api.deepinfra.com.evil.com/v1") is False

    monkeypatch.setenv("DEEPINFRA_KEY", "di-platform-secret-test")
    resolver = user_models.UserKeyResolver(pool=None)
    assert await resolver.resolve("userkey:platform_deepinfra:row-1") == "di-platform-secret-test"

    monkeypatch.setattr(user_models, "run_row", AsyncMock(return_value=user_models.RunRow(owner_id="buyer-1", way_row_id="way-1")))
    monkeypatch.setattr(
        user_models,
        "listing_for_model",
        AsyncMock(
            return_value={
                "id": "listing-1",
                "owner_id": "creator-1",
                "model": "Qwen/Qwen3.6-27B",
                "display_name": "Qwen3.6-27B",
                "base_url": "https://api.deepinfra.com/v1/openai",
                "provider_key": None,
                "visibility": "public",
                "trust_tier": "verified",
            }
        ),
    )
    resolved = await user_models.resolve_for_run(pool=object(), run_id="run-1", model="qwen/qwen3.6-27b")
    assert resolved.tier == "platform"
    assert resolved.key is not None
    assert resolved.key.id == "platform_deepinfra:listing-1"
    assert resolved.key.provider == "deepinfra"
