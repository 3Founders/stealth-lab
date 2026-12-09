"""Typed intake: what an author may declare, and what the run hands the form.

`set_step_inputs` used to accept only `text` and `file` and rebuild each input from four keys, so a Way
could not ask a question with fixed choices, a bounded number, or a URL. `inputs_needed` collapsed the
same way. The form then had nothing to draw but a text box (slice02spec §3.8 #1).

The shape is deliberately small and closed: a known `kind`, and only the fields that kind uses. An
unknown kind is refused at authoring time (not silently stored and then rendered as text), and the
options are bounded so a declaration cannot become a payload.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.services import room_runs as rr
from app.submissions import api as sub_api


# --------------------------------------------------------------------------- what an author may declare


def test_a_choice_keeps_its_options():
    clean = rr.normalize_declared_input(
        {"key": "format", "label": "Which format?", "kind": "choice",
         "choices": ["slides", "report", "memo"]})

    assert clean == {"key": "format", "label": "Which format?", "kind": "choice",
                     "required": True, "help": "", "choices": ["slides", "report", "memo"]}


def test_a_multi_choice_says_so():
    clean = rr.normalize_declared_input(
        {"key": "sections", "kind": "multi", "choices": ["intro", "method", "results"]})

    assert clean["kind"] == "multi" and clean["multiple"] is True


def test_a_number_carries_its_bounds():
    clean = rr.normalize_declared_input(
        {"key": "pages", "kind": "number", "min": 1, "max": 25, "step": 1})

    assert clean["min"] == 1 and clean["max"] == 25 and clean["step_by"] == 1
    assert "step" not in clean, "the step order is added by inputs_needed and must not be overwritten"


def test_a_url_or_repo_needs_nothing_extra():
    for kind in ("url", "repo", "json"):
        clean = rr.normalize_declared_input({"key": "k", "kind": kind})
        assert clean["kind"] == kind


def test_an_unknown_kind_is_refused_rather_than_stored_as_text():
    with pytest.raises(ValueError):
        rr.normalize_declared_input({"key": "k", "kind": "colour"})


def test_options_are_bounded_and_trimmed():
    clean = rr.normalize_declared_input(
        {"key": "k", "kind": "choice", "choices": ["  a  ", "", "b", *[f"c{i}" for i in range(40)]]})

    assert clean["choices"][0] == "a" and "" not in clean["choices"]
    assert len(clean["choices"]) <= rr.MAX_CHOICES


def test_a_choice_with_no_options_is_refused():
    with pytest.raises(ValueError):
        rr.normalize_declared_input({"key": "k", "kind": "choice", "choices": []})


# --------------------------------------------------------------------------- the run hands them to the form


class _NeededPool:
    def __init__(self, declared: list[dict[str, Any]]) -> None:
        self.declared = declared

    async def fetch(self, _sql: str, *_args: Any) -> list[dict[str, Any]]:
        return [{"step_order": 2, "title": "Set the brief", "inputs": self.declared}]


def test_inputs_needed_passes_the_typed_fields_through():
    pool = _NeededPool([
        {"key": "format", "label": "Format", "kind": "choice", "choices": ["a", "b"], "required": True},
        {"key": "pages", "kind": "number", "min": 1, "max": 25},
    ])

    out = asyncio.run(rr.inputs_needed(pool, submission_id="sub-1"))

    assert [i["kind"] for i in out] == ["choice", "number"]
    assert out[0]["choices"] == ["a", "b"]
    assert out[1]["min"] == 1 and out[1]["max"] == 25
    assert all(i["step"] == 2 for i in out)


def test_inputs_needed_still_reads_an_old_text_input():
    pool = _NeededPool([{"key": "topic", "label": "Topic"}])

    out = asyncio.run(rr.inputs_needed(pool, submission_id="sub-1"))

    assert out[0]["kind"] == "text" and out[0]["label"] == "Topic"


# --------------------------------------------------------------------------- the authoring route


class _AuthorPool:
    def __init__(self) -> None:
        self.saved: Any = None

    async def fetchval(self, sql: str, *args: Any) -> Any:
        if "FROM goal_submissions" in sql:
            return 1
        if "UPDATE goal_submission_steps" in sql:
            self.saved = args[2]
            return 1
        return None


def test_the_authoring_route_saves_the_typed_shape():
    pool = _AuthorPool()

    out = asyncio.run(sub_api.set_step_inputs(
        pool, "owner-1", "sub-1", 2,
        [{"key": "format", "kind": "choice", "choices": ["slides", "report"]}]))

    assert out["inputs"][0]["choices"] == ["slides", "report"]
    assert '"kind": "choice"' in pool.saved or '"kind":"choice"' in pool.saved


def test_the_authoring_route_refuses_an_unknown_kind():
    pool = _AuthorPool()

    with pytest.raises(sub_api.intake.SubmissionError):
        asyncio.run(sub_api.set_step_inputs(pool, "owner-1", "sub-1", 2, [{"key": "k", "kind": "colour"}]))
