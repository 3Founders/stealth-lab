"""The correctness judge (app/execution/run_judge.py) and what each RUN_JUDGE mode does to a run."""
from __future__ import annotations

import asyncio

import pytest

from app.execution import run_judge as rj
from app.execution import way_runs

GOOD = "## Findings\nThe market is about Rs 30 crore a year, from 6,000 households paying Rs 48,000 each."


def fake_ask(verdicts):
    """A judge per model in JUDGES order: 'pass' | 'fail' | None (no answer)."""
    async def ask(model, messages):
        v = verdicts[rj.JUDGES.index(model)]
        return None if v is None else {"verdict": v, "problems": [f"{model.split('/')[-1]} says no"] if v == "fail" else []}
    return ask


def step(**k):
    return {"kind": "prompt", "order": 1, "title": "Size the market", "prompt": "Estimate TAM", **k}


@pytest.mark.parametrize("verdicts,expected", [
    (("pass", "pass"), "pass"),
    (("fail", "pass"), "fail"),        # fail if EITHER fails (the bench's best rule)
    (("pass", "fail"), "fail"),
    (("pass", None), "pass"),          # one judge silent: the other decides
    ((None, None), "unjudged"),        # no verdict never fails a step
])
def test_either_judge_failing_fails_the_step(verdicts, expected):
    out = asyncio.run(rj.judge(step(), GOOD, {"input": "Pune tutoring"}, ask=fake_ask(verdicts)))
    assert out["verdict"] == expected


def test_the_judge_sees_the_persons_input_and_additions():
    seen = {}

    async def ask(model, messages):
        seen["user"] = messages[1]["content"]
        return {"verdict": "pass", "problems": []}
    run = {"input": "Market: tutoring in Pune", "additions": [
        {"kind": "answer", "question": "Which board?", "text": "CBSE", "files": [{"name": "segment.txt"}]}]}
    asyncio.run(rj.judge(step(), GOOD, run, ask=ask))
    assert "tutoring in Pune" in seen["user"] and "CBSE" in seen["user"] and "segment.txt" in seen["user"]
    assert "step-output" in seen["user"]                # the output is wrapped as untrusted data


def test_only_model_written_steps_are_judged():
    assert rj.judged(step()) and rj.judged(step(kind="fetch"))
    assert not rj.judged(step(kind="script")) and not rj.judged(step(kind="tool"))


def test_parse_tolerates_thinking_and_rejects_nonsense():
    assert rj._parse('<think>hmm</think> {"verdict": "FAIL", "problems": ["x"]}') == {"verdict": "fail",
                                                                                       "problems": ["x"]}
    assert rj._parse("no json here") is None
    assert rj._parse('{"verdict": "maybe"}') is None


# --------------------------------------------------------------------------------------------- the run, per mode

class _Pool:
    async def execute(self, *a):
        return None

    async def fetchval(self, *a):
        return None

    async def fetchrow(self, *a):
        return None

    async def fetch(self, *a):
        return []


def _run():
    return {"id": "11111111-1111-1111-1111-111111111111", "owner_id": "o", "way_id": "w", "mode": "headless",
            "status": "running", "next_step": 1, "plan": [step()], "outputs": [], "error": None, "waiting": None,
            "input": "Pune tutoring", "additions": []}


def _go(monkeypatch, mode, judge_verdicts):
    """Run one step whose judge answers judge_verdicts in turn; -> (run, prompts the worker saw)."""
    monkeypatch.setenv("RUN_JUDGE", mode)
    prompts, rulings = [], iter(judge_verdicts)

    async def fake_kell(st, run, pool=None, **k):
        prompts.append(st["prompt"])
        return GOOD

    async def fake_judge(st, output, run, **k):
        v = next(rulings)
        return {"verdict": v, "problems": ["the TAM arithmetic is 10x off"] if v == "fail" else [], "by": {}}
    monkeypatch.setattr(way_runs, "_run_by_kell", fake_kell)
    monkeypatch.setattr(rj, "judge", fake_judge)
    for name in ("_save", "_fresh_additions", "_collect_artifacts"):
        monkeypatch.setattr(way_runs, name, lambda *a, **k: asyncio.sleep(0))
    monkeypatch.setattr(way_runs, "_cancelled_meanwhile", lambda *a, **k: asyncio.sleep(0, False))
    return asyncio.run(way_runs.advance(_Pool(), _run())), prompts


def test_shadow_records_the_verdict_and_changes_nothing(monkeypatch):
    run, prompts = _go(monkeypatch, "shadow", ["fail"])
    assert run["status"] == "done" and len(prompts) == 1
    assert run["outputs"][0]["checks"]["judge"]["verdict"] == "fail"


def test_revise_retries_once_with_the_reasons_and_never_fails_the_run(monkeypatch):
    run, prompts = _go(monkeypatch, "revise", ["fail", "fail"])
    assert run["status"] == "done" and len(prompts) == 2
    assert "10x off" in prompts[1]
    assert run["outputs"][0]["checks"]["retried"]


def test_revise_keeps_the_better_second_answer(monkeypatch):
    run, _ = _go(monkeypatch, "revise", ["fail", "pass"])
    assert run["status"] == "done" and run["outputs"][0]["checks"]["judge"]["verdict"] == "pass"


def test_enforce_fails_the_run_when_the_retry_still_fails(monkeypatch):
    run, prompts = _go(monkeypatch, "enforce", ["fail", "fail"])
    assert run["status"] == "failed" and len(prompts) == 2
    assert "quality judge failed it after a retry" in run["error"]


def test_a_passing_step_is_judged_once_and_not_retried(monkeypatch):
    run, prompts = _go(monkeypatch, "enforce", ["pass"])
    assert run["status"] == "done" and len(prompts) == 1


def test_off_never_calls_the_judge(monkeypatch):
    run, prompts = _go(monkeypatch, "off", [])
    assert run["status"] == "done" and "judge" not in run["outputs"][0].get("checks", {})


def test_the_judges_own_calls_are_charged_to_the_run(monkeypatch):
    import asyncio as _a

    from app.execution import judge_spend, run_judge

    class R:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": '{"verdict": "pass", "problems": []}'}}],
                    "usage": {"prompt_tokens": 900, "completion_tokens": 40, "estimated_cost": 0.00031}}

    class C:
        async def post(self, *a, **k):
            return R()

    rows = []

    class Pool:
        async def execute(self, sql, *a):
            rows.append(a)

    async def go():
        token = judge_spend.start()
        v = await run_judge.judge({"title": "t", "prompt": "p", "kind": "prompt"}, "out", {"input": "x"}, client=C())
        await judge_spend.record(Pool(), "11111111-1111-1111-1111-111111111111", 2, judge_spend.take(token))
        return v
    monkeypatch.setattr("app.tool_routing.providers.deepinfra_key", lambda: "k")
    assert _a.run(go())["verdict"] == "pass"
    assert len(rows) == len(run_judge.JUDGES) and all(abs(r[1] - 0.00031) < 1e-9 and r[2] == 900 for r in rows)
