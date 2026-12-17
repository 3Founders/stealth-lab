"""Slice 28 — Discriminated discussion threads (post, procedure, goal) & 3 ranking policies.

Enforces:
- Strict subject discrimination (`post` | `procedure` | `goal`), 1 thread per subject.
- Server-derived visibility and authorization on every read/write.
- Same-thread parentage, no cycles, bounded depth (0..8), idempotent writes.
- Tombstones when deleting a parent that has visible descendants.
- Blocked-author filtering across lists, counts, previews, and notifications.
- Three distinct root ranking policies (post, procedure, goal) with oldest-first nested replies,
  impression-smoothed helpfulness, self-vote exclusion, and report-never-suppresses guardrails.
- Idempotent legacy migration keeping ambiguous historical `way_comments` in a quarantine view.
"""
from __future__ import annotations

import base64
import json
import math
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Optional

SubjectType = Literal["post", "procedure", "goal"]
SortMode = Literal["best", "newest"]

MAX_DEPTH = 8
DEFAULT_LIMIT = 20
MAX_LIMIT = 50


class DiscussionError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def encode_cursor(score: float, tie_id: str, snapshot_ts: float) -> str:
    raw = json.dumps({"s": round(score, 8), "id": tie_id, "ts": round(snapshot_ts, 3)}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: Optional[str]) -> Optional[dict[str, Any]]:
    if not cursor:
        return None
    try:
        pad = "=" * (-len(cursor) % 4)
        obj = json.loads(base64.urlsafe_b64decode(cursor + pad).decode("utf-8"))
        if isinstance(obj, dict) and "id" in obj and "s" in obj:
            return obj
    except Exception:
        pass
    raise DiscussionError("INVALID_CURSOR", "malformed pagination cursor", 400)


def _smoothed_helpfulness(unique_upvotes: int, impressions: int = 0) -> float:
    """Laplace/Beta-smoothed helpfulness rate in [0, 1]; missing evidence is neutral (0.5 -> 0.05..0.5)."""
    u = max(0, int(unique_upvotes))
    imp = max(u, int(impressions))
    if imp == 0:
        return 0.25 if u == 0 else min(1.0, 0.25 + 0.15 * math.log1p(u))
    # Empirical Bayes prior centered at 0.10 with pseudo-count 10
    return (u + 1.0) / (imp + 10.0)


def score_root_comment(
    comment: dict[str, Any],
    *,
    subject_type: SubjectType,
    viewer_id: Optional[str] = None,
    followed_authors: Optional[set[str]] = None,
    subject_author_id: Optional[str] = None,
    active_version_id: Optional[str] = None,
    now_ts: Optional[float] = None,
) -> tuple[float, list[str]]:
    """Compute interpretable [0, 1] root ranking score under one of the 3 discussion policies.

    Guardrails:
    - Reports NEVER penalize score.
    - Negative sentiment NEVER demotes criticism on procedure threads.
    - Star ratings are kept strictly separate from comment helpfulness.
    - Goal Directory comments NEVER multiply author popularity.
    """
    now = now_ts if now_ts is not None else time.time()
    created_ts = float(comment.get("created_ts") or now)
    age_hours = max(0.0, (now - created_ts) / 3600.0)
    freshness = 1.0 / (1.0 + age_hours / 48.0)

    # Self-votes excluded upstream; count only independent helpful votes.
    upvotes = int(comment.get("helpful_votes") or 0)
    impressions = int(comment.get("impressions") or 0)
    helpfulness = _smoothed_helpfulness(upvotes, impressions)
    reasons: list[str] = []
    if upvotes > 0:
        reasons.append("helpful_reactions")

    body = str(comment.get("body") or "")
    body_l = body.lower()

    if subject_type == "post":
        followed = bool(followed_authors and comment.get("author_user_id") in followed_authors)
        is_subject_author = bool(subject_author_id and comment.get("author_user_id") == subject_author_id)
        has_author_reply = bool(comment.get("has_author_reply"))
        rel_boost = 0.20 if (followed or is_subject_author or has_author_reply) else 0.0
        if is_subject_author or has_author_reply:
            reasons.append("author_response")
        if followed:
            reasons.append("viewer_relationship")
        constructive = 0.15 if len(body.strip()) >= 30 else 0.05
        # Do NOT boost controversy (high reply count with low helpfulness).
        score = 0.45 * helpfulness + 0.20 * freshness + rel_boost + constructive
        return min(1.0, max(0.0, score)), reasons

    if subject_type == "procedure":
        has_verified_run = bool(comment.get("verified_run_id"))
        same_version = bool(
            active_version_id and comment.get("procedure_version_id") == active_version_id
        )
        is_resolved = bool(comment.get("is_resolved"))
        # Actionable evidence (reproducible failure trace, step ref, line/code evidence) is boosted
        # regardless of whether sentiment is positive or negative.
        actionable_markers = ("repro", "traceback", "error", "failed", "step ", "line ", "fix", "patch", "```")
        is_actionable = any(m in body_l for m in actionable_markers) and len(body.strip()) >= 25
        evidence_score = 0.0
        if has_verified_run:
            evidence_score += 0.25
            reasons.append("verified_run_version")
        if is_actionable:
            evidence_score += 0.20
            reasons.append("actionable_evidence")
        if same_version:
            evidence_score += 0.15
            reasons.append("current_version")
        if is_resolved:
            evidence_score += 0.10
            reasons.append("resolved_question")
        score = 0.30 * helpfulness + evidence_score + 0.10 * freshness
        return min(1.0, max(0.0, score)), reasons

    # subject_type == "goal" (Goal Directory comments):
    # Prioritize cross-solution requirements, comparisons, benchmarks, counterexamples.
    # Strictly author-popularity-neutral.
    goal_markers = ("benchmark", "compare", "comparison", "requirement", "constraint", "counterexample", "edge case", "vs ")
    cross_solution = 0.30 if any(m in body_l for m in goal_markers) else 0.10
    if cross_solution > 0.10:
        reasons.append("cross_solution_utility")
    detail = min(0.20, (len(body.strip()) / 400.0) * 0.20)
    score = 0.40 * helpfulness + cross_solution + detail + 0.10 * freshness
    return min(1.0, max(0.0, score)), reasons


# ---------------------------------------------------------------------------
# Isolated In-Memory Store (for local fixture tests & zero-prod-write CI)
# ---------------------------------------------------------------------------


@dataclass
class InMemoryDiscussionStore:
    """Authoritative reference implementation enforcing every DB & service invariant locally."""

    subjects: dict[tuple[SubjectType, str], dict[str, Any]] = field(default_factory=dict)
    threads: dict[tuple[SubjectType, str], dict[str, Any]] = field(default_factory=dict)
    threads_by_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    comments: dict[str, dict[str, Any]] = field(default_factory=dict)
    votes: dict[str, set[str]] = field(default_factory=dict)  # comment_id -> set(user_id)
    reports: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    ratings: dict[tuple[str, str, str], dict[str, Any]] = field(default_factory=dict)  # (proc_id, ver_id, user_id)
    idempotency: dict[tuple[str, str], str] = field(default_factory=dict)  # (author_id, key) -> comment_id
    blocks: dict[str, set[str]] = field(default_factory=dict)  # blocker -> set(blocked)
    notifications: list[dict[str, Any]] = field(default_factory=list)
    legacy_way_comments: dict[str, dict[str, Any]] = field(default_factory=dict)
    migrated_legacy_ids: dict[str, str] = field(default_factory=dict)  # legacy_id -> new_comment_id
    verified_runs: dict[tuple[str, str, str], str] = field(default_factory=dict)  # (user, proc, ver) -> run_id

    def register_subject(
        self,
        subject_type: SubjectType,
        subject_id: str,
        *,
        visibility: str = "public",
        owner_id: Optional[str] = None,
        allowed_viewers: Optional[set[str]] = None,
        current_version_id: Optional[str] = None,
    ) -> None:
        self.subjects[(subject_type, subject_id)] = {
            "subject_type": subject_type,
            "subject_id": subject_id,
            "visibility": visibility,
            "owner_id": owner_id,
            "allowed_viewers": set(allowed_viewers or set()),
            "current_version_id": current_version_id,
        }

    def block_user(self, blocker_id: str, blocked_id: str) -> None:
        if blocker_id == blocked_id:
            raise DiscussionError("INVALID_BLOCK", "cannot block yourself", 400)
        self.blocks.setdefault(blocker_id, set()).add(blocked_id)

    def _check_access(self, subject_type: SubjectType, subject_id: str, viewer_id: Optional[str]) -> dict[str, Any]:
        subj = self.subjects.get((subject_type, subject_id))
        if not subj:
            raise DiscussionError("SUBJECT_NOT_FOUND", f"unknown {subject_type} {subject_id}", 404)
        vis = subj["visibility"]
        if vis == "public":
            return subj
        if not viewer_id:
            raise DiscussionError("UNAUTHORIZED", "authentication required for private thread", 401)
        if viewer_id == subj.get("owner_id") or viewer_id in subj.get("allowed_viewers", set()):
            return subj
        raise DiscussionError("FORBIDDEN", "not authorized to access this discussion", 403)

    def get_or_create_thread(self, subject_type: SubjectType, subject_id: str, viewer_id: Optional[str]) -> dict[str, Any]:
        subj = self._check_access(subject_type, subject_id, viewer_id)
        key = (subject_type, subject_id)
        if key not in self.threads:
            tid = str(uuid.uuid4())
            thread = {
                "id": tid,
                "subject_type": subject_type,
                "subject_id": subject_id,
                "visibility": subj["visibility"],  # always derived server-side
                "locked": False,
                "created_at": _now_iso(),
            }
            self.threads[key] = thread
            self.threads_by_id[tid] = thread
        return self.threads[key]

    def create_comment(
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
        created_ts: Optional[float] = None,
    ) -> dict[str, Any]:
        if not author_user_id:
            raise DiscussionError("UNAUTHORIZED", "authentication required", 401)
        subj = self._check_access(subject_type, subject_id, author_user_id)
        if subj.get("owner_id") and author_user_id in self.blocks.get(subj["owner_id"], set()):
            raise DiscussionError("FORBIDDEN", "blocked by subject owner", 403)
        clean_body = (body or "").strip()
        if not clean_body or len(clean_body) > 8000:
            raise DiscussionError("INVALID_BODY", "comment body must be 1..8000 chars", 400)

        if idempotency_key:
            existing_id = self.idempotency.get((author_user_id, idempotency_key))
            if existing_id and existing_id in self.comments:
                return dict(self.comments[existing_id])

        thread = self.get_or_create_thread(subject_type, subject_id, author_user_id)
        if thread.get("locked"):
            raise DiscussionError("THREAD_LOCKED", "thread is locked", 403)

        cid = str(uuid.uuid4())
        depth = 0
        root_id = cid
        if parent_id is not None:
            parent = self.comments.get(parent_id)
            if not parent or parent["thread_id"] != thread["id"]:
                raise DiscussionError("CROSS_THREAD_PARENT", "parent comment does not belong to this thread", 400)
            if parent["moderation_state"] in ("hidden", "removed"):
                raise DiscussionError("PARENT_UNAVAILABLE", "cannot reply to removed or hidden comment", 409)
            if parent["depth"] >= MAX_DEPTH:
                raise DiscussionError("MAX_DEPTH_EXCEEDED", f"max nesting depth {MAX_DEPTH} exceeded", 400)
            depth = parent["depth"] + 1
            root_id = parent["root_id"]

        # Server-side verified run badge lookup (never client-supplied, never leaks private run details)
        ver_id = procedure_version_id or subj.get("current_version_id") if subject_type == "procedure" else None
        verified_run_id = (
            self.verified_runs.get((author_user_id, subject_id, ver_id))
            if (subject_type == "procedure" and ver_id)
            else None
        )

        ts = created_ts if created_ts is not None else time.time()
        comment = {
            "id": cid,
            "thread_id": thread["id"],
            "subject_type": subject_type,
            "subject_id": subject_id,
            "parent_id": parent_id,
            "root_id": root_id,
            "depth": depth,
            "procedure_version_id": ver_id,
            "verified_run": bool(verified_run_id),
            "verified_run_id": verified_run_id,
            "author_user_id": author_user_id,
            "author_name": author_name or "kell member",
            "body": clean_body,
            "moderation_state": "active",
            "is_resolved": False,
            "impressions": 0,
            "created_ts": ts,
            "created_at": datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(),
            "edited_at": None,
        }
        self.comments[cid] = comment
        if idempotency_key:
            self.idempotency[(author_user_id, idempotency_key)] = cid

        # Scoped notification: only to non-blocking subject owner or parent author, strictly scoped to subject.
        recipient = None
        if parent_id and self.comments[parent_id]["author_user_id"] != author_user_id:
            recipient = self.comments[parent_id]["author_user_id"]
        elif subj.get("owner_id") and subj["owner_id"] != author_user_id:
            recipient = subj["owner_id"]
        if recipient and author_user_id not in self.blocks.get(recipient, set()):
            self.notifications.append({
                "id": str(uuid.uuid4()),
                "recipient_user_id": recipient,
                "actor_user_id": author_user_id,
                "subject_type": subject_type,
                "subject_id": subject_id,
                "thread_id": thread["id"],
                "comment_id": cid,
                "created_at": comment["created_at"],
            })
        return dict(comment)

    def delete_comment(self, comment_id: str, actor_user_id: str, *, is_moderator: bool = False) -> dict[str, Any]:
        c = self.comments.get(comment_id)
        if not c:
            raise DiscussionError("NOT_FOUND", "comment not found", 404)
        if c["author_user_id"] != actor_user_id and not is_moderator:
            raise DiscussionError("FORBIDDEN", "not allowed to delete this comment", 403)
        has_visible_children = any(
            ch["parent_id"] == comment_id and ch["moderation_state"] in ("active", "tombstoned")
            for ch in self.comments.values()
        )
        if has_visible_children:
            c["moderation_state"] = "tombstoned"
            c["body"] = None
            c["author_name"] = "[deleted]"
        else:
            c["moderation_state"] = "removed"
            c["body"] = None
        return dict(c)

    def toggle_helpful_vote(self, comment_id: str, user_id: str) -> dict[str, Any]:
        c = self.comments.get(comment_id)
        if not c or c["moderation_state"] != "active":
            raise DiscussionError("NOT_FOUND", "comment not found", 404)
        self._check_access(c["subject_type"], c["subject_id"], user_id)
        if c["author_user_id"] == user_id:
            raise DiscussionError("SELF_VOTE_FORBIDDEN", "cannot vote on your own comment", 400)
        voters = self.votes.setdefault(comment_id, set())
        if user_id in voters:
            voters.remove(user_id)
            voted = False
        else:
            voters.add(user_id)
            voted = True
        return {"comment_id": comment_id, "voted": voted, "helpful_votes": len(voters)}

    def report_comment(self, comment_id: str, reporter_user_id: str, reason: str) -> dict[str, Any]:
        c = self.comments.get(comment_id)
        if not c:
            raise DiscussionError("NOT_FOUND", "comment not found", 404)
        self._check_access(c["subject_type"], c["subject_id"], reporter_user_id)
        existing = self.reports.setdefault(comment_id, [])
        if any(r["reporter_user_id"] == reporter_user_id for r in existing):
            return {"recorded": True, "duplicate": True}
        # Report NEVER auto-hides or demotes rank.
        rec = {
            "id": str(uuid.uuid4()),
            "comment_id": comment_id,
            "reporter_user_id": reporter_user_id,
            "reason": reason.strip()[:500],
            "status": "open",
        }
        existing.append(rec)
        return {"recorded": True, "duplicate": False, "report_id": rec["id"]}

    def upsert_procedure_rating(
        self,
        *,
        procedure_id: str,
        version_id: str,
        reviewer_user_id: str,
        rating: int,
    ) -> dict[str, Any]:
        """Star ratings stay strictly separate from comment helpfulness; 1 per reviewer/version."""
        if not (1 <= int(rating) <= 5):
            raise DiscussionError("INVALID_RATING", "rating must be 1..5", 400)
        self._check_access("procedure", procedure_id, reviewer_user_id)
        key = (procedure_id, version_id, reviewer_user_id)
        self.ratings[key] = {
            "procedure_id": procedure_id,
            "version_id": version_id,
            "reviewer_user_id": reviewer_user_id,
            "rating": int(rating),
            "updated_at": _now_iso(),
        }
        return dict(self.ratings[key])

    def visible_count(self, subject_type: SubjectType, subject_id: str, viewer_id: Optional[str]) -> int:
        self._check_access(subject_type, subject_id, viewer_id)
        thread = self.threads.get((subject_type, subject_id))
        if not thread:
            return 0
        blocked = self.blocks.get(viewer_id, set()) if viewer_id else set()
        return sum(
            1
            for c in self.comments.values()
            if c["thread_id"] == thread["id"]
            and c["moderation_state"] == "active"
            and c["author_user_id"] not in blocked
        )

    def list_roots(
        self,
        *,
        subject_type: SubjectType,
        subject_id: str,
        viewer_id: Optional[str] = None,
        sort: SortMode = "best",
        limit: int = DEFAULT_LIMIT,
        cursor: Optional[str] = None,
        followed_authors: Optional[set[str]] = None,
    ) -> dict[str, Any]:
        subj = self._check_access(subject_type, subject_id, viewer_id)
        limit = max(1, min(int(limit), MAX_LIMIT))
        cur = decode_cursor(cursor)
        snapshot_ts = float(cur["ts"]) if cur else time.time()
        thread = self.threads.get((subject_type, subject_id))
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

        blocked = self.blocks.get(viewer_id, set()) if viewer_id else set()
        roots: list[tuple[float, str, dict[str, Any]]] = []
        for c in self.comments.values():
            if c["thread_id"] != thread["id"] or c["parent_id"] is not None:
                continue
            if c["created_ts"] > snapshot_ts:
                continue
            if c["moderation_state"] not in ("active", "tombstoned"):
                continue
            if c["moderation_state"] == "active" and c["author_user_id"] in blocked:
                continue
            # Exclude blocked voters from helpfulness counts so blocked users never leak signal
            voters = self.votes.get(c["id"], set()) - blocked
            enriched = dict(c)
            enriched["helpful_votes"] = len(voters)
            enriched["voted"] = bool(viewer_id and viewer_id in voters)
            # Never expose raw verified_run_id to clients — only boolean badge + version
            enriched.pop("verified_run_id", None)
            if sort == "newest":
                sc = float(c["created_ts"])
                reasons = ["chronological"]
            else:
                sc, reasons = score_root_comment(
                    enriched,
                    subject_type=subject_type,
                    viewer_id=viewer_id,
                    followed_authors=followed_authors,
                    subject_author_id=subj.get("owner_id"),
                    active_version_id=subj.get("current_version_id"),
                    now_ts=snapshot_ts,
                )
            enriched["score"] = round(sc, 6)
            enriched["reason_codes"] = reasons
            roots.append((sc, c["id"], enriched))

        # Deterministic ordering: score DESC, id ASC
        roots.sort(key=lambda t: (-t[0], t[1]))
        if cur:
            last_s, last_id = float(cur["s"]), str(cur["id"])
            roots = [t for t in roots if (-t[0], t[1]) > (-last_s, last_id)]

        page = roots[:limit]
        next_cursor = (
            encode_cursor(page[-1][0], page[-1][1], snapshot_ts)
            if len(roots) > limit and page
            else None
        )
        return {
            "request_id": str(uuid.uuid4()),
            "policy_version": "slice28.v1",
            "subject_type": subject_type,
            "subject_id": subject_id,
            "visible_count": self.visible_count(subject_type, subject_id, viewer_id),
            "items": [t[2] for t in page],
            "next_cursor": next_cursor,
        }

    def list_children(
        self,
        *,
        subject_type: SubjectType,
        subject_id: str,
        root_id: str,
        viewer_id: Optional[str] = None,
        limit: int = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        """Nested replies default to oldest-first with bounded traversal."""
        self._check_access(subject_type, subject_id, viewer_id)
        thread = self.threads.get((subject_type, subject_id))
        if not thread:
            return {"items": [], "next_cursor": None}
        blocked = self.blocks.get(viewer_id, set()) if viewer_id else set()
        children = []
        for c in self.comments.values():
            if c["thread_id"] != thread["id"] or c["root_id"] != root_id or c["parent_id"] is None:
                continue
            if c["moderation_state"] not in ("active", "tombstoned"):
                continue
            if c["moderation_state"] == "active" and c["author_user_id"] in blocked:
                continue
            item = dict(c)
            item.pop("verified_run_id", None)
            item["helpful_votes"] = len(self.votes.get(c["id"], set()) - blocked)
            children.append(item)
        children.sort(key=lambda x: (x["created_ts"], x["id"]))
        return {"items": children[: max(1, min(limit, MAX_LIMIT))], "next_cursor": None}

    def migrate_legacy_way_comments(self, submission_to_procedure: dict[str, str]) -> dict[str, int]:
        """Idempotent migration: only rows with unambiguous rating/procedure provenance migrate;
        ambiguous rows remain in `legacy_way_comments` quarantine (never duplicated or guessed)."""
        migrated = 0
        quarantined = 0
        already_done = 0
        for lid, wc in self.legacy_way_comments.items():
            if lid in self.migrated_legacy_ids:
                already_done += 1
                continue
            proc_id = submission_to_procedure.get(wc["submission_id"])
            # Unambiguous rule: explicit star rating + known procedure_id -> procedure thread.
            if wc.get("rating") is not None and proc_id and ("procedure", proc_id) in self.subjects:
                created = self.create_comment(
                    subject_type="procedure",
                    subject_id=proc_id,
                    author_user_id=wc["author_user_id"],
                    body=wc["body"],
                    author_name=wc.get("author_name"),
                    created_ts=wc.get("created_ts"),
                    idempotency_key=f"legacy:{lid}",
                )
                self.migrated_legacy_ids[lid] = created["id"]
                migrated += 1
            else:
                quarantined += 1
        return {"migrated": migrated, "quarantined": quarantined, "already_migrated": already_done}

    def rollback_legacy_migration(self) -> int:
        """Reversible rollback of migrated legacy comments."""
        removed = 0
        for lid, cid in list(self.migrated_legacy_ids.items()):
            self.comments.pop(cid, None)
            self.migrated_legacy_ids.pop(lid, None)
            removed += 1
        return removed

    def list_quarantined_legacy(self, submission_id: str) -> list[dict[str, Any]]:
        return [
            dict(wc, legacy_reason="ambiguous_legacy_origin")
            for lid, wc in self.legacy_way_comments.items()
            if wc["submission_id"] == submission_id and lid not in self.migrated_legacy_ids
        ]
