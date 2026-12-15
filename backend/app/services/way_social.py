"""Social engagement on published Ways: likes, reposts, saves, feed hides, comments, and comment upvotes.

Kept strictly separate from measured capability/evidence tables so social interactions never alter
execution metrics or pricing. Automatically ensures its additive tables exist on first use.
"""
from __future__ import annotations

import asyncio
from typing import Any, Optional
from uuid import UUID

VALID_REACTION_KINDS = frozenset({"like", "repost", "save", "hide"})
MAX_BODY = 4000
DEFAULT_LIMIT = 50
MAX_LIMIT = 100

_ENSURED = False
_ENSURE_LOCK = asyncio.Lock()

_BOOTSTRAP_SQL = """
CREATE TABLE IF NOT EXISTS way_reactions (
    submission_id   UUID NOT NULL,
    user_id         UUID NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('like', 'repost', 'save', 'hide')),
    scope           TEXT NOT NULL DEFAULT 'public',
    source          TEXT NOT NULL DEFAULT 'website',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (submission_id, user_id, kind)
);
CREATE INDEX IF NOT EXISTS idx_way_reactions_submission_kind
    ON way_reactions (submission_id, kind);
CREATE INDEX IF NOT EXISTS idx_way_reactions_user_kind
    ON way_reactions (user_id, kind, created_at DESC);

CREATE TABLE IF NOT EXISTS way_comments (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    submission_id   UUID NOT NULL,
    parent_id       UUID,
    author_user_id  UUID NOT NULL,
    author_name     TEXT,
    author_handle   TEXT,
    body            TEXT NOT NULL CHECK (length(body) BETWEEN 1 AND 4000),
    rating          SMALLINT CHECK (rating IS NULL OR rating BETWEEN 1 AND 5),
    scope           TEXT NOT NULL DEFAULT 'public',
    source          TEXT NOT NULL DEFAULT 'website',
    hidden          BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_way_comments_submission
    ON way_comments (submission_id, created_at DESC)
    WHERE hidden = FALSE;

CREATE TABLE IF NOT EXISTS way_comment_votes (
    comment_id      UUID NOT NULL,
    user_id         UUID NOT NULL,
    scope           TEXT NOT NULL DEFAULT 'public',
    source          TEXT NOT NULL DEFAULT 'website',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (comment_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_way_comment_votes_comment
    ON way_comment_votes (comment_id);
"""


class SocialError(ValueError):
    """Invalid social engagement input, with a human-readable message."""


def _as_uuid(value: Any) -> Optional[str]:
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError):
        return None


async def ensure_tables(pool: Any) -> None:
    global _ENSURED
    if _ENSURED:
        return
    async with _ENSURE_LOCK:
        if _ENSURED:
            return
        await pool.execute(_BOOTSTRAP_SQL)
        _ENSURED = True


def _serialize_ts(val: Any) -> Any:
    if val is not None and hasattr(val, "isoformat"):
        return val.isoformat()
    return val


async def _resolve_author(pool: Any, user_id: str) -> tuple[str, Optional[str]]:
    row = await pool.fetchrow(
        """SELECT COALESCE(NULLIF(trim(u.display_name), ''), NULLIF(trim(cp.username), '')) AS display_name,
                  NULLIF(trim(cp.username), '') AS username
             FROM users u
             LEFT JOIN contributor_profiles cp ON cp.user_id = u.id
            WHERE u.external_subject = $1 OR u.id::text = $1
            LIMIT 1""",
        user_id,
    )
    if not row:
        return "kell member", None
    name = (str(row["display_name"]).strip()[:80] if row.get("display_name") else "kell member")
    handle = (str(row["username"]).strip()[:60] if row.get("username") else None)
    return name, handle


async def _reaction_summary(
    pool: Any, submission_id: str, viewer_user_id: Optional[str] = None
) -> tuple[dict[str, int], dict[str, bool]]:
    rows = await pool.fetch(
        """SELECT kind, COUNT(*)::int AS cnt
             FROM way_reactions
            WHERE submission_id = $1::uuid AND kind IN ('like', 'repost', 'save')
            GROUP BY kind""",
        submission_id,
    )
    counts = {"likes": 0, "reposts": 0, "saves": 0}
    for r in rows:
        k = r["kind"]
        if k == "like":
            counts["likes"] = int(r["cnt"])
        elif k == "repost":
            counts["reposts"] = int(r["cnt"])
        elif k == "save":
            counts["saves"] = int(r["cnt"])

    viewer = {"liked": False, "reposted": False, "saved": False, "hidden": False}
    if viewer_user_id:
        vrows = await pool.fetch(
            """SELECT kind
                 FROM way_reactions
                WHERE submission_id = $1::uuid AND user_id = $2::uuid""",
            submission_id,
            viewer_user_id,
        )
        for r in vrows:
            k = r["kind"]
            if k == "like":
                viewer["liked"] = True
            elif k == "repost":
                viewer["reposted"] = True
            elif k == "save":
                viewer["saved"] = True
            elif k == "hide":
                viewer["hidden"] = True
    return counts, viewer


async def get_social(
    pool: Any,
    submission_id: str,
    *,
    viewer_user_id: Optional[str] = None,
    limit: int = DEFAULT_LIMIT,
) -> dict[str, Any]:
    """Return aggregate reaction counts, viewer reaction flags, and comments (including legacy way_reviews)."""
    await ensure_tables(pool)
    sub_uuid = _as_uuid(submission_id)
    if sub_uuid is None:
        raise LookupError("no such Way")
    viewer_uuid = _as_uuid(viewer_user_id) if viewer_user_id else None
    lim = max(1, min(int(limit or DEFAULT_LIMIT), MAX_LIMIT))

    counts, viewer = await _reaction_summary(pool, sub_uuid, viewer_uuid)

    comment_rows = await pool.fetch(
        """SELECT c.id::text AS id,
                  c.parent_id::text AS parent_id,
                  COALESCE(
                      NULLIF(NULLIF(trim(c.author_name), ''), 'kell member'),
                      NULLIF(trim(u.display_name), ''),
                      NULLIF(trim(cp.username), ''),
                      'kell member'
                  ) AS author_name,
                  COALESCE(NULLIF(trim(c.author_handle), ''), NULLIF(trim(cp.username), '')) AS author_handle,
                  c.body,
                  c.rating,
                  c.created_at,
                  COALESCE(v.cnt, 0)::int AS upvotes,
                  CASE WHEN $3::uuid IS NOT NULL AND mv.user_id IS NOT NULL THEN TRUE ELSE FALSE END AS upvoted,
                  CASE WHEN $3::uuid IS NOT NULL AND c.author_user_id = $3::uuid THEN TRUE ELSE FALSE END AS is_mine
             FROM way_comments c
             LEFT JOIN LATERAL (
                 SELECT id, display_name
                   FROM users
                  WHERE external_subject = c.author_user_id::text OR id = c.author_user_id
                  LIMIT 1
             ) u ON true
             LEFT JOIN contributor_profiles cp ON cp.user_id = u.id
             LEFT JOIN (
                 SELECT comment_id, COUNT(*)::int AS cnt
                   FROM way_comment_votes
                  GROUP BY comment_id
             ) v ON v.comment_id = c.id
             LEFT JOIN way_comment_votes mv
               ON mv.comment_id = c.id AND $3::uuid IS NOT NULL AND mv.user_id = $3::uuid
            WHERE c.submission_id = $1::uuid AND c.hidden = FALSE
            ORDER BY c.created_at DESC
            LIMIT $2""",
        sub_uuid,
        lim,
        viewer_uuid,
    )

    comments: list[dict[str, Any]] = []
    for r in comment_rows:
        comments.append(
            {
                "id": r["id"],
                "parent_id": r["parent_id"],
                "author_name": r["author_name"],
                "author_handle": r["author_handle"],
                "body": r["body"],
                "rating": int(r["rating"]) if r["rating"] is not None else None,
                "upvotes": int(r["upvotes"] or 0),
                "upvoted": bool(r["upvoted"]),
                "is_mine": bool(r["is_mine"]),
                "created_at": _serialize_ts(r["created_at"]),
            }
        )

    # Include any legacy way_reviews rows so prior comments remain visible seamlessly.
    try:
        legacy_rows = await pool.fetch(
            """SELECT r.id::text AS id,
                      COALESCE(
                          NULLIF(NULLIF(trim(r.author_name), ''), 'kell user'),
                          NULLIF(trim(u.display_name), ''),
                          NULLIF(trim(cp.username), ''),
                          'kell member'
                      ) AS author_name,
                      NULLIF(trim(cp.username), '') AS author_handle,
                      r.rating,
                      r.body,
                      r.created_at,
                      COALESCE(v.cnt, 0)::int AS upvotes,
                      CASE WHEN $3::uuid IS NOT NULL AND mv.user_id IS NOT NULL THEN TRUE ELSE FALSE END AS upvoted
                 FROM way_reviews r
                 LEFT JOIN LATERAL (
                     SELECT id, display_name
                       FROM users
                      WHERE external_subject = r.author_user_id::text OR id = r.author_user_id
                      LIMIT 1
                 ) u ON true
                 LEFT JOIN contributor_profiles cp ON cp.user_id = u.id
                 LEFT JOIN (
                     SELECT comment_id, COUNT(*)::int AS cnt
                       FROM way_comment_votes
                      GROUP BY comment_id
                 ) v ON v.comment_id = r.id
                 LEFT JOIN way_comment_votes mv
                   ON mv.comment_id = r.id AND $3::uuid IS NOT NULL AND mv.user_id = $3::uuid
                WHERE r.submission_id = $1::uuid AND r.hidden = FALSE
                ORDER BY r.created_at DESC
                LIMIT $2""",
            sub_uuid,
            lim,
            viewer_uuid,
        )
        seen_ids = {c["id"] for c in comments}
        for r in legacy_rows:
            if r["id"] in seen_ids:
                continue
            comments.append(
                {
                    "id": r["id"],
                    "parent_id": None,
                    "author_name": r["author_name"],
                    "author_handle": r["author_handle"],
                    "body": r["body"],
                    "rating": int(r["rating"]) if r["rating"] is not None else None,
                    "upvotes": int(r["upvotes"] or 0),
                    "upvoted": bool(r["upvoted"]),
                    "is_mine": False,
                    "created_at": _serialize_ts(r["created_at"]),
                }
            )
    except Exception:  # noqa: BLE001
        pass

    comments.sort(key=lambda c: str(c.get("created_at") or ""), reverse=True)
    counts_out = {**counts, "comments": len(comments)}
    return {
        "counts": counts_out,
        "viewer": viewer,
        "comments": comments[:lim],
    }


async def set_reaction(
    pool: Any,
    *,
    submission_id: str,
    user_id: Any,
    kind: Any,
    active: Optional[bool] = None,
    source: str = "website",
) -> dict[str, Any]:
    """Toggle or explicitly set a like / repost / save / hide reaction for a user on a Way."""
    await ensure_tables(pool)
    uid = _as_uuid(user_id)
    if uid is None:
        raise SocialError("sign in to interact with posts")
    sub_uuid = _as_uuid(submission_id)
    if sub_uuid is None:
        raise LookupError("no such Way")

    k = str(kind or "").strip().lower()
    if k not in VALID_REACTION_KINDS:
        raise SocialError("invalid reaction kind; expected like, repost, save, or hide")

    exists = await pool.fetchval(
        "SELECT 1 FROM goal_submissions WHERE id = $1::uuid",
        sub_uuid,
    )
    if not exists:
        raise LookupError("no such Way")

    currently = await pool.fetchval(
        """SELECT 1 FROM way_reactions
            WHERE submission_id = $1::uuid AND user_id = $2::uuid AND kind = $3""",
        sub_uuid,
        uid,
        k,
    )
    target_active = (not bool(currently)) if active is None else bool(active)
    scope = "private" if k in ("save", "hide") else "public"

    if target_active:
        await pool.execute(
            """INSERT INTO way_reactions (submission_id, user_id, kind, scope, source)
               VALUES ($1::uuid, $2::uuid, $3, $4, $5)
               ON CONFLICT (submission_id, user_id, kind) DO NOTHING""",
            sub_uuid,
            uid,
            k,
            scope,
            str(source)[:40],
        )
    else:
        await pool.execute(
            """DELETE FROM way_reactions
                WHERE submission_id = $1::uuid AND user_id = $2::uuid AND kind = $3""",
            sub_uuid,
            uid,
            k,
        )

    counts, viewer = await _reaction_summary(pool, sub_uuid, uid)
    return {"kind": k, "active": target_active, "counts": counts, "viewer": viewer}


async def add_comment(
    pool: Any,
    *,
    submission_id: str,
    author_user_id: Any,
    body: Any,
    parent_id: Optional[str] = None,
    rating: Any = None,
    source: str = "website",
) -> dict[str, Any]:
    """Insert a new comment or reply on a published Way."""
    await ensure_tables(pool)
    uid = _as_uuid(author_user_id)
    if uid is None:
        raise SocialError("sign in to post a comment")
    sub_uuid = _as_uuid(submission_id)
    if sub_uuid is None:
        raise LookupError("no such Way")

    text = str(body or "").strip()
    if len(text) < 1:
        raise SocialError("write a comment before posting")
    text = text[:MAX_BODY]

    score: Optional[int] = None
    if rating is not None and rating != "":
        try:
            score = int(rating)
        except (TypeError, ValueError):
            raise SocialError("rating must be between 1 and 5")
        if score < 1 or score > 5:
            raise SocialError("rating must be between 1 and 5")

    parent_uuid: Optional[str] = None
    if parent_id:
        parent_uuid = _as_uuid(parent_id)
        if parent_uuid is None:
            raise SocialError("invalid parent_id")

    exists = await pool.fetchval(
        "SELECT 1 FROM goal_submissions WHERE id = $1::uuid",
        sub_uuid,
    )
    if not exists:
        raise LookupError("no such Way")

    author_name, author_handle = await _resolve_author(pool, uid)

    row = await pool.fetchrow(
        """INSERT INTO way_comments
               (submission_id, parent_id, author_user_id, author_name, author_handle, body, rating, scope, source)
           VALUES ($1::uuid, $2::uuid, $3::uuid, $4, $5, $6, $7, 'public', $8)
           RETURNING id::text AS id, parent_id::text AS parent_id, author_name, author_handle, body, rating, created_at""",
        sub_uuid,
        parent_uuid,
        uid,
        author_name,
        author_handle,
        text,
        score,
        str(source)[:40],
    )
    return {
        "id": row["id"],
        "parent_id": row["parent_id"],
        "author_name": row["author_name"],
        "author_handle": row["author_handle"],
        "body": row["body"],
        "rating": int(row["rating"]) if row["rating"] is not None else None,
        "upvotes": 0,
        "upvoted": False,
        "is_mine": True,
        "created_at": _serialize_ts(row["created_at"]),
    }


async def delete_comment(
    pool: Any,
    *,
    submission_id: str,
    comment_id: str,
    user_id: Any,
) -> bool:
    """Soft-hide a comment if it belongs to the caller."""
    await ensure_tables(pool)
    uid = _as_uuid(user_id)
    sub_uuid = _as_uuid(submission_id)
    cid = _as_uuid(comment_id)
    if not uid or not sub_uuid or not cid:
        raise LookupError("no such comment")
    res = await pool.fetchval(
        """UPDATE way_comments
              SET hidden = TRUE
            WHERE id = $1::uuid AND submission_id = $2::uuid AND author_user_id = $3::uuid AND hidden = FALSE
        RETURNING id::text""",
        cid,
        sub_uuid,
        uid,
    )
    if not res:
        raise LookupError("no such comment")
    return True


async def toggle_comment_vote(
    pool: Any,
    *,
    comment_id: str,
    user_id: Any,
    active: Optional[bool] = None,
    source: str = "website",
) -> dict[str, Any]:
    """Toggle or set an upvote on a comment (works for both way_comments and legacy way_reviews ids)."""
    await ensure_tables(pool)
    uid = _as_uuid(user_id)
    if uid is None:
        raise SocialError("sign in to upvote comments")
    cid = _as_uuid(comment_id)
    if cid is None:
        raise LookupError("no such comment")

    currently = await pool.fetchval(
        "SELECT 1 FROM way_comment_votes WHERE comment_id = $1::uuid AND user_id = $2::uuid",
        cid,
        uid,
    )
    target_active = (not bool(currently)) if active is None else bool(active)

    if target_active:
        await pool.execute(
            """INSERT INTO way_comment_votes (comment_id, user_id, scope, source)
               VALUES ($1::uuid, $2::uuid, 'public', $3)
               ON CONFLICT (comment_id, user_id) DO NOTHING""",
            cid,
            uid,
            str(source)[:40],
        )
    else:
        await pool.execute(
            "DELETE FROM way_comment_votes WHERE comment_id = $1::uuid AND user_id = $2::uuid",
            cid,
            uid,
        )

    total = await pool.fetchval(
        "SELECT COUNT(*)::int FROM way_comment_votes WHERE comment_id = $1::uuid",
        cid,
    )
    return {"comment_id": cid, "upvoted": target_active, "upvotes": int(total or 0)}


async def list_hidden_ids(pool: Any, user_id: Any) -> list[str]:
    """Return submission IDs this user chose to remove from their feed."""
    await ensure_tables(pool)
    uid = _as_uuid(user_id)
    if uid is None:
        return []
    rows = await pool.fetch(
        """SELECT submission_id::text AS id
             FROM way_reactions
            WHERE user_id = $1::uuid AND kind = 'hide'
            ORDER BY created_at DESC
            LIMIT 500""",
        uid,
    )
    return [r["id"] for r in rows]
