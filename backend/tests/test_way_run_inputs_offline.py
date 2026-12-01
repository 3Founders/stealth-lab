"""A run started from the API or the MCP tool carries the person's inputs (owner, 2026-12-01: "we want to take inputs,
is that happening now?").

It was not. `way_runs.start()` has accepted `step_inputs` since db/226, but `api.start_run()` -- the one call the `run_way`
tool and `POST /v1/goals/submissions/{id}/runs` go through -- never forwarded any, and only a room did. So a Way whose
step said `inputs: [{key: "topic"}]` ran with `{}`: the required-check never ran, and the step got a blank value it
should have refused to start without.
"""
from __future__ import annotations

import pytest

from app.submissions import api


class FakePool:
    """Answers the two queries `start_run` makes: the submission's state, and its steps' declared inputs."""

    def __init__(self, *, status="ai_approved", declared=None):
        self.status = status
        self.declared = declared or []

    async def fetchrow(self, sql, *args):
        if "FROM goal_submissions" in sql:
            return {"status": self.status, "parent": "22222222-2222-2222-2222-222222222222"}
        return None

    async def fetch(self, sql, *args):
        if "goal_submission_steps" in sql:
            return [{"step_order": n, "title": f"step {n}", "inputs": inputs} for n, inputs in self.declared]
        return []


@pytest.fixture
def captured(monkeypatch):
    """Replaces the executor's `start` with a recorder, so the test sees exactly what would be stored."""
    from app.execution import way_runs

    seen: dict = {}

    async def fake_start(pool, parent, **kwargs):
        seen.update(got=kwargs, parent=parent)
        return {"run_id": "run-1", "state": "running"}

    monkeypatch.setattr(way_runs, "start", fake_start)
    return seen


DECLARED = [(1, None), (2, [{"key": "topic", "label": "What the talk is about", "required": True}])]


@pytest.mark.asyncio
async def test_start_run_forwards_the_inputs(captured):
    pool = FakePool(declared=DECLARED)
    await api.start_run(pool, "u1", "sub-1", inputs={"2.topic": "the ledger"})
    assert captured["got"]["step_inputs"] == {"2.topic": "the ledger"}


@pytest.mark.asyncio
async def test_a_missing_required_input_refuses_by_its_label(captured):
    """The refusal names what the form showed ("What the talk is about"), not the internal `2.topic` key."""
    pool = FakePool(declared=DECLARED)
    with pytest.raises(api.runs.RunError, match="What the talk is about"):
        await api.start_run(pool, "u1", "sub-1")
    assert "got" not in captured                      # nothing started


@pytest.mark.asyncio
async def test_a_blank_answer_is_not_an_answer(captured):
    pool = FakePool(declared=DECLARED)
    with pytest.raises(api.runs.RunError, match="What the talk is about"):
        await api.start_run(pool, "u1", "sub-1", inputs={"2.topic": "   "})


@pytest.mark.asyncio
async def test_a_way_declaring_nothing_starts_with_no_inputs(captured):
    """The normal case: every Way that exists today declares none, and must start at once."""
    pool = FakePool(declared=[(1, None), (2, [])])
    await api.start_run(pool, "u1", "sub-1")
    assert captured["got"]["step_inputs"] is None


@pytest.mark.asyncio
async def test_an_optional_input_may_be_left_empty(captured):
    pool = FakePool(declared=[(1, [{"key": "notes", "label": "Notes", "required": False}])])
    await api.start_run(pool, "u1", "sub-1")
    assert captured["got"]["step_inputs"] is None


@pytest.mark.asyncio
async def test_an_unapproved_way_still_refuses_before_anything_else(captured):
    pool = FakePool(status="reviewing", declared=DECLARED)
    with pytest.raises(api.runs.RunError, match="only an approved Way runs"):
        await api.start_run(pool, "u1", "sub-1", inputs={"2.topic": "x"})
    assert "got" not in captured
