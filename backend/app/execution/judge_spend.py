"""What the quality judges cost, attributed to the run they judged (docs/blinkit/marketplace_pricing_and_quality.md §10.1).

The judges (run_judge.py, design_checks.py) call DeepInfra directly, not through the provider layer that writes
`llm_spend` per run, so their cost was invisible. Each judge call notes its usage here; `way_runs._quality` collects
the notes for the step and writes them to `llm_spend` with operation 'judge'.
"""
from __future__ import annotations

import contextvars
import logging
from typing import Any, Optional

log = logging.getLogger(__name__)

_NOTES: contextvars.ContextVar[Optional[list]] = contextvars.ContextVar("judge_spend", default=None)


def start() -> contextvars.Token:
    return _NOTES.set([])


def note(model: str, response_json: Any) -> None:
    """Record one judge call's usage from an OpenAI-style response. DeepInfra puts its own price in
    usage.estimated_cost; otherwise the token counts are priced from STEALTH_MODEL_PRICES, or left at 0."""
    notes = _NOTES.get()
    if notes is None or not isinstance(response_json, dict):
        return
    u = response_json.get("usage") or {}
    tin, tout = int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
    cost = u.get("estimated_cost")
    if cost is None:
        from app.telemetry import estimate_cost_usd

        cost = estimate_cost_usd(model, tin, tout)
    notes.append({"model": model, "cost": float(cost or 0.0), "tin": tin, "tout": tout})


def take(token: contextvars.Token) -> list:
    notes = _NOTES.get() or []
    _NOTES.reset(token)
    return notes


async def record(pool: Any, run_id: Any, step_order: Any, notes: list) -> None:
    """Write the notes to llm_spend. Never raises: the verdict matters more than its bookkeeping."""
    if pool is None or not run_id or not notes:
        return
    for n in notes:
        try:
            await pool.execute(
                "INSERT INTO llm_spend (scope_key, provider, model, operation, estimated_cost, input_tokens, "
                "output_tokens, run_id, step_order) VALUES ('way_run', 'deepinfra', $1, 'judge', $2, $3, $4, $5::uuid, $6)",
                n["model"], n["cost"], n["tin"], n["tout"], str(run_id), int(step_order or 0))
        except Exception as exc:  # noqa: BLE001
            log.error("could not attribute a judge call to run %s: %s", run_id, exc)
