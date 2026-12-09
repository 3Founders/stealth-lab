"""`pinned` never substitutes, `auto` may (docs/blinkit/slice03spec.md §3.3, exit test 2).

The rule is decided in `providers.chat.chat()`, before any provider is touched: a pinned request builds an order of
exactly one unit, so the fallback list is never walked. That is what these tests hold — a Way priced on model A cannot
quietly run on model B, and the refusal says why.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.providers import chat as chat_mod
from app.providers.types import ProviderCallDenied, ProviderCallFailed


class _Params:
    unit = "deepseek-v4-pro|direct"
    stream = False
    mode: str | None = None
    body: dict = {}


def _run(pool: Any, unit_impl, **kwargs):
    return asyncio.run(chat_mod.chat(pool, None, _Params(), actor="u", tenant_id=None, org_id=None, governed=False,
                                     fallback_models=["glm-5.3-flash"], **kwargs))


def test_a_pinned_model_that_is_down_is_not_replaced_by_the_fallback(monkeypatch):
    calls: list[str] = []

    async def down(_pool, _scope, unit, _params, **_k):
        calls.append(unit)
        raise ProviderCallFailed("503 from the upstream", transport=True)

    monkeypatch.setattr(chat_mod, "_chat_unit", down)
    with pytest.raises(ProviderCallFailed) as exc:
        _run(object(), down, mode="pinned")
    assert "MODEL_UNAVAILABLE" in str(exc.value)
    assert "deepseek-v4-pro" in str(exc.value)
    assert calls == ["deepseek-v4-pro|direct"], "the fallback was never tried"


def test_the_same_failure_on_auto_moves_to_the_next_model(monkeypatch):
    calls: list[str] = []

    async def flaky(_pool, _scope, unit, _params, **_k):
        calls.append(unit)
        if unit.startswith("deepseek"):
            raise ProviderCallFailed("503 from the upstream", transport=True)
        out = chat_mod.ChatOutcome(unit=unit, requested_unit=unit, connection_id="c2", provider="openai", model=unit,
                                   json={"choices": []})
        return out

    monkeypatch.setattr(chat_mod, "_chat_unit", flaky)
    out = _run(object(), flaky, mode="auto")
    assert calls == ["deepseek-v4-pro|direct", "glm-5.3-flash|direct"]
    assert out.model == "glm-5.3-flash|direct"
    assert out.fell_back and "503" in out.fell_back[0]["error"]


def test_naming_a_model_without_a_mode_pins_it_as_the_gateway_always_did(monkeypatch):
    calls: list[str] = []

    async def down(_pool, _scope, unit, _params, **_k):
        calls.append(unit)
        raise ProviderCallFailed("503", transport=True)

    monkeypatch.setattr(chat_mod, "_chat_unit", down)
    with pytest.raises(ProviderCallFailed) as exc:
        _run(object(), down)                          # no mode: the name decides
    assert "MODEL_UNAVAILABLE" in str(exc.value) and calls == ["deepseek-v4-pro|direct"]


def test_a_refused_pinned_model_is_also_a_refusal_not_a_fallback(monkeypatch):
    calls: list[str] = []

    async def denied(_pool, _scope, unit, _params, **_k):
        calls.append(unit)
        raise ProviderCallDenied("no connection available to you offers 'deepseek-v4-pro'")

    monkeypatch.setattr(chat_mod, "_chat_unit", denied)
    with pytest.raises(ProviderCallDenied) as exc:
        _run(object(), denied, mode="pinned")
    assert "MODEL_UNAVAILABLE" in str(exc.value)
    assert calls == ["deepseek-v4-pro|direct"]
