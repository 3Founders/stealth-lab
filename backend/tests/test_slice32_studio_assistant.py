import asyncio
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.studio import StudioAssistantRequest
from app.services import studio_assistant


def setup_function():
    studio_assistant.reset_memory_quotas()


def test_default_limits_are_very_low(monkeypatch):
    for k in (
        "STUDIO_ASSISTANT_DAILY_LIMIT",
        "STUDIO_ASSISTANT_MINUTE_LIMIT",
        "STUDIO_ASSISTANT_GLOBAL_HOURLY_LIMIT",
        "STUDIO_ASSISTANT_MAX_TOKENS",
    ):
        monkeypatch.delenv(k, raising=False)
    cfg = studio_assistant.limits_config()
    assert cfg["daily_limit"] == 5
    assert cfg["minute_limit"] == 2
    assert cfg["global_hourly_limit"] == 100
    assert cfg["max_tokens"] == 2048


def test_burst_and_daily_limits_enforced(monkeypatch):
    monkeypatch.setenv("STUDIO_ASSISTANT_MINUTE_LIMIT", "2")
    monkeypatch.setenv("STUDIO_ASSISTANT_DAILY_LIMIT", "5")

    q1 = asyncio.run(studio_assistant.consume_quota(None, user_id="u-burst"))
    assert q1["used_today"] == 1 and q1["remaining_today"] == 4
    q2 = asyncio.run(studio_assistant.consume_quota(None, user_id="u-burst"))
    assert q2["used_today"] == 2 and q2["remaining_today"] == 3

    # 3rd call in the same minute must be blocked by burst limit
    with pytest.raises(HTTPException) as exc:
        asyncio.run(studio_assistant.consume_quota(None, user_id="u-burst"))
    assert exc.value.status_code == 429
    assert exc.value.detail["code"] == "STUDIO_AI_BURST_LIMIT"

    # Separate user with high burst limit hits daily limit on 6th call
    monkeypatch.setenv("STUDIO_ASSISTANT_MINUTE_LIMIT", "10")
    for i in range(5):
        q = asyncio.run(studio_assistant.consume_quota(None, user_id="u-daily"))
        assert q["used_today"] == i + 1
    with pytest.raises(HTTPException) as exc2:
        asyncio.run(studio_assistant.consume_quota(None, user_id="u-daily"))
    assert exc2.value.status_code == 429
    assert exc2.value.detail["code"] == "STUDIO_AI_DAILY_LIMIT"


def test_extract_tagged_docs_and_preflight_single_self_repair():
    calls = {"llm": 0, "preflight": 0}

    async def fake_llm(msgs, max_tokens):
        calls["llm"] += 1
        if calls["llm"] == 1:
            return (
                "Drafted your Way.\n<procedure_md>\n# Broken Way\n## Steps\n1. [Bad][invalid]\n</procedure_md>",
                "deepseek-ai/DeepSeek-V4.1-Flash-1017",
            )
        return (
            "Fixed step 1 executor.\n<procedure_md>\n# Good Way\n## Steps\n1. [Ask][human][human:self]\n   - assignee: buyer\n   - outputs: q\n</procedure_md>",
            "deepseek-ai/DeepSeek-V4.1-Flash-1017",
        )

    async def fake_preflight(proc_md):
        calls["preflight"] += 1
        if "[invalid]" in proc_md:
            return False, "unknown executor `invalid` at step 1"
        return True, None

    res = asyncio.run(
        studio_assistant.run_studio_assistant(
            None,
            user_id="u-repair",
            messages=[{"role": "user", "content": "Create a Way"}],
            procedure_md="",
            llm_caller=fake_llm,
            preflight_fn=fake_preflight,
        )
    )
    assert calls["llm"] == 2
    assert calls["preflight"] == 2
    assert res["repaired"] is True
    assert res["preflight_ok"] is True
    assert "# Good Way" in res["procedure_md"]
    assert res["quota"]["remaining_today"] == 4


def test_request_payload_caps_enforced():
    with pytest.raises(ValidationError):
        StudioAssistantRequest(
            messages=[{"role": "user", "content": "hi"}],
            procedure_md="x" * 25000,
        )
    with pytest.raises(ValidationError):
        StudioAssistantRequest(
            messages=[{"role": "user", "content": "hi"}] * 7,
            procedure_md="",
        )
