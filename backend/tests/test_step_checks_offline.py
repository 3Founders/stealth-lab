"""Per-step "done when" rules (app/execution/step_checks.py): evaluation, drafting hygiene, and the run wiring."""
from __future__ import annotations

import asyncio
import json

import pytest

from app.execution import step_checks as sc
from app.execution import way_runs

GOOD = """## Market boundary
The market is AI code review for small teams. Sources: https://a.example/x and https://b.example/y

## Risks
- price pressure
- churn
- incumbents
"""


def step(**k):
    return {"kind": "prompt", "order": 1, "title": "Write the brief", "prompt": "Write it", **k}


# --------------------------------------------------------------------------------------------- built-in checks

def test_a_good_answer_passes_the_built_ins():
    assert sc.evaluate(step(), GOOD) == {"passed": True, "failed": [], "shadow": [], "held": []}


@pytest.mark.parametrize("text,why", [
    ("", "empty"),
    ("  \n ...  ", "empty"),
    ("I'm sorry, but I cannot browse the web to research this market for you today.", "refuses"),
    ("I can't do that because I have no access to the internet or to your files, sorry.", "refuses"),
    ("Here is the plan.\n\nTODO: add the competitor table and the numbers later.", "placeholder"),
    ("Dear [insert name], the market for widgets is large and growing every year.", "placeholder"),
])
def test_built_ins_catch_non_answers(text, why):
    v = sc.evaluate(step(), text)
    assert not v["passed"] and any(why in f for f in v["failed"])


def test_a_long_answer_that_quotes_a_refusal_later_is_fine():
    text = "The market is large and growing quickly. " * 20 + "Users said: I can't afford more tools."
    assert sc.evaluate(step(), text)["passed"]


def test_built_ins_leave_script_and_tool_steps_alone():
    assert sc.evaluate(step(kind="script"), "ok")["passed"]
    assert sc.evaluate(step(kind="tool"), "{}")["passed"]


def test_declared_files_are_checked_only_when_the_files_are_known():
    s = step(produces=["report.md"])
    assert sc.evaluate(s, GOOD)["passed"]                                  # files unknown: not judged
    assert not sc.evaluate(s, GOOD, [])["passed"]
    assert sc.evaluate(s, GOOD, [{"name": "report.md"}])["passed"]


# --------------------------------------------------------------------------------------------- drafted rules

@pytest.mark.parametrize("rule,ok", [
    ({"type": "min_words", "value": 10}, True),
    ({"type": "min_words", "value": 500}, False),
    ({"type": "max_words", "value": 20}, False),
    ({"type": "has_sections", "value": ["Market boundary", "Risks"]}, True),
    ({"type": "has_sections", "value": ["Pricing"]}, False),
    ({"type": "min_links", "value": 2}, True),
    ({"type": "min_links", "value": 3}, False),
    ({"type": "min_items", "value": 3}, True),
    ({"type": "min_items", "value": 4}, False),
    ({"type": "mentions", "value": ["churn"]}, True),
    ({"type": "mentions", "value": ["TAM"]}, False),
])
def test_each_rule_type(rule, ok):
    assert (sc.check_one(rule, GOOD) is None) is ok


def test_sections_in_latex_and_html():
    tex = "\\begin{abstract}x\\end{abstract}\n\\section{Introduction}\n\\subsection*{Method details}"
    rule = {"type": "has_sections", "value": ["Abstract", "Introduction", "Method"]}
    assert sc.check_one(rule, tex) is None
    assert sc.check_one({"type": "has_sections", "value": ["Risks"]}, "<h2>Key <b>Risks</b></h2>") is None


def test_formats():
    assert sc.check_one({"type": "format", "value": "json"}, '```json\n{"a": 1}\n```') is None
    assert sc.check_one({"type": "format", "value": "json"}, "not json") is not None
    assert sc.check_one({"type": "format", "value": "csv"}, "a,b\n1,2\n3,4") is None
    assert sc.check_one({"type": "format", "value": "markdown_table"}, "| a | b |\n|---|---|\n| 1 | 2 |") is None


def test_shadow_rules_are_recorded_but_never_fail_a_step():
    s = step(checks=[{"id": "r1", "type": "has_sections", "value": ["Pricing"], "state": "shadow"},
                     {"id": "r2", "type": "min_items", "value": 2, "state": "shadow"}])
    v = sc.evaluate(s, GOOD)
    assert v["passed"] and v["shadow"][0]["id"] == "r1" and v["held"] == ["r2"]


def test_active_rules_do_fail_a_step():
    s = step(checks=[{"id": "r1", "type": "has_sections", "value": ["Pricing"], "state": "active"}])
    v = sc.evaluate(s, GOOD)
    assert not v["passed"] and "Pricing" in v["failed"][0]


def test_drafted_rules_are_cleaned_bounded_and_start_in_shadow():
    raw = {"checks": [
        {"type": "min_words", "value": "150"},
        {"type": "min_words", "value": 150},                       # duplicate
        {"type": "exec", "value": "rm -rf /"},                     # not an allowed type
        {"type": "min_links", "value": 10_000},                    # out of bounds
        {"type": "format", "value": "yaml"},                       # not an allowed format
        {"type": "has_sections", "value": ["Summary", "", "Risks"]},
    ]}
    rules = sc.clean_drafted(raw)
    assert [(r["type"], r["value"]) for r in rules] == [("min_words", 150), ("has_sections", ["Summary", "Risks"])]
    assert all(r["state"] == "shadow" and r["id"] for r in rules)


def test_draft_calls_the_model_with_the_step_wrapped_as_data():
    seen = {}

    async def fake_complete(messages, json_mode=False, max_tokens=0):
        seen["messages"] = messages
        return json.dumps({"checks": [{"type": "min_links", "value": 3}]}), "fake"
    rules = asyncio.run(sc.draft(step(prompt="List 5 sources with links"), complete=fake_complete))
    assert rules[0]["type"] == "min_links"
    assert "procedure-step" in seen["messages"][1]["content"]


def test_retry_prompt_says_what_failed_without_touching_the_plan():
    s = step()
    again = sc.retry_prompt(s, ["it is missing these parts: Risks"])
    assert "Risks" in again["prompt"] and again["_check_retry"] and "_check_retry" not in s


# --------------------------------------------------------------------------------------------- the run

class _Pool:
    async def execute(self, *a):
        return None

    async def fetchval(self, *a):
        return None

    async def fetchrow(self, *a):
        return None

    async def fetch(self, *a):
        return []


def _run(plan):
    return {"id": "11111111-1111-1111-1111-111111111111", "owner_id": "o", "way_id": "w", "mode": "headless",
            "status": "running", "next_step": 1, "plan": plan, "outputs": [], "error": None, "waiting": None,
            "input": "", "additions": []}


def test_a_failed_check_reruns_the_step_once_with_the_reason(monkeypatch):
    prompts = []

    async def fake_kell(step, run, pool=None, **k):
        prompts.append(step["prompt"])
        return "TODO later" if len(prompts) == 1 else GOOD
    monkeypatch.setattr(way_runs, "_run_by_kell", fake_kell)
    monkeypatch.setattr(way_runs, "_save", lambda *a, **k: asyncio.sleep(0))
    monkeypatch.setattr(way_runs, "_fresh_additions", lambda *a, **k: asyncio.sleep(0))
    monkeypatch.setattr(way_runs, "_cancelled_meanwhile", lambda *a, **k: asyncio.sleep(0, False))
    monkeypatch.setattr(way_runs, "_collect_artifacts", lambda *a, **k: asyncio.sleep(0))
    run = asyncio.run(way_runs.advance(_Pool(), _run([{**step(), "way": "way-1"}])))
    assert run["status"] == "done" and len(prompts) == 2
    assert "rejected by its checks" in prompts[1]
    entry = run["outputs"][0]
    assert entry["checks"]["passed"] and entry["checks"]["retried"] and entry["way"] == "way-1"


def test_a_second_failed_check_fails_the_run(monkeypatch):
    async def fake_kell(step, run, pool=None, **k):
        return "I'm sorry, I cannot do this step."
    monkeypatch.setattr(way_runs, "_run_by_kell", fake_kell)
    monkeypatch.setattr(way_runs, "_save", lambda *a, **k: asyncio.sleep(0))
    monkeypatch.setattr(way_runs, "_fresh_additions", lambda *a, **k: asyncio.sleep(0))
    monkeypatch.setattr(way_runs, "_cancelled_meanwhile", lambda *a, **k: asyncio.sleep(0, False))
    run = asyncio.run(way_runs.advance(_Pool(), _run([step()])))
    assert run["status"] == "failed" and "did not pass its checks after a retry" in run["error"]


def test_record_promotes_a_rule_that_held_and_retires_one_that_broke():
    rules = [{"id": "r1", "type": "min_items", "value": 2, "state": "shadow", "held": sc.PROMOTE_AFTER - 1, "broke": 0},
             {"id": "r2", "type": "has_sections", "value": ["X"], "state": "shadow", "held": 0,
              "broke": sc.RETIRE_AFTER - 1}]
    written = {}

    class Conn:
        async def fetchval(self, sql, *a):
            return json.dumps(rules)

        async def execute(self, sql, way, payload):
            written[way] = json.loads(payload)

        def transaction(self):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class P:
        def acquire(self):
            return Conn()

    run = {"id": "r", "status": "done", "outputs": [
        {"way": "w1", "checks": {"passed": True, "held": ["r1"], "shadow": [{"id": "r2", "reason": "x"}]}}]}
    asyncio.run(sc.record(P(), run))
    states = {r["id"]: r["state"] for r in written["w1"]}
    assert states == {"r1": "active", "r2": "retired"}
