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


class DeclaringPool:
    """`set_step_inputs`'s two checks: the Way is the caller's, and the step exists."""

    async def fetchval(self, sql, *args):
        return 1


@pytest.mark.asyncio
async def test_an_author_can_declare_a_step_s_inputs():
    """`set_step_inputs` is the ONE writer of `goal_submission_steps.inputs`, and it raised NameError on every call --
    `re` was never imported -- so no Way could declare an input at all, and the website's editor and `submit_goal`'s
    `inputs` both failed. Pinned here so the editor and the run can rely on it."""
    out = await api.set_step_inputs(DeclaringPool(), "owner", "sub-1", 2,
                                    [{"key": "topic", "label": "Which talk?"}])
    assert out == {"order": 2, "inputs": [{"key": "topic", "label": "Which talk?", "kind": "text",
                                           "required": True, "help": ""}]}


@pytest.mark.asyncio
async def test_an_author_can_ask_for_a_file_not_just_an_answer():
    """Owner, 2026-12-01: "inputs like files and answers to questions that might be important to the procedure". A file
    input is stored with `kind: "file"`, which is what tells the run to write uploaded BYTES into the workspace."""
    out = await api.set_step_inputs(DeclaringPool(), "owner", "sub-1", 1,
                                    [{"key": "brief", "label": "Your source document", "kind": "file",
                                      "accept": ".pdf,.md"}])
    assert out["inputs"][0]["kind"] == "file"
    assert out["inputs"][0]["accept"] == ".pdf,.md"


@pytest.mark.asyncio
async def test_an_unknown_input_kind_is_refused_rather_than_guessed():
    # The refusal names the kinds that exist, so the author can pick one instead of guessing why it failed.
    with pytest.raises(api.intake.SubmissionError, match="input kind must be one of"):
        await api.set_step_inputs(DeclaringPool(), "owner", "sub-1", 1,
                                  [{"key": "brief", "label": "x", "kind": "video"}])


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [
    [{"key": "has space", "label": "x"}],              # the key reaches a run's lookup: no spaces
    [{"key": "", "label": "no key"}],                  # the client derives one; a bare empty key is refused
    [{"key": "k" * 65, "label": "too long"}],
])
async def test_a_bad_input_key_is_refused_by_name(bad):
    with pytest.raises(api.intake.SubmissionError, match="letters, digits"):
        await api.set_step_inputs(DeclaringPool(), "owner", "sub-1", 2, bad)


@pytest.mark.asyncio
async def test_inputs_can_be_cleared():
    """`null` means "this step asks for nothing", which is how an author removes a value they no longer want."""
    out = await api.set_step_inputs(DeclaringPool(), "owner", "sub-1", 2, None)
    assert out == {"order": 2, "inputs": []}


@pytest.mark.asyncio
async def test_a_file_input_can_come_inline_outside_a_room(captured):
    """A file input has no room to read from when a run is started from `run_way` or the API, so the caller sends the
    bytes as {name, b64}. They are normalised into the same {name, b64, sha256, size} shape a room upload produces, so
    the executor has one thing to handle either way."""
    import base64
    import hashlib

    pool = FakePool(declared=[(1, [{"key": "brief", "label": "Your source document", "kind": "file"}])])
    raw = b"%PDF real bytes"
    await api.start_run(pool, "u1", "sub-1", inputs={"1.brief": {"name": "brief.pdf",
                                                                  "b64": base64.b64encode(raw).decode()}})
    got = captured["got"]["step_inputs"]["1.brief"]
    assert got["name"] == "brief.pdf"
    assert got["size"] == len(raw)
    assert got["sha256"] == hashlib.sha256(raw).hexdigest()          # the digest of the BYTES, computed server-side
    assert base64.b64decode(got["b64"]) == raw


@pytest.mark.asyncio
async def test_a_room_file_id_outside_a_room_is_refused_by_name(captured):
    """Guessing at a room file from outside the room would write the wrong file. Say so instead."""
    pool = FakePool(declared=[(1, [{"key": "brief", "label": "x", "kind": "file"}])])
    with pytest.raises(api.runs.RunError, match="room upload"):
        await api.start_run(pool, "u1", "sub-1", inputs={"1.brief": {"file_id": "f1"}})
    assert "got" not in captured


@pytest.mark.asyncio
async def test_bad_base64_is_refused_rather_than_stored(captured):
    pool = FakePool(declared=[(1, [{"key": "brief", "label": "x", "kind": "file"}])])
    with pytest.raises(api.runs.RunError, match="not valid base64"):
        await api.start_run(pool, "u1", "sub-1", inputs={"1.brief": {"name": "b.pdf", "b64": "!!!not base64!!!"}})
    assert "got" not in captured


@pytest.mark.asyncio
async def test_editing_a_step_s_inputs_is_not_silently_dropped(monkeypatch):
    """`fix_steps` used to parse each step through `intake.parse`, which has no `inputs` field: an author sending inputs
    with a fix was told it saved while the step kept its OLD inputs. They are now taken out before parsing and written
    through the one writer, after the step is replaced."""
    calls: list[tuple[str, object]] = []

    async def fake_get(pool, sid, owner_id=None):
        return {"id": sid}

    async def fake_replace(pool, sid, owner_id, order, step):
        calls.append(("replace", order))

    async def fake_inputs(pool, owner_id, sid, order, inputs):
        calls.append(("inputs", (order, inputs)))
        return {"order": order, "inputs": inputs}

    async def fake_limit(pool, owner_id):
        return None

    async def fake_reviewed(pool, sid, owner_id, wait):
        return {"id": sid}

    monkeypatch.setattr(api.store, "get", fake_get)
    monkeypatch.setattr(api.store, "replace_step", fake_replace)
    monkeypatch.setattr(api, "set_step_inputs", fake_inputs)
    monkeypatch.setattr(api, "_limit", fake_limit)
    monkeypatch.setattr(api, "_reviewed", fake_reviewed)

    await api.fix_steps(None, "u1", "sub-1", [
        {"order": 1, "kind": "human", "description": "Pick", "inputs": [{"key": "topic", "label": "Which talk?"}]},
        {"order": 2, "kind": "automated", "prompt": "Write"},                    # no inputs: nothing to write
    ])
    assert calls == [("replace", 1), ("replace", 2), ("inputs", (1, [{"key": "topic", "label": "Which talk?"}]))]


def test_an_author_can_read_back_the_inputs_they_declared():
    """`store.get` never selected `inputs`, so GET /v1/goals/submissions/{id} showed none and there was no way to check
    a save landed."""
    import inspect

    from app.submissions import store

    src = inspect.getsource(store.get)
    assert "inputs" in src.split("FROM goal_submission_steps")[0], "the SELECT must include inputs"


def test_a_file_answer_is_shown_by_name_and_its_bytes_never_leave_the_server():
    """`view()` is what the pane renders. A file answer is `{name, b64, sha256, size}`; passing it through put
    the whole document in the run's JSON and made React throw on an object child, which took the room to the
    error boundary. The view shows the name; execution still reads the bytes from `step_inputs`."""
    from app.execution import way_runs

    run = {"step_inputs": {"1.brief": {"name": "brief.pdf", "b64": "JVBERi0=", "sha256": "x", "size": 9},
                           "1.focus": "the ledger"}}
    step = {"order": 1}
    assert way_runs._answers_for_view(run, step) == {"brief": "brief.pdf", "focus": "the ledger"}
    assert way_runs._answers_for(run, step)["brief"]["b64"] == "JVBERi0="

