"""Unified Channel Adapter REST & SSE endpoints (Slack, GitHub PR, Linear, Coding-Agent SSE).

All inbound webhooks verify their cryptographic HMAC signature in constant time before parsing
or mutating any state. Coding-agent workers subscribe to cursor-replayed SSE (`after_seq` /
`Last-Event-ID`) instead of polling, and either submit attested outputs or escalate to a human
via Maker-Checker handoff.
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from typing import Any, Optional
from urllib.parse import parse_qs

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.services.channel_adapters import (
    AdapterError,
    ChannelType,
    InMemoryChannelStore,
    build_slack_suspended_blocks,
    parse_github_webhook,
    parse_kell_command,
    parse_linear_webhook,
    verify_github_signature,
    verify_linear_signature,
    verify_slack_signature,
)

router = APIRouter(prefix="/v1/adapters", tags=["adapters"])

_DEFAULT_STORE = InMemoryChannelStore()


def get_channel_store(request: Request) -> InMemoryChannelStore:
    store = getattr(request.app.state, "channel_store", None)
    if store is None:
        return _DEFAULT_STORE
    return store


def reset_default_channel_store() -> InMemoryChannelStore:
    global _DEFAULT_STORE
    _DEFAULT_STORE = InMemoryChannelStore()
    return _DEFAULT_STORE


def _raise_adapter(exc: AdapterError) -> None:
    raise HTTPException(status_code=exc.status, detail={"code": exc.code, "message": exc.message})


def _public_room_url(room_id: str) -> str:
    origin = (os.environ.get("KELL_PUBLIC_ORIGIN") or "https://www.kell.org.in").rstrip("/")
    return f"{origin}/chat?room={room_id}"


# ---------------------------------------------------------------------------
# 1. Slack Slash Commands & Interactive Block Kit Callbacks
# ---------------------------------------------------------------------------


@router.post("/slack/commands")
async def slack_commands(
    request: Request,
    x_slack_signature: str = Header(default="", alias="X-Slack-Signature"),
    x_slack_request_timestamp: str = Header(default="", alias="X-Slack-Request-Timestamp"),
) -> dict[str, Any]:
    raw_body = await request.body()
    secret = os.environ.get("SLACK_SIGNING_SECRET", "")
    try:
        verify_slack_signature(
            signing_secret=secret,
            timestamp=x_slack_request_timestamp,
            raw_body=raw_body,
            signature=x_slack_signature,
        )
    except AdapterError as exc:
        _raise_adapter(exc)

    form = parse_qs(raw_body.decode("utf-8", errors="replace"), keep_blank_values=True)
    text = (form.get("text") or [""])[0]
    channel_id = (form.get("channel_id") or ["direct"])[0]
    user_id = (form.get("user_id") or ["slack-user"])[0]
    team_id = (form.get("team_id") or ["team"])[0]
    thread_ts = (form.get("thread_ts") or [""])[0]
    response_url = (form.get("response_url") or [""])[0]

    parsed = parse_kell_command(text)
    action = parsed["action"]
    if action == "help":
        return {
            "response_type": "ephemeral",
            "text": "Usage: `/kell <way-slug> <target-url-or-args>` | `/kell approve` | `/kell reject` | `/kell status`",
        }

    store = get_channel_store(request)
    thread_key = f"{team_id}:{channel_id}:{thread_ts or user_id}"

    if action == "run":
        room_id = f"room-{uuid.uuid4().hex[:12]}"
        binding = store.bind_thread(
            channel_type="slack",
            external_thread_key=thread_key,
            room_id=room_id,
            owner_id=f"slack:{user_id}",
            delivery_target={"channel_id": channel_id, "response_url": response_url, "thread_ts": thread_ts},
        )
        blocks = build_slack_suspended_blocks(
            room_id=room_id,
            step_coord="1",
            step_title=f"Start {parsed['way_slug']}",
            prompt_summary=f"Triggered `/kell {parsed['way_slug']} {parsed['args']}`. Approve scope to execute.",
            callback_id=f"cb-{room_id}-1",
            room_url=_public_room_url(room_id),
        )
        store.publish_event(
            channel_type="slack",
            room_id=room_id,
            step_coord="1",
            event_kind="step.suspended",
            payload={"way_slug": parsed["way_slug"], "args": parsed["args"], "thread_key": thread_key},
        )
        return {
            "response_type": "in_channel",
            "text": f"Started Kell Way `{parsed['way_slug']}` in room `{room_id}`.",
            "room_id": room_id,
            "binding_id": binding["id"],
            "blocks": blocks,
        }

    existing = store.get_binding("slack", thread_key)
    if not existing:
        return {
            "response_type": "ephemeral",
            "text": f"No active Kell room bound to this Slack thread for `/kell {action}`.",
        }
    if action == "status":
        return {
            "response_type": "ephemeral",
            "text": f"Bound room `{existing['room_id']}`: {_public_room_url(existing['room_id'])}",
            "room_id": existing["room_id"],
        }
    ev_kind = "run.verified" if action == "approve" else "run.rolled_back"
    ev = store.publish_event(
        channel_type="slack",
        room_id=existing["room_id"],
        event_kind=ev_kind,
        payload={"decision": action, "actor": f"slack:{user_id}", "args": parsed["args"]},
    )
    return {
        "response_type": "in_channel",
        "text": f"Recorded `{action}` for room `{existing['room_id']}` (seq {ev['seq']}).",
        "room_id": existing["room_id"],
        "seq": ev["seq"],
    }


@router.post("/slack/interactions")
async def slack_interactions(
    request: Request,
    x_slack_signature: str = Header(default="", alias="X-Slack-Signature"),
    x_slack_request_timestamp: str = Header(default="", alias="X-Slack-Request-Timestamp"),
) -> dict[str, Any]:
    raw_body = await request.body()
    secret = os.environ.get("SLACK_SIGNING_SECRET", "")
    try:
        verify_slack_signature(
            signing_secret=secret,
            timestamp=x_slack_request_timestamp,
            raw_body=raw_body,
            signature=x_slack_signature,
        )
    except AdapterError as exc:
        _raise_adapter(exc)

    form = parse_qs(raw_body.decode("utf-8", errors="replace"), keep_blank_values=True)
    payload_raw = (form.get("payload") or [""])[0]
    try:
        payload = json.loads(payload_raw) if payload_raw else {}
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="invalid Slack interaction payload JSON") from exc

    actions = payload.get("actions") or []
    if not actions or not isinstance(actions[0], dict):
        return {"ok": True, "ignored": True}

    act = actions[0]
    action_id = str(act.get("action_id") or "")
    try:
        val = json.loads(act.get("value") or "{}")
    except json.JSONDecodeError:
        val = {}

    room_id = str(val.get("room_id") or "")
    step_coord = str(val.get("step_coord") or "1")
    callback_id = str(val.get("callback_id") or "")
    decision = "approve" if action_id == "kell_approve" or val.get("decision") == "approve" else "reject"
    user_id = str((payload.get("user") or {}).get("id") or "slack-user")

    store = get_channel_store(request)
    ev = store.publish_event(
        channel_type="slack",
        room_id=room_id,
        step_coord=step_coord,
        event_kind="run.verified" if decision == "approve" else "run.rolled_back",
        payload={
            "decision": decision,
            "callback_id": callback_id,
            "actor": f"slack:{user_id}",
            "actor_type": "human",
        },
    )
    return {
        "ok": True,
        "replace_original": True,
        "room_id": room_id,
        "step_coord": step_coord,
        "decision": decision,
        "seq": ev["seq"],
        "text": f"Step {step_coord} `{decision}` recorded by <@{user_id}> for room `{room_id}`.",
    }


# ---------------------------------------------------------------------------
# 2. GitHub PR Webhook Adapter
# ---------------------------------------------------------------------------


@router.post("/github/webhook")
async def github_webhook(
    request: Request,
    x_hub_signature_256: str = Header(default="", alias="X-Hub-Signature-256"),
    x_github_event: str = Header(default="", alias="X-GitHub-Event"),
) -> dict[str, Any]:
    raw_body = await request.body()
    secret = os.environ.get("GITHUB_WEBHOOK_SECRET", "")
    try:
        verify_github_signature(
            webhook_secret=secret,
            raw_body=raw_body,
            signature_256=x_hub_signature_256,
        )
    except AdapterError as exc:
        _raise_adapter(exc)

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="invalid GitHub webhook JSON") from exc

    parsed = parse_github_webhook(x_github_event, payload)
    if parsed is None:
        return {"ok": True, "ignored": True, "event": x_github_event}

    store = get_channel_store(request)
    thread_key = parsed["external_thread_key"]
    action = parsed["action"]

    if action in ("trigger_pr_audit", "pr_command_audit"):
        existing = store.get_binding("github", thread_key)
        room_id = existing["room_id"] if existing else f"room-{uuid.uuid4().hex[:12]}"
        binding = store.bind_thread(
            channel_type="github",
            external_thread_key=thread_key,
            room_id=room_id,
            owner_id=f"github:{parsed['actor']}",
            delivery_target={
                "repo": parsed["repo"],
                "pr_number": parsed["pr_number"],
                "pr_url": parsed["pr_url"],
                "head_sha": parsed.get("head_sha", ""),
            },
        )
        ev = store.publish_event(
            channel_type="coding_agent",
            room_id=room_id,
            step_coord="1",
            event_kind="step.suspended",
            payload={
                "trigger": action,
                "repo": parsed["repo"],
                "pr_number": parsed["pr_number"],
                "pr_url": parsed["pr_url"],
                "head_sha": parsed.get("head_sha", ""),
                "args": parsed.get("args", ""),
            },
        )
        return {
            "ok": True,
            "action": action,
            "room_id": room_id,
            "binding_id": binding["id"],
            "event_seq": ev["seq"],
        }

    existing = store.get_binding("github", thread_key)
    room_id = existing["room_id"] if existing else f"room-{uuid.uuid4().hex[:12]}"
    decision = "approve" if action == "pr_command_approve" else "reject"
    ev = store.publish_event(
        channel_type="github",
        room_id=room_id,
        event_kind="run.verified" if decision == "approve" else "run.rolled_back",
        payload={
            "decision": decision,
            "actor": f"github:{parsed['actor']}",
            "actor_type": "human",
            "repo": parsed["repo"],
            "pr_number": parsed["pr_number"],
            "args": parsed.get("args", ""),
        },
    )
    return {
        "ok": True,
        "action": action,
        "decision": decision,
        "room_id": room_id,
        "event_seq": ev["seq"],
    }


# ---------------------------------------------------------------------------
# 3. Linear Webhook Adapter
# ---------------------------------------------------------------------------


@router.post("/linear/webhook")
async def linear_webhook(
    request: Request,
    linear_signature: str = Header(default="", alias="Linear-Signature"),
) -> dict[str, Any]:
    raw_body = await request.body()
    secret = os.environ.get("LINEAR_WEBHOOK_SECRET", "")
    try:
        verify_linear_signature(
            webhook_secret=secret,
            raw_body=raw_body,
            signature=linear_signature,
        )
    except AdapterError as exc:
        _raise_adapter(exc)

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="invalid Linear webhook JSON") from exc

    parsed = parse_linear_webhook(payload)
    if parsed is None:
        return {"ok": True, "ignored": True}

    store = get_channel_store(request)
    thread_key = parsed["external_thread_key"]
    action = parsed["action"]

    if action == "trigger_issue_run":
        existing = store.get_binding("linear", thread_key)
        room_id = existing["room_id"] if existing else f"room-{uuid.uuid4().hex[:12]}"
        binding = store.bind_thread(
            channel_type="linear",
            external_thread_key=thread_key,
            room_id=room_id,
            owner_id="linear:webhook",
            delivery_target={"issue_id": parsed["issue_id"], "identifier": parsed["identifier"]},
        )
        ev = store.publish_event(
            channel_type="coding_agent",
            room_id=room_id,
            step_coord="1",
            event_kind="step.suspended",
            payload={
                "trigger": action,
                "issue_id": parsed["issue_id"],
                "identifier": parsed["identifier"],
                "title": parsed["title"],
                "description": parsed["description"],
            },
        )
        return {
            "ok": True,
            "action": action,
            "room_id": room_id,
            "binding_id": binding["id"],
            "event_seq": ev["seq"],
        }

    existing = store.get_binding("linear", thread_key)
    room_id = existing["room_id"] if existing else f"room-{uuid.uuid4().hex[:12]}"
    decision = "approve" if parsed.get("command") == "approve" else "reject"
    ev = store.publish_event(
        channel_type="linear",
        room_id=room_id,
        event_kind="run.verified" if decision == "approve" else "run.rolled_back",
        payload={"decision": decision, "issue_id": parsed["issue_id"], "args": parsed.get("args", "")},
    )
    return {"ok": True, "action": action, "decision": decision, "room_id": room_id, "event_seq": ev["seq"]}


# ---------------------------------------------------------------------------
# 4. Coding-Agent Adapter (Cursor-Replayed SSE + Attested Submit + Escalation)
# ---------------------------------------------------------------------------


class AgentSubmitBody(BaseModel):
    step_coord: str = Field(..., min_length=1, max_length=64)
    agent_client: str = Field(default="kell-bridge", min_length=1, max_length=120)
    payload: dict[str, Any] = Field(default_factory=dict)
    test_exit_code: Optional[int] = None
    git_sha: Optional[str] = Field(default=None, max_length=64)


class AgentEscalateBody(BaseModel):
    step_coord: str = Field(..., min_length=1, max_length=64)
    agent_client: str = Field(default="kell-bridge", min_length=1, max_length=120)
    reason: str = Field(..., min_length=1, max_length=2000)
    draft_proposal: dict[str, Any] = Field(default_factory=dict)


def _format_sse(ev: dict[str, Any]) -> str:
    return f"id: {ev['seq']}\nevent: {ev['event_kind']}\ndata: {json.dumps(ev, separators=(',', ':'))}\n\n"


@router.get("/agent/events")
async def agent_events_stream(
    request: Request,
    room_id: Optional[str] = Query(default=None),
    after_seq: int = Query(default=0, ge=0),
    channel_type: ChannelType = Query(default="coding_agent"),
    once: bool = Query(default=False),
    last_event_id: Optional[str] = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    """Cursor-replayed SSE stream for headless coding agents (`kell-bridge`)."""
    cursor = after_seq
    if cursor == 0 and last_event_id:
        try:
            cursor = max(0, int(last_event_id.strip()))
        except ValueError:
            cursor = 0

    store = get_channel_store(request)

    async def _gen():
        nonlocal cursor
        events = store.list_events_since(channel_type=channel_type, after_seq=cursor, room_id=room_id)
        for ev in events:
            cursor = max(cursor, int(ev["seq"]))
            yield _format_sse(ev)
        if once:
            return
        idle_ticks = 0
        while not await request.is_disconnected():
            await asyncio.sleep(0.5)
            new_events = store.list_events_since(channel_type=channel_type, after_seq=cursor, room_id=room_id)
            if new_events:
                idle_ticks = 0
                for ev in new_events:
                    cursor = max(cursor, int(ev["seq"]))
                    yield _format_sse(ev)
            else:
                idle_ticks += 1
                if idle_ticks % 20 == 0:
                    yield ": keepalive\n\n"

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/agent/rooms/{room_id}/submit")
async def agent_submit_step(room_id: str, body: AgentSubmitBody, request: Request) -> dict[str, Any]:
    """Record an attested coding-agent step completion (`actor_type="coding_agent"`)."""
    store = get_channel_store(request)
    rec = store.submit_agent_step(
        room_id=room_id,
        step_coord=body.step_coord,
        agent_client=body.agent_client,
        payload=body.payload,
        test_exit_code=body.test_exit_code,
        git_sha=body.git_sha,
    )
    ev = store.publish_event(
        channel_type="coding_agent",
        room_id=room_id,
        step_coord=body.step_coord,
        event_kind="run.verified",
        payload={
            "submission_id": rec["id"],
            "actor_type": "coding_agent",
            "agent_client": body.agent_client,
            "attestation": rec["attestation"],
        },
    )
    return {"ok": True, "submission": rec, "event_seq": ev["seq"]}


@router.post("/agent/rooms/{room_id}/escalate")
async def agent_escalate_step(room_id: str, body: AgentEscalateBody, request: Request) -> dict[str, Any]:
    """Maker-Checker handoff: agent escalates a step to a human with a pre-filled draft proposal."""
    store = get_channel_store(request)
    esc = store.escalate_to_human(
        room_id=room_id,
        step_coord=body.step_coord,
        agent_client=body.agent_client,
        reason=body.reason,
        draft_proposal=body.draft_proposal,
    )
    return {"ok": True, "escalation": esc}
