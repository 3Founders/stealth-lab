"""What actually ran, and why (docs/blinkit/slice03spec.md §3.3, exit tests 1–3 and 7).

`model_attempts` is the slice's reason to exist: a Way priced on model A must not silently run on model B, and
"it fell back" has to be a query, not a log line. These tests pin the two rules that make that worth reading — `pinned`
never substitutes, and a budget cap refuses rather than downgrades — and the shape of the record itself.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.providers import attempts


# ---------------------------------------------------------------- mode and tier

def test_a_named_model_is_pinned_and_the_word_auto_is_not():
    assert attempts.mode_of("deepseek-v4-pro") == "pinned"
    assert attempts.mode_of("auto") == "auto"
    assert attempts.mode_of("") == "auto"
    assert attempts.mode_of("deepseek-v4-pro", pinned=False) == "auto", "an explicit flag wins over the name"
    assert attempts.mode_of("auto", pinned=True) == "pinned"


def test_the_three_tiers_are_the_registry_s_owner_field():
    assert attempts.tier_of("platform") == "platform"
    assert attempts.tier_of("user:creator", scope="way", way_row_id="w-1") == "creator"
    assert attempts.tier_of("user:someone") == "byo"


# ---------------------------------------------------------------- exit test 1: a fallback is recorded

def test_a_fallback_writes_one_failed_row_then_one_ok_row():
    rows = attempts.attempts_for(
        [{"unit": "deepseek-v4-pro", "connection_id": "deepinfra-main", "error": "503 from the upstream"}],
        requested="auto", mode="auto", tier="platform",
        final={"connection_id": "openai-main", "provider": "openai", "model": "glm-5.3-flash", "latency_ms": 420,
               "cost_usd": 0.0004})
    assert [r.outcome for r in rows] == ["failed", "ok"], "one attempt that failed, one that answered"
    assert rows[1].reason.startswith(attempts.REASON_ORDER) and "503" in rows[1].reason, \
        "the second row says WHY it happened"
    assert rows[0].mode == "auto" and rows[0].requested == "auto"
    assert rows[1].model == "glm-5.3-flash" and rows[1].cost_usd == 0.0004


# ---------------------------------------------------------------- exit test 2: pinned never substitutes

def test_a_pinned_model_that_is_down_is_a_refusal_not_a_fallback():
    why = attempts.substitute_error("deepseek-v4-pro", mode="pinned", why="503 from the upstream")
    assert why is not None and why.startswith(attempts.MODEL_UNAVAILABLE)
    assert "substituted" in why


def test_auto_may_fall_over():
    assert attempts.substitute_error("auto", mode="auto", why="503") is None


# ---------------------------------------------------------------- exit test 3: a cap refuses, it never downgrades

def test_a_key_at_its_cap_is_refused_and_not_sent_to_a_cheaper_model():
    why = attempts.budget_error("acme/large-1", cap_usd=0.05, spent_usd=0.05)
    assert why is not None and why.startswith(attempts.BUDGET_EXCEEDED)
    assert "cheaper model" in why
    assert attempts.budget_error("acme/large-1", cap_usd=0.05, spent_usd=0.02) is None
    assert attempts.budget_error("acme/large-1", cap_usd=None, spent_usd=1.0) is None, "no cap, no refusal"


# ---------------------------------------------------------------- a key is bound to its provider and host

def test_a_key_for_one_provider_never_answers_another():
    why = attempts.key_refusal(key_provider="deepinfra", connection_provider="openai",
                               key_host="https://api.deepinfra.com", connection_host="https://api.openai.com")
    assert why is not None and "another provider" in why


def test_a_key_bound_to_one_host_is_refused_at_another():
    why = attempts.key_refusal(key_provider="acme", connection_provider="acme",
                               key_host="https://gw.example.com/v1", connection_host="https://other.example.com/v1")
    assert why is not None and "may only be sent to" in why
    assert attempts.key_refusal(key_provider="acme", connection_provider="acme",
                                key_host="https://gw.example.com/v1", connection_host="https://gw.example.com/v2") is None


# ---------------------------------------------------------------- the record itself

class _Pool:
    def __init__(self) -> None:
        self.inserted: list[tuple] = []
        self.fail = False

    async def execute(self, sql: str, *args: Any) -> None:
        if self.fail:
            raise RuntimeError("the table is gone")
        self.inserted.append(args)


def test_each_attempt_is_one_row_and_the_run_is_carried():
    pool = _Pool()
    rows = attempts.attempts_for([{"unit": "a", "connection_id": "c-a", "error": "timeout"}],
                                 requested="auto", mode="auto", tier="platform",
                                 final={"connection_id": "c-b", "provider": "deepinfra", "model": "m-b"})
    written = asyncio.run(attempts.record(pool, rows))
    assert written == 2 and len(pool.inserted) == 2
    owner, run_id, coord, requested, mode, tier, conn, _prov, model, outcome, reason, latency, cost, input_tokens, cached_tokens = pool.inserted[1]
    assert (requested, mode, tier, conn, model, outcome) == ("auto", "auto", "platform", "c-b", "m-b", "ok")
    assert run_id is None and owner is None


def test_recording_never_breaks_the_call_it_describes():
    pool = _Pool()
    pool.fail = True
    row = attempts.Attempt(requested="m", mode="pinned", tier="byo", connection="c", provider="p", model="m",
                           outcome="ok")
    assert asyncio.run(attempts.record(pool, [row])) == 0, "a ledger that cannot be written is logged, not raised"


def test_a_bad_mode_is_a_programming_error_not_a_silent_row():
    with pytest.raises(ValueError):
        attempts.Attempt(requested="m", mode="sometimes", tier="byo", connection="c", provider="p", model="m",
                         outcome="ok")
