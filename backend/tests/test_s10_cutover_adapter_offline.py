"""S10 kernel cutover adapter: room/run wiring, file blob refs, and the Guided-Deck projection."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json

import pytest

from app.execution import way_runs
from app.services import room_runs


class _Resp:
    def __init__(self, body, status=200):
        self.status_code = status
        self.content = json.dumps(body).encode()
        self.text = json.dumps(body)

    def json(self):
        return json.loads(self.content)


class _Client:
    def __init__(self, created="run-abc"):
        self.calls = []
        self.created = created

    async def post(self, url, json=None, headers=None, content=None):
        self.calls.append({"url": url, "json": json, "content": content})
        if url.endswith("/api/rooms"):
            return _Resp({"run_id": self.created})
        return _Resp({"sha256": "x"})


class _Pool:
    def __init__(self, *, updated: int = 0):
        self.updated = updated
        self.executed = []
        self.queried = []

    async def fetchval(self, sql, *args):
        self.queried.append((sql, args))
        return self.updated

    async def fetchrow(self, sql, *args):
        return None

    async def execute(self, sql, *args):
        self.executed.append((sql, args))
        return "OK"


def test_kernel_start_sets_room_pointer_seeds_plan_and_passes_blob_refs(monkeypatch):
    from app.api import room_canvas
    from app.services import procedure_billing

    client = _Client()
    monkeypatch.setattr(room_canvas, "_client", lambda: client)
    monkeypatch.setattr(room_canvas, "subject_token", lambda *a, **k: "signed")
    monkeypatch.setattr(room_canvas, "_internal_token", lambda: "internal")

    async def doc(_pool, **kw):
        return "# Way\n## Steps\n1. [Do it][model][auto]\n"

    async def needed(_pool, **kw):
        return []

    async def purchase(_pool, **kw):
        return "22222222-2222-2222-2222-222222222222"

    async def way(_pool, _id, _owner):
        return {"id": "33333333-3333-3333-3333-333333333333"}

    async def expand(_pool, _way, _owner):
        return [{"order": 1, "title": "Do it", "executor": "model"}]

    async def attach(_pool, _plan):
        return None

    monkeypatch.setattr(room_runs, "_kernel_document", doc)
    monkeypatch.setattr(room_runs, "inputs_needed", needed)
    monkeypatch.setattr(procedure_billing, "paid_purchase_id", purchase)
    monkeypatch.setattr(way_runs, "_way", way)
    monkeypatch.setattr(way_runs, "expand", expand)
    monkeypatch.setattr(way_runs.step_checks, "attach", attach)

    payload = base64.b64encode(b"hello kernel").decode()
    digest = hashlib.sha256(b"hello kernel").hexdigest()
    pool = _Pool(updated=0)
    out = asyncio.run(room_runs._start_on_kernel(
        pool, room_id="room-1", submission_id="sub-1",
        parent="33333333-3333-3333-3333-333333333333",
        supplied={"1.brief": "make it", "1.doc": {"name": "brief.txt", "b64": payload}},
        owner_id="owner-1", summary="make it", paid=True))

    assert out["execution"] == "kernel" and out["run_id"] == "abc"
    created = next(c for c in client.calls if c["url"].endswith("/api/rooms"))
    assert created["json"]["initial_fields"]["brief"] == "make it"
    assert created["json"]["initial_fields"]["doc"] == f"bb:sha256/{digest}"
    assert "1.brief" not in created["json"]["initial_fields"]
    assert "1.doc" not in created["json"]["initial_fields"]
    blob = next(c for c in client.calls if c["url"].endswith("/blobs"))
    assert blob["content"] == b"hello kernel"

    inserts = [sql for sql, _ in pool.executed if "INSERT INTO way_runs" in sql]
    assert inserts, "a product way_runs row is written when the kernel returned a new id"
    insert_args = next(args for sql, args in pool.executed if "INSERT INTO way_runs" in sql)
    plan = json.loads(insert_args[7])
    assert plan == [{"order": 1, "title": "Do it", "executor": "model"}]
    room_update = next((args for sql, args in pool.executed if "UPDATE rooms SET way_run_id" in sql), None)
    assert room_update == ("room-1", "run-abc")


def test_kernel_start_does_not_fake_seed_an_omitted_optional_input(monkeypatch):
    """S10 §3.9: an optional input the buyer skipped is absent from `initial_fields`, not `""`.

    The kernel reads `$.seed_doc?` as null, so Step 1 still auto-completes; seeding `""` only put
    dead rows on the blackboard (and into every prompt) that the Workspace Inspector showed.
    """
    from app.api import room_canvas
    from app.services import procedure_billing

    client = _Client()
    monkeypatch.setattr(room_canvas, "_client", lambda: client)
    monkeypatch.setattr(room_canvas, "subject_token", lambda *a, **k: "signed")
    monkeypatch.setattr(room_canvas, "_internal_token", lambda: "internal")

    async def doc(_pool, **kw):
        return "# Way\n## Steps\n1. [Do it][human][human:self]\n"

    async def needed(_pool, **kw):
        return [
            {"step": 1, "key": "topic", "kind": "text", "required": True},
            {"step": 1, "key": "seed_doc", "kind": "file", "required": False},
        ]

    async def purchase(_pool, **kw):
        return None

    async def way(_pool, _id, _owner):
        return {"id": "33333333-3333-3333-3333-333333333333"}

    async def expand(_pool, _way, _owner):
        return []

    async def attach(_pool, _plan):
        return None

    monkeypatch.setattr(room_runs, "_kernel_document", doc)
    monkeypatch.setattr(room_runs, "inputs_needed", needed)
    monkeypatch.setattr(procedure_billing, "paid_purchase_id", purchase)
    monkeypatch.setattr(way_runs, "_way", way)
    monkeypatch.setattr(way_runs, "expand", expand)
    monkeypatch.setattr(way_runs.step_checks, "attach", attach)

    # A client that still sends the blank optional: the adapter must not turn it into a row either.
    asyncio.run(room_runs._start_on_kernel(
        _Pool(), room_id="room-1", submission_id="sub-1",
        parent="33333333-3333-3333-3333-333333333333",
        supplied={"1.topic": "make it", "1.seed_doc": ""},
        owner_id="owner-1", summary="make it", paid=False))

    created = next(c for c in client.calls if c["url"].endswith("/api/rooms"))
    initial = created["json"]["initial_fields"]
    assert initial["topic"] == "make it"
    assert "seed_doc" not in initial, initial
    assert "seed_doc_text" not in initial, initial


def _run():
    return {"id": "r1", "room_key": "run-abc", "status": "running", "plan": [], "outputs": [],
            "step_records": [], "waiting": None, "error": "", "owner_id": "owner-1",
            "way_id": "way-1", "mode": "headless", "input": "", "step_inputs": {}, "retries": {},
            "next_step": 1, "started_at": None, "finished_at": None}


def test_a_human_pause_projects_into_waiting_human_and_the_deck():
    run = _run()
    way_runs.project_kernel(run, {
        "room_status": "RUNNING", "status": "RUNNING", "last_error": None,
        "steps": [
            {"coord": "1.1", "label": "Draft", "status": "DONE", "detail": {"output": "first draft"}},
            {"coord": "2.1", "label": "Approve", "status": "SUSPENDED", "detail": {}},
        ],
        "pause": {"kind": "human", "coord": "2.1", "callback_id": "cb-1"},
        "outputs_json": None,
    })
    assert run["status"] == "waiting_human"
    assert run["outputs"][0]["output"] == "first draft"
    assert run["waiting"]["order"] == 2 and run["waiting"]["title"] == "Approve"
    assert run["plan"][0]["order"] == 1 and run["plan"][0]["title"] == "Draft"


@pytest.mark.parametrize("room_status,expected", [("VERIFIED", "done"), ("ROLLED_BACK", "failed")])
def test_terminal_kernel_status_maps_to_done_and_failed(room_status, expected):
    run = _run()
    way_runs.project_kernel(run, {"room_status": room_status, "status": room_status,
                                  "last_error": "boom", "steps": [], "pause": None})
    assert run["status"] == expected
    if expected == "failed":
        assert run["error"] == "boom"


def test_a_tool_job_pause_is_a_running_run_with_a_status_note():
    run = _run()
    way_runs.project_kernel(run, {"room_status": "WAITING_TOOL_JOB", "status": "RUNNING",
                                  "pause": {"kind": "tool_job", "coord": "2.1", "job_id": "job-1"},
                                  "steps": [{"coord": "2.1", "label": "Render", "status": "SUSPENDED"}]})
    assert run["status"] == "running"
    assert run["kernel_status_note"] == "waiting_tool_job"


def test_view_uses_the_projected_kernel_state(monkeypatch):
    run = _run()
    snap = {"room_status": "RUNNING", "status": "RUNNING", "pause": {"kind": "human", "coord": "1.1"},
            "steps": [{"coord": "1.1", "label": "Draft", "status": "SUSPENDED", "detail": {}}]}

    async def load(_pool, _rid, _owner):
        return run

    async def snapshot(_pool, _run):
        return snap

    monkeypatch.setattr(way_runs, "_load", load)
    monkeypatch.setattr(way_runs, "kernel_snapshot", snapshot)
    out = asyncio.run(way_runs.get("pool", "r1", owner_id="owner-1"))
    assert out["execution"] == "kernel"
    assert out["status"] == "waiting_human"
    assert out["waiting_on"]["order"] == 1



@pytest.mark.asyncio
async def test_kernel_document_scales_ceiling_for_many_steps():
    class _ManyStepPool:
        async def fetchval(self, *_args):
            return None

        async def fetchrow(self, *_args):
            return {"goal_name": "Create an audited academic research talk with slides and speaker script"}

        async def fetch(self, *_args):
            rows = [{"step_order": 1, "kind": "human", "title": "Upload paper", "description": "", "prompt": "", "locator": None, "inputs": [{"key": "paper", "kind": "file"}]}]
            for i in range(2, 13):
                rows.append({"step_order": i, "kind": "automated", "title": f"Step {i}", "description": "", "prompt": f"Do {i}", "locator": None, "inputs": []})
            return rows

    doc = await room_runs._kernel_document(_ManyStepPool(), submission_id="00000000-0000-0000-0000-000000000001", parent="00000000-0000-0000-0000-000000000002")
    assert "max_cost_inr: 110" in doc


@pytest.mark.asyncio
async def test_kernel_document_compiles_tool_steps_and_sanitizes_undeclared_vars():
    class _ToolPool:
        async def fetchval(self, *_args):
            return None

        async def fetchrow(self, *_args):
            return {"goal_name": "Multi-Source Research"}

        async def fetch(self, *_args):
            return [
                {"step_order": 1, "kind": "human", "title": "Topic", "description": "", "prompt": "",
                 "locator": None, "inputs": [{"key": "topic", "kind": "text"}]},
                {"step_order": 2, "kind": "automated", "title": "Search Exa", "description": "", "prompt": "Search",
                 "locator": '{"type": "tool", "value": "tool://11111111-1111-1111-1111-111111111111/web_search_exa"}',
                 "inputs": []},
                {"step_order": 3, "kind": "automated", "title": "Audit", "description": "",
                 "prompt": "Audit {{exa_results}} for {{topic}}.",
                 "locator": None, "inputs": []},
            ]

    doc = await room_runs._kernel_document(_ToolPool(), submission_id="sub-1", parent="proc-1")
    assert "2. [Search Exa](tool://11111111-1111-1111-1111-111111111111/web_search_exa)" in doc
    assert "{{exa_results}}" not in doc
    assert "{{topic}}" in doc
    assert "{{step_2}}" in doc


@pytest.mark.asyncio
async def test_kernel_document_marks_optional_inputs_with_a_trailing_question_mark():
    """S10 §3.9: `required: false` is emitted as `$.key?` everywhere the key is read or written."""
    class _OptionalPool:
        async def fetchval(self, *_args):
            return None

        async def fetchrow(self, *_args):
            return {"goal_name": "Optional inputs"}

        async def fetch(self, *_args):
            return [
                {"step_order": 1, "kind": "human", "title": "Your goal", "description": "", "prompt": "",
                 "locator": None,
                 "inputs": [{"key": "topic", "kind": "text", "required": True},
                            {"key": "seed_doc", "kind": "file", "required": False}]},
                {"step_order": 2, "kind": "automated", "title": "Draft", "description": "",
                 "prompt": "Draft {{topic}} from {{seed_doc_text}}.", "locator": None, "inputs": []},
                {"step_order": 3, "kind": "automated", "title": "Send", "description": "", "prompt": "Send",
                 "locator": '{"type": "tool", "value": "tool://11111111-1111-1111-1111-111111111111/send"}',
                 "inputs": []},
            ]

    doc = await room_runs._kernel_document(_OptionalPool(), submission_id="sub-1", parent="proc-1")
    # The buyer's own step reads and writes both keys; only the optional one carries `?`.
    assert "inputs: { topic: $.topic, seed_doc: $.seed_doc? }" in doc
    assert "outputs: { topic: $.topic, seed_doc: $.seed_doc? }" in doc
    # A required key stays strict, so a typo still fails loudly.
    assert "topic: $.topic?" not in doc
    # Downstream model and tool steps read the optional file's extracted text optionally too.
    assert "seed_doc_text: $.seed_doc_text?" in doc
    assert doc.count("seed_doc_text: $.seed_doc_text?") == 2


@pytest.mark.asyncio
async def test_kernel_document_compiles_a_nested_way_step():
    """S10 §3.10: a step whose locator is another Way compiles to `[procedure][db://procedures/<id>]`."""
    class _NestedPool:
        async def fetchval(self, *_args):
            return None

        async def fetchrow(self, *_args):
            return {"goal_name": "Outer Way"}

        async def fetch(self, *_args):
            return [
                {"step_order": 1, "kind": "human", "title": "Topic", "description": "", "prompt": "",
                 "locator": None,
                 "inputs": [{"key": "topic", "kind": "text", "required": True},
                            {"key": "seed_doc", "kind": "file", "required": False}]},
                {"step_order": 2, "kind": "automated", "title": "Run the inner Way", "description": "",
                 "prompt": "",
                 "locator": '{"type": "procedure", "value": "db://procedures/11111111-1111-1111-1111-111111111111"}',
                 "inputs": []},
                {"step_order": 3, "kind": "automated", "title": "Summarise", "description": "",
                 "prompt": "Summarise", "locator": None, "inputs": []},
            ]

    doc = await room_runs._kernel_document(_NestedPool(), submission_id="sub-1", parent="proc-1")
    assert "2. [Run the inner Way][procedure][db://procedures/11111111-1111-1111-1111-111111111111]" in doc
    # The child's whole output object comes back to the parent (not a single key it may not have).
    assert "outputs: { step_2: $ }" in doc
    # The child sees the buyer's answers; the optional file's text stays optional.
    assert "topic: $.topic, seed_doc_text: $.seed_doc_text?" in doc
    # And the next step can read what the child returned.
    assert "step_2: $.step_2" in doc


@pytest.mark.asyncio
async def test_live_run_preserves_room_key_and_resume_hits_kernel_callback(monkeypatch):
    class _ResumePool:
        async def fetchrow(self, sql, *args):
            if "FROM way_runs" in sql:
                return {
                    "id": "3ee9e31e-51ec-417d-a117-09d754335318",
                    "status": "suspended",
                    "next_step": 1,
                    "owner_id": "owner-1",
                    "waiting": None,
                    "error": "",
                    "step_records": "[]",
                    "retries": "{}",
                    "continues": 0,
                    "addition_seq": 0,
                    "plan": "[]",
                    "outputs": "[]",
                    "step_inputs": '{"1.topic": "workflows", "1.audience": "Casual"}',
                    "room_key": "run-3ee9e31e-51ec-417d-a117-09d754335318",
                }
            if "FROM way_run_callbacks" in sql:
                return {"coord": "1", "callback_id": "cb-123"}
            if "FROM goal_submission_steps" in sql:
                return {"inputs": [{"key": "topic", "kind": "text"},
                                   {"key": "seed_doc", "kind": "file", "required": False}]}
            return None

        async def fetchval(self, sql, *args):
            if "FROM rooms" in sql:
                return "sub-1"
            return None

    calls = []

    async def fake_kernel_call(method, path, *, json_body=None, subject=None, **_kw):
        calls.append({"method": method, "path": path, "json": json_body, "subject": subject})
        return _Resp({"status": "running"}, 200)

    from app.api import room_canvas

    monkeypatch.setattr(room_canvas, "_kernel_call", fake_kernel_call)
    pool = _ResumePool()
    live = await room_runs._live_run(pool, "01a26250-228c-7038-887a-e2e535e98c17")
    assert live["room_key"] == "run-3ee9e31e-51ec-417d-a117-09d754335318"

    out = await room_runs.resume(pool, room_id="01a26250-228c-7038-887a-e2e535e98c17", note="go", owner_id="owner-1")
    assert out["state"] == "running"
    assert len(calls) == 1
    assert calls[0]["path"] == "/api/rooms/run-3ee9e31e-51ec-417d-a117-09d754335318/steps/1/human-callback"
    assert calls[0]["json"]["callback_id"] == "cb-123"
    assert calls[0]["json"]["payload"]["topic"] == "workflows"
    assert "seed_doc" not in calls[0]["json"]["payload"], \
        "an optional field the person left blank is not backfilled into the answer"
