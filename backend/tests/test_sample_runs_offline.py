"""Sample-run inputs (app/services/sample_runs.py) and the measure choice (way_tiers.choose_measure), offline."""
from __future__ import annotations

import asyncio
import base64
import json

from app.services import run_preflight as rp
from app.services import sample_runs as sr
from app.services import way_tiers as wt


def _given(supplied: dict) -> list[rp.Given]:
    return [rp.Given.from_b64(v) for v in supplied.values() if isinstance(v, dict)]


def test_the_measure_follows_the_ways_own_words():
    assert wt.choose_measure({"name": "Clean my CSV", "steps": []}) == "rows"
    assert wt.choose_measure({"name": "Summarise a contract", "goal": "read the PDF"}) == "pages"
    assert wt.choose_measure({"name": "Research each company", "goal": "list of companies, one per line"}) == "items"
    assert wt.choose_measure({"name": "Write a poem", "goal": "a short poem"}) == "words"


GOT = {"task": "Summarise this for my team.", "document": "Para one is here.\nPara two is longer than one.",
       "items": ["https://a.example", "https://b.example"], "csv_header": ["name", "score"],
       "csv_rows": [["Asha", "3"], ["Ravi", "5"]], "inputs": {"1.topic": "pricing"}}
WAY = {"steps": [{"order": 1, "inputs": [{"name": "topic", "type": "text"}]}]}


def test_materialised_inputs_reach_the_target_size():
    for measure, size in [("pages", 12), ("rows", 100), ("files", 3), ("items", 15), ("words", 1500)]:
        task, supplied = sr.materialise(measure, size, GOT, WAY, seed=1)
        got = rp.measure(measure, task, _given(supplied))
        assert size * 0.9 <= got <= size * 1.25 + 2, (measure, size, got)
        assert supplied["1.topic"] == "pricing"


def test_a_declared_file_input_gets_the_document():
    way = {"steps": [{"order": 2, "inputs": [{"name": "deck", "type": "file"}]}]}
    _, supplied = sr.materialise("pages", 4, GOT, way, seed=2)
    assert supplied["2.deck"]["name"] == "document.md" and not any(k.startswith("0.") for k in supplied)


def test_run_stops_at_the_budget_and_recomputes(monkeypatch):
    starts = []

    class Pool:
        async def fetchrow(self, sql, *a):
            return {"id": "w1", "name": "W", "goal": "a short poem", "steps": "[]"}

        async def fetchval(self, sql, *a):
            if "llm_spend" in sql:
                return 200 / wt.inr_per_usd()            # every sample costs Rs 200
            return "words"

        async def execute(self, *a):
            return None

    async def fake_row(pool, ref):
        return {"id": "w1"}

    async def fake_complete(messages, **kw):
        return json.dumps({"task": "Write about rain."}), "m"

    async def fake_start(pool, way_id, **kw):
        starts.append(kw)
        assert kw["purpose"] == "sample" and kw["mode"] == "headless" and callable(kw["on_progress"])
        return {"run_id": f"r{len(starts)}", "status": "done"}

    async def fake_recompute(pool, row_id, **kw):
        return {"tiers": [{"price_paise": 100}]}

    import app.services.procedure_billing as pb
    monkeypatch.setattr(pb, "procedure_row", fake_row)
    monkeypatch.setattr(wt, "recompute", fake_recompute)
    out = asyncio.run(sr.run(Pool(), "w1", budget_rupees=300, complete=fake_complete, start=fake_start))
    assert len(starts) == 2 and out["spent_rupees"] == 400
    assert [round(k["cost_cap"]) for k in starts] == [300, 100], "each run is capped at the budget left"
    assert [r.get("mode") for r in out["runs"]] == ["author_example", "synthetic"]

    starts.clear()
    out2 = asyncio.run(sr.run(Pool(), "w1", budget_rupees=150, complete=fake_complete, start=fake_start))
    assert len(starts) == 1 and out2["spent_rupees"] == 200
    assert out2["runs"][1].get("skipped") == "budget reached"


def test_a_person_step_is_answered_and_the_run_goes_on():
    calls = []

    async def fake_complete(messages, **kw):
        return "Brief: a 20-minute talk for ML reviewers.", "m"

    async def fake_report(pool, rid, **kw):
        calls.append(kw)
        return {"run_id": rid, "status": "done"}

    async def fake_get(pool, rid, **kw):
        raise AssertionError("not polled")

    first = {"run_id": "r1", "status": "waiting_human", "waiting_on": {"title": "Give the talk brief"}}
    out = asyncio.run(sr._drive(None, {"name": "Talk", "steps": []}, first, "Make a talk",
                                complete=fake_complete, report=fake_report, get=fake_get))
    assert out["status"] == "done" and calls[0]["done"] is True and "20-minute" in calls[0]["note"]


def test_drive_polls_through_queued_status_after_report(monkeypatch):
    """When report() re-enqueues a run onto the worker queue (`status == 'queued'`), _drive must keep polling
    instead of returning 'queued' and cancelling the run as 'stopped where it needed a person'."""
    polls = iter([
        {"run_id": "r2", "status": "queued"},
        {"run_id": "r2", "status": "running"},
        {"run_id": "r2", "status": "done", "result": "ok"},
    ])

    async def fake_sleep(_s):
        return None

    async def fake_complete(messages, **kw):
        return "IIT Bombay CS101", "m"

    async def fake_report(pool, rid, **kw):
        return {"run_id": rid, "status": "queued"}

    async def fake_get(pool, rid, **kw):
        return next(polls)

    monkeypatch.setattr(sr.asyncio, "sleep", fake_sleep)
    first = {"run_id": "r2", "status": "waiting_human", "waiting_on": {"kind": "question", "title": "Clarify"}}
    out = asyncio.run(sr._drive(None, {"name": "Exam Prep", "steps": []}, first, "Exam prep",
                                complete=fake_complete, report=fake_report, get=fake_get))
    assert out["status"] == "done"


def test_author_example_does_not_poison_optional_inputs_or_attach_fake_csv():
    """Author-example pass must use the creator's exact examples without inventing conflicting
    universities/professors or stuffing a fake `data.csv` into an optional `.pdf,.md,.txt` file input."""
    way = {
        "name": "Any Subject College exam prep",
        "steps": [
            {
                "order": 1,
                "inputs": [
                    {"key": "university", "label": "University", "kind": "text", "required": True, "example": "IIT Bombay"},
                    {"key": "course", "label": "Course", "kind": "text", "required": True, "example": "CS101"},
                    {"key": "instructor", "label": "Instructor", "kind": "text", "required": False},
                    {"key": "notes", "label": "Notes", "kind": "file", "required": False, "accept": ".pdf,.md,.txt"},
                ],
            }
        ],
    }

    async def fail_if_called(*a, **kw):
        raise AssertionError("LLM synthesis should not run when all required author examples are present")

    got = asyncio.run(sr.generate(way, "rows", 10, seed=100, use_example=True, include_example_hint=True,
                                  complete=fail_if_called))
    assert got["_author_example"] is True
    assert got["inputs"] == {"1.university": "IIT Bombay", "1.course": "CS101"}
    assert "IIT Bombay" in got["task"] and "CS101" in got["task"]

    task, supplied = sr.materialise("rows", 10, got, way, seed=100)
    assert supplied["1.university"] == "IIT Bombay"
    assert supplied["1.course"] == "CS101"
    assert "1.instructor" not in supplied
    assert "1.notes" not in supplied
    assert not any(k.startswith("0.") for k in supplied)
    assert supplied["_source"] == "author_example"


def test_sample_timeout_scales_with_step_count():
    assert sr._sample_timeout_s({"steps": [{}] * 3}) == sr.SAMPLE_TIMEOUT_S
    assert sr._sample_timeout_s({"steps": [{}] * 16}) == 16 * sr.SECONDS_PER_STEP
    assert sr._sample_timeout_s({"steps": [{}] * 20}) == sr.MAX_SAMPLE_TIMEOUT_S
    assert sr._sample_timeout_s({"steps": [{}] * 10}) == 1500


def test_every_paid_price_is_at_least_29_rupees():
    from app.services import way_pricing as wp

    assert wp.at_least_min(300) == 2900 and wp.at_least_min(15000) == 15000 and wp.at_least_min(0) == 0
    assert wp.desktop_price_paise(3000, 5.0, 0.0) == 2900
    assert wp.floor_paise(wp.Distribution.of([0.2, 0.3, 0.25])) == 2900
