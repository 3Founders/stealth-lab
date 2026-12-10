"""The WHOLE chain for a Way's inputs, in one test (owner, 2026-12-02: "granular audit ... what is the problem").

Every existing input test hands a dict straight to `input_files` or `with_inputs`, so each unit passes while the chain
between them is broken. This file runs the chain the way a run does:

    resolve_supplied  ->  way_runs.step_inputs  ->  _answers_for  ->  with_inputs  (the prompt)
                                                                ->  input_files   (the workspace)

and asserts what the step actually receives. It is the test that should have existed when files were added: the bug it
catches (`inputs_for_step` stringified every value) made a file input paste its base64 into the prompt and write no file
at all, and every unit test stayed green.
"""
from __future__ import annotations

import base64
import asyncio
import hashlib

import pytest

from app.execution import way_runs
from app.services import room_runs as rr

PDF = b"%PDF-1.4\n\x00\x01\x02 real binary bytes"
TOPIC = "the ledger talk"


def _run(supplied: dict) -> dict:
    """A run row as the executor holds it, with this step's inputs frozen on it (what `way_runs.start` stores)."""
    return {"id": "run-1", "way_id": "11111111-1111-1111-1111-111111111111", "input": "", "outputs": [], "error": "",
            "waiting": None, "mode": "headless", "next_step": 1, "step_inputs": supplied,
            "sandbox": {"unavailable": "test"}}


STEP = {"order": 1, "kind": "prompt", "prompt": "Write the script",
        "inputs": [{"key": "topic", "label": "Which talk?", "kind": "text"},
                   {"key": "brief", "label": "Your source document", "kind": "file"}]}


def _frozen() -> dict:
    """What `resolve_supplied` produces for a room upload: {name, b64, sha256, size}, keyed "{step}.{key}"."""
    return {"1.brief": {"name": "brief.pdf", "b64": base64.b64encode(PDF).decode("ascii"),
                        "sha256": hashlib.sha256(PDF).hexdigest(), "size": len(PDF)},
            "1.topic": TOPIC}


def test_an_answer_reaches_the_prompt():
    answers = way_runs._answers_for(_run(_frozen()), STEP)
    assert answers["topic"] == TOPIC
    assert TOPIC in rr.with_inputs(STEP, answers)["prompt"]


def test_a_file_reaches_the_workspace_as_its_real_bytes():
    """The failure this file exists for: `input_files` returned {} for a resolved upload, so a step that opens
    `brief.pdf` found nothing."""
    answers = way_runs._answers_for(_run(_frozen()), STEP)
    files = rr.input_files(STEP, answers)
    assert files == {"brief.pdf": PDF}
    assert isinstance(files["brief.pdf"], bytes)


def test_a_file_never_pastes_its_base64_into_the_prompt():
    """`with_inputs` is written to point at the file instead. That guard only works if the answer is still a mapping by
    the time it runs -- which it was not, because `_answers_for` had already stringified it."""
    answers = way_runs._answers_for(_run(_frozen()), STEP)
    prompt = rr.with_inputs(STEP, answers)["prompt"]
    assert "brief.pdf" in prompt
    assert base64.b64encode(PDF).decode("ascii") not in prompt, "the whole base64 blob must not be in the prompt"
    assert hashlib.sha256(PDF).hexdigest() not in prompt, "nor the digest"
    assert f"{len(PDF)} bytes" in prompt


def test_a_blank_answer_is_still_dropped():
    """The old behaviour that mattered: a whitespace-only answer is not an answer."""
    run = _run({"1.topic": "   ", "1.brief": _frozen()["1.brief"]})
    answers = way_runs._answers_for(run, STEP)
    assert "topic" not in answers
    assert "brief" in answers


def test_only_this_step_s_answers_are_seen():
    run = _run({"1.topic": "mine", "2.topic": "theirs"})
    assert way_runs._answers_for(run, STEP)["topic"] == "mine"
    assert "topic" not in way_runs._answers_for(run, {**STEP, "order": 3})


class Sandbox:
    """Stands in for Agent37 just far enough to capture what `_write_supplied` writes into the workspace.

    The real function is exercised; only the network client behind it is faked, so the test covers the actual call,
    the actual `input_files` result and the actual bytes handed to `write_file`.
    """

    def __init__(self) -> None:
        self.written: dict[str, bytes] = {}

    async def ensure(self, pool, run, a37):          # noqa: ARG002
        return "inst-1"

    async def write_file(self, a37, iid, path, body):  # noqa: ARG002
        name = path.rsplit("/", 1)[-1]
        self.written[name] = body


@pytest.fixture
def sandbox(monkeypatch):
    from app.execution import run_sandbox

    box = Sandbox()

    async def fake_ensure(pool, run, a37):           # noqa: ARG001
        return "inst-1"

    async def fake_write_file(a37, iid, path, body):  # noqa: ARG001
        box.written[path.rsplit("/", 1)[-1]] = body

    class FakeA37:
        async def aclose(self):
            return None

    monkeypatch.setattr(run_sandbox, "ensure", fake_ensure)
    monkeypatch.setattr(run_sandbox, "write_file", fake_write_file)
    monkeypatch.setattr(run_sandbox, "Agent37", lambda: FakeA37())
    monkeypatch.setattr(run_sandbox, "WORK", "work")
    return box


def test_write_supplied_puts_the_file_on_disk(sandbox):
    """`_write_supplied` was stubbed out of every test, so the workspace write had never actually run. This runs it."""
    run = _run(_frozen())
    asyncio.run(way_runs._write_supplied(None, run, STEP))
    assert sandbox.written == {"brief.pdf": PDF}


def test_a_tool_step_is_not_told_a_file_is_where_it_cannot_look():
    """A tool step runs through the MCP gateway on kell's server, which never sees the sandbox's working directory.
    Text answers reach it; a file input cannot, so it is named rather than promised at a path that has nothing in it."""
    answers = way_runs._answers_for(_run(_frozen()), STEP)
    tool_prompt = rr.with_inputs({**STEP, "kind": "tool"}, answers)["prompt"]
    assert TOPIC in tool_prompt
    assert "brief.pdf" in tool_prompt
    assert "in the working directory" not in tool_prompt


def test_opening_human_intake_auto_completes_and_carries_uploaded_files():
    """An opening human intake step whose inputs were already supplied at Start auto-completes without popping a
    duplicate 'Waiting on you' dialog, and attaches uploaded files to run['additions'] so step 2+ finds them."""
    run = {**_run(_frozen()), "plan": [{**STEP, "kind": "human", "title": "Attach the document", "description": "Attach"}],
           "next_step": 1, "status": "running", "owner_id": "u-1"}

    class Pool:
        async def execute(self, sql, *args):
            return None

    out = asyncio.run(way_runs.advance(Pool(), run))
    assert out["status"] == "done"
    assert len(run["outputs"]) == 1
    assert "brief.pdf" in run["outputs"][0]["output"]
    assert any(
        f["name"] == "brief.pdf"
        for a in run.get("additions", [])
        for f in a.get("files", [])
    )


def test_a_human_step_is_shown_the_answers_the_run_was_started_with():
    """A later manual/review step (after prior output exists) still pauses and is shown the values it depends on."""
    step2 = {**STEP, "order": 2, "kind": "human", "title": "Review the talk", "description": "Review the talk"}
    frozen2 = {f"2.{k.split('.', 1)[1]}": v for k, v in _frozen().items()}
    run = {
        **_run(frozen2),
        "plan": [
            {"order": 1, "kind": "prompt", "title": "Draft", "description": "Draft"},
            step2,
        ],
        "outputs": [{"order": 1, "title": "Draft", "actor": "kell", "output": "Draft text"}],
        "next_step": 2,
        "status": "running",
    }

    class Pool:
        """`advance` saves the run as it goes; the human branch writes nothing that this test inspects."""
        async def execute(self, sql, *args):
            return None

    out = asyncio.run(way_runs.advance(Pool(), run))
    assert out["status"] == "waiting_human"
    assert out["waiting_on"]["given"] == {"topic": TOPIC, "brief": "brief.pdf"}
