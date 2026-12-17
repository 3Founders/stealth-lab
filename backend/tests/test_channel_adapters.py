"""Isolated unit tests for the Unified Channel Adapter Layer (Slack, GitHub PR, Linear, Coding-Agent SSE)."""
from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import os
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import channel_adapters as adapters_api
from app.mcp_server.rest_routes import is_user_path
from app.services.channel_adapters import (
    AdapterError,
    InMemoryChannelStore,
    create_github_pull_request,
    post_github_pr_comment,
    verify_slack_signature,
)


def _make_app() -> tuple[FastAPI, InMemoryChannelStore]:
    app = FastAPI()
    store = InMemoryChannelStore()
    app.state.channel_store = store
    app.include_router(adapters_api.router)
    return app, store


def _slack_sig(secret: str, ts: int, body: bytes) -> str:
    base = b"v0:" + str(ts).encode("ascii") + b":" + body
    return "v0=" + hmac.new(secret.encode("utf-8"), base, hashlib.sha256).hexdigest()


def _github_sig(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def _linear_sig(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


# ---------------------------------------------------------------------------
# 1. Slack Adapter Tests
# ---------------------------------------------------------------------------


def test_slack_signature_replay_and_tamper_rejected():
    secret = "test-slack-secret"
    body = b"text=security-audit"
    now = 1_700_000_000
    good_sig = _slack_sig(secret, now, body)
    verify_slack_signature(signing_secret=secret, timestamp=str(now), raw_body=body, signature=good_sig, now_ts=now + 10)

    # >5 minute replay rejected
    with pytest.raises(AdapterError) as exc_replay:
        verify_slack_signature(
            signing_secret=secret,
            timestamp=str(now - 301),
            raw_body=body,
            signature=_slack_sig(secret, now - 301, body),
            now_ts=now,
        )
    assert exc_replay.value.code == "SLACK_REPLAY_EXPIRED"

    # Tampered body rejected
    with pytest.raises(AdapterError) as exc_tamper:
        verify_slack_signature(
            signing_secret=secret,
            timestamp=str(now),
            raw_body=b"text=tampered",
            signature=good_sig,
            now_ts=now,
        )
    assert exc_tamper.value.code == "SLACK_BAD_SIGNATURE"


def test_slack_command_and_interaction_roundtrip(monkeypatch):
    secret = "slack-test-secret-123"
    monkeypatch.setenv("SLACK_SIGNING_SECRET", secret)
    app, store = _make_app()
    client = TestClient(app)

    ts = int(time.time())
    form_body = urlencode(
        {
            "text": "security-audit https://github.com/acme/app",
            "channel_id": "C01SEC",
            "user_id": "U99ALICE",
            "team_id": "T01ACME",
            "thread_ts": "1700000000.000100",
        }
    ).encode("utf-8")

    resp = client.post(
        "/v1/adapters/slack/commands",
        content=form_body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Slack-Request-Timestamp": str(ts),
            "X-Slack-Signature": _slack_sig(secret, ts, form_body),
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["response_type"] == "in_channel"
    room_id = data["room_id"]
    assert room_id.startswith("room-")
    actions_block = [b for b in data["blocks"] if b["type"] == "actions"][0]
    approve_btn = actions_block["elements"][0]
    assert approve_btn["action_id"] == "kell_approve"

    # Click Approve button via /slack/interactions
    inter_payload = {
        "user": {"id": "U99ALICE"},
        "actions": [{"action_id": "kell_approve", "value": approve_btn["value"]}],
    }
    inter_body = urlencode({"payload": json.dumps(inter_payload)}).encode("utf-8")
    resp2 = client.post(
        "/v1/adapters/slack/interactions",
        content=inter_body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Slack-Request-Timestamp": str(ts),
            "X-Slack-Signature": _slack_sig(secret, ts, inter_body),
        },
    )
    assert resp2.status_code == 200
    d2 = resp2.json()
    assert d2["ok"] is True
    assert d2["decision"] == "approve"
    assert d2["room_id"] == room_id
    assert any(ev["event_kind"] == "run.verified" and ev["room_id"] == room_id for ev in store.outbox)


# ---------------------------------------------------------------------------
# 2. GitHub PR Adapter & FIDES Guardrail Tests
# ---------------------------------------------------------------------------


def test_github_pr_opened_and_comment_approve(monkeypatch):
    secret = "gh-webhook-secret"
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", secret)
    app, store = _make_app()
    client = TestClient(app)

    pr_payload = json.dumps(
        {
            "action": "opened",
            "repository": {"full_name": "acme/payments"},
            "sender": {"login": "chaitanya"},
            "pull_request": {
                "number": 42,
                "html_url": "https://github.com/acme/payments/pull/42",
                "diff_url": "https://github.com/acme/payments/pull/42.diff",
                "head": {"sha": "deadbeef1234"},
                "base": {"ref": "main"},
            },
        }
    ).encode("utf-8")

    # Bad signature rejected
    bad_resp = client.post(
        "/v1/adapters/github/webhook",
        content=pr_payload,
        headers={"X-GitHub-Event": "pull_request", "X-Hub-Signature-256": "sha256=bad"},
    )
    assert bad_resp.status_code == 401

    # Valid signature triggers PR audit + wakes coding_agent SSE outbox
    ok_resp = client.post(
        "/v1/adapters/github/webhook",
        content=pr_payload,
        headers={"X-GitHub-Event": "pull_request", "X-Hub-Signature-256": _github_sig(secret, pr_payload)},
    )
    assert ok_resp.status_code == 200
    d1 = ok_resp.json()
    assert d1["action"] == "trigger_pr_audit"
    room_id = d1["room_id"]

    # PR comment `/kell approve` resolves against the same bound room
    comment_payload = json.dumps(
        {
            "action": "created",
            "repository": {"full_name": "acme/payments"},
            "sender": {"login": "reviewer1"},
            "issue": {"number": 42, "pull_request": {"url": "https://api.github.com/repos/acme/payments/pulls/42"}},
            "comment": {"body": "Looks solid.\n/kell approve ship it"},
        }
    ).encode("utf-8")
    ok_comment = client.post(
        "/v1/adapters/github/webhook",
        content=comment_payload,
        headers={"X-GitHub-Event": "issue_comment", "X-Hub-Signature-256": _github_sig(secret, comment_payload)},
    )
    assert ok_comment.status_code == 200
    d2 = ok_comment.json()
    assert d2["room_id"] == room_id
    assert d2["decision"] == "approve"
    assert store.get_binding("github", "acme/payments#42")["room_id"] == room_id


@pytest.mark.asyncio
async def test_github_pr_create_fides_gate_and_host_pinning():
    # FIDES guardrail: refuses PR creation without human_approved=True
    with pytest.raises(AdapterError) as exc:
        await create_github_pull_request(
            github_token="ghp_test",
            repo="acme/payments",
            title="Fix SSRF",
            body_markdown="Patched",
            head_branch="fix/ssrf",
            human_approved=False,
        )
    assert exc.value.code == "HUMAN_APPROVAL_REQUIRED"
    assert exc.value.status == 403

    # Host-pinned PR comment posts strictly to https://api.github.com
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(201, json={"id": 999, "html_url": "https://github.com/acme/payments/pull/42#issuecomment-999"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as cli:
        res = await post_github_pr_comment(
            github_token="ghp_test",
            repo="acme/payments",
            pr_number=42,
            body_markdown="Kell audit complete.",
            client=cli,
        )
    assert res["id"] == 999
    assert seen_urls == ["https://api.github.com/repos/acme/payments/issues/42/comments"]


# ---------------------------------------------------------------------------
# 3. Linear Webhook Adapter Tests
# ---------------------------------------------------------------------------


def test_linear_issue_label_trigger(monkeypatch):
    secret = "linear-sec"
    monkeypatch.setenv("LINEAR_WEBHOOK_SECRET", secret)
    app, store = _make_app()
    client = TestClient(app)

    payload = json.dumps(
        {
            "type": "Issue",
            "action": "update",
            "data": {
                "id": "lin-uuid-1",
                "identifier": "SEC-104",
                "title": "Audit webhook replay handling",
                "description": "Check Slack and GitHub signature verification",
                "labels": [{"name": "security"}, {"name": "kell-run"}],
            },
        }
    ).encode("utf-8")

    resp = client.post(
        "/v1/adapters/linear/webhook",
        content=payload,
        headers={"Linear-Signature": _linear_sig(secret, payload)},
    )
    assert resp.status_code == 200
    d = resp.json()
    assert d["action"] == "trigger_issue_run"
    assert store.get_binding("linear", "linear:lin-uuid-1")["room_id"] == d["room_id"]


# ---------------------------------------------------------------------------
# 4. Coding-Agent SSE Cursor Replay, Attested Submit, Escalate & Bridge Parser
# ---------------------------------------------------------------------------


def test_agent_sse_cursor_replay_submit_and_escalate():
    app, store = _make_app()
    client = TestClient(app)

    ev1 = store.publish_event(
        channel_type="coding_agent",
        room_id="room-ci-1",
        step_coord="2",
        event_kind="step.suspended",
        payload={"task": "Run pytest on auth module"},
    )
    ev2 = store.publish_event(
        channel_type="coding_agent",
        room_id="room-ci-1",
        step_coord="3",
        event_kind="step.suspended",
        payload={"task": "Verify patch diff"},
    )

    # Stream from after_seq=0 returns both events
    r_all = client.get("/v1/adapters/agent/events", params={"room_id": "room-ci-1", "after_seq": 0, "once": "true"})
    assert r_all.status_code == 200
    assert "text/event-stream" in r_all.headers["content-type"]

    # Load parse_sse_lines from scripts/kell_agent_bridge.py
    bridge_path = Path(__file__).resolve().parents[2] / "scripts" / "kell_agent_bridge.py"
    spec = importlib.util.spec_from_file_location("kell_agent_bridge", bridge_path)
    bridge = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(bridge)

    frames_all = list(bridge.parse_sse_lines(r_all.text.splitlines()))
    assert [int(f["id"]) for f in frames_all] == [ev1["seq"], ev2["seq"]]
    assert frames_all[0]["event"] == "step.suspended"

    # Reconnect with Last-Event-ID replays strictly after ev1
    r_resume = client.get(
        "/v1/adapters/agent/events",
        params={"room_id": "room-ci-1", "once": "true"},
        headers={"Last-Event-ID": str(ev1["seq"])},
    )
    frames_resume = list(bridge.parse_sse_lines(r_resume.text.splitlines()))
    assert [int(f["id"]) for f in frames_resume] == [ev2["seq"]]

    # Attested coding-agent submit
    sub_resp = client.post(
        "/v1/adapters/agent/rooms/room-ci-1/submit",
        json={
            "step_coord": "2",
            "agent_client": "codex-cli",
            "payload": {"tests_passed": 18},
            "test_exit_code": 0,
            "git_sha": "abc123def456",
        },
    )
    assert sub_resp.status_code == 200
    sub = sub_resp.json()["submission"]
    assert sub["actor_type"] == "coding_agent"
    assert sub["attestation"] == {"test_exit_code": 0, "git_sha": "abc123def456"}

    # Maker-Checker escalation to human
    esc_resp = client.post(
        "/v1/adapters/agent/rooms/room-ci-1/escalate",
        json={
            "step_coord": "3",
            "agent_client": "codex-cli",
            "reason": "Migration touches production billing table; requires human sign-off",
            "draft_proposal": {"sql": "ALTER TABLE ..."},
        },
    )
    assert esc_resp.status_code == 200
    assert any(ev["channel_type"] == "slack" and ev["event_kind"] == "step.escalated" for ev in store.outbox)


def test_mcp_rest_routes_expose_adapters():
    assert is_user_path("/v1/adapters/slack/commands") is True
    assert is_user_path("/v1/adapters/slack/interactions") is True
    assert is_user_path("/v1/adapters/github/webhook") is True
    assert is_user_path("/v1/adapters/linear/webhook") is True
    assert is_user_path("/v1/adapters/agent/events") is True
