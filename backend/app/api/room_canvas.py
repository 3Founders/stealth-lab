"""The authenticated bridge from a Trial room to the kernel's execution room.

A Trial room is a Postgres room (membership, events, access) that points at a kernel run
(`rooms.way_run_id`). Everything the browser edits — a field, a revision, a human answer — is a call
on the kernel's own API, and this module is the only place that holds the kernel URL. The browser
never talks to the kernel directly: the kernel has no user authentication of its own, and putting it
on a public origin would hand every room to anyone who found it.

Two rules this file exists to enforce:

* **Membership first.** Every route checks `room_members` for the caller before it forwards
  anything. The kernel's own ACL is a second line, not the first.
* **A stale edit is a 409, not a lost edit.** The kernel refuses an edit made against a revision the
  run has left; that refusal is passed through with its current revision so the client can merge.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from collections import OrderedDict
from typing import Any, Optional
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from starlette.responses import StreamingResponse

from app.api.deps import require_authenticated_user
from app.api.http_range import ranged_response
from app.services.auth_context import AuthContext
from app.services.object_storage import get_store, sha256_hex, store_blob

router = APIRouter(prefix="/v1/rooms", tags=["trial-canvas"])
agent_router = APIRouter(prefix="/v1/rooms", tags=["coding-agent-handoff"])


def _kernel() -> str:
    return (os.environ.get("HTN_KERNEL_URL") or "http://127.0.0.1:8080").rstrip("/")


# One client for the process, not one per request. Opening a connection per canvas read meant a
# fresh TCP + TLS handshake for every keystroke the room polled, which is most of the room-open
# latency in .scratch/research/room_load/REPORT.md. The SSE route still builds its own streaming
# client: it must not share a 30s timeout with a request that is meant to stay open.
_KERNEL_CLIENT: Optional[httpx.AsyncClient] = None
_KERNEL_CLIENT_LOCK = asyncio.Lock()


def _client() -> httpx.AsyncClient:
    global _KERNEL_CLIENT
    if _KERNEL_CLIENT is None:
        _KERNEL_CLIENT = httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=5.0),
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=30.0),
        )
    return _KERNEL_CLIENT


async def aclose_kernel_client() -> None:
    """Close the pooled client on shutdown. Safe to call when it was never opened."""
    global _KERNEL_CLIENT
    client, _KERNEL_CLIENT = _KERNEL_CLIENT, None
    if client is not None:
        try:
            await client.aclose()
        except Exception:  # noqa: BLE001 -- shutdown must not fail on a socket already gone
            pass


#: (run_id, revision) -> (body, content_type). A room's document is immutable for a revision, so a
#: re-read at the same revision is the same bytes: re-fetching it is pure latency, especially for a
#: terminal room that will never change again. Bounded, and the revision is the key, so a write that
#: bumps it simply misses.
# The key starts with the ccept it was fetched for: /canvas is text/html and
# /canvas/document is application/json, and they share a run and a revision. Keying without it
# served whichever arrived first to both callers.
_CANVAS_CACHE: "OrderedDict[tuple[str, str, str], tuple[bytes, str]]" = OrderedDict()
_CANVAS_CACHE_MAX = 128


def _cache_get(key: tuple[str, str, str]) -> Optional[tuple[bytes, str]]:
    hit = _CANVAS_CACHE.get(key)
    if hit is not None:
        _CANVAS_CACHE.move_to_end(key)
    return hit


def _cache_put(key: tuple[str, str, str], body: bytes, content_type: str) -> None:
    _CANVAS_CACHE[key] = (body, content_type)
    _CANVAS_CACHE.move_to_end(key)
    while len(_CANVAS_CACHE) > _CANVAS_CACHE_MAX:
        _CANVAS_CACHE.popitem(last=False)


def _cache_evict(run_ids: list[str]) -> int:
    """Evict all cached canvas entries for shredded run_ids (both prefixed and bare UUIDs)."""
    targets = set()
    for rid in run_ids:
        if not rid:
            continue
        targets.add(str(rid))
        targets.add(str(rid).removeprefix("run-"))
        targets.add(f"run-{str(rid).removeprefix('run-')}")
    dead = [k for k in _CANVAS_CACHE if k[1] in targets]
    for k in dead:
        _CANVAS_CACHE.pop(k, None)
    return len(dead)


async def _revision(pool: Any, run_id: str) -> str:
    """The run's current revision, or '' when the row is not readable yet."""
    try:
        value = await pool.fetchval(
            "SELECT COALESCE(current_revision, 0)::text FROM way_runs WHERE id = $1::uuid", str(run_id))
    except Exception:  # noqa: BLE001 -- a missing column/row simply means "do not cache"
        return ""
    return str(value or "")


async def _cached_document(pool: Any, run_id: str, path: str, *, subject: str,
                           tenant: Optional[str], accept: str = "application/json") -> Response:
    revision = await _revision(pool, run_id)
    try:
        # The kernel records a human pause in `way_run_callbacks`; the product owns the queue. Bridging
        # it here means a room somebody opens shows its review job without a separate sweeper.
        from app.services import human_jobs

        await human_jobs.sync_run(pool, run_id)
    except Exception:  # noqa: BLE001 -- a queue that cannot sync must not fail the room read
        pass
    key = (accept, str(run_id), revision)
    if revision:
        hit = _cache_get(key)
        if hit is not None:
            body, content_type = hit
            return Response(content=body, status_code=200, media_type=content_type)
    response = await _kernel_call("GET", path, accept=accept, subject=subject, tenant=tenant)
    forwarded = _forward(response)
    if revision and forwarded.status_code == 200:
        _cache_put(key, forwarded.body, forwarded.media_type or "application/json")
    return forwarded


#: The one audience a kernel accepts in `X-HTN-Subject-Token`. A token minted for anything else is
#: refused there, so a leak cannot be replayed against another service that shares the key.
SUBJECT_TOKEN_AUDIENCE = "kell-kernel"

#: How long a subject token lives. A room call is made in the same second it is minted, so this only
#: needs to cover a retry; it is deliberately far shorter than an internal-token rotation.
SUBJECT_TOKEN_TTL_S = 60

#: Contract constants mirrored verbatim from `htn-kernel/crates/htn-server/src/identity.rs`.
SUBJECT_TOKEN_MAX_TTL_S = 600
SUBJECT_TOKEN_CLOCK_SKEW_S = 60


def require_signed_subject_tokens() -> bool:
    """True when unsigned subject-header fallback must fail closed (HTTP 503).

    Explicit `HTN_REQUIRE_SIGNED_SUBJECT_TOKENS` wins (`1`/`true`/`yes`/`on` vs `0`/`false`/`no`/`off`).
    When unset, defaults to fail-closed in production (`APP_ENV` / `KELL_ENV` in `prod`, `production`)
    and permissive in local/dev so existing dev/test setups keep working without extra env boilerplate.
    """
    raw = os.environ.get("HTN_REQUIRE_SIGNED_SUBJECT_TOKENS")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in ("1", "true", "yes", "on")
    env = (os.environ.get("APP_ENV") or os.environ.get("KELL_ENV") or "").strip().lower()
    return env in ("prod", "production")


def allow_plain_subject_headers() -> bool:
    """Whether legacy plain `X-HTN-Subject` / `X-HTN-Tenant` headers are still sent alongside signed tokens.

    Set `HTN_ALLOW_PLAIN_SUBJECT_HEADERS=0` once all kernel replicas enforce `X-HTN-Subject-Token`.
    """
    raw = os.environ.get("HTN_ALLOW_PLAIN_SUBJECT_HEADERS")
    if raw is None or raw.strip() == "":
        return True
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_values(name: str) -> list[str]:
    """A comma-separated secret setting, current first. Two keys make rotation a deploy, not a flag day."""
    return [part.strip() for part in (os.environ.get(name) or "").split(",") if part.strip()]


def signing_keys() -> list[str]:
    """Every accepted subject-signing key: `current` first, then `previous` during a rotation."""
    return _env_values("HTN_SUBJECT_SIGNING_KEY")


def _signing_key() -> Optional[str]:
    """The key the kernel verifies subject tokens with; new tokens are signed with the CURRENT one."""
    keys = signing_keys()
    return keys[0] if keys else None


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def subject_token(subject: str, tenant: Optional[str] = None, *, key: Optional[str] = None,
                  now: Optional[int] = None, ttl_s: int = SUBJECT_TOKEN_TTL_S) -> Optional[str]:
    """The signature over the claim: `X-HTN-Subject` says who, and this says the gateway said it.

    `X-HTN-Internal-Token` proves the caller holds the deployment's secret. That is one static string
    with no expiry and no audience, shared by every service in the deployment, so whoever reads it can
    act as the gateway for anybody, forever. A signed token narrows that: it names one subject and one
    tenant, it is addressed to `kell-kernel` alone, it lives sixty seconds, and it cannot be minted
    without the key. The kernel reads the subject out of these verified claims rather than out of a
    header a client could have written.

    `None` when no key is configured: the caller then sends the older headers, and the kernel's own
    posture (token + header) applies. That is what makes the upgrade deployable in two steps - the
    gateway starts signing first, and the kernel starts requiring it second.
    """
    signing = key if key is not None else _signing_key()
    if not signing or not subject:
        return None
    issued = int(time.time()) if now is None else int(now)
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64(json.dumps({
        "sub": subject,
        "tenant": tenant,
        "aud": SUBJECT_TOKEN_AUDIENCE,
        "iat": issued,
        "exp": issued + int(ttl_s),
        "jti": secrets.token_urlsafe(12),
    }, separators=(",", ":")).encode())
    signing_input = f"{header}.{payload}"
    signature = _b64(hmac.new(signing.encode(), signing_input.encode(), hashlib.sha256).digest())
    return f"{signing_input}.{signature}"


def _b64_decode(segment: str) -> bytes:
    pad = "=" * ((4 - len(segment) % 4) % 4)
    return base64.urlsafe_b64decode(segment + pad)


def verify_subject_token(
    token: str,
    *,
    keys: Optional[list[str]] = None,
    now: Optional[int] = None,
) -> dict[str, Any]:
    """Verify a subject token against the exact `htn-server/src/identity.rs` contract.

    Checks `alg == "HS256"`, `typ == "JWT"`, constant-time HMAC signature across `keys` (supporting
    current/previous rotation), `aud == "kell-kernel"`, `iat`/`exp` clock-skew and max-TTL bounds,
    non-empty `sub`, and non-empty `jti`. Raises `ValueError` on any violation.
    """
    accepted_keys = list(keys) if keys is not None else signing_keys()
    if not accepted_keys:
        raise ValueError("no subject signing keys configured")
    parts = (token or "").strip().split(".")
    if len(parts) != 3:
        raise ValueError("the subject token is not a JWT")
    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64_decode(header_b64).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ValueError("the subject token header is not JSON") from exc
    if header.get("alg") != "HS256":
        raise ValueError("the subject token is not HS256")
    if header.get("typ") not in (None, "JWT"):
        raise ValueError("the subject token is not a JWT")

    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    try:
        presented = _b64_decode(sig_b64)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("the subject token signature is not base64url") from exc

    matched = False
    for k in accepted_keys:
        expected = hmac.new(k.encode(), signing_input, hashlib.sha256).digest()
        if hmac.compare_digest(expected, presented):
            matched = True
            break
    if not matched:
        raise ValueError("the subject token signature does not match")

    try:
        claims = json.loads(_b64_decode(payload_b64).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ValueError("the subject token payload is not JSON") from exc

    aud = claims.get("aud")
    aud_ok = (aud == SUBJECT_TOKEN_AUDIENCE) or (isinstance(aud, list) and SUBJECT_TOKEN_AUDIENCE in aud)
    if not aud_ok:
        raise ValueError(f"the subject token is not for {SUBJECT_TOKEN_AUDIENCE}")

    now_s = int(time.time()) if now is None else int(now)
    exp = claims.get("exp")
    iat = claims.get("iat")
    if not isinstance(exp, int) or isinstance(exp, bool):
        raise ValueError("the subject token has no expiry")
    if not isinstance(iat, int) or isinstance(iat, bool):
        raise ValueError("the subject token has no issue time")
    if now_s > exp + SUBJECT_TOKEN_CLOCK_SKEW_S:
        raise ValueError("the subject token has expired")
    if iat > now_s + SUBJECT_TOKEN_CLOCK_SKEW_S:
        raise ValueError("the subject token is issued in the future")
    if exp - iat > SUBJECT_TOKEN_MAX_TTL_S:
        raise ValueError("the subject token lives longer than a gateway token may")

    sub = str(claims.get("sub") or "").strip()
    if not sub:
        raise ValueError("the subject token names no subject")
    jti = str(claims.get("jti") or "").strip()
    if not jti:
        raise ValueError("the subject token has no jti")
    return claims


def assert_subject_token_self_test() -> None:
    """Startup self-test (C3): mint and verify a probe token against the kernel contract.

    Fails loudly if signing is required (`require_signed_subject_tokens()`) and no key is set, or if
    the minted token ever drifts from `alg=HS256`, `aud=kell-kernel`, `jti`, or `exp - iat == 60`.
    """
    keys = signing_keys()
    if not keys:
        if require_signed_subject_tokens():
            raise RuntimeError(
                "HTN_SUBJECT_SIGNING_KEY is unset while signed subject tokens are required"
            )
        return
    now_s = int(time.time())
    tok = subject_token("selftest:gateway", "selftest-tenant", now=now_s)
    if not tok:
        raise RuntimeError("subject_token() returned None despite configured signing keys")
    claims = verify_subject_token(tok, keys=keys, now=now_s)
    if claims.get("aud") != SUBJECT_TOKEN_AUDIENCE or claims.get("exp") - claims.get("iat") != SUBJECT_TOKEN_TTL_S:
        raise RuntimeError("subject_token() self-test violated kernel audience/TTL contract")


def build_kernel_identity_headers(subject: Optional[str], tenant: Optional[str]) -> dict[str, str]:
    """Build gateway -> kernel identity headers with fail-closed signing when required (C2)."""
    headers: dict[str, str] = {}
    token = _internal_token()
    if token:
        headers["X-HTN-Internal-Token"] = token
    if not subject:
        if tenant:
            headers["X-HTN-Tenant"] = tenant
        return headers

    signed = subject_token(subject, tenant)
    if signed:
        headers["X-HTN-Subject-Token"] = signed
        if allow_plain_subject_headers():
            headers["X-HTN-Subject"] = subject
            if tenant:
                headers["X-HTN-Tenant"] = tenant
        return headers

    if require_signed_subject_tokens():
        raise HTTPException(
            status_code=503,
            detail="subject-token signing is required (HTN_SUBJECT_SIGNING_KEY is not configured)",
        )
    headers["X-HTN-Subject"] = subject
    if tenant:
        headers["X-HTN-Tenant"] = tenant
    return headers


def _internal_token() -> Optional[str]:
    """The shared secret the kernel requires before it believes a caller's subject.

    Both sides read `HTN_INTERNAL_TOKEN`. It accepts `current,previous` so a rotation can deploy a new
    secret before the old one is retired (S09 3B/3C); the CURRENT (first) value is what we send.
    """
    tokens = _env_values("HTN_INTERNAL_TOKEN")
    return tokens[0] if tokens else None


def _trace_headers() -> dict[str, str]:
    """`traceparent` + `X-Request-ID` for a gateway -> kernel hop (S09 3C).

    The gateway already exports OTLP spans; without these headers the kernel's work is a separate
    trace. A request id is always sent so one call can be found in both services' logs.
    """
    import uuid

    headers = {"X-Request-ID": uuid.uuid4().hex}
    try:
        from opentelemetry import trace

        ctx = trace.get_current_span().get_span_context()
        if ctx is not None and ctx.is_valid:
            flags = "01" if ctx.trace_flags.sampled else "00"
            headers["traceparent"] = f"00-{ctx.trace_id:032x}-{ctx.span_id:016x}-{flags}"
    except Exception:  # noqa: BLE001 -- tracing is observability, never a reason to fail a room call
        pass
    return headers


async def _room_for_caller(pool: Any, room_id: str, subject: str) -> dict[str, Any]:
    row = await pool.fetchrow(
        "SELECT r.id, r.room_type, r.way_run_id, r.owner_sub, r.source_github_url, "
        "       r.source_commit_sha, r.source_spdx "
        "  FROM rooms r "
        "  JOIN room_members m ON m.room_id = r.id "
        " WHERE r.id = $1::uuid AND m.member_sub = $2 AND m.removed_at IS NULL AND r.deleted_at IS NULL",
        room_id,
        subject,
    )
    if row is None:
        # The same answer for "no such room" and "not yours": a room id must not be an oracle.
        raise HTTPException(status_code=404, detail="no such room")
    return dict(row)


def _run_id(room: dict[str, Any]) -> str:
    run_id = room.get("way_run_id")
    if not run_id:
        raise HTTPException(
            status_code=409,
            detail="this room has no execution yet; start one with POST /v1/trials/{id}/run",
        )
    return str(run_id)


async def _kernel_call(
    method: str,
    path: str,
    *,
    json_body: Optional[dict] = None,
    accept: str = "application/json",
    subject: Optional[str] = None,
    tenant: Optional[str] = None,
) -> httpx.Response:
    """Call the kernel as the authenticated caller, never as an anonymous one.

    Three headers, and each one closes a hole:

    * `X-HTN-Subject` — who is asking. Without it the kernel treats the request as the owner, so
      every room was editable by anyone who reached this bridge.
    * `X-HTN-Tenant` — which tenant. The kernel refuses a room whose `tenant_key` differs.
    * `X-HTN-Internal-Token` — proof that the subject came from the gateway rather than from a
      client that guessed the kernel's port. When the kernel has a token configured it refuses a
      request that does not present it, so this is not decoration.
    """
    headers = {"Accept": accept, **_trace_headers(), **build_kernel_identity_headers(subject, tenant)}
    try:
        # The pooled client, not a fresh connection per request (see `_client`).
        return await _client().request(
            method, f"{_kernel()}{path}", json=json_body, headers=headers
        )
    except httpx.HTTPError as error:
        raise HTTPException(
            status_code=502, detail=f"the execution kernel is unreachable: {error}"
        ) from error


def _forward(response: httpx.Response) -> Response:
    """Pass the kernel's answer through, including a 409 and the revision it carries."""
    if response.status_code >= 500:
        raise HTTPException(status_code=502, detail=response.text[:400] or "the kernel failed")
    content_type = response.headers.get("content-type", "application/json")
    return Response(content=response.content, status_code=response.status_code, media_type=content_type)


@router.get("/{room_id}/open")
async def room_open(
    room_id: str,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Everything the room page needs to draw its first frame, in one call.

    The page used to make four: the room, the Way card, the run and the canvas. This does the
    independent reads at the same time and returns them together; the kernel snapshot is best-effort,
    so a room whose run has not started still opens.
    """
    import asyncio

    pool = request.app.state.pool
    room = await _room_for_caller(pool, room_id, principal.subject)
    run_id = room.get("way_run_id")

    async def _way_card() -> Optional[dict[str, Any]]:
        try:
            from app.submissions import api as subs_api

            submission = room.get("way_submission_id")
            if not submission:
                return None
            return await subs_api.get_public(pool, principal.subject, str(submission))
        except Exception:  # noqa: BLE001 -- a missing card must not block the room
            return None

    async def _snapshot() -> Optional[dict[str, Any]]:
        if not run_id:
            return None
        try:
            response = await _kernel_call(
                "GET", f"/api/rooms/{quote(str(run_id))}", subject=principal.subject,
                tenant=principal.tenant_id or principal.subject)
        except Exception:  # noqa: BLE001
            return None
        if response.status_code != 200:
            return None
        try:
            return response.json()
        except Exception:  # noqa: BLE001
            return None

    async def _file_authors() -> dict[str, Any]:
        if not run_id:
            return {}
        try:
            from app.services import recommendations as recs

            return await recs.file_authors_for_room(pool, room_key=str(run_id))
        except Exception:  # noqa: BLE001 -- attribution is a nicety, never a reason not to open
            return {}

    card, snapshot, authors = await asyncio.gather(_way_card(), _snapshot(), _file_authors())
    return {
        "room": {k: v for k, v in room.items() if k != "way_run_id"} | {"room_id": str(room.get("id"))},
        "way": card,
        "way_run_id": str(run_id) if run_id else None,
        "canvas": snapshot,
        # {sha256: {sub, name, display_name}} so RunFilePanel draws a creator chip per file.
        "file_authors": authors,
    }


async def _fetch_descendant_children(pool: Any, root_run_key: str, max_depth: int = 6) -> list[dict[str, Any]]:
    """Slice 37.11: Single `WITH RECURSIVE` query over `way_runs.parent_room_key` (replaces N+1 BFS)."""
    bare_root = root_run_key[4:] if root_run_key.startswith("run-") else root_run_key
    try:
        rows = await pool.fetch(
            """
            WITH RECURSIVE tree AS (
                SELECT id::text AS run_id,
                       'run-' || id::text AS room_key,
                       status,
                       parent_room_key,
                       parent_coord AS coord,
                       started_at,
                       updated_at,
                       last_error,
                       1 AS depth,
                       ARRAY[COALESCE('Step ' || NULLIF(parent_coord, ''), 'Nested Way')]::text[] AS lineage,
                       ARRAY[id::text]::text[] AS seen
                  FROM way_runs
                 WHERE parent_room_key IN ($1, $2)
                UNION ALL
                SELECT c.id::text AS run_id,
                       'run-' || c.id::text AS room_key,
                       c.status,
                       c.parent_room_key,
                       c.parent_coord AS coord,
                       c.started_at,
                       c.updated_at,
                       c.last_error,
                       t.depth + 1 AS depth,
                       t.lineage || COALESCE('Step ' || NULLIF(c.parent_coord, ''), 'Nested Way'),
                       t.seen || c.id::text
                  FROM way_runs c
                  JOIN tree t
                    ON c.parent_room_key IN (t.room_key, t.run_id)
                 WHERE t.depth < $3
                   AND NOT (c.id::text = ANY(t.seen))
            )
            SELECT run_id, room_key, status, parent_room_key, coord, started_at, updated_at, last_error, depth, lineage
              FROM tree
             ORDER BY depth ASC, started_at ASC
            """,
            root_run_key,
            bare_root,
            int(max_depth),
        )
        return [dict(r) for r in rows]
    except Exception:  # noqa: BLE001 -- older schema without parent_coord or test fake
        return []


async def _is_descendant_run(pool: Any, root_run_key: str, target_run_id: str, max_depth: int = 8) -> bool:
    """Verify `target_run_id` belongs to `root_run_key`'s descendant tree (prevents cross-room callback spoofing)."""
    root_bare = root_run_key[4:] if root_run_key.startswith("run-") else root_run_key
    cur = target_run_id[4:] if target_run_id.startswith("run-") else target_run_id
    if cur == root_bare:
        return True
    seen: set[str] = {cur}
    for _ in range(max_depth):
        try:
            row = await pool.fetchrow(
                "SELECT parent_room_key FROM way_runs WHERE id = $1::uuid",
                cur,
            )
        except Exception:  # noqa: BLE001
            return False
        if not row or not row.get("parent_room_key"):
            return False
        pkey = str(row["parent_room_key"])
        pbare = pkey[4:] if pkey.startswith("run-") else pkey
        if pbare == root_bare or pkey == root_run_key:
            return True
        if pbare in seen:
            return False
        seen.add(pbare)
        cur = pbare
    return False


async def fetch_room_children_snapshot(pool: Any, room_id: str, subject: str) -> dict[str, Any]:
    """Return `{children, refutations}` for a room, with every nested descendant enriched with live kernel steps."""
    room = await _room_for_caller(pool, room_id, subject)
    run_key = str(room.get("way_run_id") or room.get("id"))
    bare = run_key[4:] if run_key.startswith("run-") else run_key
    children = await _fetch_descendant_children(pool, run_key)
    try:
        refutations = await pool.fetch(
            """SELECT id, run_id, coord, code, outcome, violated, read_set, values, minimal,
                      module_digest, detail, at
                 FROM step_refutations
                WHERE run_id IN ($1, $2) OR room_id::text = $2
                ORDER BY at DESC LIMIT 200""", run_key, bare)
    except Exception:  # noqa: BLE001
        refutations = []
    enriched_children: list[dict[str, Any]] = []
    if children:
        async def _enrich_child(item: dict[str, Any]) -> dict[str, Any]:
            rkey = str(item.get("room_key") or item.get("run_id") or "")
            if rkey:
                try:
                    resp = await _kernel_call("GET", f"/api/rooms/{rkey}", subject=subject)
                    if resp.status_code == 200:
                        snap = resp.json()
                        if snap.get("title"):
                            item["title"] = str(snap["title"])
                        suspended_map: dict[str, str] = {}
                        for sup in snap.get("suspended") or []:
                            if isinstance(sup, dict) and sup.get("coord") and sup.get("callback_id"):
                                suspended_map[str(sup["coord"])] = str(sup["callback_id"])
                        if isinstance(snap.get("pause"), dict):
                            item["pause"] = snap["pause"]
                        raw_steps = snap.get("steps") or []
                        if isinstance(raw_steps, list):
                            enriched_steps = []
                            for s in raw_steps:
                                if not isinstance(s, dict):
                                    continue
                                sc = str(s.get("coord") or "")
                                cb = s.get("callback_id") or suspended_map.get(sc)
                                cb_is_human = bool(cb and not str(cb).startswith(("tool:", "cred:")))
                                is_human = bool(s.get("is_human") or s.get("kind") == "human" or cb_is_human)
                                enriched_steps.append({
                                    "coord": sc,
                                    "label": str(s.get("label") or f"Step {sc}").strip(),
                                    "status": str(s.get("status") or "PENDING").lower(),
                                    "kind": str(s.get("kind") or ("human" if is_human else "step")),
                                    "is_human": is_human,
                                    "description": s.get("description"),
                                    "assignee": s.get("assignee"),
                                    "callback_id": cb,
                                    "error": (s.get("detail") or {}).get("message") if isinstance(s.get("detail"), dict) else None,
                                })
                            item["steps"] = enriched_steps
                except Exception:  # noqa: BLE001 -- never break parent room if child snapshot is unavailable
                    pass
            return item

        enriched_children = list(await asyncio.gather(*(_enrich_child(r) for r in children)))
    return {"children": enriched_children,
            "refutations": [dict(r) for r in refutations]}


@router.get("/{room_id}/children")
async def room_children(
    room_id: str,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """The child rooms this room's steps spawned (S07), and the refutations they produced."""
    return await fetch_room_children_snapshot(request.app.state.pool, room_id, principal.subject)


@router.get("/{room_id}/trace")
async def room_trace(
    room_id: str,
    request: Request,
    include_children: bool = True,
    idle_gap_ms: int | None = None,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Slice 27: Observability trace waterfall + O(N) cost/token/critical-path rollup."""
    room = await _room_for_caller(request.app.state.pool, room_id, principal.subject)
    run_id = _run_id(room)
    qs = f"?include_children={'true' if include_children else 'false'}"
    if idle_gap_ms is not None and idle_gap_ms >= 0:
        qs += f"&idle_gap_ms={int(idle_gap_ms)}"
    resp = await _kernel_call(
        "GET",
        f"/api/rooms/{quote(run_id)}/trace{qs}",
        subject=principal.subject,
        tenant=principal.tenant_id or principal.subject,
    )
    return _forward(resp)


@router.post("/{room_id}/steps/{coord}/replay")
async def replay_room_step(
    room_id: str,
    coord: str,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Slice 31 #7: Step-Level Replay DevTools — invalidate `coord` and downstream dependents and re-run."""
    room = await _room_for_caller(request.app.state.pool, room_id, principal.subject)
    run_id = _run_id(room)
    try:
        body = await request.json()
    except Exception:
        body = {}
    resp = await _kernel_call(
        "POST",
        f"/api/rooms/{quote(run_id)}/steps/{quote(coord)}/replay",
        subject=principal.subject,
        tenant=principal.tenant_id or principal.subject,
        json_body=body if isinstance(body, dict) else {},
    )
    return _forward(resp)


@router.get("/{room_id}/canvas")
async def canvas(
    room_id: str,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """The kernel's `workspace.html` for this room's run, as the raw document.

    Served from the revision cache when the room has not moved: the document is immutable for a
    revision, and a terminal room never moves again (S06 room-open latency).
    """
    room = await _room_for_caller(request.app.state.pool, room_id, principal.subject)
    run_id = _run_id(room)
    return await _cached_document(
        request.app.state.pool, run_id, f"/rooms/{quote(run_id)}",
        accept="text/html", subject=principal.subject,
        tenant=principal.tenant_id or principal.subject)


@router.get("/{room_id}/canvas/document")
async def canvas_document(
    room_id: str,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """`snapshot_json()` — the blackboard as data, for the React editor. Revision-cached."""
    room = await _room_for_caller(request.app.state.pool, room_id, principal.subject)
    run_id = _run_id(room)
    return await _cached_document(
        request.app.state.pool, run_id, f"/api/rooms/{quote(run_id)}",
        subject=principal.subject, tenant=principal.tenant_id or principal.subject)


@router.get("/{room_id}/events")
async def room_events(room_id: str, request: Request, principal: AuthContext = Depends(require_authenticated_user)):
    """The room's live execution events, streamed and resumable by `Last-Event-ID` (S02 §3.3).

    `_kernel_call` cannot serve this: its 30 s read timeout kills a stream mid-run, and `_forward` reads the whole body
    before responding, which is the one thing a stream must not do. So this holds its own client.

    Membership is checked HERE, first, exactly as every other route in this file does — the stream is the easiest place
    to forget it, and the kernel's ACL is a second line, not the first. The response is then relayed byte for byte:
    `id:` (the resume token), `event:` (the kind) and `data:` are the kernel's, and rewriting them in the gateway is
    how the two sides drift.
    """
    room = await _room_for_caller(request.app.state.pool, room_id, principal.subject)
    run_id = _run_id(room)
    tenant = principal.tenant_id or principal.subject
    headers = {
        "Accept": "text/event-stream",
        **_trace_headers(),
        **build_kernel_identity_headers(principal.subject, tenant),
    }
    if request.headers.get("last-event-id"):
        headers["Last-Event-ID"] = request.headers["last-event-id"]

    # No read timeout: a stream is idle between events by design. Connect and pool timeouts stay short so a dead kernel
    # is a fast, honest error rather than a spinner.
    timeout = httpx.Timeout(connect=5.0, read=None, write=10.0, pool=5.0)
    client = httpx.AsyncClient(timeout=timeout)
    try:
        upstream = await client.send(
            client.build_request("GET", f"{_kernel()}/rooms/{quote(run_id)}/events", headers=headers),
            stream=True)
    except httpx.HTTPError as error:
        await client.aclose()
        raise HTTPException(status_code=502, detail=f"the execution kernel is unreachable: {error}") from error
    if upstream.status_code >= 400:
        detail = (await upstream.aread()).decode("utf-8", "replace")[:400]
        await upstream.aclose()
        await client.aclose()
        raise HTTPException(status_code=502, detail=detail or f"the kernel refused the stream ({upstream.status_code})")

    async def relay():
        try:
            async for chunk in upstream.aiter_bytes():
                if await request.is_disconnected():
                    break
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    # `no-transform` and `X-Accel-Buffering: no` are load-bearing: without them a proxy buffers the stream and the
    # browser sees nothing until the run ends, which looks exactly like a broken feature.
    return StreamingResponse(relay(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache, no-transform",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    })


class FieldEdit(BaseModel):
    key: str = Field(min_length=1, max_length=200)
    value: Any = None
    base_revision: Optional[int] = Field(default=None, ge=0)
    editor: Optional[str] = Field(default=None, max_length=80)
    #: `None` pins (an ordinary edit), `False` unpins without changing the value, `True` pins an unchanged value.
    pinned: Optional[bool] = None


class FieldEdits(BaseModel):
    #: One edit, or several applied in order against the same base revision.
    edits: list[FieldEdit] = Field(min_length=1, max_length=20)
    base_revision: Optional[int] = Field(default=None, ge=0)
    #: The client's own id for this request, minted when the button was pressed (a uuid). A retry — the phone
    #: switched networks, the 30 s proxy gave up on a request that then applied — carries the SAME key and is
    #: answered with what the first attempt already did, instead of being applied a second time (S02 §3.9.4).
    edit_key: Optional[str] = Field(default=None, min_length=8, max_length=64)


#: `edit_key -> the answer already given`. In process, and deliberately not a table: the kernel is the one writer,
#: the window a duplicate can arrive in is the length of one HTTP timeout, and a row per keystroke is not a thing
#: this database should hold. A restart loses the map, which degrades to today's behaviour (a stale base is a 409),
#: never to a double-apply — because the kernel's revision check is still the backstop.
_EDITS_SEEN: "OrderedDict[str, tuple[int, bytes, dict[str, str]]]" = OrderedDict()
_EDITS_SEEN_MAX = 256


def _remember_edit(key: Optional[str], result: tuple[int, bytes, dict[str, str]]) -> None:
    if not key:
        return
    _EDITS_SEEN[key] = result
    while len(_EDITS_SEEN) > _EDITS_SEEN_MAX:
        _EDITS_SEEN.popitem(last=False)


@router.patch("/{room_id}/canvas/fields")
async def canvas_fields(
    room_id: str,
    body: FieldEdits,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Apply edits against a base revision. A stale base is the kernel's 409, passed through.

    `edit_key` makes the request replayable: the same key twice returns the first answer and applies nothing a second
    time. It is scoped to the caller and the room, so one person's key can never replay another's edit.
    """
    room = await _room_for_caller(request.app.state.pool, room_id, principal.subject)
    run_id = _run_id(room)
    if room.get("owner_sub") != principal.subject:
        raise HTTPException(status_code=403, detail="only the room's owner may edit the blackboard")

    # The same key only ever replays for the room and person that sent it first.
    scoped = f"{principal.subject}:{room['id']}:{body.edit_key}" if body.edit_key else None
    earlier = _EDITS_SEEN.get(scoped) if scoped else None
    if earlier is not None:
        status, content, headers = earlier
        return Response(content=content, status_code=status, media_type="application/json", headers=headers)

    last: Optional[httpx.Response] = None
    for edit in body.edits:
        payload: dict[str, Any] = {
            "key": edit.key,
            "value": edit.value,
            "base_revision": edit.base_revision if edit.base_revision is not None else body.base_revision,
            "editor": edit.editor or f"human:{principal.subject[:24]}",
        }
        # Absent means "pin", which is what every edit did before this: only a caller that says otherwise changes it.
        if edit.pinned is not None:
            payload["pinned"] = edit.pinned
        last = await _kernel_call(
            "PATCH",
            f"/api/rooms/{quote(run_id)}/fields",
            json_body=payload,
            subject=principal.subject,
            tenant=principal.tenant_id or principal.subject,
        )
        if last.status_code >= 400:
            _remember_edit(scoped, (last.status_code, last.content, dict(last.headers)))
            return _forward(last)
    assert last is not None
    _remember_edit(scoped, (last.status_code, last.content, dict(last.headers)))
    return _forward(last)


class HumanAnswer(BaseModel):
    callback_id: str = Field(min_length=8, max_length=200)
    payload: Any = None
    child_run_id: Optional[str] = Field(default=None, max_length=120)


@router.post("/{room_id}/canvas/steps/{coord}/human-callback")
async def canvas_callback(
    room_id: str,
    coord: str,
    body: HumanAnswer,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    room = await _room_for_caller(request.app.state.pool, room_id, principal.subject)
    root_run_id = _run_id(room)
    target_run_id = root_run_id
    if body.child_run_id:
        candidate = body.child_run_id.strip()
        ok_desc = await _is_descendant_run(request.app.state.pool, root_run_id, candidate)
        if not ok_desc:
            raise HTTPException(status_code=403, detail="Target child run does not belong to this room.")
        target_run_id = candidate if candidate.startswith("run-") else f"run-{candidate}"
    response = await _kernel_call(
        "POST",
        f"/api/rooms/{quote(target_run_id)}/steps/{quote(coord)}/human-callback",
        json_body={"callback_id": body.callback_id, "payload": body.payload},
        subject=principal.subject,
        tenant=principal.tenant_id or principal.subject,
    )
    return _forward(response)


@router.post("/{room_id}/blobs")
async def put_blob(
    room_id: str,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
    name: str = "upload.bin",
):
    """Upload a file into the room's blob space.

    The bytes go to object storage and are indexed in `raw_objects` by their SHA-256; a `room_blobs`
    row records that **this room** may read them. The two are separate on purpose: content
    addressing means two rooms uploading the same PDF share one object, so the digest is an address,
    not a permission. Writing only `generated_files` here (which is what this route used to do)
    meant the matching `GET` could never find the bytes.
    """
    room = await _room_for_caller(request.app.state.pool, room_id, principal.subject)
    store = get_store()
    if store is None:
        raise HTTPException(status_code=503, detail="object storage is not configured")
    data = await request.body()
    if not data:
        raise HTTPException(status_code=400, detail="an empty file is not a file")
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="the file is over 25 MB")

    content_type = request.headers.get("content-type") or "application/octet-stream"
    pool = request.app.state.pool
    stored = await store_blob(pool, store, data, content_type=content_type)
    if stored["sha256"] != sha256_hex(data):
        raise HTTPException(status_code=500, detail="the store returned a digest that does not match")
    await _authorise_blob(
        pool,
        room_key=str(room["id"]),
        sha256=stored["sha256"],
        display_name=name,
        content_type=content_type,
        size_bytes=len(data),
        created_by=principal.subject,
    )
    return {
        "bb_uri": f"bb:sha256/{stored['sha256']}",
        "sha256": stored["sha256"],
        "size": len(data),
        "content_type": content_type,
        "url": f"/v1/rooms/{room_id}/blobs/{stored['sha256']}",
    }


async def _authorise_blob(
    pool: Any,
    *,
    room_key: str,
    sha256: str,
    display_name: str,
    content_type: str,
    size_bytes: int,
    created_by: str,
) -> None:
    """Record that one room may read one object. Idempotent: the same upload twice is one row."""
    await pool.execute(
        "INSERT INTO room_blobs (room_key, sha256, display_name, content_type, size_bytes, created_by) "
        "VALUES ($1, $2, $3, $4, $5, $6) "
        "ON CONFLICT (room_key, sha256) DO UPDATE SET display_name = excluded.display_name",
        room_key,
        sha256,
        display_name[:200],
        content_type[:200],
        int(size_bytes),
        created_by[:200],
    )


@router.get("/{room_id}/blobs/{sha}")
async def get_blob(
    room_id: str,
    sha: str,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    room = await _room_for_caller(request.app.state.pool, room_id, principal.subject)
    store = get_store()
    pool = request.app.state.pool
    row = None
    if store is not None:
        # Two checks, one query: `room_blobs` is the permission and `raw_objects` is the address.
        row = await pool.fetchrow(
            "SELECT o.locator, b.display_name, b.content_type "
            "  FROM room_blobs b JOIN raw_objects o ON o.sha256 = b.sha256 "
            " WHERE b.room_key = $1 AND b.sha256 = $2",
            str(room["id"]), sha.lower())
    if row is not None and store is not None:
        data = await store.get(row["locator"])
        if sha256_hex(data) != sha.lower():
            raise HTTPException(status_code=500, detail="the stored bytes do not match their digest")
        media_type = row["content_type"] or "application/octet-stream"
    else:
        # Fallback: kernel-sealed `$bb_claim` / `workspace_tree` blob for this room's run.
        run_id = _run_id(room)
        resp = await _kernel_call(
            "GET",
            f"/api/rooms/{quote(run_id)}/blobs/{quote(sha.lower())}",
            subject=principal.subject,
            tenant=getattr(principal, "tenant_id", None) or principal.subject,
        )
        if resp.status_code != 200:
            raise HTTPException(status_code=404, detail="no such blob")
        data = resp.content
        media_type = resp.headers.get("content-type") or "application/octet-stream"
    # A blob is read as itself, so a browser may seek it (a video's Range request). Permission was checked above.
    return ranged_response(data, header=request.headers.get("range"), media_type=media_type, headers={
        "Cache-Control": "private, no-store",
        "Content-Disposition": f"inline; filename=\"{sha[:16]}\"",
        "X-Content-Type-Options": "nosniff",
    })


class RetentionRequest(BaseModel):
    retention_policy: str = Field(..., pattern="^(standard|zero_retention|ephemeral_24h)$")


@router.post("/{room_id}/retention")
async def set_room_retention(
    room_id: str,
    body: RetentionRequest,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Update retention policy (`standard`, `zero_retention`, `ephemeral_24h`) on a room's run."""
    pool = request.app.state.pool
    room = await _room_for_caller(pool, room_id, principal.subject)
    run_id = _run_id(room)
    resp = await _kernel_call(
        "POST",
        f"/api/rooms/{quote(run_id)}/retention",
        json_body={"retention_policy": body.retention_policy},
        subject=principal.subject,
        tenant=principal.tenant_id or principal.subject,
    )
    return _forward(resp)


@router.post("/{room_id}/shred")
async def shred_room(
    room_id: str,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Cryptographically shred a room's run, all descendant child runs, blobs, and caches (Slice 25).

    1. Calls kernel `POST /api/rooms/{run_id}/shred` to destroy per-run `wrapped_dek` and purge DB state.
    2. Unlinks `room_blobs` for the room + descendants, and ref-count GCs unreferenced `raw_objects`
       from object storage (S3/R2/disk) so no other room's deduplicated blob is ever harmed.
    3. Evicts in-memory `_CANVAS_CACHE` entries for the shredded runs.
    """
    pool = request.app.state.pool
    room = await _room_for_caller(pool, room_id, principal.subject)
    run_id = _run_id(room)

    # 1. Kernel crypto-shred (root + all descendant child runs).
    resp = await _kernel_call(
        "POST",
        f"/api/rooms/{quote(run_id)}/shred",
        subject=principal.subject,
        tenant=principal.tenant_id or principal.subject,
    )
    if resp.status_code >= 400:
        return _forward(resp)
    try:
        kernel_data = resp.json()
    except Exception:  # noqa: BLE001
        kernel_data = {"run_ids": [run_id], "room_keys": [str(room["id"])]}

    shredded_run_ids = [str(r) for r in (kernel_data.get("run_ids") or [run_id])]
    # Slice 37.10: bump current_revision on shredded runs so revision-keyed _CANVAS_CACHE
    # immediately invalidates across ALL 4 kell-mcp workers, not just the local process.
    try:
        bare_uuids = [r.removeprefix("run-") for r in shredded_run_ids]
        await pool.execute(
            "UPDATE way_runs SET current_revision = COALESCE(current_revision, 0) + 1 "
            "WHERE id::text = ANY($1::text[])",
            bare_uuids,
        )
    except Exception:  # noqa: BLE001
        pass
    shredded_room_keys = list({
        str(room["id"]),
        str(room_id),
        *[str(rk) for rk in (kernel_data.get("room_keys") or []) if rk],
        *[r.removeprefix("run-") for r in shredded_run_ids],
    })

    # 2. Unlink room_blobs and ref-count GC unreferenced raw_objects.
    blobs_unlinked = 0
    objects_deleted = 0
    try:
        unlinked_rows = await pool.fetch(
            "DELETE FROM room_blobs WHERE room_key = ANY($1::text[]) RETURNING sha256",
            shredded_room_keys,
        )
        candidate_shas = sorted({str(r["sha256"]) for r in unlinked_rows if r.get("sha256")})
        blobs_unlinked = len(unlinked_rows)
        store = get_store()
        for sha in candidate_shas:
            still_used = await pool.fetchval(
                "SELECT 1 FROM room_blobs WHERE sha256 = $1 LIMIT 1",
                sha,
            )
            if still_used is not None:
                continue
            obj = await pool.fetchrow(
                "DELETE FROM raw_objects WHERE sha256 = $1 RETURNING locator",
                sha,
            )
            if obj and store is not None and obj.get("locator"):
                if await store.delete(str(obj["locator"])):
                    objects_deleted += 1
    except Exception:  # noqa: BLE001 -- best-effort blob GC must not undo kernel crypto-shred
        pass

    # 3. Evict in-memory plaintext canvas cache.
    cache_evicted = _cache_evict(shredded_run_ids)

    return {
        "shredded": True,
        "room_id": str(room["id"]),
        "run_ids": shredded_run_ids,
        "shredded_at_ms": kernel_data.get("shredded_at_ms"),
        "blobs_unlinked": blobs_unlinked,
        "objects_deleted": objects_deleted,
        "cache_evicted": cache_evicted,
    }


# ---------------------------------------------------------------------------
# Slice 26 — Coding-Agent-in-the-Loop (CAitL) Project Q&A Handoff Routes
# ---------------------------------------------------------------------------


class AgentHandoffRequest(BaseModel):
    ttl_sec: int = Field(default=3600, ge=60, le=3600)


class AgentResumeRequest(BaseModel):
    note: str = Field(..., min_length=1, max_length=64000)
    expected_revision: Optional[int] = None
    agent_client: Optional[str] = Field(default=None, max_length=64)
    model: Optional[str] = Field(default=None, max_length=64)


@router.post("/{room_id}/agent-handoff")
async def create_agent_handoff(
    room_id: str,
    request: Request,
    body: Optional[AgentHandoffRequest] = None,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Mint a 1-hour room-scoped `krt1.*` handoff token + 1-line copy-paste prompt (Slice 26)."""
    from app.services import room_agent_handoff

    pool = request.app.state.pool
    room = await _room_for_caller(pool, room_id, principal.subject)
    ttl = body.ttl_sec if body is not None else 3600
    return room_agent_handoff.build_handoff_payload(
        room_id=str(room["id"]),
        owner_id=principal.subject,
        ttl_sec=ttl,
    )


@router.get("/{room_id}/agent-presence")
async def get_agent_presence(
    room_id: str,
    request: Request,
    principal: AuthContext = Depends(require_authenticated_user),
):
    """Return whether an external coding agent is currently attached to this room's `/agent-wait`."""
    from app.services import room_agent_handoff

    pool = request.app.state.pool
    room = await _room_for_caller(pool, room_id, principal.subject)
    return room_agent_handoff.get_agent_presence(str(room["id"]))


@agent_router.get("/{room_id}/agent-brief")
async def get_agent_brief(room_id: str, request: Request) -> Response:
    """Return a self-contained, nonce-delimited Markdown Q&A brief for the external coding agent."""
    from app.services import room_agent_handoff

    auth = request.headers.get("authorization")
    claims = room_agent_handoff.verify_handoff_token(auth, expected_room_id=room_id)
    owner_id = str(claims.get("owner_id") or "")
    token = str(auth or "").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    state = await room_agent_handoff.get_pending_question(
        request.app.state.pool, room_id=room_id, owner_id=owner_id
    )
    room_agent_handoff.mark_agent_connected(room_id, agent_client=request.query_params.get("agent_client"))
    md = room_agent_handoff.render_agent_brief(room_id=room_id, state=state, token=token)
    return Response(
        content=md,
        media_type="text/markdown; charset=utf-8",
        headers={"Cache-Control": "private, no-store"},
    )


@agent_router.get("/{room_id}/agent-wait")
async def wait_for_agent_question(
    room_id: str,
    request: Request,
    after_rev: int = 0,
    timeout_s: float = 75.0,
    agent_client: Optional[str] = None,
):
    """Zero-polling SSE wait: emits `: heartbeat` every 15s and closes on `step_suspended` or completion."""
    from app.services import room_agent_handoff

    claims = room_agent_handoff.verify_handoff_token(
        request.headers.get("authorization"), expected_room_id=room_id
    )
    owner_id = str(claims.get("owner_id") or "")
    stream = room_agent_handoff.wait_for_question_sse(
        request.app.state.pool,
        room_id=room_id,
        owner_id=owner_id,
        after_rev=after_rev,
        last_event_id=request.headers.get("last-event-id"),
        timeout_s=timeout_s,
        agent_client=agent_client,
    )
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@agent_router.get("/{room_id}/agent-blobs/{sha}")
async def get_agent_blob(room_id: str, sha: str, request: Request):
    """Read-only artifact download scoped strictly to this room's `coding_agent_handoff` token."""
    from app.services import room_agent_handoff

    claims = room_agent_handoff.verify_handoff_token(
        request.headers.get("authorization"), expected_room_id=room_id
    )
    owner_id = str(claims.get("owner_id") or "")
    pool = request.app.state.pool
    room = await _room_for_caller(pool, room_id, owner_id)
    store = get_store()
    if store is None:
        raise HTTPException(status_code=503, detail="object storage is not configured")
    row = await pool.fetchrow(
        "SELECT o.locator, b.display_name, b.content_type "
        "  FROM room_blobs b JOIN raw_objects o ON o.sha256 = b.sha256 "
        " WHERE b.room_key = $1 AND b.sha256 = $2",
        str(room["id"]),
        sha.lower(),
    )
    if row is not None:
        data = await store.get(row["locator"])
        if sha256_hex(data) != sha.lower():
            raise HTTPException(status_code=500, detail="stored blob digest mismatch")
        return Response(
            content=data,
            media_type=row["content_type"] or "application/octet-stream",
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        )
    # Fallback: kernel sealed blob for this room's run.
    run_id = _run_id(room)
    resp = await _kernel_call(
        "GET",
        f"/api/rooms/{quote(run_id)}/blobs/{quote(sha.lower())}",
        subject=owner_id,
        tenant=owner_id,
    )
    if resp.status_code == 200:
        return Response(
            content=resp.content,
            media_type=resp.headers.get("content-type") or "application/octet-stream",
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        )
    raise HTTPException(status_code=404, detail="no such blob")


@agent_router.post("/{room_id}/agent-resume")
async def resume_as_coding_agent(
    room_id: str,
    body: AgentResumeRequest,
    request: Request,
):
    """Resume a `coding_agent` or `human_or_agent` suspended step (enforces CAS + policy gate)."""
    from app.services import room_agent_handoff

    claims = room_agent_handoff.verify_handoff_token(
        request.headers.get("authorization"), expected_room_id=room_id
    )
    owner_id = str(claims.get("owner_id") or "")
    return await room_agent_handoff.answer_question(
        request.app.state.pool,
        room_id=room_id,
        owner_id=owner_id,
        note=body.note,
        expected_revision=body.expected_revision,
        idempotency_key=request.headers.get("idempotency-key"),
        agent_client=body.agent_client,
        model=body.model,
    )
