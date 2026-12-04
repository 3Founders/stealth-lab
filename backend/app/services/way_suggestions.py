"""Improvement suggestions on a Way, sent to its creator (db/237_way_suggestions.sql).

A buyer who sees how a Way could be better says so; the creator gets it by email and on their Way page. Private:
other buyers never see suggestions (reviews are the public opinion). Only published Ways take them, only signed-in
people may write one, a creator cannot suggest to themselves, and one person may leave at most DAILY_LIMIT a day on
one Way.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Optional

log = logging.getLogger(__name__)

MIN_BODY = 10
MAX_BODY = 2000
DAILY_LIMIT = 5


class SuggestionError(ValueError):
    """A suggestion that cannot be stored, with the sentence to show the person."""


async def _way(pool: Any, submission_id: str) -> Optional[dict]:
    try:
        row = await pool.fetchrow(
            "SELECT id::text AS id, goal_name, owner_id, status FROM goal_submissions WHERE id = $1::uuid",
            str(submission_id))
    except Exception:  # noqa: BLE001 -- not a uuid
        return None
    return dict(row) if row else None


async def add(pool: Any, *, submission_id: str, author_user_id: str, body: Any, send: Any = None) -> dict:
    text = " ".join(str(body or "").split()) if "\n" not in str(body or "") else str(body or "").strip()
    if len(text) < MIN_BODY:
        raise SuggestionError("say what could be better, in a sentence or two")
    if len(text) > MAX_BODY:
        raise SuggestionError(f"keep it under {MAX_BODY} characters")
    way = await _way(pool, submission_id)
    if way is None or way["status"] not in ("approved", "ai_approved"):
        raise LookupError("no such Way")
    if str(way["owner_id"]) == str(author_user_id):
        raise SuggestionError("this is your own Way: change it from your Ways page instead")
    recent = await pool.fetchval(
        "SELECT count(*) FROM way_suggestions WHERE submission_id = $1::uuid AND author_user_id = $2 "
        "AND created_at > now() - interval '1 day'", way["id"], str(author_user_id))
    if int(recent or 0) >= DAILY_LIMIT:
        raise SuggestionError("you have sent several suggestions on this Way today; try again tomorrow")
    sid = await pool.fetchval(
        "INSERT INTO way_suggestions (submission_id, author_user_id, body) VALUES ($1::uuid, $2, $3) RETURNING id::text",
        way["id"], str(author_user_id), text)
    try:
        if await (send or email_creator)(pool, way, text):
            await pool.execute("UPDATE way_suggestions SET emailed_at = now() WHERE id = $1::uuid", sid)
    except Exception:  # noqa: BLE001 -- stored is what matters; the creator still sees it on their page
        log.warning("suggestion %s: email to the creator failed", sid, exc_info=True)
    return {"id": sid, "sent": True}


async def for_creator(pool: Any, *, submission_id: str, owner_id: str, limit: int = 50) -> list[dict]:
    """The creator's own suggestions, newest first. Anyone else gets nothing (LookupError)."""
    way = await _way(pool, submission_id)
    if way is None or str(way["owner_id"]) != str(owner_id):
        raise LookupError("no such Way")
    rows = await pool.fetch(
        "SELECT id::text AS id, body, created_at, read_at FROM way_suggestions WHERE submission_id = $1::uuid "
        "ORDER BY created_at DESC LIMIT $2", way["id"], max(1, min(int(limit), 200)))
    await pool.execute("UPDATE way_suggestions SET read_at = now() WHERE submission_id = $1::uuid AND read_at IS NULL",
                       way["id"])
    return [{"id": r["id"], "body": r["body"], "created_at": r["created_at"].isoformat(),
             "new": r["read_at"] is None} for r in rows]


async def email_creator(pool: Any, way: dict, text: str) -> bool:
    """One email to the creator with the suggestion. The suggester's identity is not included."""
    import httpx

    from app.config import settings
    from app.submissions.notify import RESEND_URL, owner_email

    key = settings.resend_api_key
    sender = os.environ.get("SUBMISSION_NOTIFY_FROM") or settings.contact_notify_from
    to = await owner_email(pool, way["owner_id"])
    if not (key and sender and to):
        return False
    site = (os.environ.get("PUBLIC_SITE_URL") or "https://www.kell.org.in").rstrip("/")
    body = "\n".join([f'Someone who looked at your Way "{way["goal_name"]}" suggested an improvement:', "",
                      text, "", f"Your Way: {site}/way/{way['id']}", "", "-- kell"])
    async with httpx.AsyncClient(timeout=10.0) as c:
        r = await c.post(RESEND_URL, json={"from": sender, "to": [to],
                                           "subject": f'A suggestion for your Way "{way["goal_name"][:80]}"',
                                           "text": body}, headers={"Authorization": f"Bearer {key}"})
    return 200 <= r.status_code < 300
