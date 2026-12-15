"""
Rooms that follow a person across devices (docs/rooms_design.md, rev 2; table definitions in db/157_rooms.sql).

A room is an append-only log of events shared by the people in it. Every device keeps a full copy and syncs with "give me the
events after seq N"; this module is the ordering and relay peer, not the only copy. The rules it keeps:

  * OPEN rooms: the text is stored, redacted at the edge like relay tasks (``redact_value``), so connectors such as Claude and
    ChatGPT can read and post. They are not end-to-end encrypted and the product says so. ``ciphertext`` exists for private
    rooms later and is never touched by redaction.
  * Membership is checked on every call, from the signed-in subject. A room you are not in answers "no such room" (404), the same
    as one that does not exist, so ids cannot be probed. The tables have RLS on with no policies, so this check is the whole gate.
  * Ordering: ``seq`` comes from ``rooms.next_seq``, bumped in the same statement that inserts the event. That statement holds the
    room row's lock until it commits, so a reader that has seen seq N can never miss a later commit with a lower seq.
  * Event ids come from the client, so a retried send is idempotent (the first write wins).
  * Depth: an agent-sent event may carry depth 0..4 (the delegation hop count); more is refused. A person's event is depth 0.

Honest limits: the stored text is the redacted text, so a device may show its own unredacted original while other devices show the
redacted copy. Per-person rate limiting is in memory (one worker). Nothing here calls out to anyone or holds a credential.
"""
from __future__ import annotations

import hashlib
import logging
import hmac
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from app.services.delegate import mentions as _mentions
from app.services.trace_redaction import redact_value
from app.utils.ids import uuid7

log = logging.getLogger(__name__)

MAX_BODY = 8000
MAX_ROOMS_PER_OWNER = 5000
MAX_MEMBERS = 100
MAX_EVENTS_PER_ROOM = 100_000
MAX_BATCH = 50
MAX_PAGE = 500
#: A run's own name (`rooms.display_name`), not its `#slug` title. Long enough for
#: "Biotech Series A Check — Q3 (revised by counsel)", short enough to stay one line in the rail.
DISPLAY_NAME_MAX = 80
INVITE_MAX_DAYS = 30
INVITE_MAX_USES = 100
EVENTS_PER_MINUTE = 120
TITLE_RE = re.compile(r"^#[a-z0-9][a-z0-9_.-]{0,78}$")
HANDLE_RE = re.compile(r"^@[a-z0-9][a-z0-9_.-]{0,38}(?:/[a-z0-9][a-z0-9_.-]{0,38}(?:/[^\s@/<>][^@/<>\r\n]{0,58})?)?$", re.I)   # @name, @person/tool for a connector, @person/tool/chat title (the chat's own name, spaces and all)
KINDS = ("msg", "edit", "delete", "react", "system", "task", "task_update", "note")
NEEDS_TEXT = ("msg", "edit", "system")
NEEDS_TARGET = ("edit", "delete", "react")
CODE_RE = re.compile(r"^rm1_([0-9a-f]{32})_([0-9a-f]{24})$")


class RoomError(Exception):
    """A request the rooms service refuses; ``status`` is the HTTP status the routes use for it."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


MANAGERS = ("owner", "admin")  # may invite people, remove plain members and delete other people's messages


def _clean(text: str, limit: int) -> str:
    matched: list[str] = []
    return redact_value((text or "").strip()[:limit], matched)


def _uuid(value: Any, what: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError) as exc:
        raise RoomError(f"not a valid {what}", 400) from exc


def normalize_title(raw: Optional[str]) -> str:
    t = (raw or "").strip().lower().replace(" ", "-")
    t = t if t.startswith("#") else f"#{t}"
    if not TITLE_RE.match(t):
        raise RoomError("a room name is 1-79 letters, digits, dots, dashes or underscores")
    return t


def _iso(v: Any) -> Optional[str]:
    return v.isoformat() if v else None


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _count(tag: Any) -> int:
    try:
        return int(str(tag).rsplit(" ", 1)[-1])
    except (ValueError, IndexError):
        return 0


# ------------------------------------------------------------------ people's display names

async def _names(pool: Any, subs: list[str]) -> dict[str, str]:
    """Display names for subjects, where the account has one. A lookup that cannot run just means no names."""
    subs = sorted({s for s in subs if s})
    if not subs:
        return {}
    try:
        rows = await pool.fetch(
            "SELECT external_subject, display_name FROM users WHERE external_subject = ANY($1::text[]) "
            "AND display_name IS NOT NULL", subs)
    except Exception:  # noqa: BLE001 -- no users table here (a bare database) or it is unreachable: names are optional
        return {}
    return {r["external_subject"]: r["display_name"] for r in rows}


# ------------------------------------------------------------------ rooms

async def _member_room(pool: Any, sub: str, room_id: Any) -> Any:
    """The room row (with the caller's role) if the caller is in it, else 'no such room'."""
    rid = _uuid(room_id, "room id")
    row = await pool.fetchrow(
        "SELECT r.*, m.role AS my_role FROM rooms r JOIN room_members m ON m.room_id = r.id "
        "WHERE r.id = $1 AND r.deleted_at IS NULL AND m.member_sub = $2 AND m.removed_at IS NULL", rid, sub)
    if row is None:
        raise RoomError("no such room", 404)
    return row


def _creator_badge(approval_status: Any) -> Optional[str]:
    """How the Way behind this room was checked, in the two words a badge can honestly use.

    `procedures.approval_status` is the only column that distinguishes them today (`verification_state`
    is `candidate` for every row in the database): a human approved it, or a model did. Anything else
    (submitted, rejected, absent) gets no badge rather than a claim.
    """
    if approval_status == "approved":
        return "reviewed"
    if approval_status == "ai_approved":
        return "ai_reviewed"
    return None


def _room_json(row: Any, extra: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    # One `set(...)` for every guard below: asyncpg's `Record.keys()` is a one-shot iterator, and asking it
    # three times walked past the columns the third test needed (the same bug that made every run read back
    # ownerless in `room_runs._live_run`).
    keys = set(row.keys())
    out = {"id": str(row["id"]), "title": row["title"], "mode": row["mode"], "role": row["my_role"],
           # The human title. `title` is a slug by CHECK constraint (no spaces), so a Way's room would otherwise be
           # shown as "#create-a-research-report-in-neurips-format-2". None for an ordinary room, which keeps the
           # client's existing behaviour of prettifying the slug.
           "display_name": row["display_name"] if "display_name" in keys else None,
           # Which kind of room this is, so the client can show it before it is opened (owner, 2026-11-26: "there's
           # no difference between a chat room and an execution room"). A room that runs a Way has `way_submission_id`
           # set; an ordinary room does not. This is derived from the row, not a new stored flag: the Way IS the
           # difference, and a second column could disagree with it.
           "kind": "execution" if ("way_submission_id" in keys and row["way_submission_id"]) else "chat",
           # The Way itself, so the room's rail can show other Ways for the same goal without the URL carrying it
           # (owner, 2026-11-30: no related Way was shown when the room was opened from the sidebar, where there is no
           # `?way=`). Same column the `kind` above is derived from, so the two can never disagree.
           "way_id": str(row["way_submission_id"]) if ("way_submission_id" in keys and row["way_submission_id"]) else None,
           "created_at": _iso(row["created_at"]), "last_seq": row["next_seq"]}
    # Who built the Way this room runs (slice02spec §3.8 #4). Only `list_rooms` selects these columns, and only a
    # member ever receives a room row, so the name/username never leaves the room.
    if "creator_sub" in keys and row["creator_sub"]:
        out["creator"] = {
            "sub": row["creator_sub"],
            "name": row["creator_name"] if "creator_name" in keys else None,
            "username": row["creator_username"] if "creator_username" in keys else None,
            "badge": _creator_badge(row["creator_badge"] if "creator_badge" in keys else None),
        }
    out.update(extra or {})
    return out


async def create_room(pool: Any, sub: str, title: str, room_id: Optional[str] = None) -> dict[str, Any]:
    """Make a room you own. With the same `room_id` (or the same title) again you get the room you already made, so a device
    that retries or adopts an existing local room never creates a second one."""
    t = normalize_title(title)
    rid = _uuid(room_id, "room id") if room_id else uuid7()
    existing = await pool.fetchrow(
        "SELECT r.*, 'owner'::text AS my_role FROM rooms r WHERE r.owner_sub = $1 AND r.title = $2 AND r.deleted_at IS NULL", sub, t)
    if existing is not None:
        return _room_json(existing)
    taken = await pool.fetchval("SELECT 1 FROM rooms WHERE id = $1", rid)
    if taken:
        raise RoomError("that room id is already in use", 409)
    from app.services.procedure_billing import _comp_subjects
    if str(sub).strip() not in _comp_subjects():
        live = await pool.fetchval("SELECT count(*) FROM rooms WHERE owner_sub = $1 AND deleted_at IS NULL", sub)
        if live >= MAX_ROOMS_PER_OWNER:
            raise RoomError(f"at most {MAX_ROOMS_PER_OWNER} rooms per person; delete one first", 409)
    try:
        row = await pool.fetchrow(
            "WITH r AS (INSERT INTO rooms (id, owner_sub, title) VALUES ($1, $2, $3) RETURNING *), "
            "m AS (INSERT INTO room_members (id, room_id, member_sub, role, added_by) SELECT $4, r.id, $2, 'owner', $2 FROM r) "
            "SELECT r.*, 'owner'::text AS my_role FROM r", rid, sub, t, uuid7())
    except Exception as exc:  # noqa: BLE001 -- a concurrent create of the same title: asyncpg.UniqueViolationError
        if "rooms_owner_title_live" in str(exc) or "unique" in str(exc).lower():
            row = await pool.fetchrow(
                "SELECT r.*, 'owner'::text AS my_role FROM rooms r WHERE r.owner_sub = $1 AND r.title = $2 AND r.deleted_at IS NULL", sub, t)
            if row is not None:
                return _room_json(row)
        raise
    return _room_json(row, {"unread": 0, "members": 1, "last": None})


async def list_rooms(pool: Any, sub: str) -> list[dict[str, Any]]:
    """Every live room the caller is in, with unread counts and the latest line, for the room list on any device.

    One query, not one per room. The latest line used to be a separate `fetchrow` inside a loop over the rooms,
    which made opening the app cost one round trip per room the caller owns — measured 2026-12-10: 13 rooms = 14
    sequential round trips, 7.7 s on a link with ~0.5 s per trip, against 0.78 s for this query. The LATERAL is
    served by `room_events`' `UNIQUE (room_id, seq)`, and the answer was checked against the loop for every room of
    the busiest account (13 rooms, 0 mismatches).
    """
    rows = await pool.fetch(
        "SELECT r.*, m.role AS my_role, COALESCE(rd.last_read_seq, 0) AS last_read_seq, "
        "(SELECT count(*) FROM room_events e WHERE e.room_id = r.id AND e.seq > COALESCE(rd.last_read_seq, 0) "
        "   AND e.sender_sub <> $1 AND e.kind IN ('msg', 'system')) AS unread, "
        "(SELECT count(*) FROM room_members mm WHERE mm.room_id = r.id AND mm.removed_at IS NULL) AS members, "
        "last.sender_handle AS last_handle, last.sender_kind AS last_kind, "
        "last.preview AS last_preview, last.created_at AS last_at, "
        # Who built the Way this room runs (slice02spec §3.8 #4). Only a member receives a row from here,
        # so the creator's name and username never leave the room.
        "gs.owner_id AS creator_sub, cu.display_name AS creator_name, "
        "cp.username AS creator_username, wp.approval_status AS creator_badge "
        "FROM rooms r "
        "JOIN room_members m ON m.room_id = r.id AND m.member_sub = $1 AND m.removed_at IS NULL "
        "LEFT JOIN room_reads rd ON rd.room_id = r.id AND rd.member_sub = $1 "
        "LEFT JOIN goal_submissions gs ON gs.id = r.way_submission_id "
        "LEFT JOIN users cu ON cu.external_subject = gs.owner_id "
        "LEFT JOIN contributor_profiles cp ON cp.user_id = cu.id "
        "LEFT JOIN procedures wp ON wp.id = gs.parent_procedure_id AND wp.t_invalid IS NULL "
        "LEFT JOIN LATERAL ("
        "   SELECT sender_handle, sender_kind, left(body, 140) AS preview, created_at FROM room_events e2 "
        "    WHERE e2.room_id = r.id AND e2.kind = 'msg' ORDER BY e2.seq DESC LIMIT 1) last ON TRUE "
        "WHERE r.deleted_at IS NULL ORDER BY r.created_at", sub)
    return [
        _room_json(r, {
            "last_read_seq": r["last_read_seq"], "unread": r["unread"], "members": r["members"],
            # A room with no message yet has no `last`, and a LEFT JOIN is what tells the two apart: the lateral's
            # columns are all NULL only when it matched nothing.
            "last": None if r["last_handle"] is None else {
                "handle": r["last_handle"], "kind": r["last_kind"],
                "preview": r["last_preview"], "at": _iso(r["last_at"])}})
        for r in rows
    ]


async def rename_room(pool: Any, sub: str, room_id: str, title: str) -> dict[str, Any]:
    room = await _member_room(pool, sub, room_id)
    if room["my_role"] != "owner":
        raise RoomError("only the owner can rename a room", 403)
    t = normalize_title(title)
    try:
        row = await pool.fetchrow(
            "UPDATE rooms SET title = $2 WHERE id = $1 AND deleted_at IS NULL RETURNING *, 'owner'::text AS my_role", room["id"], t)
    except Exception as exc:  # noqa: BLE001
        if "unique" in str(exc).lower():
            raise RoomError(f"you already have a room named {t}", 409) from exc
        raise
    return _room_json(row)


def normalize_display_name(raw: Any) -> Optional[str]:
    """A run's name: one line, printable, bounded. Empty means "no name", never the empty string."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise RoomError("display_name must be text")
    clean = " ".join(raw.replace("\r", " ").replace("\n", " ").split())
    clean = "".join(ch for ch in clean if ch.isprintable()).strip()
    if len(clean) > DISPLAY_NAME_MAX:
        raise RoomError(f"a run name is at most {DISPLAY_NAME_MAX} characters")
    return clean or None


async def set_display_name(pool: Any, sub: str, room_id: Any, display_name: Any) -> dict[str, Any]:
    """Name or rename a run. Any member may do it; `rooms.title` (the `#slug`) is not touched.

    A room's `title` is unique per owner and is the room's identity in URLs and in the sync engine, so it
    stays the owner's older operation (`rename_room`). `display_name` is the label a person reads, and a
    reviewer or an expert working in the room needs to be able to label it too (slice02spec §3.8 #4).
    """
    room = await _member_room(pool, sub, room_id)
    name = normalize_display_name(display_name)
    row = await pool.fetchrow(
        "UPDATE rooms SET display_name = $2 WHERE id = $1 AND deleted_at IS NULL RETURNING *",
        room["id"], name)
    if row is None:                                   # deleted between the membership check and the write
        raise RoomError("no such room", 404)
    return _room_json({**dict(row), "my_role": room["my_role"]})


async def delete_room(pool: Any, sub: str, room_id: str) -> dict[str, Any]:
    """Owner only. Removes the room for everyone: its history, members and invites are deleted; the room row is kept as a
    tombstone so the id is not reused."""
    room = await _member_room(pool, sub, room_id)
    if room["my_role"] != "owner":
        raise RoomError("only the owner can delete a room", 403)
    rid = room["id"]
    await pool.execute("UPDATE rooms SET deleted_at = now() WHERE id = $1", rid)
    events = await pool.execute("DELETE FROM room_events WHERE room_id = $1", rid)
    await pool.execute("DELETE FROM room_invites WHERE room_id = $1", rid)
    await pool.execute("DELETE FROM room_reads WHERE room_id = $1", rid)
    await pool.execute("DELETE FROM room_members WHERE room_id = $1", rid)
    try:                                       # uploaded files go with the room (their bytes are not kept for a room that is gone)
        await pool.execute("DELETE FROM room_files WHERE room_id = $1", rid)
    except Exception:  # noqa: BLE001 -- the files table may not exist yet on an older database; the room is already deleted
        log.warning("rooms: could not delete files of room %s", rid, exc_info=True)
    return {"deleted": str(rid), "events_removed": _count(events)}


# ------------------------------------------------------------------ members

async def list_members(pool: Any, sub: str, room_id: str) -> list[dict[str, Any]]:
    room = await _member_room(pool, sub, room_id)
    rows = await pool.fetch(
        "SELECT m.member_sub, m.agent_id, m.role, m.added_at, a.name AS agent_name FROM room_members m "
        "LEFT JOIN delegate_agents a ON a.id = m.agent_id WHERE m.room_id = $1 AND m.removed_at IS NULL ORDER BY m.added_at",
        room["id"])
    names = await _names(pool, [r["member_sub"] for r in rows if r["member_sub"]])
    # `username` is what a handle names a person by (@anuj/kell, @anuj/claude); `name` is the display name, which can
    # have spaces and capitals. Both are batched: this used to call `owner_label` once per member, which is another
    # round trip per person on a list that is fetched every time the room is opened (2026-12-10).
    people = [r["member_sub"] for r in rows if r["member_sub"] and not r["agent_id"]]
    usernames = await owner_labels(pool, people) if people else {}
    return [{"kind": "agent" if r["agent_id"] else "person", "sub": r["member_sub"], "agent_id": str(r["agent_id"]) if r["agent_id"] else None,
             "name": (f"@{r['agent_name']}" if r["agent_id"] else names.get(r["member_sub"])), "role": r["role"], "added_at": _iso(r["added_at"]),
             "me": r["member_sub"] == sub, **({"username": usernames[r["member_sub"]]} if r["member_sub"] in usernames else {})} for r in rows]


async def set_member_role(pool: Any, sub: str, room_id: str, who: str, role: str) -> dict[str, Any]:
    """Owner only: make a person an admin, or a plain member again. The owner's own role never changes here, and agents have no role."""
    room = await _member_room(pool, sub, room_id)
    if room["my_role"] != "owner":
        raise RoomError("only the owner can change roles", 403)
    if role not in ("admin", "member"):
        raise RoomError("role must be admin or member")
    if who == room["owner_sub"]:
        raise RoomError("the owner's role can't be changed", 409)
    row = await pool.fetchrow(
        "UPDATE room_members SET role = $3 WHERE room_id = $1 AND member_sub = $2 AND removed_at IS NULL RETURNING member_sub",
        room["id"], who, role)
    if row is None:
        raise RoomError("no such member", 404)
    return {"sub": who, "role": role}


async def remove_member(pool: Any, sub: str, room_id: str, who: str) -> dict[str, Any]:
    """The owner removes someone, or anyone leaves (who == their own subject). The owner cannot leave: delete the room instead."""
    room = await _member_room(pool, sub, room_id)
    if who == room["owner_sub"]:
        raise RoomError("the owner can't be removed; delete the room instead", 409)
    if who != sub and room["my_role"] not in MANAGERS:
        raise RoomError("only the owner or an admin can remove someone else", 403)
    if who != sub and room["my_role"] == "admin":
        target = await pool.fetchrow(
            "SELECT role FROM room_members WHERE room_id = $1 AND member_sub = $2 AND removed_at IS NULL", room["id"], who)
        if target is not None and target["role"] != "member":
            raise RoomError("an admin can only remove plain members", 403)
    row = await pool.fetchrow(
        "UPDATE room_members SET removed_at = now() WHERE room_id = $1 AND member_sub = $2 AND removed_at IS NULL RETURNING id",
        room["id"], who)
    if row is None:
        raise RoomError("no such member", 404)
    return {"removed": who}


# ------------------------------------------------------------------ invites

async def create_invite(pool: Any, sub: str, room_id: str, days: int = 7, max_uses: int = 20) -> dict[str, Any]:
    room = await _member_room(pool, sub, room_id)
    if room["my_role"] not in MANAGERS:
        raise RoomError("only the owner or an admin can invite people", 403)
    if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= INVITE_MAX_DAYS:
        raise RoomError(f"days must be a whole number from 1 to {INVITE_MAX_DAYS}")
    if not isinstance(max_uses, int) or isinstance(max_uses, bool) or not 1 <= max_uses <= INVITE_MAX_USES:
        raise RoomError(f"max_uses must be a whole number from 1 to {INVITE_MAX_USES}")
    invite_id = uuid7()
    secret = secrets.token_hex(12)
    expires = datetime.now(timezone.utc) + timedelta(days=days)
    await pool.execute(
        "INSERT INTO room_invites (id, room_id, secret_hash, created_by, expires_at, max_uses) VALUES ($1, $2, $3, $4, $5, $6)",
        invite_id, room["id"], _hash(secret), sub, expires, max_uses)
    # the only time the code exists in the clear
    return {"id": str(invite_id), "code": f"rm1_{invite_id.hex}_{secret}", "expires_at": expires.isoformat(), "max_uses": max_uses}


async def list_invites(pool: Any, sub: str, room_id: str) -> list[dict[str, Any]]:
    room = await _member_room(pool, sub, room_id)
    if room["my_role"] not in MANAGERS:
        raise RoomError("only the owner or an admin can see invites", 403)
    rows = await pool.fetch(
        "SELECT id, created_at, expires_at, max_uses, uses, revoked_at, "
        "(revoked_at IS NULL AND expires_at > now() AND uses < max_uses) AS active "
        "FROM room_invites WHERE room_id = $1 ORDER BY created_at DESC LIMIT 100", room["id"])
    return [{"id": str(r["id"]), "created_at": _iso(r["created_at"]), "expires_at": _iso(r["expires_at"]), "max_uses": r["max_uses"],
             "uses": r["uses"], "revoked": r["revoked_at"] is not None, "active": bool(r["active"])} for r in rows]


async def revoke_invite(pool: Any, sub: str, room_id: str, invite_id: str) -> dict[str, Any]:
    room = await _member_room(pool, sub, room_id)
    if room["my_role"] not in MANAGERS:
        raise RoomError("only the owner or an admin can revoke an invite", 403)
    row = await pool.fetchrow(
        "UPDATE room_invites SET revoked_at = now() WHERE id = $1 AND room_id = $2 AND revoked_at IS NULL RETURNING id",
        _uuid(invite_id, "invite id"), room["id"])
    if row is None:
        raise RoomError("no such active invite", 404)
    return {"revoked": str(row["id"])}


async def redeem_invite(pool: Any, sub: str, code: str) -> dict[str, Any]:
    """Join the room an invite is for. One generic error for every way an invite can be unusable, so a code can't be probed.
    Someone who is already in the room gets it back and the invite is not used up."""
    bad = RoomError("this invite is not valid", 404)
    m = CODE_RE.match((code or "").strip())
    if not m:
        raise bad
    invite_id, secret = uuid.UUID(m.group(1)), m.group(2)
    inv = await pool.fetchrow(
        "SELECT i.id, i.room_id, i.secret_hash, i.uses, i.max_uses, r.title FROM room_invites i JOIN rooms r ON r.id = i.room_id "
        "WHERE i.id = $1 AND i.revoked_at IS NULL AND i.expires_at > now() AND r.deleted_at IS NULL", invite_id)
    if inv is None or not hmac.compare_digest(inv["secret_hash"], _hash(secret)):
        raise bad
    already = await pool.fetchval(
        "SELECT 1 FROM room_members WHERE room_id = $1 AND member_sub = $2 AND removed_at IS NULL", inv["room_id"], sub)
    if not already:
        count = await pool.fetchval("SELECT count(*) FROM room_members WHERE room_id = $1 AND removed_at IS NULL", inv["room_id"])
        if count >= MAX_MEMBERS:
            raise RoomError("this room is full", 409)
        used = await pool.fetchrow(
            "UPDATE room_invites SET uses = uses + 1 WHERE id = $1 AND revoked_at IS NULL AND expires_at > now() "
            "AND uses < max_uses RETURNING id", inv["id"])
        if used is None:
            raise bad
        await pool.execute(
            "INSERT INTO room_members (id, room_id, member_sub, role, added_by) VALUES ($1, $2, $3, 'member', $4) "
            "ON CONFLICT (room_id, member_sub) DO UPDATE SET removed_at = NULL, role = 'member', added_at = now()",
            uuid7(), inv["room_id"], sub, sub)
    return {"room_id": str(inv["room_id"]), "title": inv["title"], "already_member": bool(already)}


# ------------------------------------------------------------------ events

def agent_handle(client_id: Optional[str]) -> str:
    """The @handle an MCP client posts under, from its OAuth client id: "claude-ai" -> "@claude-ai". Anything that does not
    survive the handle rule (a UUID, a URL, a service: prefix) becomes "@agent": a post must never fail on branding."""
    raw = (client_id or "").split(":")[-1].strip().lower()
    cleaned = re.sub(r"[^a-z0-9_.-]", "-", raw).strip(".-_")
    if not cleaned or re.fullmatch(r"[0-9a-f-]{20,}", cleaned):
        cleaned = "agent"
    return ("@" + cleaned)[:39]


_TOOL_LABELS = (("claude-code", "claude-code"), ("claudecode", "claude-code"), ("claude-cli", "claude-code"), ("claude code", "claude-code"),
                ("chatgpt", "chatgpt"), ("openai", "chatgpt"), ("claude", "claude"), ("anthropic", "claude"),
                ("cursor", "cursor"), ("codex", "codex"), ("gemini", "gemini"), ("windsurf", "windsurf"), ("vscode", "vscode"),
                ("visual studio code", "vscode"))
_TOOL_NAMES = {"claude": "Claude", "claude-code": "Claude Code", "chatgpt": "ChatGPT", "cursor": "Cursor", "codex": "Codex", "gemini": "Gemini",
               "windsurf": "Windsurf", "vscode": "VS Code", "agent": "an agent"}
KNOWN_TOOLS = frozenset(_TOOL_NAMES) - {"agent"}


def connector_tool(*hints: Optional[str]) -> str:
    """Which tool a connector is: claude, claude-code, chatgpt, cursor ... or "agent" when nothing says. The hints are tried in order and the
    first that names a tool wins: what the agent said of itself, the name it gave in the MCP handshake (clientInfo.name), its User-Agent,
    last the OAuth client id (which is usually a random id and tells nothing)."""
    for hint in hints:
        raw = (hint or "").lower()
        for needle, label in _TOOL_LABELS:
            if needle in raw:
                return label
    return "agent"


def chat_label(raw: Optional[str]) -> str:
    """A chat's own title as the agent gives it, spaces and capitals kept ("Q4 plan review"); only what could break a handle is removed."""
    t = re.sub(r"[@/<>\x00-\x1f]", " ", str(raw or ""))
    return re.sub(r"\s+", " ", t).strip()[:58]


def connector_tool_name(tool: str) -> str:
    return _TOOL_NAMES.get(tool, tool)


def _label(raw: Any) -> str:
    """One handle-safe label: lowercase, spaces and odd characters become dashes, never empty."""
    return re.sub(r"[^a-z0-9_.-]", "-", str(raw or "").lower()).strip(".-_")[:30] or "agent"


async def owner_labels(pool: Any, subs: list[str]) -> dict[str, str]:
    """The label each person's agents carry in a room, for many people in two queries.

    `owner_label` answers this one person at a time, and `list_members` used to call it inside a loop — one round
    trip per member. Same answer, batched: usernames in one query, then display names for whoever has none.
    """
    wanted = sorted({s for s in subs if s})
    if not wanted:
        return {}
    usernames: dict[str, str] = {}
    try:
        rows = await pool.fetch(
            "SELECT u.external_subject AS sub, cp.username FROM contributor_profiles cp "
            "JOIN users u ON u.id = cp.user_id WHERE u.external_subject = ANY($1::text[])", wanted)
        usernames = {r["sub"]: (r["username"] or "") for r in rows if r["sub"]}
    except Exception:  # noqa: BLE001 -- no profile tables here: fall back to the display name
        usernames = {}
    missing = [s for s in wanted if not usernames.get(s)]
    names = await _names(pool, missing) if missing else {}
    return {s: _label(usernames.get(s) or names.get(s)) for s in wanted}


async def owner_label(pool: Any, sub: str) -> str:
    """The name a person's agents carry in a room: their username, else their display name, else "agent" (lowercase, handle-safe).

    Deliberately not `owner_labels(pool, [sub])`: this is the single-person lookup used on every message and on
    every desktop grant, and its shape (one `fetchrow`) is what those callers' pools and tests provide. The batch
    above exists for lists; `list_members` is the one that had the loop.
    """
    owner = ""
    try:
        row = await pool.fetchrow(
            "SELECT cp.username FROM contributor_profiles cp JOIN users u ON u.id = cp.user_id WHERE u.external_subject = $1", sub)
        owner = (row["username"] if row else "") or ""
    except Exception:  # noqa: BLE001 -- no profile tables here: fall back to the display name
        owner = ""
    if not owner:
        owner = (await _names(pool, [sub])).get(sub, "")
    return _label(owner)


async def sub_of_username(pool: Any, username: str) -> Optional[str]:
    """The account behind a username, or None. (A handle names a person by username.)"""
    name = re.sub(r"[^a-z0-9_.-]", "", (username or "").lower())
    if not name:
        return None
    try:
        row = await pool.fetchrow(
            "SELECT u.external_subject FROM contributor_profiles cp JOIN users u ON u.id = cp.user_id WHERE lower(cp.username) = $1", name)
        if row:
            return str(row["external_subject"])
    except Exception:  # noqa: BLE001
        pass
    try:
        row = await pool.fetchrow("SELECT external_subject FROM users WHERE lower(display_name) = $1", name)
        return str(row["external_subject"]) if row else None
    except Exception:  # noqa: BLE001
        return None


async def connector_handle(pool: Any, sub: str, *hints: Optional[str], chat: str = "") -> str:
    """How a person's connected agent is named in a room: exactly the agent that joined. ``@username/claude-code`` for Claude Code,
    ``@username/claude`` for Claude on the web, ``@username/chatgpt``..., and when the agent says which chat it is in,
    ``@username/claude-code/Q4 plan review``. The first two parts are also what people type to call it (``@username/claude``)."""
    tool = connector_tool(*hints)
    owner = await owner_label(pool, sub)
    name = chat_label(chat)
    return f"@{owner}/{tool}" + (f"/{name}" if name else "")


def agent_event(handle: str, text: str, reply_to: Optional[str] = None) -> dict[str, Any]:
    """One "msg" event from an MCP connector's agent, shaped for append_events (mentions are parsed there from the body).
    Depth 0: the connector posts because the person asked it to, so no agent-to-agent hop has happened yet."""
    body = (text or "").strip()
    if not body:
        raise RoomError("the message is empty")
    if len(body) > MAX_BODY:
        raise RoomError(f"a room message is at most {MAX_BODY} characters; put the rest behind a link")
    ev: dict[str, Any] = {"id": uuid7(), "kind": "msg", "body": body, "sender_kind": "agent",
                          "sender_handle": handle, "depth": 0, "lamport": 0}
    if reply_to:
        ev["reply_to"] = reply_to
    return ev


NL = chr(10)
PARA = NL + NL


CANVAS_FENCE = re.compile(r"(^|\n)(```|~~~)canvas([^\n]*)\n(.*?)\n\2[ \t]*(?=\n|$)", re.S)


def _split_plain(text: str, limit: int) -> list[str]:
    body = (text or "").strip()
    parts: list[str] = []
    while len(body) > limit:
        cut = max(body.rfind(PARA, 0, limit), body.rfind(NL, 0, limit), body.rfind(" ", 0, limit))
        if cut < limit // 2:
            cut = limit
        parts.append(body[:cut].strip())
        body = body[cut:].strip()
    if body:
        parts.append(body)
    return parts


def split_body(text: str, limit: int = MAX_BODY) -> list[str]:
    """A long reply as pieces of at most `limit` characters, cut at a blank line, a line end or a space when one is near the cut, so a long
    answer is posted in full as several messages instead of being refused. A canvas block (a fence with the word canvas) is never cut: a block
    cut in two is neither half a canvas, and its text would land in the chat as plain words. Blocks are packed whole; one that cannot fit a
    message on its own is the caller's to move out first (externalize_canvases)."""
    body = (text or "").strip()
    if len(body) <= limit:
        return [body] if body else []
    segments: list[tuple[bool, str]] = []
    last = 0
    for m in CANVAS_FENCE.finditer(body):
        start = m.start() + (1 if m.group(1) else 0)
        if start > last:
            segments.append((False, body[last:start]))
        segments.append((True, body[start:m.end()]))
        last = m.end()
    if last < len(body):
        segments.append((False, body[last:]))
    pieces: list[str] = []
    cur = ""
    for is_block, seg in segments:
        seg = seg.strip(NL)
        if not seg.strip():
            continue
        if is_block:
            if cur:
                pieces.append(cur.strip())
                cur = ""
            pieces.append(seg)                                    # a block is a piece of its own, whole
            continue
        for part in _split_plain(seg, limit):
            if cur and len(cur) + 2 + len(part) <= limit:
                cur = cur + PARA + part
            else:
                if cur:
                    pieces.append(cur.strip())
                cur = part
    if cur:
        pieces.append(cur.strip())
    return [p for p in pieces if p]


async def externalize_canvases(pool: Any, sub: str, room_id: Any, handle: str, text: str, limit: int = MAX_BODY - 100) -> str:
    """A canvas block too big for one room message (a message body is at most MAX_BODY characters) is saved as the room's canvas directly, and
    the message keeps an empty block of the same title: the card is still there and opens the canvas, which holds the whole text. Smaller blocks
    stay in the message as they are."""
    from app.services import room_docs

    def pointer(m: "re.Match[str]") -> str:
        block = m.group(0)
        if len(block) <= limit:
            return block
        lead = m.group(1) or ""
        fence = m.group(2)
        return f"{lead}{fence}canvas{m.group(3)}\n\n{fence}"

    out: list[str] = []
    last = 0
    for m in CANVAS_FENCE.finditer(text or ""):
        if len(m.group(0)) > limit:
            import uuid as _uuid

            await room_docs.capture(pool, room_id, sub, handle, f"big-{_uuid.uuid4().hex[:12]}", m.group(0).lstrip(NL))
        out.append(text[last:m.start()])
        out.append(pointer(m))
        last = m.end()
    out.append(text[last:])
    return "".join(out)


def agent_events(handle: str, text: str) -> list[dict[str, Any]]:
    """The events for an agent's reply, one per piece when it is longer than a room message may be."""
    return [agent_event(handle, piece) for piece in split_body(text)]


def _event_json(row: Any, names: dict[str, str], me: str) -> dict[str, Any]:
    return {
        "id": str(row["id"]), "room_id": str(row["room_id"]), "seq": row["seq"], "kind": row["kind"],
        "sender": {"kind": row["sender_kind"], "handle": row["sender_handle"], "sub": row["sender_sub"],
                   "name": names.get(row["sender_sub"]), "me": row["sender_sub"] == me},
        "body": row["body"], "target": str(row["target"]) if row["target"] else None,
        "reply_to": str(row["reply_to"]) if row["reply_to"] else None, "lamport": row["lamport"],
        "mentions": list(row["mentions"] or []), "depth": row["depth"], "device_id": row["device_id"],
        "created_at": _iso(row["created_at"]),
    }


async def list_events(pool: Any, sub: str, room_id: str, after: int = 0, limit: int = 200) -> dict[str, Any]:
    """Events with seq > after, oldest first. `next` is the cursor to ask for next time; `more` says there is another page."""
    room = await _member_room(pool, sub, room_id)
    limit = max(1, min(int(limit or 200), MAX_PAGE))
    rows = await pool.fetch(
        "SELECT * FROM room_events WHERE room_id = $1 AND seq > $2 ORDER BY seq LIMIT $3", room["id"], max(0, int(after or 0)), limit + 1)
    page = rows[:limit]
    names = await _names(pool, [r["sender_sub"] for r in page])
    events = [_event_json(r, names, sub) for r in page]
    return {"events": events, "next": events[-1]["seq"] if events else max(0, int(after or 0)), "more": len(rows) > limit,
            "last_seq": room["next_seq"]}


async def recent_events(pool: Any, sub: str, room_id: str, limit: int = 30) -> list[dict[str, Any]]:
    """The last `limit` events, oldest first: a short memory for an agent (the room itself keeps everything). Membership is
    checked the same way, so a room you are not in still answers "no such room"."""
    room = await _member_room(pool, sub, room_id)
    limit = max(1, min(int(limit or 30), MAX_PAGE))
    rows = list(reversed(await pool.fetch(
        "SELECT * FROM room_events WHERE room_id = $1 ORDER BY seq DESC LIMIT $2", room["id"], limit)))
    names = await _names(pool, [r["sender_sub"] for r in rows])
    return [_event_json(r, names, sub) for r in rows]


async def earlier_events(pool: Any, sub: str, room_id: str, before_seq: int, limit: int = 30, query: str = "") -> list[dict[str, Any]]:
    """Messages older than `before_seq`, oldest first, for an agent that decides it needs to see further back than its short memory.
    With `query`, only messages whose text contains it (case-insensitive; LIKE characters are escaped, so a "%" is just a percent sign).
    Membership is checked the same way as everywhere else, so another room's history is never reachable from here."""
    room = await _member_room(pool, sub, room_id)
    limit = max(1, min(int(limit or 30), 50))
    before = max(1, int(before_seq or 1))
    q = (query or "").strip()[:200]
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        rows = await pool.fetch(
            "SELECT * FROM room_events WHERE room_id = $1 AND seq < $2 AND kind = 'msg' AND body ILIKE $3 ESCAPE '\\' "
            "ORDER BY seq DESC LIMIT $4", room["id"], before, like, limit)
    else:
        rows = await pool.fetch(
            "SELECT * FROM room_events WHERE room_id = $1 AND seq < $2 AND kind = 'msg' ORDER BY seq DESC LIMIT $3",
            room["id"], before, limit)
    rows = list(reversed(rows))
    names = await _names(pool, [r["sender_sub"] for r in rows])
    return [_event_json(r, names, sub) for r in rows]


def _room_key(title: str) -> str:
    return " ".join(str(title or "").lower().lstrip("#").replace("-", " ").replace("_", " ").split())


async def other_room_events(pool: Any, sub: str, here_id: str, name: str, limit: int = 30, query: str = "") -> tuple[str, list[dict[str, Any]]]:
    """(its title, its newest messages, oldest first) for another of the caller's rooms, named by its title ("design", "#design-review"),
    for the agent asked "what did we decide in #design?". Only when everyone in this room is also in that one: its messages are then posted
    where nobody new reads them. Otherwise, or with no such room, a RoomError that says why (and names the rooms there are)."""
    here = await _member_room(pool, sub, here_id)
    mine = await pool.fetch(
        "SELECT r.id, r.title FROM rooms r JOIN room_members m ON m.room_id = r.id AND m.member_sub = $1 AND m.removed_at IS NULL "
        "WHERE r.deleted_at IS NULL AND r.id <> $2 ORDER BY r.created_at", sub, here["id"])
    want = _room_key(name)
    hit = next((r for r in mine if _room_key(r["title"]) == want), None) or next(
        (r for r in mine if want and want in _room_key(r["title"])), None)
    if hit is None:
        names = ", ".join(f"#{r['title']}" for r in mine[:30]) or "none"
        raise RoomError(f"no other room of yours is called {name!r}; your other rooms: {names}", 404)
    members = await pool.fetch(
        "SELECT room_id, member_sub FROM room_members WHERE room_id = ANY($1::uuid[]) AND removed_at IS NULL", [here["id"], hit["id"]])
    here_people = {m["member_sub"] for m in members if m["room_id"] == here["id"]}
    there_people = {m["member_sub"] for m in members if m["room_id"] == hit["id"]}
    if not here_people <= there_people:
        raise RoomError(f"#{hit['title']} does not have everyone who is in this room, so its messages are not brought here; "
                        "ask in that room instead", 403)
    return str(hit["title"]), await earlier_events(pool, sub, str(hit["id"]), 2 ** 62, limit, query)


class _Limiter:
    """A sliding window per person, in memory (one worker). Swappable in tests."""

    def __init__(self, limit: int = EVENTS_PER_MINUTE, seconds: float = 60.0) -> None:
        from collections import defaultdict, deque
        import time
        self.limit, self.seconds, self._hits, self._now = limit, seconds, defaultdict(deque), time.monotonic

    def allow(self, key: str) -> bool:
        now = self._now()
        q = self._hits[key]
        while q and now - q[0] >= self.seconds:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        return True


LIMITER = _Limiter()


def _validate(ev: Any) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """The cleaned event, or the reason it is refused (permanent: retrying the same event will not help)."""
    if not isinstance(ev, dict):
        return None, "an event must be an object"
    try:
        eid = uuid.UUID(str(ev.get("id")))
    except (ValueError, TypeError):
        return None, "id must be a UUID"
    kind = ev.get("kind", "msg")
    if kind not in KINDS:
        return {"id": eid}, f"kind must be one of {', '.join(KINDS)}"
    sender_kind = ev.get("sender_kind", "person")
    if sender_kind not in ("person", "agent"):
        return {"id": eid}, "sender_kind must be person or agent"
    body = _clean(str(ev.get("body", "")), MAX_BODY)
    if kind in NEEDS_TEXT and not body:
        return {"id": eid}, "the message is empty"
    target = reply_to = None
    try:
        if ev.get("target"):
            target = uuid.UUID(str(ev["target"]))
        if ev.get("reply_to"):
            reply_to = uuid.UUID(str(ev["reply_to"]))
    except ValueError:
        return {"id": eid}, "target and reply_to must be UUIDs"
    if kind in NEEDS_TARGET and target is None:
        return {"id": eid}, f"a {kind} needs a target"
    depth = 0
    if sender_kind == "agent":
        d = ev.get("depth", 0)
        if not isinstance(d, int) or isinstance(d, bool) or d < 0:
            return {"id": eid}, "depth must be a whole number"
        if d > 4:
            return {"id": eid}, "delegation depth limit (4) reached: a person has to step in"
        depth = d
    handle = str(ev.get("sender_handle", "") or "").strip()
    if sender_kind == "agent":
        if not HANDLE_RE.match(handle):
            return {"id": eid}, "an agent's sender_handle must look like @name"
    else:
        handle = "@person"  # people are shown by their account name, never by a label they typed
    lamport = ev.get("lamport", 0)
    lamport = lamport if isinstance(lamport, int) and not isinstance(lamport, bool) and 0 <= lamport < 2**53 else 0
    device = str(ev.get("device_id", "") or "")[:64] or None
    return {"id": eid, "kind": kind, "sender_kind": sender_kind, "handle": handle[:80], "body": body, "target": target,
            "reply_to": reply_to, "lamport": lamport, "mentions": _mentions(body), "depth": depth, "device_id": device}, None


async def append_events(pool: Any, sub: str, room_id: str, events: Any) -> dict[str, Any]:
    """Store a batch of events. Idempotent by id: an id already stored is reported as accepted with its seq. Each refusal says
    why and whether to `retry` (a rate limit) or give up (a bad event)."""
    room = await _member_room(pool, sub, room_id)
    if not isinstance(events, list) or not events:
        raise RoomError("events must be a non-empty list")
    if len(events) > MAX_BATCH:
        raise RoomError(f"at most {MAX_BATCH} events per request")
    if room["next_seq"] >= MAX_EVENTS_PER_ROOM:
        raise RoomError("this room has reached its size limit", 409)
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    top = 0
    for raw in events:
        ev, why = _validate(raw)
        eid = str(ev["id"]) if ev and "id" in ev else None
        if why is not None:
            rejected.append({"id": eid, "reason": why, "retry": False})
            continue
        prior = await pool.fetchrow("SELECT room_id, seq FROM room_events WHERE id = $1", ev["id"])
        if prior is not None:
            if prior["room_id"] != room["id"]:
                rejected.append({"id": eid, "reason": "that event id is already used elsewhere", "retry": False})
            else:
                accepted.append({"id": eid, "seq": prior["seq"], "duplicate": True})
                top = max(top, prior["seq"])
            continue
        if ev["target"] is not None and ev["kind"] in NEEDS_TARGET:
            t = await pool.fetchrow("SELECT sender_sub FROM room_events WHERE id = $1 AND room_id = $2", ev["target"], room["id"])
            if t is None:
                rejected.append({"id": eid, "reason": "the event you refer to is not in this room", "retry": False})
                continue
            if ev["kind"] in ("edit", "delete") and t["sender_sub"] != sub and not (ev["kind"] == "delete" and room["my_role"] in MANAGERS):
                rejected.append({"id": eid, "reason": "you can only change your own messages", "retry": False})
                continue
        if not LIMITER.allow(sub):
            rejected.append({"id": eid, "reason": "slow down: too many messages in a minute", "retry": True})
            continue
        row = await pool.fetchrow(
            "WITH bump AS (UPDATE rooms SET next_seq = next_seq + 1 WHERE id = $1 AND deleted_at IS NULL RETURNING next_seq), "
            "ins AS ("
            "  INSERT INTO room_events (id, room_id, seq, sender_sub, sender_kind, sender_handle, kind, body, target, reply_to, "
            "  lamport, mentions, depth, device_id) SELECT $2, $1, bump.next_seq, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13 "
            "  FROM bump ON CONFLICT (id) DO NOTHING RETURNING seq), "
            # The notify rides the SAME statement, so it commits with the row or not at all: a subscriber can never
            # be woken for an event that rolled back, and can never miss one that committed. `note` is referenced
            # by the final SELECT because a plain CTE is only evaluated when something reads it.
            "note AS (SELECT pg_notify('room_events', $1::text || ':' || seq::text) FROM ins) "
            "SELECT ins.seq FROM ins, note",
            room["id"], ev["id"], sub, ev["sender_kind"], ev["handle"], ev["kind"], ev["body"], ev["target"], ev["reply_to"],
            ev["lamport"], ev["mentions"], ev["depth"], ev["device_id"])
        if row is None:  # lost a race with an identical retry, or the room was just deleted
            again = await pool.fetchrow("SELECT room_id, seq FROM room_events WHERE id = $1", ev["id"])
            if again is not None and again["room_id"] == room["id"]:
                accepted.append({"id": eid, "seq": again["seq"], "duplicate": True})
                top = max(top, again["seq"])
            else:
                rejected.append({"id": eid, "reason": "no such room", "retry": False})
            continue
        accepted.append({"id": eid, "seq": row["seq"]})
        top = max(top, row["seq"])
        if ev["kind"] == "msg" and "canvas" in (ev["body"] or ""):          # a canvas block in a message becomes a version of the room's document
            from app.services import room_docs as _docs

            await _docs.capture(pool, room["id"], sub, ev["handle"] or "someone", eid or "", ev["body"])
    if top:  # what you send is read by you
        await pool.execute(
            "INSERT INTO room_reads (room_id, member_sub, last_read_seq) VALUES ($1, $2, $3) "
            "ON CONFLICT (room_id, member_sub) DO UPDATE SET last_read_seq = GREATEST(room_reads.last_read_seq, EXCLUDED.last_read_seq), "
            "updated_at = now()", room["id"], sub, top)
    return {"accepted": accepted, "rejected": rejected}


async def mark_read(pool: Any, sub: str, room_id: str, seq: int) -> dict[str, Any]:
    room = await _member_room(pool, sub, room_id)
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        raise RoomError("seq must be a whole number")
    seq = min(seq, room["next_seq"])
    row = await pool.fetchrow(
        "INSERT INTO room_reads (room_id, member_sub, last_read_seq) VALUES ($1, $2, $3) "
        "ON CONFLICT (room_id, member_sub) DO UPDATE SET last_read_seq = GREATEST(room_reads.last_read_seq, EXCLUDED.last_read_seq), "
        "updated_at = now() RETURNING last_read_seq", room["id"], sub, seq)
    return {"last_read_seq": row["last_read_seq"]}
