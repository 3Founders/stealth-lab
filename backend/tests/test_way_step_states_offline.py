"""A step's own lifecycle (docs/blinkit/slice02spec.md §3.9): the fold, and the writer that feeds it.

`way_runs.step_records` is one entry per attempt. A single record cannot say whether a step is RE-RUNNING (that needs
the attempt history) or INTERRUPTED (that needs the run's liveness), so the reader is a fold over the whole list, not a
lookup of the last entry. These tests pin the fold's eight states and the two places that write the new records —
`inputs_recorded` when a person answers, and `queued` before the engine dispatches a step.
"""

from __future__ import annotations

import asyncio

import pytest

from app.execution import way_runs


# --- the fold: one state per step, from the whole journal ---------------------------------------------------------

def _fold(records, live=False):
    return way_runs.fold_step_states(records, run_live=live)


def test_a_step_whose_inputs_were_recorded_and_never_claimed_is_ready_to_run():
    """"I answered, did it run?" — the answer was stored; no worker ever claimed the step.

    This is the state the owner keeps hitting: the inputs are in the run, so it can be tried again without asking.
    """
    out = _fold([{"order": 3, "state": "inputs_recorded", "attempt": 0, "source": "inputs"}])
    assert out[3]["state"] == "inputs_recorded"
    assert out[3]["attempt"] == 0
    assert out[3]["attempts"] == 0, "the person's answer is not an attempt at the step"
    assert out[3]["source"] == "inputs"


def test_a_try_that_produced_reads_as_produced():
    out = _fold([{"order": 1, "state": "started", "attempt": 1},
                 {"order": 1, "state": "produced", "attempt": 1, "output_chars": 12}])
    assert out[1]["state"] == "produced"
    assert out[1]["attempt"] == 1 and out[1]["attempts"] == 1


def test_an_empty_string_is_empty_not_failed_and_not_produced():
    """`empty` (it ran and produced nothing) is a different fact from `failed` (its work broke) — kept apart."""
    out = _fold([{"order": 2, "state": "started", "attempt": 1},
                 {"order": 2, "state": "empty", "attempt": 1, "output_chars": 0}])
    assert out[2]["state"] == "empty"


def test_a_non_zero_exit_reads_as_failed_with_its_message():
    out = _fold([{"order": 2, "state": "started", "attempt": 1},
                 {"order": 2, "state": "failed", "attempt": 1, "error": "the sandbox exited 1"}])
    assert out[2]["state"] == "failed"
    assert out[2]["error"] == "the sandbox exited 1"


def test_a_claimed_step_with_no_start_yet_is_queued_while_the_run_is_live():
    """`queued` is the engine's claim. A crash between claim and start leaves this, not an eternal "running"."""
    out = _fold([{"order": 4, "state": "queued", "attempt": 1, "source": "continue"}], live=True)
    assert out[4]["state"] == "queued"
    assert out[4]["source"] == "continue"


def test_the_same_claim_with_the_run_no_longer_live_is_interrupted_not_queued():
    """Nothing is coming for it: the run is terminal, so the honest word is `interrupted`."""
    out = _fold([{"order": 4, "state": "queued", "attempt": 1, "source": "continue"}], live=False)
    assert out[4]["state"] == "interrupted"


def test_a_started_step_with_no_outcome_is_running_while_live_and_interrupted_when_it_is_not():
    out_live = _fold([{"order": 5, "state": "started", "attempt": 1}], live=True)
    out_dead = _fold([{"order": 5, "state": "started", "attempt": 1}], live=False)
    assert out_live[5]["state"] == "running"
    assert out_dead[5]["state"] == "interrupted"


def test_attempt_two_in_flight_is_retrying():
    """The exact case: "is this step re-running?" — attempt 2, a prior attempt already behind it."""
    out = _fold([
        {"order": 6, "state": "started", "attempt": 1},
        {"order": 6, "state": "failed", "attempt": 1, "error": "503"},
        {"order": 6, "state": "started", "attempt": 2, "source": "retry", "rerun_of_attempt": 1},
    ], live=True)
    assert out[6]["state"] == "retrying"
    assert out[6]["attempt"] == 2
    assert out[6]["attempts"] == 2
    assert out[6]["source"] == "retry"
    assert out[6]["rerun_of"] == 1


def test_retrying_is_not_sticky_once_the_step_settles():
    """Sticky means "until it settles", not forever: a produced attempt 2 is produced, not retrying."""
    out = _fold([
        {"order": 6, "state": "started", "attempt": 1},
        {"order": 6, "state": "failed", "attempt": 1},
        {"order": 6, "state": "started", "attempt": 2, "source": "retry", "rerun_of_attempt": 1},
        {"order": 6, "state": "produced", "attempt": 2, "source": "worker"},
    ], live=True)
    assert out[6]["state"] == "produced"
    assert out[6]["attempts"] == 2


def test_the_fold_keeps_steps_apart_and_ordered():
    out = _fold([
        {"order": 2, "state": "produced", "attempt": 1},
        {"order": 1, "state": "produced", "attempt": 1},
        {"order": 3, "state": "inputs_recorded", "attempt": 0},
    ])
    assert list(out) == [1, 2, 3]


def test_a_journal_with_nothing_for_a_step_has_no_entry_for_it():
    """The fold reports what the journal says; the caller decides what "no record" means for its own run."""
    assert _fold([]) == {}


def test_records_without_an_attempt_field_are_read_as_attempt_one():
    """Every record written before this change has no `attempt`; none of them may read as "attempt 0"."""
    out = _fold([{"order": 1, "state": "started"}, {"order": 1, "state": "produced"}], live=True)
    assert out[1]["state"] == "produced" and out[1]["attempt"] == 1


def test_a_garbage_record_does_not_break_the_fold():
    """The journal is jsonb written by several processes; one malformed entry must not blind the page."""
    out = _fold([None, "nonsense", {"state": "produced"}], live=True)  # type: ignore[list-item]
    assert out == {}


# --- the writer: inputs_recorded and queued ----------------------------------------------------------------

def test_recording_inputs_appends_one_ready_to_run_entry():
    run: dict = {"step_records": []}
    step = {"order": 3, "title": "Write the brief", "kind": "prompt"}
    way_runs._record_step(run, step, state="inputs_recorded")
    assert run["step_records"] == [{
        "order": 3, "title": "Write the brief", "kind": "prompt", "via": "model",
        "state": "inputs_recorded", "attempt": 0, "source": "inputs",
    }]


def test_recording_inputs_twice_keeps_one_entry():
    """A second identical Start must not append a second one: the writer upserts on (order, inputs_recorded)."""
    run: dict = {"step_records": []}
    step = {"order": 3, "title": "Write the brief", "kind": "prompt"}
    way_runs._record_step(run, step, state="inputs_recorded")
    way_runs._record_step(run, step, state="inputs_recorded")
    assert len(run["step_records"]) == 1


def test_recording_inputs_after_a_real_attempt_does_not_erase_it():
    """Inputs arriving again after the step ran never erase what it did: the attempt records stay, in order, and the
    step keeps reading as what it produced (the `inputs_recorded` entry has no attempt, so nothing is lost)."""
    run: dict = {"step_records": [{"order": 3, "state": "started", "attempt": 1},
                                  {"order": 3, "state": "produced", "attempt": 1}]}
    way_runs._record_step(run, {"order": 3, "title": "Write the brief", "kind": "prompt"}, state="inputs_recorded")
    assert [r["state"] for r in run["step_records"]] == ["started", "produced", "inputs_recorded"]
    assert way_runs.fold_step_states(run["step_records"], run_live=False)[3]["state"] == "produced", (
        "a late answer never turns a step that produced into one that only has inputs")


def test_a_claim_after_inputs_is_queued_attempt_one():
    run: dict = {"step_records": [{"order": 3, "state": "inputs_recorded", "attempt": 0}]}
    way_runs._record_step(run, {"order": 3, "title": "Write the brief", "kind": "prompt"}, state="queued")
    last = run["step_records"][-1]
    assert last["state"] == "queued"
    assert last["attempt"] == 1, "the person's answer is not an attempt"
    assert last["source"] == "worker"


def test_a_rerun_says_which_attempt_it_redoes():
    run: dict = {"step_records": [{"order": 1, "state": "started", "attempt": 1},
                                  {"order": 1, "state": "produced", "attempt": 1}]}
    way_runs._record_step(run, {"order": 1, "title": "Write", "kind": "prompt"}, state="started", source="retry")
    last = run["step_records"][-1]
    assert last["attempt"] == 2
    assert last["source"] == "retry"
    assert last["rerun_of_attempt"] == 1


def test_a_started_record_keeps_an_attempt_counted_from_records_not_from_a_clock():
    """The cap is counted from the journal (§3.9.5 test 17), so attempt numbers must never repeat."""
    run: dict = {"step_records": []}
    for _ in range(3):
        way_runs._record_step(run, {"order": 1, "title": "Write", "kind": "prompt"}, state="started")
        way_runs._record_step(run, {"order": 1, "title": "Write", "kind": "prompt"}, state="failed")
    assert [r.get("attempt") for r in run["step_records"] if r["state"] == "started"] == [1, 2, 3]
    folded = way_runs.fold_step_states(run["step_records"], run_live=False)
    assert folded[1]["attempts"] == 3


# --- what the page reads ----------------------------------------------------------------------------------

def test_the_page_gets_the_folded_state_not_the_raw_last_record():
    """`resume.steps[]` carries the eight states so the rail can read "ready to run" vs "running · attempt 2"."""
    from app.services import room_runs

    run = {
        "id": "r", "status": "failed", "next_step": 3, "continues": 0, "retries": {},
        "plan": [{"order": 1, "title": "Ask"}, {"order": 2, "title": "Write"}, {"order": 3, "title": "Check"}],
        "outputs": [{"order": 1, "output": "answer"}],
        "step_inputs": {},
        "step_records": [
            {"order": 1, "state": "started", "attempt": 1},
            {"order": 1, "state": "produced", "attempt": 1},
            {"order": 2, "state": "inputs_recorded", "attempt": 0, "source": "inputs"},
        ],
    }
    plan = room_runs._resume_plan(run, [])
    by_order = {s["order"]: s for s in plan["steps"]}
    assert by_order[1]["state"] == "produced"
    assert by_order[1]["stage"] == "produced"
    assert by_order[2]["state"] == "not_run", "an answer is not an attempt, so nothing came out of step 2"
    assert by_order[2]["stage"] == "inputs_recorded"
    assert by_order[2]["attempt"] == 0
    assert by_order[2]["attempts"] == 0
    assert by_order[2]["source"] == "inputs"


def test_a_run_still_running_folds_as_live():
    """`run_live` comes from the run's status: a `running` run's unfinished step is running, not interrupted."""
    from app.services import room_runs

    run = {
        "id": "r", "status": "running", "next_step": 2, "continues": 0, "retries": {},
        "plan": [{"order": 1, "title": "Ask"}, {"order": 2, "title": "Write"}],
        "outputs": [{"order": 1, "output": "answer"}], "step_inputs": {},
        "step_records": [{"order": 1, "state": "produced", "attempt": 1},
                         {"order": 2, "state": "started", "attempt": 1},
                         {"order": 2, "state": "failed", "attempt": 1},
                         {"order": 2, "state": "started", "attempt": 2, "source": "retry",
                          "rerun_of_attempt": 1}],
    }
    by_order = {s["order"]: s for s in room_runs._resume_plan(run, [])["steps"]}
    assert by_order[2]["stage"] == "retrying"
    assert by_order[2]["attempt"] == 2
    assert by_order[2]["source"] == "retry"
    assert by_order[2]["rerun_of"] == 1


@pytest.mark.parametrize("live, expected", [(True, "running"), (False, "interrupted")])
def test_the_run_view_folds_its_step_records_too(live, expected):
    """`GET /v1/goals/runs/{id}` gains each step's folded state; the raw records stay for the audit trail."""
    from app.execution import way_runs as wr

    run = {
        "id": "r", "way_id": "w", "status": "running" if live else "failed", "mode": "headless", "next_step": 1,
        "plan": [{"order": 1, "title": "Write", "kind": "prompt"}], "outputs": [], "error": None,
        "step_records": [{"order": 1, "state": "started", "attempt": 1}], "retries": {},
    }
    out = wr.view(run)
    assert out["step_states"][1]["state"] == expected
    assert out["step_records"][0]["state"] == "started", "the journal itself is unchanged"


def test_advance_writes_queued_before_the_step_starts():
    """A crash between the claim and the start must leave `queued`, not silence (§3.9.1 rule 2)."""
    written: list[dict] = []
    run = {
        "id": "00000000-0000-0000-0000-000000000001", "way_id": "00000000-0000-0000-0000-000000000002",
        "status": "running", "next_step": 1, "mode": "headless",
        "plan": [{"order": 1, "title": "Write", "kind": "tool", "locator": {"type": "http", "value": "x"}}],
        "outputs": [], "step_records": [], "retries": {}, "step_inputs": {}, "waiting": None, "error": None,
    }

    class Pool:
        async def fetchval(self, *_a, **_k):
            return 0

        async def execute(self, *_a, **_k):
            return None

        async def fetchrow(self, *_a, **_k):
            return None

        async def fetch(self, *_a, **_k):
            return []

    async def seen_by_the_step(*_a, **_k):
        written.extend(r for r in run["step_records"] if r["state"] == "queued")
        raise way_runs.RunError("stop here")

    import app.execution.way_runs as wr
    original = wr._in_sandbox
    wr._in_sandbox = seen_by_the_step          # type: ignore[assignment]
    try:
        asyncio.run(wr.advance(Pool(), run))
    finally:
        wr._in_sandbox = original        # type: ignore[assignment]
    assert written and written[0]["state"] == "queued" and written[0]["attempt"] == 1
    states = [r["state"] for r in run["step_records"] if int(r["order"]) == 1]
    assert states[:2] == ["queued", "started"], "the claim is written before the start, both before dispatch"
