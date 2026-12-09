"""The sandbox runner's exit code, offline.

The regression this guards is small and expensive: `payload.get("exit_code") or -1` reports `-1` for
a *successful* script, because `0` is falsy. A procedure that gates on `assert: $.code == 0` then
fails every run, and the failure looks like the sandbox's, not the kernel's.
"""

from __future__ import annotations

from app.api.internal_sandbox import _exit_code


def test_a_successful_run_reports_zero():
    assert _exit_code({"exit_code": 0, "stdout": "hi"}) == 0


def test_a_failing_run_keeps_its_code():
    assert _exit_code({"exit_code": 2}) == 2
    assert _exit_code({"exit_code": -9}) == -9


def test_a_missing_or_unusable_code_is_unknown():
    assert _exit_code({}) == -1
    assert _exit_code({"exit_code": None}) == -1
    assert _exit_code({"exit_code": "0"}) == -1, "a string is not a code"
    assert _exit_code({"exit_code": True}) == -1, "a bool is not a code"
    assert _exit_code(None) == -1
