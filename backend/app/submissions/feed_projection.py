"""Slice 30 — Incremental CQRS read-projection service for `public_feed_cards`.

Why a regular table instead of `REFRESH MATERIALIZED VIEW CONCURRENTLY`:
On Neon Postgres (copy-on-write storage + autoscaling compute), periodic full-view
concurrent refreshes churn MVCC dead tuples, bloat indexes, amplify WAL/storage bills,
and cannot deliver instant read-your-own-writes. Instead, `public_feed_cards` is updated
incrementally (single-row UPSERT/DELETE/counter bump) on write and read via a single
indexed keyset scan (<5 ms).
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Literal, Optional

logger = logging.getLogger(__name__)


def _trigger_edge_revalidate(tag: str = "public-feed") -> None:
    """Best-effort async invalidation of Vercel's Edge CDN `/api/revalidate-feed` (non-blocking)."""
    secret = (os.environ.get("REVALIDATE_SECRET") or "").strip()
    if not secret:
        return
    origin = (os.environ.get("KELL_FRONTEND_ORIGIN") or "https://www.kell.org.in").strip().rstrip("/")

    async def _post() -> None:
        try:
            import httpx
            async with httpx.AsyncClient(timeout=4.0) as client:
                await client.post(
                    f"{origin}/api/revalidate-feed",
                    headers={"x-revalidate-secret": secret, "Content-Type": "application/json"},
                    json={"tag": tag},
                )
        except Exception:  # noqa: BLE001
            pass

    try:
        loop = asyncio.get_running_loop()
        loop.create_task(_post())
    except RuntimeError:
        pass


async def refresh_output_previews(pool: Any, procedure_row_id: Optional[str] = None) -> int:
    """Populate `public_feed_cards.output_preview_json` from the latest completed sample run."""
    if pool is None or not hasattr(pool, "execute"):
        return 0
    try:
        where_proc = "AND c.parent_procedure_id = $1::uuid" if procedure_row_id else ""
        sql = f"""UPDATE public_feed_cards c
                     SET output_preview_json = jsonb_build_object(
                             'title', c.goal_name,
                             'kind', 'sample_run',
                             'url', '/way/' || c.id
                         ),
                         updated_at = now()
                   WHERE EXISTS (
                       SELECT 1 FROM way_runs wr
                        LEFT JOIN goal_submissions gs ON gs.parent_procedure_id = c.parent_procedure_id
                        WHERE wr.procedure_row_id = c.parent_procedure_id
                          AND wr.status IN ('done', 'verified')
                          AND (wr.owner_id = 'kell-sample-runs' OR wr.purpose = 'sample' OR wr.owner_id = gs.owner_id)
                   )
                   {where_proc}"""
        res = await (pool.execute(sql, str(procedure_row_id)) if procedure_row_id else pool.execute(sql))
        return int(str(res).split()[-1]) if isinstance(res, str) and res.split()[-1].isdigit() else 0
    except Exception:  # noqa: BLE001
        return 0

_BACKFILL_DONE = False
_BACKFILL_LOCK: Optional[asyncio.Lock] = None


def _get_backfill_lock() -> asyncio.Lock:
    global _BACKFILL_LOCK
    if _BACKFILL_LOCK is None:
        _BACKFILL_LOCK = asyncio.Lock()
    return _BACKFILL_LOCK


async def _ensure_backfilled(pool: Any) -> bool:
    """Ensure `public_feed_cards` is never left partially populated (e.g. only 2 write-through rows).

    Runs at most once per process boot: compares `public_feed_cards` count against approved priced
    `goal_submissions` and idempotently backfills any missing rows before serving reads.
    Returns False if the table does not exist or cannot be verified.
    """
    global _BACKFILL_DONE
    if _BACKFILL_DONE:
        return True
    if not hasattr(pool, "fetchval") or not hasattr(pool, "execute"):
        return True
    async with _get_backfill_lock():
        if _BACKFILL_DONE:
            return True
        try:
            proj_cnt = int(await pool.fetchval("SELECT count(*) FROM public_feed_cards") or 0)
            live_cnt = int(
                await pool.fetchval(
                    """SELECT count(*)
                         FROM goal_submissions g
                         JOIN procedures p ON p.id = g.parent_procedure_id
                        WHERE g.status IN ('approved', 'ai_approved')
                          AND g.hidden_at IS NULL
                          AND p.price_paise IS NOT NULL"""
                )
                or 0
            )
            if proj_cnt < live_cnt:
                n = await backfill_public_feed_cards(pool, limit=2000)
                logger.info("public_feed_cards auto-backfilled %d rows (was %d, live=%d)", n, proj_cnt, live_cnt)
            _BACKFILL_DONE = True
            return True
        except Exception as exc:  # noqa: BLE001
            if "public_feed_cards" in str(exc):
                return False
            logger.warning("_ensure_backfilled skipped: %s", exc)
            return False

CounterField = Literal["likes_count", "reposts_count", "saves_count", "comments_count"]
_ALLOWED_COUNTER_FIELDS = frozenset({"likes_count", "reposts_count", "saves_count", "comments_count"})

_GOAL_TREE_SQL = """(WITH RECURSIVE down(goal_id, depth) AS (
    SELECT {p_gid}::uuid, 0
    UNION
    SELECT r.specific_goal_id, down.depth + 1
      FROM down
      JOIN goal_relations r ON r.abstract_goal_id = down.goal_id
       AND r.relation_type = 'SPECIALIZES' AND r.status = 'accepted'
     WHERE down.depth < 5
) SELECT goal_id FROM down)"""


def encode_keyset_cursor(created_at: Any, card_id: str) -> str:
    """Encode `(created_at, id)` as an opaque URL-safe base64 keyset cursor."""
    iso = created_at.isoformat() if hasattr(created_at, "isoformat") else str(created_at)
    raw = json.dumps({"t": iso, "id": str(card_id)}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_keyset_cursor(cursor: Optional[str]) -> Optional[tuple[datetime, str]]:
    """Decode an opaque keyset cursor into `(datetime, card_id)`, or `None` if invalid."""
    if not cursor or not str(cursor).strip():
        return None
    try:
        s = str(cursor).strip()
        pad = "=" * (-len(s) % 4)
        obj = json.loads(base64.urlsafe_b64decode((s + pad).encode("ascii")).decode("utf-8"))
        iso = str(obj.get("t") or "").strip()
        cid = str(obj.get("id") or "").strip()
        if not iso or not cid:
            return None
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt, cid
    except Exception:
        return None


def row_to_public_card(row: dict[str, Any]) -> dict[str, Any]:
    """Convert a `public_feed_cards` DB row into the hydrated API projection."""
    from app.services import way_thumbnails as thumbs
    from app.submissions import intake

    created_at = row.get("created_at")
    if hasattr(created_at, "isoformat"):
        created_at = created_at.isoformat()
    mode = str(row.get("mode") or "publish_way")
    thumb_url = thumbs.url_for(row.get("thumb_sha"), row.get("thumb_stored_in"))
    owner_sub = row.get("owner_sub")
    creator = (
        {
            "sub": str(owner_sub),
            "display_name": row.get("creator_name"),
            "username": row.get("creator_username"),
        }
        if owner_sub or row.get("creator_name") or row.get("creator_username")
        else None
    )
    preview = row.get("output_preview_json")
    if isinstance(preview, str):
        try:
            preview = json.loads(preview)
        except json.JSONDecodeError:
            preview = {}
    if not isinstance(preview, dict):
        preview = {}
    return {
        "id": str(row["id"]),
        "goal_id": str(row["goal_id"]) if row.get("goal_id") else None,
        "goal_name": str(row.get("goal_name") or ""),
        "description": str(row.get("description") or ""),
        "mode": mode,
        "mode_label": intake.MODE_LABEL.get(mode, mode),
        "status": str(row.get("status") or "approved"),
        "created_at": created_at,
        "parent_procedure_id": str(row["parent_procedure_id"]) if row.get("parent_procedure_id") else None,
        "price_paise": row.get("price_paise"),
        "price_currency": str(row.get("price_currency") or "INR"),
        "step_count": int(row.get("step_count") or 0),
        "thumb_url": thumb_url,
        "thumb_source": row.get("thumb_source"),
        "creator": creator,
        "output_preview": preview or None,
        "counts": {
            "likes": int(row.get("likes_count") or 0),
            "reposts": int(row.get("reposts_count") or 0),
            "saves": int(row.get("saves_count") or 0),
            "comments": int(row.get("comments_count") or 0),
        },
    }


def build_feed_cards_query(
    *,
    term: str = "",
    goal_id: str = "",
    limit: int = 12,
    offset: int = 0,
    cursor: Optional[str] = None,
) -> tuple[str, list[Any]]:
    """Build a parameterized single-table SQL query against `public_feed_cards`."""
    where: list[str] = []
    args: list[Any] = []

    decoded = decode_keyset_cursor(cursor)
    if decoded is not None:
        dt, cid = decoded
        args.extend([dt, cid])
        where.append(f"(created_at, id) < (${len(args) - 1}::timestamptz, ${len(args)}::text)")

    if term:
        args.append(term)
        p_term = f"${len(args)}"
        where.append(
            f"(search_tsv @@ websearch_to_tsquery('english', {p_term}) "
            f"OR lower(goal_name) LIKE '%' || lower({p_term}) || '%' "
            f"OR lower(description) LIKE '%' || lower({p_term}) || '%')"
        )

    if goal_id:
        args.append(goal_id)
        p_gid = f"${len(args)}"
        where.append(f"goal_id IN {_GOAL_TREE_SQL.format(p_gid=p_gid)}")

    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    args.append(max(1, min(int(limit), 51)))
    p_lim = f"${len(args)}"

    offset_sql = ""
    if decoded is None and offset > 0:
        args.append(max(0, int(offset)))
        offset_sql = f"OFFSET ${len(args)}"

    sql = f"""SELECT id, parent_procedure_id::text AS parent_procedure_id,
                     goal_id::text AS goal_id, goal_name, description, mode, status,
                     price_paise, price_currency, step_count, owner_sub,
                     creator_name, creator_username, thumb_sha, thumb_stored_in, thumb_source,
                     output_preview_json, likes_count, reposts_count, saves_count, comments_count,
                     created_at
                FROM public_feed_cards
               {where_sql}
               ORDER BY created_at DESC, id DESC
               LIMIT {p_lim} {offset_sql}"""
    return sql, args


async def query_public_feed_cards(
    pool: Any,
    *,
    term: str = "",
    goal_id: str = "",
    limit: int = 12,
    offset: int = 0,
    cursor: Optional[str] = None,
) -> Optional[list[dict[str, Any]]]:
    """Read from `public_feed_cards`. Returns `None` if the table is not yet migrated or empty."""
    ready = await _ensure_backfilled(pool)
    if not ready:
        return None
    sql, args = build_feed_cards_query(term=term, goal_id=goal_id, limit=limit, offset=offset, cursor=cursor)
    try:
        rows = await pool.fetch(sql, *args)
    except Exception as exc:  # noqa: BLE001 -- UndefinedTableError before migration 289 runs
        if "public_feed_cards" in str(exc):
            return None
        logger.warning("public_feed_cards read fallback triggered: %s", exc)
        return None
    if not rows:
        # If `public_feed_cards` has not been backfilled yet (0 rows total), always fall back
        # to the live hydrated query — even for search, goal_id filters, and page 2+ pagination.
        try:
            has_any = await pool.fetchval("SELECT EXISTS(SELECT 1 FROM public_feed_cards LIMIT 1)")
            if not has_any:
                return None
        except Exception:  # noqa: BLE001
            return None
    return [row_to_public_card(dict(r)) for r in rows]


async def bump_public_feed_counter(pool: Any, card_id: str, field: CounterField, delta: int) -> None:
    """Increment/decrement an aggregate counter on `public_feed_cards` (no-op if not migrated)."""
    if field not in _ALLOWED_COUNTER_FIELDS or delta == 0:
        return
    try:
        await pool.execute(
            f"UPDATE public_feed_cards SET {field} = GREATEST(0, {field} + $2), updated_at = now() WHERE id = $1",
            str(card_id),
            int(delta),
        )
    except Exception:  # noqa: BLE001
        pass


async def delete_public_feed_card(pool: Any, card_id: str) -> None:
    """Remove a hidden/withdrawn card from `public_feed_cards`."""
    try:
        await pool.execute("DELETE FROM public_feed_cards WHERE id = $1", str(card_id))
        _trigger_edge_revalidate("public-feed")
    except Exception:  # noqa: BLE001
        pass


async def sync_for_procedure(pool: Any, procedure_row_id: str) -> int:
    """Write-through CQRS sync: upsert `public_feed_cards` for approved submission(s) of `procedure_row_id`."""
    if pool is None or not hasattr(pool, "execute") or not procedure_row_id:
        return 0
    try:
        res = await pool.execute(
            """INSERT INTO public_feed_cards (
                   id, source_kind, parent_procedure_id, goal_id, goal_name, description,
                   mode, status, price_paise, price_currency, step_count,
                   owner_sub, creator_name, creator_username, created_at, updated_at
               )
               SELECT g.id::text, 'submission', g.parent_procedure_id,
                      COALESCE(g.goal_id, p.achieves_goal_id),
                      g.goal_name, COALESCE(g.description, ''),
                      COALESCE(g.mode, 'publish_way'), g.status,
                      p.price_paise, COALESCE(p.price_currency, 'INR'),
                      (SELECT count(*) FROM goal_submission_steps s WHERE s.submission_id = g.id),
                      g.owner_id, cr.display_name, cr.username, g.created_at, now()
                 FROM goal_submissions g
                 JOIN procedures p ON p.id = g.parent_procedure_id
                 LEFT JOIN LATERAL (
                     SELECT u.display_name, cp.username
                       FROM users u
                       LEFT JOIN contributor_profiles cp ON cp.user_id = u.id
                      WHERE u.id::text = g.owner_id OR u.external_subject = g.owner_id
                      LIMIT 1
                 ) cr ON true
                WHERE p.id = $1::uuid
                  AND g.status IN ('approved', 'ai_approved')
                  AND g.hidden_at IS NULL
                  AND p.price_paise IS NOT NULL
               ON CONFLICT (id) DO UPDATE SET
                   parent_procedure_id = EXCLUDED.parent_procedure_id,
                   goal_id = EXCLUDED.goal_id,
                   goal_name = EXCLUDED.goal_name,
                   description = EXCLUDED.description,
                   status = EXCLUDED.status,
                   price_paise = EXCLUDED.price_paise,
                   price_currency = EXCLUDED.price_currency,
                   step_count = EXCLUDED.step_count,
                   creator_name = EXCLUDED.creator_name,
                   creator_username = EXCLUDED.creator_username,
                   updated_at = now()""",
            str(procedure_row_id),
        )
        count = int(str(res).split()[-1]) if isinstance(res, str) and res.split()[-1].isdigit() else 0
        await refresh_output_previews(pool, str(procedure_row_id))
        _trigger_edge_revalidate("public-feed")
        return count
    except Exception as exc:  # noqa: BLE001
        logger.debug("sync_for_procedure skipped for %s: %s", str(procedure_row_id)[:8], exc)
        return 0


async def sync_for_submission(pool: Any, submission_id: str) -> int:
    """Write-through CQRS sync: upsert `public_feed_cards` for one approved `goal_submissions` row."""
    if pool is None or not hasattr(pool, "execute") or not submission_id:
        return 0
    try:
        res = await pool.execute(
            """INSERT INTO public_feed_cards (
                   id, source_kind, parent_procedure_id, goal_id, goal_name, description,
                   mode, status, price_paise, price_currency, step_count,
                   owner_sub, creator_name, creator_username, created_at, updated_at
               )
               SELECT g.id::text, 'submission', g.parent_procedure_id,
                      COALESCE(g.goal_id, p.achieves_goal_id),
                      g.goal_name, COALESCE(g.description, ''),
                      COALESCE(g.mode, 'publish_way'), g.status,
                      p.price_paise, COALESCE(p.price_currency, 'INR'),
                      (SELECT count(*) FROM goal_submission_steps s WHERE s.submission_id = g.id),
                      g.owner_id, cr.display_name, cr.username, g.created_at, now()
                 FROM goal_submissions g
                 JOIN procedures p ON p.id = g.parent_procedure_id
                 LEFT JOIN LATERAL (
                     SELECT u.display_name, cp.username
                       FROM users u
                       LEFT JOIN contributor_profiles cp ON cp.user_id = u.id
                      WHERE u.id::text = g.owner_id OR u.external_subject = g.owner_id
                      LIMIT 1
                 ) cr ON true
                WHERE g.id = $1::uuid
                  AND g.status IN ('approved', 'ai_approved')
                  AND g.hidden_at IS NULL
                  AND p.price_paise IS NOT NULL
               ON CONFLICT (id) DO UPDATE SET
                   parent_procedure_id = EXCLUDED.parent_procedure_id,
                   goal_id = EXCLUDED.goal_id,
                   goal_name = EXCLUDED.goal_name,
                   description = EXCLUDED.description,
                   status = EXCLUDED.status,
                   price_paise = EXCLUDED.price_paise,
                   price_currency = EXCLUDED.price_currency,
                   step_count = EXCLUDED.step_count,
                   creator_name = EXCLUDED.creator_name,
                   creator_username = EXCLUDED.creator_username,
                   updated_at = now()""",
            str(submission_id),
        )
        count = int(str(res).split()[-1]) if isinstance(res, str) and res.split()[-1].isdigit() else 0
        proc_id = await pool.fetchval(
            "SELECT parent_procedure_id::text FROM goal_submissions WHERE id = $1::uuid",
            str(submission_id),
        )
        await refresh_output_previews(pool, proc_id)
        _trigger_edge_revalidate("public-feed")
        return count
    except Exception as exc:  # noqa: BLE001
        logger.debug("sync_for_submission skipped for %s: %s", str(submission_id)[:8], exc)
        return 0


async def backfill_public_feed_cards(pool: Any, limit: int = 1000) -> int:
    """Idempotently populate `public_feed_cards` from approved `goal_submissions` and public `procedures`."""
    from app.services import way_thumbnails as thumbs

    total = 0
    try:
        res1 = await pool.execute(
            f"""INSERT INTO public_feed_cards (
                   id, source_kind, parent_procedure_id, goal_id, goal_name, description,
                   mode, status, price_paise, price_currency, step_count,
                   owner_sub, creator_name, creator_username, thumb_sha, thumb_stored_in,
                   created_at, updated_at
               )
               SELECT g.id::text, 'submission', g.parent_procedure_id,
                      COALESCE(g.goal_id, p.achieves_goal_id),
                      g.goal_name, COALESCE(g.description, ''),
                      COALESCE(g.mode, 'publish_way'), g.status,
                      p.price_paise, COALESCE(p.price_currency, 'INR'),
                      (SELECT count(*) FROM goal_submission_steps s WHERE s.submission_id = g.id),
                      g.owner_id, cr.display_name, cr.username,
                      th.thumb_sha, th.thumb_stored_in,
                      g.created_at, now()
                 FROM goal_submissions g
                 JOIN procedures p ON p.id = g.parent_procedure_id
                 LEFT JOIN LATERAL (
                     SELECT u.display_name, cp.username
                       FROM users u
                       LEFT JOIN contributor_profiles cp ON cp.user_id = u.id
                      WHERE u.id::text = g.owner_id OR u.external_subject = g.owner_id
                      LIMIT 1
                 ) cr ON true
                 {thumbs.ACTIVE_LATERAL}
                WHERE g.status IN ('approved', 'ai_approved')
                  AND g.hidden_at IS NULL
                  AND p.price_paise IS NOT NULL
                ORDER BY g.created_at DESC
                LIMIT $1
               ON CONFLICT (id) DO UPDATE SET
                   goal_id = EXCLUDED.goal_id,
                   goal_name = EXCLUDED.goal_name,
                   description = EXCLUDED.description,
                   status = EXCLUDED.status,
                   price_paise = EXCLUDED.price_paise,
                   step_count = EXCLUDED.step_count,
                   creator_name = EXCLUDED.creator_name,
                   creator_username = EXCLUDED.creator_username,
                   thumb_sha = COALESCE(EXCLUDED.thumb_sha, public_feed_cards.thumb_sha),
                   thumb_stored_in = COALESCE(EXCLUDED.thumb_stored_in, public_feed_cards.thumb_stored_in),
                   updated_at = now()""",
            int(limit),
        )
        total += int(str(res1).split()[-1]) if res1 and str(res1).split()[-1].isdigit() else 0

        res2 = await pool.execute(
            """INSERT INTO public_feed_cards (
                   id, source_kind, parent_procedure_id, goal_id, goal_name, description,
                   mode, status, price_paise, price_currency, step_count,
                   owner_sub, creator_name, creator_username, created_at, updated_at
               )
               SELECT 'proc-' || p.id::text, 'procedure', p.id, p.achieves_goal_id,
                      COALESCE(NULLIF(p.display_name, ''), NULLIF(p.goal, ''), p.name),
                      COALESCE(p.display_description, p.goal, ''),
                      'publish_way', 'approved',
                      p.price_paise, COALESCE(p.price_currency, 'INR'), 0,
                      p.owner_id, cr.display_name, cr.username, p.created_at, now()
                 FROM procedures p
                 LEFT JOIN LATERAL (
                     SELECT u.display_name, cp.username
                       FROM users u
                       LEFT JOIN contributor_profiles cp ON cp.user_id = u.id
                      WHERE u.id::text = p.owner_id OR u.external_subject = p.owner_id
                      LIMIT 1
                 ) cr ON true
                WHERE p.approval_status IN ('approved', 'ai_approved')
                  AND p.visibility = 'public'
                  AND p.body_md IS NOT NULL
                  AND p.price_paise IS NOT NULL
                  AND NOT EXISTS (SELECT 1 FROM goal_submissions g
                                   WHERE g.parent_procedure_id = p.id AND g.hidden_at IS NULL)
                ORDER BY p.created_at DESC
                LIMIT $1
               ON CONFLICT (id) DO UPDATE SET
                   goal_id = EXCLUDED.goal_id,
                   goal_name = EXCLUDED.goal_name,
                   description = EXCLUDED.description,
                   price_paise = EXCLUDED.price_paise,
                   creator_name = EXCLUDED.creator_name,
                   creator_username = EXCLUDED.creator_username,
                   updated_at = now()""",
            int(limit),
        )
        total += int(str(res2).split()[-1]) if res2 and str(res2).split()[-1].isdigit() else 0
        await refresh_output_previews(pool)
        _trigger_edge_revalidate("public-feed")
        return total
    except Exception as exc:  # noqa: BLE001
        logger.warning("backfill_public_feed_cards skipped: %s", exc)
        return total
