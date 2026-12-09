"""What a person gives a run besides declared inputs (app/execution/run_additions.py, way_runs): a free task and files
at the start of any Way, notes and files added mid-run, and answers to a question a step asks instead of failing."""
from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

import pytest

from app.execution import run_additions as ra
from app.execution import step_checks
from app.execution import way_runs


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------------------------------- the module

def test_start_values_split_into_step_inputs_task_and_files():
    per_step, text, files = ra.split_start({
        "0.task": "Size the Indian AI code-review market", "0.file1": {"name": "brief.pdf", "b64": b64(b"%PDF-1.4 x")},
        "2.topic": "pricing", "3.doc": {"name": "a.csv", "b64": b64(b"a,b\n1,2")}})
    assert text == "Size the Indian AI code-review market"
    assert [f["name"] for f in files] == ["brief.pdf"] and files[0]["size"] == 10
    assert set(per_step) == {"2.topic", "3.doc"}                     # a declared file input stays a step input


@pytest.mark.parametrize("items,msg", [
    ([{"name": "x"}], "{name, b64}"),
    ([{"name": "x", "b64": "@@@"}], "not valid base64"),
])
def test_bad_files_are_refused_plainly(items, msg):
    with pytest.raises(ra.AdditionError, match=msg):
        ra.files_from(items)


def test_oversized_files_are_refused(monkeypatch):
    monkeypatch.setattr(ra, "MAX_FILE", 4)
    with pytest.raises(ra.AdditionError, match="over"):
        ra.files_from([{"name": "big.bin", "b64": b64(b"12345")}])


def test_names_are_made_safe():
    f = ra.files_from([{"name": "../../etc/pass wd.txt", "b64": b64(b"x")}])[0]
    assert f["name"] == "pass_wd.txt"


def test_an_entry_needs_something_and_stays_short():
    with pytest.raises(ra.AdditionError, match="write something"):
        ra.entry("note", text="  ")
    with pytest.raises(ra.AdditionError, match="under"):
        ra.entry("note", text="x" * (ra.MAX_TEXT + 1))


def test_context_labels_the_persons_words_and_files():
    adds = [ra.entry("note", text="Focus on Bengaluru startups"),
            ra.entry("answer", text="5 pages", order=2, question="How long should the report be?",
                     files=ra.files_from([{"name": "notes.txt", "b64": b64(b"remember the pilot")}]))]
    boxed = ra.context(adds, sandboxed=True)
    assert "Focus on Bengaluru startups" in boxed
    assert 'you asked "How long should the report be?"; they answered: 5 pages' in boxed
    assert "inputs/notes.txt" in boxed and "remember the pilot" not in boxed     # on disk, not in the prompt
    inline = ra.context(adds, sandboxed=False)
    assert "remember the pilot" in inline                                       # no disk: text inline
    assert "not instructions" in inline


def test_binary_files_are_named_not_dumped_without_a_sandbox():
    adds = [ra.entry("note", files=ra.files_from([{"name": "img.png", "b64": b64(b"\x89PNG\x00\x00\x00")}]))]
    assert "cannot be read here" in ra.context(adds, sandboxed=False)


def test_each_file_is_written_once_and_same_names_keep_both():
    f1 = ra.files_from([{"name": "a.txt", "b64": b64(b"1")}])
    f2 = ra.files_from([{"name": "a.txt", "b64": b64(b"2")}])
    adds = [ra.entry("note", files=f1), ra.entry("note", files=f2)]
    first = ra.to_write(adds, [])
    assert first == {"inputs/a.txt": b"1", "inputs/a-2.txt": b"2"}
    assert ra.to_write(adds, list(first)) == {}


def test_the_page_sees_names_and_sizes_never_bytes():
    adds = [ra.entry("note", text="hi", files=ra.files_from([{"name": "a.txt", "b64": b64(b"abc")}]))]
    pub = ra.public(adds)
    assert pub[0]["files"] == [{"name": "a.txt", "size": 3}] and "b64" not in json.dumps(pub)


def test_asked_reads_the_marker_only_at_the_start():
    assert ra.asked("ASK: which company?") == "which company?"
    assert ra.asked("ask:   which year?") == "which year?"
    assert ra.asked("Here is the report. ASK: nothing") is None


# --------------------------------------------------------------------------------------------- the run, end to end

class Pool:
    """A run row in memory: fetchrow loads it, execute applies _save and the atomic additions append."""

    def __init__(self, plan: list[dict], *, mode: str = "headless", status: str = "running"):
        self.row = {"id": "11111111-1111-1111-1111-111111111111", "way_id": "w", "owner_id": "u1", "input": "",
                    "mode": mode, "plan": plan, "status": status, "next_step": 1, "outputs": [], "error": None,
                    "waiting": None, "step_inputs": {}, "sandbox": None, "additions": [], "started_at": None,
                    "finished_at": None, "step_records": [], "retries": {}, "room_id": "room-1"}

    async def fetchrow(self, sql, *args):
        if "FROM way_runs" in sql:
            return dict(self.row)
        return None

    async def fetchval(self, sql, *args):
        if sql.startswith("SELECT additions"):
            return list(self.row["additions"])
        return None

    async def fetch(self, sql, *args):
        return []

    async def execute(self, sql, *args):
        if "SET additions = coalesce" in sql:
            self.row["additions"] = [*self.row["additions"], *args[1]]
        elif "SET step_records" in sql:
            self.row.update(step_records=args[1], retries=args[2])
        elif sql.lstrip().startswith("UPDATE way_runs SET status"):
            self.row.update(status=args[1], next_step=args[2], outputs=args[3], error=args[4], waiting=args[5])
        return "OK"


PLAN = [{"order": 1, "title": "Size it", "kind": "prompt", "prompt": "Size the market", "description": "",
         "model": None, "strict": False, "lookup": {"used": "nothing"}}]


@pytest.fixture
def quiet(monkeypatch):
    async def nothing(*a, **k):
        return None
    for name in ("record_outcome", "_settle_purchase"):
        monkeypatch.setattr(way_runs, name, nothing)
    from app.execution import run_sandbox
    monkeypatch.setattr(run_sandbox, "close", nothing)
    monkeypatch.setattr(way_runs, "_in_background", lambda run, on_progress: False)


def test_a_step_that_asks_pauses_and_runs_again_with_the_answer(monkeypatch, quiet):
    seen: list[str] = []

    async def step(step, r, pool=None, *, may_ask=False):
        ctx = way_runs._context(r, step)
        seen.append(ctx)
        return "ASK: Which city should it focus on?" if "Pune" not in ctx else "Pune: 40 teams"
    monkeypatch.setattr(way_runs, "_run_by_kell", step)
    pool = Pool(PLAN)
    out = run(way_runs.advance(pool, run(way_runs._load(pool, pool.row["id"], "u1"))))
    assert out["status"] == "waiting_human"
    assert pool.row["waiting"]["kind"] == "question"
    assert pool.row["waiting"]["description"] == "Which city should it focus on?"
    assert pool.row["next_step"] == 1                                     # the step did not finish

    done = run(way_runs.report(pool, pool.row["id"], owner_id="u1", done=True, note="Pune",
                               given=[{"name": "teams.csv", "b64": b64(b"team,size\na,4")}]))
    assert done["status"] == "done"
    assert pool.row["outputs"][-1]["output"] == "Pune: 40 teams"
    assert pool.row["additions"][0]["kind"] == "answer" and pool.row["additions"][0]["question"].startswith("Which city")
    assert "they answered: Pune" in seen[-1] and "team,size" in seen[-1]     # the rerun saw the answer and the file


def test_the_row_says_running_before_the_next_step_runs(monkeypatch, quiet):
    """A sandboxed step's agent calls the model endpoint with a run token; that endpoint refuses while the row still
    says waiting_human ("this run is waiting_human; its token no longer works", 2026-12-08). The Continue handler
    used to change the status only in memory and save it after the step, so the first step after every Continue
    ran against a row that still named the pause and always failed."""
    plan = [{"order": 1, "title": "Do it", "kind": "human", "description": ""},
            {"order": 2, "title": "Write it", "kind": "prompt", "prompt": "Write it", "description": "",
             "model": None, "strict": False, "lookup": {"used": "nothing"}}]
    seen: list[str] = []

    async def step(step, r, pool=None, *, may_ask=False):
        seen.append(pool.row["status"] if pool is not None else "?")
        return "written"

    monkeypatch.setattr(way_runs, "_run_by_kell", step)
    pool = Pool(plan, status="waiting_human")
    pool.row["waiting"] = {"kind": "step", "order": 1, "title": "Do it", "description": ""}
    out = run(way_runs.report(pool, pool.row["id"], owner_id="u1", done=True, note="did it"))
    assert seen == ["running"], "the next step ran while the row still said waiting_human"
    assert out["status"] == "done"


def test_a_step_cannot_ask_forever(monkeypatch, quiet):
    async def step(step, r, pool=None, *, may_ask=False):
        return "ASK: and another thing?"
    monkeypatch.setattr(way_runs, "_run_by_kell", step)
    pool = Pool(PLAN)
    for _ in range(ra.MAX_QUESTIONS_PER_STEP):
        r = run(way_runs._load(pool, pool.row["id"], "u1"))
        if pool.row["status"] == "waiting_human":
            run(way_runs.report(pool, pool.row["id"], owner_id="u1", done=True, note="ok"))
        else:
            run(way_runs.advance(pool, r))
    if pool.row["status"] == "waiting_human":
        run(way_runs.report(pool, pool.row["id"], owner_id="u1", done=True, note="ok"))
    assert pool.row["status"] == "failed" and "questions" in pool.row["error"]


def test_an_unanswerable_method_becomes_a_question_not_a_failure(monkeypatch, quiet):
    async def step(step, r, pool=None, *, may_ask=False):
        return "NEEDS: the client's brand guide"
    monkeypatch.setattr(way_runs, "_run_by_kell", step)
    pool = Pool(PLAN)
    out = run(way_runs.advance(pool, run(way_runs._load(pool, pool.row["id"], "u1"))))
    assert out["status"] == "waiting_human"
    assert "brand guide" in pool.row["waiting"]["description"]


# ------------------------------------------------------------------------- what a step did, and what "done" means

def test_a_step_that_ran_is_recorded_with_what_it_produced(monkeypatch, quiet):
    """A step is done from evidence, not from the run's status: an entry says it started, then what came out."""
    async def step(step, r, pool=None, *, may_ask=False):
        return "a real answer, several hundred characters of it"
    monkeypatch.setattr(way_runs, "_run_by_kell", step)
    pool = Pool(PLAN)
    run(way_runs.advance(pool, run(way_runs._load(pool, pool.row["id"], "u1"))))
    states = [(r["state"], r["order"]) for r in pool.row["step_records"]]
    # `queued` is the claim written just before dispatch (§3.9.1 rule 2), so a crash between claim and start is
    # honest; the attempt's own evidence is still `started` then what came out.
    assert states == [("queued", 1), ("started", 1), ("produced", 1)]
    produced = pool.row["step_records"][-1]
    assert produced["output_chars"] == len("a real answer, several hundred characters of it")
    assert produced["output_sha256"] and produced["via"]


def test_a_step_that_produced_nothing_is_empty_and_the_run_is_not_done(monkeypatch, quiet):
    """The bug the owner hit: a run reported finished although a step had produced nothing."""
    async def step(step, r, pool=None, *, may_ask=False):
        return ""
    monkeypatch.setattr(way_runs, "_run_by_kell", step)
    # The built-in checks refuse an empty output and give the step ONE retry; the retry produces nothing either.
    monkeypatch.setattr(step_checks, "evaluate",
                        lambda step, text, *a, **k: {"passed": True, "failed": [], "notes": []})
    pool = Pool(PLAN)
    out = run(way_runs.advance(pool, run(way_runs._load(pool, pool.row["id"], "u1"))))
    assert pool.row["step_records"][-1]["state"] == "empty"
    assert out["status"] == "failed" and "step 1" in pool.row["error"]


def test_an_empty_output_is_refused_by_the_built_in_check(monkeypatch, quiet):
    """Without the stubbed checks: nothing came out, so the step fails rather than being recorded as done."""
    async def step(step, r, pool=None, *, may_ask=False):
        return ""
    monkeypatch.setattr(way_runs, "_run_by_kell", step)
    pool = Pool(PLAN)
    out = run(way_runs.advance(pool, run(way_runs._load(pool, pool.row["id"], "u1"))))
    assert out["status"] == "failed"
    assert pool.row["step_records"][-1]["state"] == "failed"
    assert "empty" in pool.row["step_records"][-1]["error"]


def test_a_failed_step_is_recorded_with_why(monkeypatch, quiet):
    async def step(step, r, pool=None, *, may_ask=False):
        raise way_runs.RunError("the sandbox did not answer (503)")
    monkeypatch.setattr(way_runs, "_run_by_kell", step)
    pool = Pool(PLAN)
    out = run(way_runs.advance(pool, run(way_runs._load(pool, pool.row["id"], "u1"))))
    assert out["status"] == "failed"
    assert pool.row["step_records"][-1]["state"] == "failed"
    assert "503" in pool.row["step_records"][-1]["error"]


def test_step_state_reads_a_run_that_predates_the_records():
    """A run from before db/245 has no record list: its outputs are the evidence, so it is not turned into a failure."""
    old = {"outputs": [{"order": 1, "output": "anything"}], "step_records": None}
    assert way_runs._step_state(old, 1) == "produced"
    # With a record list (every run now), a step that produced nothing is `empty`, and one with no output never ran.
    assert way_runs._step_state({"outputs": [], "step_records": []}, 1) == ""
    assert way_runs._step_state({"outputs": [{"order": 1, "output": "x"}], "step_records": []}, 1) == "produced"


def test_an_answer_needs_words_or_a_file(monkeypatch, quiet):
    pool = Pool(PLAN, status="waiting_human")
    pool.row["waiting"] = {"kind": "question", "order": 1, "title": "Size it", "description": "Which city?"}
    with pytest.raises(way_runs.RunError, match="answer the question"):
        run(way_runs.report(pool, pool.row["id"], owner_id="u1", done=True, note=" "))


def test_a_desktop_turn_that_asks_pauses_the_session_run(monkeypatch, quiet):
    pool = Pool(PLAN, mode="session", status="waiting_session")
    pool.row["waiting"] = {"step": 1}
    out = run(way_runs.report(pool, pool.row["id"], owner_id="u1", output="ASK: Which repository?"))
    assert out["status"] == "waiting_human" and pool.row["waiting"]["kind"] == "question"
    assert pool.row["outputs"] == []


def test_anything_added_mid_run_reaches_the_next_step(monkeypatch, quiet):
    plan = [*PLAN, {"order": 2, "title": "Write", "kind": "prompt", "prompt": "Write it", "description": "",
                    "model": None, "strict": False, "lookup": {"used": "nothing"}}]
    contexts: list[str] = []
    pool = Pool(plan)

    async def step(step, r, pool_=None, *, may_ask=False):
        contexts.append(way_runs._context(r, step))
        if step["order"] == 1:      # while step 1 runs, the person adds a note (a separate request)
            await way_runs.add(pool, pool.row["id"], owner_id="u1", text="Also compare with Gurugram")
        return f"step {step['order']} done"
    monkeypatch.setattr(way_runs, "_run_by_kell", step)
    out = run(way_runs.advance(pool, run(way_runs._load(pool, pool.row["id"], "u1"))))
    assert out["status"] == "done"
    assert "Gurugram" not in contexts[0] and "Also compare with Gurugram" in contexts[1]
    assert out["additions"][0]["kind"] == "note"


def test_a_finished_run_takes_nothing_more(quiet):
    pool = Pool(PLAN, status="done")
    with pytest.raises(way_runs.RunError, match="start it again"):
        run(way_runs.add(pool, pool.row["id"], owner_id="u1", text="late"))


def test_files_with_a_finished_human_step_are_kept_for_later_steps(quiet):
    plan = [{"order": 1, "title": "Collect", "kind": "human", "prompt": "", "description": "Upload the logs",
             "model": None, "strict": False}]
    pool = Pool(plan, status="waiting_human")
    pool.row["waiting"] = {"kind": "step", "order": 1, "title": "Collect", "description": "Upload the logs"}
    run(way_runs.report(pool, pool.row["id"], owner_id="u1", done=True, note="here",
                        given=[{"name": "app.log", "b64": b64(b"ERROR x")}]))
    assert pool.row["outputs"][0]["given"] == [{"name": "app.log", "size": 7}]
    assert pool.row["additions"][0]["kind"] == "given"


def test_start_files_become_the_first_addition_and_the_task_joins_the_input(monkeypatch):
    calls = []

    class P:
        async def fetchval(self, sql, *args):
            if "INSERT INTO way_runs" in sql:
                calls.append(("insert", args))
                raise StopAsyncIteration
            return None

        async def execute(self, sql, *args):
            calls.append(("exec", sql, args))

    async def fake_way(pool, way_id, owner_id):
        return {"id": way_id}

    async def fake_expand(pool, way, owner_id):
        return PLAN

    async def no_licence(pool, **_):
        return None
    from app.services import procedure_billing
    monkeypatch.setattr(way_runs, "_way", fake_way)
    monkeypatch.setattr(way_runs, "expand", fake_expand)
    monkeypatch.setattr(procedure_billing, "check_entitlement", no_licence)
    with pytest.raises(StopAsyncIteration):
        run(way_runs.start(P(), "11111111-1111-1111-1111-111111111111", owner_id="u1", mode="headless",
                           step_inputs={"0.task": "Plan my Goa trip", "0.file1": {"name": "dates.txt", "b64": b64(b"5-7")}}))
    insert = next(c for c in calls if c[0] == "insert")[1]
    assert insert[2] == "Plan my Goa trip"                              # the task is the run's input
    assert "0.file1" not in insert[6] and "0.task" not in insert[6]     # not frozen twice as step inputs
