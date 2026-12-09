"""Thumbnail suggestions on a Way, from buyers to its creator (db/248).

A published Way's picture belongs to its creator. Anyone else may send a picture as a suggestion from
/submit; it is screened, stored privately, and never shown on the Way until the creator accepts it.
Accepting copies it into `way_thumbnails` as a normal custom picture, so the catalogue serves it through
the same path as an owner upload.

The rules, in order:
  * only a published Way takes one, and not from its own creator;
  * at most DAILY_LIMIT a day from one person on one Way;
  * the same type/size/aspect rules as an owner upload, re-encoded to 1280x720 WebP;
  * the image screen must answer. A refusal is not stored; a borderline picture is stored for the
    creator to decide, because only the creator sees it;
  * the creator, and only the creator, may list or decide them.
"""
from __future__ import annotations

import base64
import hashlib
import logging
from typing import Any, Optional

from app.services import way_thumbnails as thumbs

log = logging.getLogger(__name__)

DAILY_LIMIT = 5
MAX_NOTE = 500


class ThumbnailSuggestionError(ValueError):
    """A suggestion that cannot be stored, with the sentence to show the person."""


async def _way(pool: Any, submission_id: str) -> Optional[dict]:
    try:
        row = await pool.fetchrow(
            "SELECT id::text AS id, goal_name, owner_id, status, hidden_at FROM goal_submissions "
            "WHERE id = $1::uuid", str(submission_id))
    except Exception:  # noqa: BLE001 -- not a uuid / older schema
        return None
    return dict(row) if row else None


def _reason(screen: thumbs.Screen) -> str:
    if screen.minors:
        return "sexual content involving minors"
    return screen.reason or ", ".join(screen.categories or ["unsafe content"])


async def add(pool: Any, *, submission_id: str, author_user_id: str, data: bytes,
              note: str = "", screen_fn: Any = None, send: Any = None) -> dict:
    """Store one private suggestion. -> {id, status, reason}."""
    way = await _way(pool, submission_id)
    if way is None or way["status"] not in ("approved", "ai_approved") or way.get("hidden_at"):
        raise LookupError("no such Way")
    if str(way["owner_id"]) == str(author_user_id):
        raise ThumbnailSuggestionError("this is your own Way: change its thumbnail from its page")

    recent = await pool.fetchval(
        "SELECT count(*) FROM way_thumbnail_suggestions WHERE submission_id = $1::uuid "
        "AND author_user_id = $2 AND created_at > now() - interval '1 day'",
        way["id"], str(author_user_id))
    if int(recent or 0) >= DAILY_LIMIT:
        raise ThumbnailSuggestionError("you have sent several thumbnail suggestions on this Way today; "
                                       "try again tomorrow")

    webp, phash = thumbs.normalise(data, strict=True)
    screen = await (screen_fn or thumbs.screen_image)(webp)
    if screen is None:
        raise ThumbnailSuggestionError("the image could not be checked right now; try again in a few minutes")
    if screen.decision == "reject":
        raise ThumbnailSuggestionError(f"this image can't be used: {_reason(screen)}")
    if screen.minors:
        raise ThumbnailSuggestionError("this image can't be used")

    sha = hashlib.sha256(webp).hexdigest()
    clean_note = str(note or "").strip()[:MAX_NOTE]
    sid = await pool.fetchval(
        """INSERT INTO way_thumbnail_suggestions
               (submission_id, author_user_id, sha256, webp, width, height, phash, note, reason, moderation)
           VALUES ($1::uuid, $2, $3, $4, $5, $6, $7, $8, $9, $10::jsonb)
           RETURNING id::text""",
        way["id"], str(author_user_id), sha, webp, thumbs.TARGET_W, thumbs.TARGET_H, phash,
        clean_note, ("held for the creator to decide: " + _reason(screen)) if screen.decision == "hold" else "",
        screen.as_dict())
    try:
        from app.services import way_suggestions

        text = ("Someone suggested a new thumbnail for your Way. Review it on your Way page and choose "
                "whether to use it.")
        await (send or way_suggestions.email_creator)(pool, way, text)
    except Exception:  # noqa: BLE001 -- stored is what matters; the creator still sees it on the page
        log.warning("thumbnail suggestion %s: email to the creator failed", sid, exc_info=True)
    return {"id": sid, "status": "pending",
            "reason": "held for the creator to decide" if screen.decision == "hold" else ""}


async def for_creator(pool: Any, *, submission_id: str, owner_id: str, limit: int = 20) -> list[dict]:
    """The creator's pending suggestions, newest first, with the picture as a data URL. Anyone else: LookupError."""
    way = await _way(pool, submission_id)
    if way is None or str(way["owner_id"]) != str(owner_id):
        raise LookupError("no such Way")
    rows = await pool.fetch(
        """SELECT id::text AS id, note, reason, created_at, webp
             FROM way_thumbnail_suggestions
            WHERE submission_id = $1::uuid AND status = 'pending'
            ORDER BY created_at DESC LIMIT $2""",
        way["id"], max(1, min(int(limit), 50)))
    out = []
    for r in rows:
        raw = bytes(r["webp"] or b"")
        out.append({
            "id": r["id"],
            "note": r["note"] or "",
            "reason": r["reason"] or "",
            "created_at": r["created_at"].isoformat() if hasattr(r["created_at"], "isoformat") else r["created_at"],
            "image": "data:image/webp;base64," + base64.b64encode(raw).decode("ascii"),
        })
    return out


async def decide(pool: Any, *, suggestion_id: str, owner_id: str, accept: bool) -> dict:
    """The creator accepts or dismisses one suggestion. Accepting makes it the Way's live picture."""
    row = await pool.fetchrow(
        """SELECT s.id::text AS id, s.submission_id::text AS submission_id, s.webp, s.sha256, s.phash,
                  s.status, s.moderation, g.owner_id
             FROM way_thumbnail_suggestions s
             JOIN goal_submissions g ON g.id = s.submission_id
            WHERE s.id = $1::uuid""", str(suggestion_id))
    if row is None or str(row["owner_id"]) != str(owner_id):
        raise LookupError("no such suggestion")
    if row["status"] != "pending":
        raise ThumbnailSuggestionError("this suggestion has already been decided")

    if not accept:
        await pool.execute(
            "UPDATE way_thumbnail_suggestions SET status = 'rejected', decided_at = now(), decided_by = $2 "
            "WHERE id = $1::uuid", row["id"], str(owner_id))
        return {"status": "rejected"}

    rid = await thumbs._record_custom(
        pool, row["submission_id"], str(owner_id), "ready",
        phash=int(row["phash"]), sha=row["sha256"], webp=bytes(row["webp"] or b""), where="db",
        moderation=dict(row["moderation"]) if isinstance(row["moderation"], dict) else None,
        reason="accepted from a buyer's suggestion")
    await pool.execute(
        """UPDATE way_thumbnails SET status = 'retired'
            WHERE submission_id = $1::uuid AND source = 'custom'
              AND status IN ('ready', 'held') AND id <> $2::uuid""",
        row["submission_id"], rid)
    await pool.execute(
        "UPDATE way_thumbnail_suggestions SET status = 'accepted', decided_at = now(), decided_by = $2 "
        "WHERE id = $1::uuid", row["id"], str(owner_id))
    out = await thumbs.view(pool, row["submission_id"], owner=True)
    return {"status": "accepted", **out}
