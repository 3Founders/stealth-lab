"""Agent37 as a second sandbox backend, and the two defaults that must not drift.

The reason these tests exist is not "the code runs". It is that Agent37's *defaults are wrong for our threat
model* and the fix is a configuration choice, so a later edit can silently undo it:

  - Agent37's default instance is a **container**; gVisor is an option (their own vs-Modal page says so).
  - Agent37 allows **public egress by default**; our Modal path sets `block_network=True`.

Both are safe today only because we ask for them explicitly. Anything that drops `deny-all`, or makes Agent37
the fallback provider, is a security regression that would otherwise look like a tidy-up.
"""
from __future__ import annotations

import asyncio

import pytest

from app.execution import run_sandbox
from app.submissions import sandbox


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("AGENT37_API_KEY", "AGENT37_KEY", "AGENT37_NETWORK", "SUBMISSION_SANDBOX",
                 "MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET"):
        monkeypatch.delenv(name, raising=False)
    yield


def test_agent37_is_the_default_when_it_is_configured(monkeypatch):
    """The owner's call (2026-11-22): cheapest first, with egress closed rather than open."""
    monkeypatch.setenv("AGENT37_API_KEY", "sk_live_test")
    monkeypatch.setenv("MODAL_TOKEN_ID", "x")
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "y")
    assert sandbox.provider() == "agent37"


def test_modal_is_used_when_it_is_the_only_option(monkeypatch):
    monkeypatch.setenv("MODAL_TOKEN_ID", "x")
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "y")
    assert sandbox.provider() == "modal"


# --- the instance lifecycle: create/start are asynchronous ---------------------------------------------------

class _WakeAgent:
    """A fake Agent37 that reports the instance asleep, then starting, then running."""

    def __init__(self):
        self.calls: list[str] = []
        self.states = [{"status": "sleeping"}, {"status": "starting"}, {"status": "running"}]

    async def get(self, iid):
        self.calls.append("get")
        return self.states.pop(0) if self.states else {"status": "running"}

    async def start(self, iid):
        self.calls.append("start")
        return {"status": "starting"}


def test_wait_running_wakes_a_sleeping_instance(monkeypatch):
    """Agent37 says to poll GET until `running`; exec before that is the 503 "not on this host"."""
    async def no_sleep(_):
        return None

    monkeypatch.setattr(run_sandbox.asyncio, "sleep", no_sleep)
    a = _WakeAgent()
    out = asyncio.run(run_sandbox.Agent37.wait_running(a, "iid", timeout_s=5))
    assert out["status"] == "running"
    assert a.calls == ["get", "start", "get", "get"]


class _EnsureAgent:
    def __init__(self, *, existing: bool):
        self.existing = existing
        self.created = 0
        self.ready = 0

    async def get(self, iid):
        return {"status": "running"} if self.existing else None

    async def create(self, *, run_id):
        self.created += 1
        return "new-instance"

    async def wait_running(self, iid, **kw):
        return {"status": "running"}

    async def exec(self, iid, command, **kw):
        self.ready += 1
        return {"exit_code": 0, "stdout": "opencode 1.0"}


def test_ensure_replaces_an_instance_deleted_outside_the_run():
    run = {"id": "run-1", "sandbox": {"id": "old", "ready": True, "deleted": False}}
    a = _EnsureAgent(existing=False)
    iid = asyncio.run(run_sandbox.ensure(None, run, a))
    assert iid == "new-instance"
    assert run["sandbox"]["id"] == "new-instance" and run["sandbox"]["ready"] is True
    assert a.created == 1


def test_ensure_reuses_a_running_instance_without_reinstalling():
    run = {"id": "run-1", "sandbox": {"id": "old", "ready": True, "deleted": False}}
    a = _EnsureAgent(existing=True)
    iid = asyncio.run(run_sandbox.ensure(None, run, a))
    assert iid == "old" and a.created == 0 and a.ready == 0


def test_switching_back_to_modal_is_one_variable(monkeypatch):
    monkeypatch.setenv("AGENT37_API_KEY", "sk_live_test")
    monkeypatch.setenv("MODAL_TOKEN_ID", "x")
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "y")
    monkeypatch.setenv("SUBMISSION_SANDBOX", "modal")
    assert sandbox.provider() == "modal"


def test_agent37_is_used_only_when_it_is_the_only_option(monkeypatch):
    monkeypatch.setenv("AGENT37_API_KEY", "sk_live_test")
    assert sandbox.provider() == "agent37"


def test_explicit_choice_wins(monkeypatch):
    monkeypatch.setenv("AGENT37_API_KEY", "sk_live_test")
    monkeypatch.setenv("MODAL_TOKEN_ID", "x")
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "y")
    monkeypatch.setenv("SUBMISSION_SANDBOX", "agent37")
    assert sandbox.provider() == "agent37"


def test_nothing_configured_reports_none_rather_than_guessing():
    assert sandbox.provider() == ""


def test_asking_for_agent37_without_a_key_is_not_a_silent_fallback_to_modal(monkeypatch):
    """If an operator asked for agent37 and gave no key, run nothing — never quietly use a different backend."""
    monkeypatch.setenv("MODAL_TOKEN_ID", "x")
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "y")
    monkeypatch.setenv("SUBMISSION_SANDBOX", "agent37")
    assert sandbox.provider() == ""


def test_a_script_never_runs_when_no_sandbox_is_configured():
    """The failure must be loud and named — never a local subprocess standing in for a sandbox."""
    with pytest.raises(sandbox.SandboxUnavailable) as exc:
        import asyncio
        asyncio.run(sandbox.run_script("print(1)", "x.py"))
    assert "AGENT37_API_KEY" in str(exc.value) or "MODAL" in str(exc.value)


def test_unknown_language_is_refused_before_any_provider_call():
    with pytest.raises(sandbox.SandboxUnavailable):
        import asyncio
        asyncio.run(sandbox.run_script("puts 1", "x.rb"))


def test_agent37_request_denies_egress_by_default(monkeypatch):
    """The create body must ask for deny-all. This is the whole reason Agent37 is opt-in."""
    monkeypatch.setenv("AGENT37_API_KEY", "sk_live_test")
    seen: dict = {}

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **kw):
            seen.setdefault("posts", []).append((url, kw.get("json")))

            class R:
                status_code = 200

                @staticmethod
                def json():
                    return {"id": "inst1", "exit_code": 0, "stdout": "", "stderr": ""}

            return R()

        async def delete(self, *a, **kw):
            return None

    monkeypatch.setattr("httpx.AsyncClient", lambda *a, **kw: FakeClient())
    import asyncio
    asyncio.run(sandbox._run_on_agent37(("python3", "-c"), "print(1)", ""))

    create = seen["posts"][0][1]
    assert create.get("network") == "deny-all", "Agent37 must be asked for deny-all egress"
    # Agent37's floor is 300; asking for less is `invalid_request` on every create.
    assert create.get("idle_timeout_seconds", 0) >= 300
