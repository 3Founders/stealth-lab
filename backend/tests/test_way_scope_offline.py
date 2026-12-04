"""The scope check before paying and before a paid run (app/services/way_scope.py), offline."""
from __future__ import annotations

import asyncio
import json

from app.services import way_scope as ws

WAY = {"name": "NeurIPS paper report", "goal": "Read an ML paper and write a reviewer-style report",
       "steps": json.dumps([{"title": "Read the paper"}, {"title": "Write the report"}])}


def _model(answer):
    seen = []

    async def complete(messages, **kw):
        seen.append(messages)
        return json.dumps(answer), "m"
    return complete, seen


def test_a_clear_no_is_reported_with_a_suggestion(monkeypatch):
    monkeypatch.delenv("RUN_SCOPE", raising=False)
    complete, seen = _model({"fits": "no", "reason": "it asks for a wedding speech", "suggest": "Give it a paper."})
    got = asyncio.run(ws.check(WAY, "Write my best man speech for Saturday", complete=complete))
    assert got == {"fits": "no", "reason": "it asks for a wedding speech", "suggest": "Give it a paper.", "checked": True}
    assert "Write the report" in seen[0][1]["content"] and "<request>" in seen[0][1]["content"]
    text = ws.refusal(got)
    assert "wedding speech" in text and "not used" in text


def test_short_tasks_off_mode_and_broken_models_fit(monkeypatch):
    complete, seen = _model({"fits": "no", "reason": "x", "suggest": ""})
    assert asyncio.run(ws.check(WAY, "hi", complete=complete))["fits"] == "yes" and not seen
    monkeypatch.setenv("RUN_SCOPE", "off")
    assert asyncio.run(ws.check(WAY, "Write my best man speech", complete=complete))["fits"] == "yes"
    monkeypatch.delenv("RUN_SCOPE")

    async def boom(messages, **kw):
        raise RuntimeError("down")
    assert asyncio.run(ws.check(WAY, "Write my best man speech", complete=boom))["fits"] == "unsure"

    async def junk(messages, **kw):
        return "I think it fits", "m"
    assert asyncio.run(ws.check(WAY, "Write my best man speech", complete=junk))["fits"] == "unsure"
