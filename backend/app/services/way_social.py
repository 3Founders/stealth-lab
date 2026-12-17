"""Social engagement on published Ways: likes, reposts, saves, feed hides, comments, and comment upvotes.

Kept strictly separate from measured capability/evidence tables so social interactions never alter
execution metrics or pricing. Automatically ensures its additive tables exist on first use.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator, Optional
from uuid import UUID

VALID_REACTION_KINDS = frozenset({"like", "repost", "save", "hide"})
MAX_BODY = 4000
DEFAULT_LIMIT = 50
MAX_LIMIT = 100
_PG_CHANNEL = "kell_social_notifs"
_KEEPALIVE_SECONDS = 25.0


class _NotificationHub:
    """In-process fan-out per recipient user_id, backed by Postgres NOTIFY for multi-worker delivery."""

    def __init__(self) -> None:
        self._subs: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}
        self._listener_started = False
        self._listener_lock = asyncio.Lock()

    def subscribe(self, user_id: str) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=64)
        self._subs.setdefault(user_id, set()).add(q)
        return q

    def unsubscribe(self, user_id: str, q: asyncio.Queue[dict[str, Any]]) -> None:
        bucket = self._subs.get(user_id)
        if not bucket:
            return
        bucket.discard(q)
        if not bucket:
            self._subs.pop(user_id, None)

    def publish_local(self, recipient_id: str, event: dict[str, Any]) -> None:
        bucket = self._subs.get(recipient_id)
        if not bucket:
            return
        for q in list(bucket):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                    q.put_nowait(event)
                except Exception:  # noqa: BLE001
                    pass

    async def ensure_pg_listener(self, pool: Any) -> None:
        if self._listener_started:
            return
        async with self._listener_lock:
            if self._listener_started:
                return
            self._listener_started = True
            asyncio.create_task(self._pg_listen_loop(pool))

    async def _pg_listen_loop(self, pool: Any) -> None:
        while True:
            conn = None
            try:
                conn = await pool.acquire()
                loop = asyncio.get_running_loop()
                done = loop.create_future()

                def _on_notify(_c: Any, _pid: int, _channel: str, payload: str) -> None:
                    try:
                        data = json.loads(payload)
                        rid = str(data.get("recipient_id") or "")
                        if rid:
                            self.publish_local(rid, data)
                    except Exception:  # noqa: BLE001
                        pass

                await conn.add_listener(_PG_CHANNEL, _on_notify)
                try:
                    # Keep listener alive while connection is healthy
                    while not conn.is_closed():
                        await asyncio.sleep(30.0)
                finally:
                    try:
                        await conn.remove_listener(_PG_CHANNEL, _on_notify)
                    except Exception:  # noqa: BLE001
                        pass
                    if not done.done():
                        done.set_result(None)
            except asyncio.CancelledError:
                return
            except Exception:  # noqa: BLE001
                await asyncio.sleep(3.0)
            finally:
                if conn is not None:
                    try:
                        await pool.release(conn)
                    except Exception:  # noqa: BLE001
                        pass


_HUB = _NotificationHub()


async def _emit_live_notification(pool: Any, recipient_id: str, notif: dict[str, Any]) -> None:
    """Publish a newly inserted notification to local SSE subscribers and Postgres NOTIFY."""
    event = {"type": "notification", "recipient_id": recipient_id, "notification": notif}
    _HUB.publish_local(recipient_id, event)
    try:
        payload = json.dumps(event, separators=(",", ":"))
        if len(payload) < 7500:
            await pool.execute("SELECT pg_notify($1, $2)", _PG_CHANNEL, payload)
    except Exception:  # noqa: BLE001
        pass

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

CREATE TABLE IF NOT EXISTS social_notifications (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    recipient_user_id   UUID NOT NULL,
    actor_user_id       UUID NOT NULL,
    actor_name          TEXT,
    actor_handle        TEXT,
    kind                TEXT NOT NULL CHECK (kind IN ('like', 'repost', 'comment', 'comment_upvote')),
    submission_id       UUID NOT NULL,
    comment_id          UUID,
    excerpt             TEXT,
    scope               TEXT NOT NULL DEFAULT 'private',
    source              TEXT NOT NULL DEFAULT 'website',
    read_at             TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_social_notifications_recipient
    ON social_notifications (recipient_user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_social_notifications_unread
    ON social_notifications (recipient_user_id)
    WHERE read_at IS NULL;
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


async def batch_counts(pool: Any, submission_ids: list[str]) -> dict[str, dict[str, int]]:
    """Slice 30: Fetch aggregate social counts for up to 50 Ways in 2 bulk queries (eliminates N+1)."""
    valid: list[UUID] = []
    for raw in submission_ids[:50]:
        u = _as_uuid(raw)
        if u is not None:
            valid.append(u)
    out: dict[str, dict[str, int]] = {
        str(u): {"likes": 0, "reposts": 0, "saves": 0, "comments": 0} for u in valid
    }
    if not valid:
        return out
    try:
        await ensure_tables(pool)
        r_rows, c_rows = await asyncio.gather(
            pool.fetch(
                """SELECT submission_id::text AS sid, kind, COUNT(*)::int AS cnt
                     FROM way_reactions
                    WHERE submission_id = ANY($1::uuid[]) AND kind IN ('like', 'repost', 'save')
                    GROUP BY submission_id, kind""",
                valid,
            ),
            pool.fetch(
                """SELECT submission_id::text AS sid, COUNT(*)::int AS cnt
                     FROM way_comments
                    WHERE submission_id = ANY($1::uuid[])
                    GROUP BY submission_id""",
                valid,
            ),
        )
        for r in r_rows:
            bucket = out.get(str(r["sid"]))
            if not bucket:
                continue
            k = r["kind"]
            if k == "like":
                bucket["likes"] = int(r["cnt"])
            elif k == "repost":
                bucket["reposts"] = int(r["cnt"])
            elif k == "save":
                bucket["saves"] = int(r["cnt"])
        for r in c_rows:
            bucket = out.get(str(r["sid"]))
            if bucket:
                bucket["comments"] = int(r["cnt"])
    except Exception:  # noqa: BLE001 -- never break public feed if social tables unavailable
        pass
    return out


async def batch_viewer_state(
    pool: Any,
    submission_ids: list[str],
    *,
    viewer_user_id: Optional[str],
) -> dict[str, dict[str, bool]]:
    """Slice 30: Fetch signed-in viewer flags for up to 50 Ways in 1 bulk SQL query."""
    valid: list[UUID] = []
    for raw in submission_ids[:50]:
        u = _as_uuid(raw)
        if u is not None:
            valid.append(u)
    out: dict[str, dict[str, bool]] = {
        str(u): {"liked": False, "reposted": False, "saved": False, "hidden": False} for u in valid
    }
    viewer_uuid = _as_uuid(viewer_user_id) if viewer_user_id else None
    if not valid or viewer_uuid is None:
        return out
    try:
        await ensure_tables(pool)
        rows = await pool.fetch(
            """SELECT submission_id::text AS sid, kind
                 FROM way_reactions
                WHERE submission_id = ANY($1::uuid[]) AND user_id = $2::uuid""",
            valid,
            viewer_uuid,
        )
        for r in rows:
            bucket = out.get(str(r["sid"]))
            if not bucket:
                continue
            k = r["kind"]
            if k == "like":
                bucket["liked"] = True
            elif k == "repost":
                bucket["reposted"] = True
            elif k == "save":
                bucket["saved"] = True
            elif k == "hide":
                bucket["hidden"] = True
    except Exception:  # noqa: BLE001
        pass
    return out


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
                  c.author_user_id::text AS author_id,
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
                "author_id": r["author_id"],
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
                      r.author_user_id::text AS author_id,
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
                    "author_id": r["author_id"],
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

    sub_row = await pool.fetchrow(
        "SELECT owner_id, goal_name FROM goal_submissions WHERE id = $1::uuid",
        sub_uuid,
    )
    if not sub_row:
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
        if k in ("like", "repost"):
            recipient_uid = _as_uuid(sub_row.get("owner_id"))
            if recipient_uid and recipient_uid != uid:
                actor_name, actor_handle = await _resolve_author(pool, uid)
                # Deduplicate active like/repost notification from same actor on same submission
                await pool.execute(
                    """DELETE FROM social_notifications
                        WHERE recipient_user_id = $1::uuid AND actor_user_id = $2::uuid
                          AND kind = $3 AND submission_id = $4::uuid""",
                    recipient_uid,
                    uid,
                    k,
                    sub_uuid,
                )
                nrow = await pool.fetchrow(
                    """INSERT INTO social_notifications
                           (recipient_user_id, actor_user_id, actor_name, actor_handle, kind, submission_id, excerpt, scope, source)
                       VALUES ($1::uuid, $2::uuid, $3, $4, $5, $6::uuid, $7, 'private', $8)
                       RETURNING id::text AS id, created_at""",
                    recipient_uid,
                    uid,
                    actor_name,
                    actor_handle,
                    k,
                    sub_uuid,
                    str(sub_row.get("goal_name") or "")[:160],
                    str(source)[:40],
                )
                if nrow:
                    await _emit_live_notification(
                        pool,
                        recipient_uid,
                        {
                            "id": nrow["id"],
                            "actor_id": uid,
                            "actor_name": actor_name,
                            "actor_handle": actor_handle,
                            "kind": k,
                            "submission_id": sub_uuid,
                            "comment_id": None,
                            "goal_name": str(sub_row.get("goal_name") or ""),
                            "excerpt": str(sub_row.get("goal_name") or "")[:160],
                            "read": False,
                            "created_at": _serialize_ts(nrow["created_at"]),
                        },
                    )
    else:
        await pool.execute(
            """DELETE FROM way_reactions
                WHERE submission_id = $1::uuid AND user_id = $2::uuid AND kind = $3""",
            sub_uuid,
            uid,
            k,
        )
        if k in ("like", "repost"):
            await pool.execute(
                """DELETE FROM social_notifications
                    WHERE actor_user_id = $1::uuid AND kind = $2 AND submission_id = $3::uuid AND read_at IS NULL""",
                uid,
                k,
                sub_uuid,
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

    sub_row = await pool.fetchrow(
        "SELECT owner_id, goal_name FROM goal_submissions WHERE id = $1::uuid",
        sub_uuid,
    )
    if not sub_row:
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
    recipient_uid = _as_uuid(sub_row.get("owner_id"))
    if recipient_uid and recipient_uid != uid:
        nrow = await pool.fetchrow(
            """INSERT INTO social_notifications
                   (recipient_user_id, actor_user_id, actor_name, actor_handle, kind, submission_id, comment_id, excerpt, scope, source)
               VALUES ($1::uuid, $2::uuid, $3, $4, 'comment', $5::uuid, $6::uuid, $7, 'private', $8)
               RETURNING id::text AS id, created_at""",
            recipient_uid,
            uid,
            author_name,
            author_handle,
            sub_uuid,
            row["id"],
            text[:160],
            str(source)[:40],
        )
        if nrow:
            await _emit_live_notification(
                pool,
                recipient_uid,
                {
                    "id": nrow["id"],
                    "actor_id": uid,
                    "actor_name": author_name,
                    "actor_handle": author_handle,
                    "kind": "comment",
                    "submission_id": sub_uuid,
                    "comment_id": row["id"],
                    "goal_name": str(sub_row.get("goal_name") or ""),
                    "excerpt": text[:160],
                    "read": False,
                    "created_at": _serialize_ts(nrow["created_at"]),
                },
            )
    return {
        "id": row["id"],
        "parent_id": row["parent_id"],
        "author_id": uid,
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
        # Notify the comment's author if someone else upvoted their comment
        c_row = await pool.fetchrow(
            "SELECT author_user_id::text AS author_id, submission_id::text AS sub_id, body FROM way_comments WHERE id = $1::uuid",
            cid,
        )
        if c_row:
            recipient_uid = _as_uuid(c_row.get("author_id"))
            if recipient_uid and recipient_uid != uid:
                actor_name, actor_handle = await _resolve_author(pool, uid)
                await pool.execute(
                    """DELETE FROM social_notifications
                        WHERE recipient_user_id = $1::uuid AND actor_user_id = $2::uuid
                          AND kind = 'comment_upvote' AND comment_id = $3::uuid""",
                    recipient_uid,
                    uid,
                    cid,
                )
                nrow = await pool.fetchrow(
                    """INSERT INTO social_notifications
                           (recipient_user_id, actor_user_id, actor_name, actor_handle, kind, submission_id, comment_id, excerpt, scope, source)
                       VALUES ($1::uuid, $2::uuid, $3, $4, 'comment_upvote', $5::uuid, $6::uuid, $7, 'private', $8)
                       RETURNING id::text AS id, created_at""",
                    recipient_uid,
                    uid,
                    actor_name,
                    actor_handle,
                    c_row["sub_id"],
                    cid,
                    str(c_row.get("body") or "")[:160],
                    str(source)[:40],
                )
                if nrow:
                    gname = await pool.fetchval(
                        "SELECT goal_name FROM goal_submissions WHERE id = $1::uuid",
                        c_row["sub_id"],
                    )
                    await _emit_live_notification(
                        pool,
                        recipient_uid,
                        {
                            "id": nrow["id"],
                            "actor_id": uid,
                            "actor_name": actor_name,
                            "actor_handle": actor_handle,
                            "kind": "comment_upvote",
                            "submission_id": c_row["sub_id"],
                            "comment_id": cid,
                            "goal_name": str(gname or ""),
                            "excerpt": str(c_row.get("body") or "")[:160],
                            "read": False,
                            "created_at": _serialize_ts(nrow["created_at"]),
                        },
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


async def list_notifications(
    pool: Any,
    user_id: Any,
    *,
    limit: int = DEFAULT_LIMIT,
) -> dict[str, Any]:
    """Return notifications for the signed-in user (likes, reposts, comments, comment upvotes)."""
    await ensure_tables(pool)
    uid = _as_uuid(user_id)
    if uid is None:
        return {"unread_count": 0, "notifications": []}
    lim = max(1, min(int(limit or DEFAULT_LIMIT), MAX_LIMIT))

    unread_count = await pool.fetchval(
        """SELECT COUNT(*)::int
             FROM social_notifications
            WHERE recipient_user_id = $1::uuid AND read_at IS NULL""",
        uid,
    )
    rows = await pool.fetch(
        """SELECT n.id::text AS id,
                  n.actor_user_id::text AS actor_id,
                  COALESCE(
                      NULLIF(NULLIF(trim(n.actor_name), ''), 'kell member'),
                      NULLIF(trim(u.display_name), ''),
                      NULLIF(trim(cp.username), ''),
                      'kell member'
                  ) AS actor_name,
                  COALESCE(NULLIF(trim(n.actor_handle), ''), NULLIF(trim(cp.username), '')) AS actor_handle,
                  n.kind,
                  n.submission_id::text AS submission_id,
                  n.comment_id::text AS comment_id,
                  COALESCE(g.goal_name, '') AS goal_name,
                  n.excerpt,
                  n.read_at,
                  n.created_at
             FROM social_notifications n
             LEFT JOIN goal_submissions g ON g.id = n.submission_id
             LEFT JOIN LATERAL (
                 SELECT id, display_name
                   FROM users
                  WHERE external_subject = n.actor_user_id::text OR id = n.actor_user_id
                  LIMIT 1
             ) u ON true
             LEFT JOIN contributor_profiles cp ON cp.user_id = u.id
            WHERE n.recipient_user_id = $1::uuid
            ORDER BY n.created_at DESC
            LIMIT $2""",
        uid,
        lim,
    )
    items = []
    for r in rows:
        items.append(
            {
                "id": r["id"],
                "actor_id": r["actor_id"],
                "actor_name": r["actor_name"],
                "actor_handle": r["actor_handle"],
                "kind": r["kind"],
                "submission_id": r["submission_id"],
                "comment_id": r["comment_id"],
                "goal_name": r["goal_name"],
                "excerpt": r["excerpt"],
                "read": r["read_at"] is not None,
                "created_at": _serialize_ts(r["created_at"]),
            }
        )
    return {"unread_count": int(unread_count or 0), "notifications": items}


async def mark_notifications_read(
    pool: Any,
    user_id: Any,
    *,
    notification_id: Optional[str] = None,
) -> dict[str, Any]:
    """Mark one or all notifications as read for the signed-in user."""
    await ensure_tables(pool)
    uid = _as_uuid(user_id)
    if uid is None:
        return {"unread_count": 0}
    if notification_id:
        nid = _as_uuid(notification_id)
        if nid:
            await pool.execute(
                """UPDATE social_notifications
                      SET read_at = now()
                    WHERE id = $1::uuid AND recipient_user_id = $2::uuid AND read_at IS NULL""",
                nid,
                uid,
            )
    else:
        await pool.execute(
            """UPDATE social_notifications
                  SET read_at = now()
                WHERE recipient_user_id = $1::uuid AND read_at IS NULL""",
            uid,
        )
    unread = await pool.fetchval(
        "SELECT COUNT(*)::int FROM social_notifications WHERE recipient_user_id = $1::uuid AND read_at IS NULL",
        uid,
    )
    return {"unread_count": int(unread or 0)}


async def list_user_collections(
    pool: Any,
    user_id: Any,
    *,
    limit: int = 50,
) -> dict[str, Any]:
    """Return the signed-in user's Saved, Liked, and Reposted Ways for their Profile."""
    await ensure_tables(pool)
    uid = _as_uuid(user_id)
    if uid is None:
        return {"saved": [], "liked": [], "reposted": []}
    lim = max(1, min(int(limit or 50), MAX_LIMIT))

    rows = await pool.fetch(
        """SELECT wr.kind,
                  wr.created_at AS reacted_at,
                  g.id::text AS id,
                  g.goal_id::text AS goal_id,
                  g.goal_name,
                  g.description,
                  g.created_at,
                  COALESCE(sc.cnt, 0)::int AS step_count,
                  COALESCE(
                      NULLIF(trim(u.display_name), ''),
                      NULLIF(trim(cp.username), ''),
                      'kell creator'
                  ) AS creator_name,
                  NULLIF(trim(cp.username), '') AS creator_handle,
                  g.owner_id AS creator_sub
             FROM way_reactions wr
             JOIN goal_submissions g ON g.id = wr.submission_id
             LEFT JOIN (
                 SELECT submission_id, COUNT(*)::int AS cnt
                   FROM goal_submission_steps
                  GROUP BY submission_id
             ) sc ON sc.submission_id = g.id
             LEFT JOIN LATERAL (
                 SELECT id, display_name
                   FROM users
                  WHERE external_subject = g.owner_id OR id::text = g.owner_id
                  LIMIT 1
             ) u ON true
             LEFT JOIN contributor_profiles cp ON cp.user_id = u.id
            WHERE wr.user_id = $1::uuid
              AND wr.kind IN ('save', 'like', 'repost')
              AND g.hidden_at IS NULL
            ORDER BY wr.created_at DESC
            LIMIT $2""",
        uid,
        lim * 3,
    )

    buckets: dict[str, list[dict[str, Any]]] = {"saved": [], "liked": [], "reposted": []}
    key_map = {"save": "saved", "like": "liked", "repost": "reposted"}
    for r in rows:
        bucket = buckets[key_map[r["kind"]]]
        if len(bucket) >= lim:
            continue
        bucket.append(
            {
                "id": r["id"],
                "goal_id": r["goal_id"],
                "goal_name": r["goal_name"],
                "description": r["description"] or "",
                "step_count": int(r["step_count"] or 0),
                "creator": {
                    "sub": r["creator_sub"],
                    "display_name": r["creator_name"],
                    "username": r["creator_handle"],
                },
                "reacted_at": _serialize_ts(r["reacted_at"]),
                "created_at": _serialize_ts(r["created_at"]),
            }
        )
    return buckets


async def stream_notifications(
    pool: Any,
    user_id: Any,
    is_disconnected: Any,
) -> AsyncIterator[str]:
    """Yield Server-Sent Events for live notifications for one signed-in user."""
    await ensure_tables(pool)
    uid = _as_uuid(user_id)
    if uid is None:
        return
    await _HUB.ensure_pg_listener(pool)
    q = _HUB.subscribe(uid)
    seen_ids: set[str] = set()
    try:
        unread = await pool.fetchval(
            "SELECT COUNT(*)::int FROM social_notifications WHERE recipient_user_id = $1::uuid AND read_at IS NULL",
            uid,
        )
        yield f"event: unread\ndata: {json.dumps({'unread_count': int(unread or 0)})}\n\n"

        while True:
            if await is_disconnected():
                break
            try:
                event = await asyncio.wait_for(q.get(), timeout=_KEEPALIVE_SECONDS)
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"
                continue
            notif = event.get("notification") if isinstance(event, dict) else None
            if isinstance(notif, dict):
                nid = str(notif.get("id") or "")
                if nid and nid in seen_ids:
                    continue
                if nid:
                    seen_ids.add(nid)
                    if len(seen_ids) > 200:
                        seen_ids.clear()
                yield f"event: notification\ndata: {json.dumps(notif)}\n\n"
    except asyncio.CancelledError:
        raise
    finally:
        _HUB.unsubscribe(uid, q)
