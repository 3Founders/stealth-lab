"""Slice 28 — Asyncpg Postgres adapter for discriminated discussions (`db/284`).

Implements the exact same contract as `InMemoryDiscussionStore`, backed by:
- `discussion_threads`, `discussion_comments`, `discussion_comment_votes`,
  `discussion_reports`, `user_blocks`, `feed_posts`, `goals`, `goal_submissions`.
All SQL is parameterized (`$1..$N`). Same-thread parentage and depth bounds are enforced
at BOTH service and database boundaries.
"""
from __future__ import annotations

import time
import uuid
from typing import Any, Optional

from app.services.discussions import (
    DEFAULT_LIMIT,
    MAX_DEPTH,
    MAX_LIMIT,
    DiscussionError,
    SortMode,
    SubjectType,
    decode_cursor,
    encode_cursor,
    score_root_comment,
)


class PostgresDiscussionStore:
    def __init__(self, pool: Any):
        self.pool = pool

    async def _resolve_subject(
        self, subject_type: SubjectType, subject_id: str, viewer_id: Optional[str]
    ) -> dict[str, Any]:
        if subject_type == "post":
            row = await self.pool.fetchrow(
                "SELECT id::text AS id, visibility, author_user_id::text AS owner_id "
                "FROM feed_posts WHERE id = $1::uuid AND moderation_state = 'active'",
                subject_id,
            )
            if not row:
                raise DiscussionError("SUBJECT_NOT_FOUND", f"post {subject_id} not found", 404)
            subj = {"visibility": row["visibility"], "owner_id": row["owner_id"], "current_version_id": None}
        elif subject_type == "procedure":
            row = await self.pool.fetchrow(
                "SELECT id::text AS id, COALESCE(visibility, 'public') AS visibility, "
                "owner_id::text AS owner_id, id::text AS current_version_id "
                "FROM goal_submissions WHERE id = $1::uuid",
                subject_id,
            )
            if not row:
                row = await self.pool.fetchrow(
                    "SELECT id::text AS id, COALESCE(visibility, 'public') AS visibility, "
                    "owner_id::text AS owner_id, id::text AS current_version_id "
                    "FROM procedures WHERE id = $1::uuid",
                    subject_id,
                )
            if not row:
                raise DiscussionError("SUBJECT_NOT_FOUND", f"procedure {subject_id} not found", 404)
            subj = {
                "visibility": row["visibility"],
                "owner_id": row["owner_id"],
                "current_version_id": row["current_version_id"],
            }
        else:
            row = await self.pool.fetchrow(
                "SELECT id::text AS id FROM goals WHERE id = $1::uuid",
                subject_id,
            )
            if not row:
                raise DiscussionError("SUBJECT_NOT_FOUND", f"goal {subject_id} not found", 404)
            subj = {"visibility": "public", "owner_id": None, "current_version_id": None}

        if subj["visibility"] != "public":
            if not viewer_id:
                raise DiscussionError("UNAUTHORIZED", "authentication required for private thread", 401)
            if str(viewer_id) != str(subj.get("owner_id") or ""):
                raise DiscussionError("FORBIDDEN", "not authorized to access this discussion", 403)
        return subj

    async def _blocked_set(self, viewer_id: Optional[str]) -> set[str]:
        if not viewer_id:
            return set()
        rows = await self.pool.fetch(
            "SELECT blocked_user_id::text AS uid FROM user_blocks WHERE blocker_user_id = $1::uuid",
            viewer_id,
        )
        return {str(r["uid"]) for r in rows}

    async def _get_or_create_thread(
        self, subject_type: SubjectType, subject_id: str, visibility: str
    ) -> dict[str, Any]:
        row = await self.pool.fetchrow(
            "INSERT INTO discussion_threads (subject_type, subject_id, visibility) "
            "VALUES ($1, $2::uuid, $3) "
            "ON CONFLICT (subject_type, subject_id) DO UPDATE SET visibility = EXCLUDED.visibility "
            "RETURNING id::text AS id, subject_type, subject_id::text AS subject_id, visibility, locked",
            subject_type,
            subject_id,
            visibility,
        )
        return dict(row)

    async def create_comment(
        self,
        *,
        subject_type: SubjectType,
        subject_id: str,
        author_user_id: str,
        body: str,
        parent_id: Optional[str] = None,
        procedure_version_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        author_name: Optional[str] = None,
    ) -> dict[str, Any]:
        subj = await self._resolve_subject(subject_type, subject_id, author_user_id)
        clean_body = (body or "").strip()
        if not clean_body or len(clean_body) > 8000:
            raise DiscussionError("INVALID_BODY", "comment body must be 1..8000 chars", 400)

        if subj.get("owner_id"):
            blocked = await self.pool.fetchval(
                "SELECT 1 FROM user_blocks WHERE blocker_user_id = $1::uuid AND blocked_user_id = $2::uuid",
                subj["owner_id"],
                author_user_id,
            )
            if blocked:
                raise DiscussionError("FORBIDDEN", "blocked by subject owner", 403)

        if idempotency_key:
            existing = await self.pool.fetchrow(
                "SELECT id::text AS id, thread_id::text AS thread_id, parent_id::text AS parent_id, "
                "root_id::text AS root_id, depth, procedure_version_id::text AS procedure_version_id, "
                "(verified_run_id IS NOT NULL) AS verified_run, author_user_id::text AS author_user_id, "
                "author_name, body, moderation_state, created_at "
                "FROM discussion_comments WHERE author_user_id = $1::uuid AND idempotency_key = $2",
                author_user_id,
                idempotency_key,
            )
            if existing:
                return self._serialize_comment(existing, subject_type, subject_id)

        thread = await self._get_or_create_thread(subject_type, subject_id, subj["visibility"])
        if thread.get("locked"):
            raise DiscussionError("THREAD_LOCKED", "thread is locked", 403)

        cid = str(uuid.uuid4())
        depth = 0
        root_id = cid
        if parent_id:
            parent = await self.pool.fetchrow(
                "SELECT depth, root_id::text AS root_id, moderation_state "
                "FROM discussion_comments WHERE id = $1::uuid AND thread_id = $2::uuid",
                parent_id,
                thread["id"],
            )
            if not parent:
                raise DiscussionError("CROSS_THREAD_PARENT", "parent comment does not belong to this thread", 400)
            if parent["moderation_state"] in ("hidden", "removed"):
                raise DiscussionError("PARENT_UNAVAILABLE", "cannot reply to removed or hidden comment", 409)
            if int(parent["depth"]) >= MAX_DEPTH:
                raise DiscussionError("MAX_DEPTH_EXCEEDED", f"max nesting depth {MAX_DEPTH} exceeded", 400)
            depth = int(parent["depth"]) + 1
            root_id = str(parent["root_id"])

        ver_id = (procedure_version_id or subj.get("current_version_id")) if subject_type == "procedure" else None
        row = await self.pool.fetchrow(
            "INSERT INTO discussion_comments "
            "(id, thread_id, parent_id, root_id, depth, procedure_version_id, author_user_id, "
            " author_name, body, idempotency_key) "
            "VALUES ($1::uuid, $2::uuid, $3::uuid, $4::uuid, $5, $6::uuid, $7::uuid, $8, $9, $10) "
            "RETURNING id::text AS id, thread_id::text AS thread_id, parent_id::text AS parent_id, "
            "root_id::text AS root_id, depth, procedure_version_id::text AS procedure_version_id, "
            "(verified_run_id IS NOT NULL) AS verified_run, author_user_id::text AS author_user_id, "
            "author_name, body, moderation_state, created_at",
            cid,
            thread["id"],
            parent_id,
            root_id,
            depth,
            ver_id,
            author_user_id,
            author_name or "kell member",
            clean_body,
            idempotency_key,
        )
        return self._serialize_comment(row, subject_type, subject_id)

    async def delete_comment(self, comment_id: str, actor_user_id: str, *, is_moderator: bool = False) -> dict[str, Any]:
        c = await self.pool.fetchrow(
            "SELECT c.id::text AS id, c.author_user_id::text AS author_user_id, "
            "t.subject_type, t.subject_id::text AS subject_id "
            "FROM discussion_comments c JOIN discussion_threads t ON t.id = c.thread_id "
            "WHERE c.id = $1::uuid",
            comment_id,
        )
        if not c:
            raise DiscussionError("NOT_FOUND", "comment not found", 404)
        if str(c["author_user_id"]) != str(actor_user_id) and not is_moderator:
            raise DiscussionError("FORBIDDEN", "not allowed to delete this comment", 403)
        has_children = await self.pool.fetchval(
            "SELECT EXISTS(SELECT 1 FROM discussion_comments "
            "WHERE parent_id = $1::uuid AND moderation_state IN ('active', 'tombstoned'))",
            comment_id,
        )
        new_state = "tombstoned" if has_children else "removed"
        row = await self.pool.fetchrow(
            "UPDATE discussion_comments SET moderation_state = $2, body = NULL, "
            "author_name = CASE WHEN $2 = 'tombstoned' THEN '[deleted]' ELSE author_name END "
            "WHERE id = $1::uuid "
            "RETURNING id::text AS id, thread_id::text AS thread_id, parent_id::text AS parent_id, "
            "root_id::text AS root_id, depth, procedure_version_id::text AS procedure_version_id, "
            "(verified_run_id IS NOT NULL) AS verified_run, author_user_id::text AS author_user_id, "
            "author_name, body, moderation_state, created_at",
            comment_id,
            new_state,
        )
        return self._serialize_comment(row, c["subject_type"], c["subject_id"])

    async def toggle_helpful_vote(self, comment_id: str, user_id: str) -> dict[str, Any]:
        c = await self.pool.fetchrow(
            "SELECT c.author_user_id::text AS author_user_id, c.moderation_state, "
            "t.subject_type, t.subject_id::text AS subject_id "
            "FROM discussion_comments c JOIN discussion_threads t ON t.id = c.thread_id "
            "WHERE c.id = $1::uuid",
            comment_id,
        )
        if not c or c["moderation_state"] != "active":
            raise DiscussionError("NOT_FOUND", "comment not found", 404)
        await self._resolve_subject(c["subject_type"], c["subject_id"], user_id)
        if str(c["author_user_id"]) == str(user_id):
            raise DiscussionError("SELF_VOTE_FORBIDDEN", "cannot vote on your own comment", 400)
        deleted = await self.pool.fetchval(
            "DELETE FROM discussion_comment_votes WHERE comment_id = $1::uuid AND user_id = $2::uuid RETURNING 1",
            comment_id,
            user_id,
        )
        if deleted:
            voted = False
        else:
            await self.pool.execute(
                "INSERT INTO discussion_comment_votes (comment_id, user_id) VALUES ($1::uuid, $2::uuid) "
                "ON CONFLICT (comment_id, user_id) DO NOTHING",
                comment_id,
                user_id,
            )
            voted = True
        total = await self.pool.fetchval(
            "SELECT COUNT(*) FROM discussion_comment_votes WHERE comment_id = $1::uuid",
            comment_id,
        )
        return {"comment_id": comment_id, "voted": voted, "helpful_votes": int(total or 0)}

    async def report_comment(self, comment_id: str, reporter_user_id: str, reason: str) -> dict[str, Any]:
        c = await self.pool.fetchrow(
            "SELECT t.subject_type, t.subject_id::text AS subject_id "
            "FROM discussion_comments c JOIN discussion_threads t ON t.id = c.thread_id "
            "WHERE c.id = $1::uuid",
            comment_id,
        )
        if not c:
            raise DiscussionError("NOT_FOUND", "comment not found", 404)
        await self._resolve_subject(c["subject_type"], c["subject_id"], reporter_user_id)
        rid = await self.pool.fetchval(
            "INSERT INTO discussion_reports (comment_id, reporter_user_id, reason) "
            "VALUES ($1::uuid, $2::uuid, $3) "
            "ON CONFLICT (comment_id, reporter_user_id) DO NOTHING RETURNING id::text",
            comment_id,
            reporter_user_id,
            reason.strip()[:500],
        )
        return {"recorded": True, "duplicate": rid is None, "report_id": rid}

    async def list_roots(
        self,
        *,
        subject_type: SubjectType,
        subject_id: str,
        viewer_id: Optional[str] = None,
        sort: SortMode = "best",
        limit: int = DEFAULT_LIMIT,
        cursor: Optional[str] = None,
    ) -> dict[str, Any]:
        subj = await self._resolve_subject(subject_type, subject_id, viewer_id)
        limit = max(1, min(int(limit), MAX_LIMIT))
        cur = decode_cursor(cursor)
        snapshot_ts = float(cur["ts"]) if cur else time.time()
        thread = await self.pool.fetchrow(
            "SELECT id::text AS id FROM discussion_threads WHERE subject_type = $1 AND subject_id = $2::uuid",
            subject_type,
            subject_id,
        )
        if not thread:
            return {
                "request_id": str(uuid.uuid4()),
                "policy_version": "slice28.v1",
                "subject_type": subject_type,
                "subject_id": subject_id,
                "visible_count": 0,
                "items": [],
                "next_cursor": None,
            }

        blocked = await self._blocked_set(viewer_id)
        rows = await self.pool.fetch(
            "SELECT c.id::text AS id, c.thread_id::text AS thread_id, c.parent_id::text AS parent_id, "
            "c.root_id::text AS root_id, c.depth, c.procedure_version_id::text AS procedure_version_id, "
            "(c.verified_run_id IS NOT NULL) AS verified_run, c.author_user_id::text AS author_user_id, "
            "c.author_name, c.body, c.moderation_state, c.is_resolved, "
            "EXTRACT(EPOCH FROM c.created_at) AS created_ts, c.created_at, "
            "(SELECT COUNT(*) FROM discussion_comment_votes v WHERE v.comment_id = c.id) AS helpful_votes "
            "FROM discussion_comments c "
            "WHERE c.thread_id = $1::uuid AND c.parent_id IS NULL "
            "  AND c.moderation_state IN ('active', 'tombstoned') "
            "  AND EXTRACT(EPOCH FROM c.created_at) <= $2 "
            "ORDER BY c.created_at DESC LIMIT 200",
            thread["id"],
            snapshot_ts,
        )

        scored: list[tuple[float, str, dict[str, Any]]] = []
        for r in rows:
            if r["moderation_state"] == "active" and str(r["author_user_id"]) in blocked:
                continue
            item = self._serialize_comment(r, subject_type, subject_id)
            item["helpful_votes"] = int(r["helpful_votes"] or 0)
            item["created_ts"] = float(r["created_ts"] or snapshot_ts)
            item["is_resolved"] = bool(r["is_resolved"])
            if sort == "newest":
                sc, reasons = item["created_ts"], ["chronological"]
            else:
                sc, reasons = score_root_comment(
                    item,
                    subject_type=subject_type,
                    viewer_id=viewer_id,
                    subject_author_id=subj.get("owner_id"),
                    active_version_id=subj.get("current_version_id"),
                    now_ts=snapshot_ts,
                )
            item["score"] = round(sc, 6)
            item["reason_codes"] = reasons
            scored.append((sc, item["id"], item))

        scored.sort(key=lambda t: (-t[0], t[1]))
        if cur:
            last_s, last_id = float(cur["s"]), str(cur["id"])
            scored = [t for t in scored if (-t[0], t[1]) > (-last_s, last_id)]
        page = scored[:limit]
        next_cursor = encode_cursor(page[-1][0], page[-1][1], snapshot_ts) if len(scored) > limit and page else None
        return {
            "request_id": str(uuid.uuid4()),
            "policy_version": "slice28.v1",
            "subject_type": subject_type,
            "subject_id": subject_id,
            "visible_count": len([t for t in scored if t[2]["moderation_state"] == "active"]),
            "items": [t[2] for t in page],
            "next_cursor": next_cursor,
        }

    async def list_children(
        self,
        *,
        subject_type: SubjectType,
        subject_id: str,
        root_id: str,
        viewer_id: Optional[str] = None,
        limit: int = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        await self._resolve_subject(subject_type, subject_id, viewer_id)
        blocked = await self._blocked_set(viewer_id)
        rows = await self.pool.fetch(
            "SELECT c.id::text AS id, c.thread_id::text AS thread_id, c.parent_id::text AS parent_id, "
            "c.root_id::text AS root_id, c.depth, c.procedure_version_id::text AS procedure_version_id, "
            "(c.verified_run_id IS NOT NULL) AS verified_run, c.author_user_id::text AS author_user_id, "
            "c.author_name, c.body, c.moderation_state, c.created_at, "
            "(SELECT COUNT(*) FROM discussion_comment_votes v WHERE v.comment_id = c.id) AS helpful_votes "
            "FROM discussion_comments c JOIN discussion_threads t ON t.id = c.thread_id "
            "WHERE t.subject_type = $1 AND t.subject_id = $2::uuid "
            "  AND c.root_id = $3::uuid AND c.parent_id IS NOT NULL "
            "  AND c.moderation_state IN ('active', 'tombstoned') "
            "ORDER BY c.created_at ASC, c.id ASC LIMIT $4",
            subject_type,
            subject_id,
            root_id,
            max(1, min(int(limit), MAX_LIMIT)),
        )
        items = []
        for r in rows:
            if r["moderation_state"] == "active" and str(r["author_user_id"]) in blocked:
                continue
            item = self._serialize_comment(r, subject_type, subject_id)
            item["helpful_votes"] = int(r["helpful_votes"] or 0)
            items.append(item)
        return {"items": items, "next_cursor": None}

    @staticmethod
    def _serialize_comment(row: Any, subject_type: str, subject_id: str) -> dict[str, Any]:
        created_at = row["created_at"]
        return {
            "id": str(row["id"]),
            "thread_id": str(row["thread_id"]),
            "subject_type": subject_type,
            "subject_id": subject_id,
            "parent_id": str(row["parent_id"]) if row["parent_id"] else None,
            "root_id": str(row["root_id"]),
            "depth": int(row["depth"]),
            "procedure_version_id": str(row["procedure_version_id"]) if row["procedure_version_id"] else None,
            "verified_run": bool(row["verified_run"]),
            "author_user_id": str(row["author_user_id"]),
            "author_name": row["author_name"],
            "body": row["body"],
            "moderation_state": row["moderation_state"],
            "helpful_votes": 0,
            "created_at": created_at.isoformat() if hasattr(created_at, "isoformat") else str(created_at),
        }
