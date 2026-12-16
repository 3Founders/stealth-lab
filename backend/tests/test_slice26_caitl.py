import pytest
from fastapi import HTTPException

from app.api import harness_proxy
from app.services import authn, room_agent_handoff


def test_handoff_token_roundtrip_and_cross_room_block(monkeypatch):
    monkeypatch.setenv("KELL_HARNESS_TOKEN_SECRET", "test-slice26-secret-key")
    tok = room_agent_handoff.mint_handoff_token(room_id="room-A", owner_id="user-1", ttl_sec=600)
    claims = room_agent_handoff.verify_handoff_token(f"Bearer {tok}", expected_room_id="room-A")
    assert claims["room_id"] == "room-A"
    assert claims["owner_id"] == "user-1"
    assert claims["source_visibility"] == "coding_agent_handoff"

    # Cross-room replay must fail closed with 403
    with pytest.raises(HTTPException) as exc:
        room_agent_handoff.verify_handoff_token(f"Bearer {tok}", expected_room_id="room-B")
    assert exc.value.status_code == 403
    assert exc.value.detail["code"] == "HANDOFF_TOKEN_WRONG_ROOM"


def test_sandbox_token_cannot_impersonate_handoff(monkeypatch):
    monkeypatch.setenv("KELL_HARNESS_TOKEN_SECRET", "test-slice26-secret-key")
    sandbox_tok = harness_proxy.mint_run_token(
        run_id="run-1", room_id="room-A", owner_id="user-1", source_visibility="sealed"
    )
    with pytest.raises(HTTPException) as exc:
        room_agent_handoff.verify_handoff_token(f"Bearer {sandbox_tok}", expected_room_id="room-A")
    assert exc.value.status_code == 403
    assert exc.value.detail["code"] == "HANDOFF_TOKEN_WRONG_SCOPE"


def test_handoff_prompt_uses_bearer_header_never_query_string(monkeypatch):
    monkeypatch.setenv("KELL_HARNESS_TOKEN_SECRET", "test-slice26-secret-key")
    payload = room_agent_handoff.build_handoff_payload(room_id="room-123", owner_id="user-1")
    assert "?token=" not in payload["prompt"]
    assert "Authorization: Bearer krt1." in payload["prompt"]
    assert "read-only" in payload["prompt"].lower()


def test_authn_exempt_regex_is_strictly_scoped():
    sha = "a" * 64
    assert authn._is_exempt_path("/v1/rooms/01a2-room/agent-brief") is True
    assert authn._is_exempt_path("/v1/rooms/01a2-room/agent-wait") is True
    assert authn._is_exempt_path("/v1/rooms/01a2-room/agent-resume") is True
    assert authn._is_exempt_path(f"/v1/rooms/01a2-room/agent-blobs/{sha}") is True

    # Must NEVER exempt user-authed room endpoints
    assert authn._is_exempt_path("/v1/rooms/01a2-room/agent-handoff") is False
    assert authn._is_exempt_path("/v1/rooms/01a2-room/agent-presence") is False
    assert authn._is_exempt_path("/v1/rooms/01a2-room/events") is False
    assert authn._is_exempt_path("/v1/rooms/01a2-room/shred") is False
    assert authn._is_exempt_path(f"/v1/rooms/01a2-room/blobs/{sha}") is False
    assert authn._is_exempt_path("/v1/rooms/01a2-room/agent-blobs/not-a-sha") is False

    from app.mcp_server import rest_routes
    for p in ("/v1/rooms/01a2-room/agent-handoff", "/v1/rooms/01a2-room/agent-presence"):
        assert rest_routes.is_user_path(p) is True, f"expected user_app: {p}"
        assert rest_routes.is_internal_path(p) is False
    for p in (
        "/v1/rooms/01a2-room/agent-brief",
        "/v1/rooms/01a2-room/agent-wait",
        "/v1/rooms/01a2-room/agent-resume",
        f"/v1/rooms/01a2-room/agent-blobs/{sha}",
    ):
        assert rest_routes.is_internal_path(p) is True, f"expected internal_app (krt1.* auth): {p}"
        assert rest_routes.is_user_path(p) is False


def test_assignee_policy_gate():
    assert room_agent_handoff.step_allows_coding_agent({"assignee": "coding_agent"}) is True
    assert room_agent_handoff.step_allows_coding_agent({"assignee": "coding-agent"}) is True
    assert room_agent_handoff.step_allows_coding_agent({"assignee": "human_or_agent"}) is True
    assert room_agent_handoff.step_allows_coding_agent({"assignee": "human-or-agent"}) is True
    assert room_agent_handoff.step_allows_coding_agent({"assignee": "buyer"}) is False
    assert room_agent_handoff.step_allows_coding_agent({"assignee": "reviewer"}) is False
    assert room_agent_handoff.step_allows_coding_agent({}) is False


def test_agent_brief_uses_nonce_delimiters_and_read_only_rules():
    state = {
        "status": "suspended",
        "revision": 5,
        "is_terminal": False,
        "question": {
            "coord": "3",
            "label": "Select target directories",
            "prompt": "Pick subdirectories to audit",
            "assignee": "coding_agent",
            "allows_coding_agent": True,
        },
        "artifacts": [],
        "recent_context": {"step_2": "repo tree summary"},
    }
    md = room_agent_handoff.render_agent_brief(room_id="room-1", state=state, token="krt1.abc.def")
    assert '<kell_untrusted_context nonce="' in md
    assert "</kell_untrusted_context>" in md
    assert "Read-only local inspection only" in md
    assert "Idempotency-Key:" in md
    assert "Authorization: Bearer krt1.abc.def" in md
