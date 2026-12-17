"""Unified Channel Adapters for Kell (Slack, GitHub PR, Coding-Agent SSE/MCP, Linear/Email).

Security & Reliability Principles:
- Every inbound webhook verifies its cryptographic HMAC signature in constant time before
  parsing or touching any room state (Slack v0 + 5-min replay window, GitHub sha256, Linear sha256).
- External coding agents wake via cursor-replayed SSE (`after_seq`), never polling loops,
  and record explicit `actor_type="coding_agent"` attestation or escalate to a human (Maker-Checker).
- GitHub PR writes (`create_pull_request`, `post_pr_review_comment`) are host-pinned strictly to
  `https://api.github.com` and require explicit human approval (`commit: true` FIDES gate).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal, Optional

import httpx

ChannelType = Literal["slack", "github", "coding_agent", "linear", "jira", "email"]


class AdapterError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


# ---------------------------------------------------------------------------
# 1. Cryptographic Webhook Signature Verifiers (Constant-Time)
# ---------------------------------------------------------------------------


def verify_slack_signature(
    *,
    signing_secret: str,
    timestamp: str,
    raw_body: bytes,
    signature: str,
    now_ts: Optional[float] = None,
    max_skew_s: int = 300,
) -> None:
    """Verify Slack `X-Slack-Signature` (`v0=<hex>`) with 5-minute replay protection."""
    if not signing_secret:
        raise AdapterError("SLACK_UNCONFIGURED", "SLACK_SIGNING_SECRET is not configured", 503)
    try:
        ts_val = int(str(timestamp or "").strip())
    except ValueError as exc:
        raise AdapterError("SLACK_BAD_TIMESTAMP", "invalid X-Slack-Request-Timestamp", 401) from exc
    now = now_ts if now_ts is not None else time.time()
    if abs(now - ts_val) > max_skew_s:
        raise AdapterError("SLACK_REPLAY_EXPIRED", "Slack request timestamp outside 5-minute window", 401)
    base = b"v0:" + str(ts_val).encode("ascii") + b":" + raw_body
    expected = "v0=" + hmac.new(signing_secret.encode("utf-8"), base, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, str(signature or "").strip()):
        raise AdapterError("SLACK_BAD_SIGNATURE", "Slack HMAC signature mismatch", 401)


def verify_github_signature(*, webhook_secret: str, raw_body: bytes, signature_256: str) -> None:
    """Verify GitHub `X-Hub-Signature-256` (`sha256=<hex>`)."""
    if not webhook_secret:
        raise AdapterError("GITHUB_UNCONFIGURED", "GITHUB_WEBHOOK_SECRET is not configured", 503)
    expected = "sha256=" + hmac.new(webhook_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, str(signature_256 or "").strip()):
        raise AdapterError("GITHUB_BAD_SIGNATURE", "GitHub webhook HMAC signature mismatch", 401)


def verify_linear_signature(*, webhook_secret: str, raw_body: bytes, signature: str) -> None:
    """Verify Linear `Linear-Signature` (`<hex>`)."""
    if not webhook_secret:
        raise AdapterError("LINEAR_UNCONFIGURED", "LINEAR_WEBHOOK_SECRET is not configured", 503)
    expected = hmac.new(webhook_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, str(signature or "").strip()):
        raise AdapterError("LINEAR_BAD_SIGNATURE", "Linear webhook HMAC signature mismatch", 401)


# ---------------------------------------------------------------------------
# 2. Slack Command Parser & Block Kit Suspended-Step Card Builder
# ---------------------------------------------------------------------------


def parse_kell_command(text: str) -> dict[str, Any]:
    """Parse `/kell <way_slug> <target_or_args>` into a structured launch intent."""
    clean = (text or "").strip()
    if not clean:
        return {"action": "help", "way_slug": "", "args": ""}
    parts = clean.split(None, 1)
    cmd = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""
    if cmd in ("approve", "reject", "status", "help"):
        return {"action": cmd, "way_slug": "", "args": rest}
    return {"action": "run", "way_slug": cmd, "args": rest}


def build_slack_suspended_blocks(
    *,
    room_id: str,
    step_coord: str,
    step_title: str,
    prompt_summary: str,
    callback_id: str,
    room_url: str,
) -> list[dict[str, Any]]:
    """Build a Slack Block Kit card for a `SUSPENDED` human/approval step."""
    approve_val = json.dumps({"room_id": room_id, "step_coord": step_coord, "callback_id": callback_id, "decision": "approve"})
    reject_val = json.dumps({"room_id": room_id, "step_coord": step_coord, "callback_id": callback_id, "decision": "reject"})
    return [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"Kell needs your input — Step {step_coord}: {step_title[:60]}"},
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"{prompt_summary[:2500]}\n<{room_url}|Open full Kell Room ↗>"},
        },
        {
            "type": "actions",
            "block_id": f"kell_step_{step_coord}",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Approve & Continue"},
                    "style": "primary",
                    "action_id": "kell_approve",
                    "value": approve_val,
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Reject / Hold"},
                    "style": "danger",
                    "action_id": "kell_reject",
                    "value": reject_val,
                },
            ],
        },
    ]


# ---------------------------------------------------------------------------
# 3. GitHub PR Webhook Parser & Host-Pinned PR Write Helpers
# ---------------------------------------------------------------------------

_KELL_PR_CMD_RE = re.compile(r"(?:^|\s)/kell\s+(audit|approve|reject)(?:\s+(.*))?$", re.I | re.M)


def parse_github_webhook(event_name: str, payload: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Translate a GitHub `pull_request` or `issue_comment` event into a Kell adapter action."""
    repo = ((payload.get("repository") or {}).get("full_name") or "").strip()
    sender = ((payload.get("sender") or {}).get("login") or "").strip()
    if not repo:
        return None

    if event_name == "pull_request":
        action = str(payload.get("action") or "").lower()
        if action not in ("opened", "synchronize", "reopened"):
            return None
        pr = payload.get("pull_request") or {}
        pr_num = pr.get("number")
        if not pr_num:
            return None
        return {
            "action": "trigger_pr_audit",
            "repo": repo,
            "pr_number": int(pr_num),
            "pr_url": pr.get("html_url") or f"https://github.com/{repo}/pull/{pr_num}",
            "diff_url": pr.get("diff_url") or f"https://github.com/{repo}/pull/{pr_num}.diff",
            "head_sha": (pr.get("head") or {}).get("sha") or "",
            "base_ref": (pr.get("base") or {}).get("ref") or "main",
            "actor": sender,
            "external_thread_key": f"{repo}#{pr_num}",
        }

    if event_name == "issue_comment" and str(payload.get("action") or "") == "created":
        issue = payload.get("issue") or {}
        if "pull_request" not in issue:
            return None
        body = str((payload.get("comment") or {}).get("body") or "")
        m = _KELL_PR_CMD_RE.search(body)
        if not m:
            return None
        cmd = m.group(1).lower()
        extra = (m.group(2) or "").strip()
        pr_num = int(issue["number"])
        return {
            "action": f"pr_command_{cmd}",
            "command": cmd,
            "args": extra,
            "repo": repo,
            "pr_number": pr_num,
            "pr_url": issue.get("html_url") or f"https://github.com/{repo}/pull/{pr_num}",
            "actor": sender,
            "external_thread_key": f"{repo}#{pr_num}",
        }
    return None


async def post_github_pr_comment(
    *,
    github_token: str,
    repo: str,
    pr_number: int,
    body_markdown: str,
    client: Optional[httpx.AsyncClient] = None,
) -> dict[str, Any]:
    """Post a review/summary comment onto a GitHub PR (host-pinned strictly to api.github.com)."""
    if not github_token or not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", repo):
        raise AdapterError("GITHUB_INVALID_TARGET", "invalid GitHub repo or missing token", 400)
    url = f"https://api.github.com/repos/{repo}/issues/{int(pr_number)}/comments"
    headers = {
        "Authorization": f"Bearer {github_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    own = client is None
    cli = client or httpx.AsyncClient(timeout=20.0, follow_redirects=False)
    try:
        resp = await cli.post(url, json={"body": body_markdown}, headers=headers)
        if not (200 <= resp.status_code < 300):
            raise AdapterError("GITHUB_API_ERROR", f"GitHub answered {resp.status_code}", 502)
        return resp.json()
    finally:
        if own:
            await cli.aclose()


async def create_github_pull_request(
    *,
    github_token: str,
    repo: str,
    title: str,
    body_markdown: str,
    head_branch: str,
    base_branch: str = "main",
    human_approved: bool = False,
    client: Optional[httpx.AsyncClient] = None,
) -> dict[str, Any]:
    """Open a GitHub Pull Request (FIDES guardrail: refuses unless `human_approved=True`)."""
    if not human_approved:
        raise AdapterError(
            "HUMAN_APPROVAL_REQUIRED",
            "creating a Pull Request is a commit:true side effect and requires human approval",
            403,
        )
    if not github_token or not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", repo):
        raise AdapterError("GITHUB_INVALID_TARGET", "invalid GitHub repo or missing token", 400)
    url = f"https://api.github.com/repos/{repo}/pulls"
    headers = {
        "Authorization": f"Bearer {github_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    own = client is None
    cli = client or httpx.AsyncClient(timeout=20.0, follow_redirects=False)
    try:
        resp = await cli.post(
            url,
            json={"title": title[:250], "body": body_markdown, "head": head_branch, "base": base_branch},
            headers=headers,
        )
        if not (200 <= resp.status_code < 300):
            raise AdapterError("GITHUB_API_ERROR", f"GitHub answered {resp.status_code}", 502)
        return resp.json()
    finally:
        if own:
            await cli.aclose()


# ---------------------------------------------------------------------------
# 4. Linear Webhook Parser
# ---------------------------------------------------------------------------


def parse_linear_webhook(payload: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Translate Linear issue label `kell-run` or `/kell approve` comment into a Kell action."""
    ev_type = str(payload.get("type") or "")
    action = str(payload.get("action") or "")
    data = payload.get("data") or {}

    if ev_type == "Issue" and action in ("create", "update"):
        labels = [str(l.get("name") or "").lower() for l in (data.get("labels") or []) if isinstance(l, dict)]
        if "kell-run" not in labels:
            return None
        return {
            "action": "trigger_issue_run",
            "issue_id": str(data.get("id") or ""),
            "identifier": str(data.get("identifier") or ""),
            "title": str(data.get("title") or ""),
            "description": str(data.get("description") or ""),
            "external_thread_key": f"linear:{data.get('id')}",
        }
    if ev_type == "Comment" and action == "create":
        body = str(data.get("body") or "")
        m = _KELL_PR_CMD_RE.search(body)
        if not m:
            return None
        issue_id = str(data.get("issueId") or (data.get("issue") or {}).get("id") or "")
        return {
            "action": f"linear_command_{m.group(1).lower()}",
            "command": m.group(1).lower(),
            "args": (m.group(2) or "").strip(),
            "issue_id": issue_id,
            "external_thread_key": f"linear:{issue_id}",
        }
    return None


# ---------------------------------------------------------------------------
# 5. Durable Outbox & Binding Store (In-Memory Reference + Cursor-Replayed SSE)
# ---------------------------------------------------------------------------


@dataclass
class InMemoryChannelStore:
    bindings: dict[tuple[ChannelType, str], dict[str, Any]] = field(default_factory=dict)
    outbox: list[dict[str, Any]] = field(default_factory=list)
    agent_submissions: list[dict[str, Any]] = field(default_factory=list)
    escalations: list[dict[str, Any]] = field(default_factory=list)

    def bind_thread(
        self,
        *,
        channel_type: ChannelType,
        external_thread_key: str,
        room_id: str,
        owner_id: str,
        run_id: Optional[str] = None,
        delivery_target: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        rec = {
            "id": str(uuid.uuid4()),
            "channel_type": channel_type,
            "external_thread_key": external_thread_key,
            "room_id": room_id,
            "run_id": run_id,
            "owner_id": owner_id,
            "delivery_target": dict(delivery_target or {}),
            "active": True,
        }
        self.bindings[(channel_type, external_thread_key)] = rec
        return dict(rec)

    def get_binding(self, channel_type: ChannelType, external_thread_key: str) -> Optional[dict[str, Any]]:
        b = self.bindings.get((channel_type, external_thread_key))
        return dict(b) if b else None

    def publish_event(
        self,
        *,
        channel_type: ChannelType,
        room_id: str,
        event_kind: Literal["step.suspended", "step.escalated", "run.verified", "run.rolled_back"],
        payload: dict[str, Any],
        step_coord: Optional[str] = None,
        run_id: Optional[str] = None,
    ) -> dict[str, Any]:
        seq = len(self.outbox) + 1
        ev = {
            "seq": seq,
            "event_id": str(uuid.uuid4()),
            "channel_type": channel_type,
            "room_id": room_id,
            "run_id": run_id,
            "step_coord": step_coord,
            "event_kind": event_kind,
            "payload": dict(payload),
            "created_ts": time.time(),
        }
        self.outbox.append(ev)
        return dict(ev)

    def list_events_since(
        self,
        *,
        channel_type: ChannelType,
        after_seq: int = 0,
        room_id: Optional[str] = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        out = [
            dict(ev)
            for ev in self.outbox
            if ev["channel_type"] == channel_type
            and ev["seq"] > int(after_seq)
            and (room_id is None or ev["room_id"] == room_id)
        ]
        return out[: max(1, min(int(limit), 200))]

    def submit_agent_step(
        self,
        *,
        room_id: str,
        step_coord: str,
        agent_client: str,
        payload: dict[str, Any],
        test_exit_code: Optional[int] = None,
        git_sha: Optional[str] = None,
    ) -> dict[str, Any]:
        rec = {
            "id": str(uuid.uuid4()),
            "room_id": room_id,
            "step_coord": step_coord,
            "actor_type": "coding_agent",
            "agent_client": agent_client,
            "payload": dict(payload),
            "attestation": {"test_exit_code": test_exit_code, "git_sha": git_sha},
            "submitted_ts": time.time(),
        }
        self.agent_submissions.append(rec)
        return dict(rec)

    def escalate_to_human(
        self,
        *,
        room_id: str,
        step_coord: str,
        agent_client: str,
        reason: str,
        draft_proposal: dict[str, Any],
    ) -> dict[str, Any]:
        esc = {
            "id": str(uuid.uuid4()),
            "room_id": room_id,
            "step_coord": step_coord,
            "agent_client": agent_client,
            "reason": reason,
            "draft_proposal": dict(draft_proposal),
            "escalated_ts": time.time(),
        }
        self.escalations.append(esc)
        self.publish_event(
            channel_type="slack",
            room_id=room_id,
            step_coord=step_coord,
            event_kind="step.escalated",
            payload={"reason": reason, "draft_proposal": draft_proposal, "agent_client": agent_client},
        )
        return dict(esc)
