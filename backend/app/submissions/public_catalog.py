"""The published-Ways catalogue: the public list behind the homepage and the task search.

Kept out of `store.py` so the catalogue query does not ride on the submission-store module's
uncommitted work. Only approved/ai_approved Ways; the owner, the reviewer and the internal goal
ids are never in the projection. The exact version's price comes from its parent procedure.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Awaitable, Callable, Optional

GOAL_TREE_DEPTH = 5
_CACHE_TTL_S = 30.0
_STALE_TTL_S = 300.0
_PUBLIC_CACHE: dict[tuple[str, str, int, int, str], tuple[float, list[dict]]] = {}
_INFLIGHT: dict[tuple[str, str, int, int, str], asyncio.Future] = {}


def invalidate_cache() -> None:
    """Clear the short-lived public catalogue cache after a publish, edit, or delete."""
    _PUBLIC_CACHE.clear()


async def singleflight_cached(
    key: tuple[str, str, int, int, str],
    loader: Callable[[], Awaitable[list[dict]]],
    *,
    fresh_ttl_s: float = _CACHE_TTL_S,
    stale_ttl_s: float = _STALE_TTL_S,
) -> list[dict]:
    """Slice 30: Async Singleflight + Soft-SWR cache.

    - Fresh hit (< fresh_ttl_s): return immediately.
    - Stale hit (fresh_ttl_s <= age < stale_ttl_s): return stale immediately and spawn
      at most ONE background refresh for `key` (zero tail latency + zero stampede).
    - Cold miss: coalesce all concurrent callers onto a single `asyncio.Future` so N
      concurrent requests execute exactly 1 DB query.
    """
    now = time.monotonic()
    cached = _PUBLIC_CACHE.get(key)
    if cached is not None:
        age = now - cached[0]
        if age < fresh_ttl_s:
            return [dict(item) for item in cached[1]]
        if age < stale_ttl_s:
            if key not in _INFLIGHT:
                loop = asyncio.get_running_loop()
                fut: asyncio.Future = loop.create_future()
                _INFLIGHT[key] = fut

                async def _bg_refresh() -> None:
                    try:
                        val = await loader()
                        if len(_PUBLIC_CACHE) > 256:
                            _PUBLIC_CACHE.clear()
                        _PUBLIC_CACHE[key] = (time.monotonic(), [dict(item) for item in val])
                        if not fut.done():
                            fut.set_result(val)
                    except Exception as exc:  # noqa: BLE001
                        if not fut.done():
                            fut.set_exception(exc)
                    finally:
                        _INFLIGHT.pop(key, None)

                asyncio.create_task(_bg_refresh())
            return [dict(item) for item in cached[1]]

    existing = _INFLIGHT.get(key)
    if existing is not None:
        res = await asyncio.shield(existing)
        return [dict(item) for item in res]

    loop = asyncio.get_running_loop()
    fut = loop.create_future()
    _INFLIGHT[key] = fut
    try:
        val = await loader()
        if len(_PUBLIC_CACHE) > 256:
            _PUBLIC_CACHE.clear()
        _PUBLIC_CACHE[key] = (time.monotonic(), [dict(item) for item in val])
        if not fut.done():
            fut.set_result(val)
        return [dict(item) for item in val]
    except Exception as exc:
        if not fut.done():
            fut.set_exception(exc)
        raise
    finally:
        _INFLIGHT.pop(key, None)

# The Goal and every Goal that SPECIALIZES it (transitively, bounded). UNION (not UNION ALL) plus the depth
# bound keeps a cyclic edge set from looping. `$4` is the target Goal id.
_GOAL_TREE = f"""(WITH RECURSIVE down(goal_id, depth) AS (
                 SELECT $4::uuid, 0
                 UNION
                 SELECT r.specific_goal_id, down.depth + 1 FROM down
                   JOIN goal_relations r ON r.abstract_goal_id = down.goal_id
                    AND r.relation_type = 'SPECIALIZES' AND r.status = 'accepted'
                  WHERE down.depth < {GOAL_TREE_DEPTH}
             ) SELECT goal_id FROM down)"""


def clean_goal_id(goal_id: str) -> str:
    """The canonical UUID text, or '' when it is not one (an invalid filter is ignored, not an error)."""
    try:
        return str(uuid.UUID(str(goal_id or "").strip()))
    except (ValueError, AttributeError):
        return ""


def _plain(row: dict) -> dict:
    for key, value in list(row.items()):
        if hasattr(value, "isoformat"):
            row[key] = value.isoformat()
    return row


async def list_public(
    pool: Any,
    *,
    q: str = "",
    goal_id: str = "",
    limit: int = 12,
    offset: int = 0,
    cursor: Optional[str] = None,
) -> list[dict]:
    from app.services import way_social, way_thumbnails as thumbs, way_tiers
    from app.submissions import feed_projection

    gid = clean_goal_id(goal_id)
    # When filtering by a Goal chip (`goal_id`), return every Way achieving that Goal or any of its
    # `SPECIALIZES` descendants — do not intersect with the parent Goal's exact title string, which
    # otherwise drops specialized Ways whose titles don't repeat the parent Goal's name verbatim.
    term = "" if gid else (q or "").strip()
    lim = int(limit)
    off = max(0, int(offset))
    cur_str = (cursor or "").strip()
    cache_key = (term.lower(), gid, lim, off, cur_str)

    async def _load() -> list[dict]:
        # Slice 30 fast path: read from incremental CQRS projection table `public_feed_cards` when populated.
        projected = await feed_projection.query_public_feed_cards(
            pool, term=term, goal_id=gid, limit=lim, offset=off, cursor=cur_str or None
        )
        if projected is not None:
            return await way_tiers.shown_prices(pool, projected)

        # Fallback: hydrated live query (also embeds goal_id + batched aggregate social counts).
        args: list[Any] = [lim, off]
        sub_search = ""
        proc_search = ""
        if term:
            args.append(term)
            p_term = f"${len(args)}"
            sub_search = (
                f"AND (lower(regexp_replace(trim(g.goal_name || ' ' || COALESCE(g.description, '')), '\\s+', ' ', 'g')) "
                f"LIKE '%' || lower({p_term}) || '%' "
                f"OR word_similarity(lower({p_term}), lower(regexp_replace("
                f"trim(g.goal_name || ' ' || COALESCE(g.description, '')), '\\s+', ' ', 'g'))) > 0.35 "
                f"OR to_tsvector('english', COALESCE(g.goal_name, '') || ' ' || COALESCE(g.description, '')) "
                f"@@ websearch_to_tsquery('english', {p_term}) "
                f"OR EXISTS (SELECT 1 FROM regexp_split_to_table(lower({p_term}), '[^a-z0-9]+') AS tok "
                f"WHERE tok <> '' AND lower(g.goal_name) LIKE '%' || tok || '%'))"
            )
            proc_search = (
                f"AND (lower(regexp_replace(trim(COALESCE(NULLIF(p.display_name, ''), p.name) || ' ' "
                f"|| COALESCE(p.display_description, p.goal, '')), '\\s+', ' ', 'g')) "
                f"LIKE '%' || lower({p_term}) || '%' "
                f"OR word_similarity(lower({p_term}), lower(regexp_replace(trim("
                f"COALESCE(NULLIF(p.display_name, ''), p.name) || ' ' "
                f"|| COALESCE(p.display_description, p.goal, '')), '\\s+', ' ', 'g'))) > 0.35 "
                f"OR to_tsvector('english', COALESCE(p.display_name, '') || ' ' || COALESCE(p.name, '') || ' ' "
                f"|| COALESCE(p.display_description, '') || ' ' || COALESCE(p.goal, '')) "
                f"@@ websearch_to_tsquery('english', {p_term}) "
                f"OR EXISTS (SELECT 1 FROM regexp_split_to_table(lower({p_term}), '[^a-z0-9]+') AS tok "
                f"WHERE tok <> '' AND lower(COALESCE(NULLIF(p.display_name, ''), p.name)) LIKE '%' || tok || '%'))"
            )
        sub_goal = ""
        proc_goal = ""
        if gid:
            args.append(gid)
            p_gid = f"${len(args)}"
            tree = _GOAL_TREE.replace("$4", p_gid)
            sub_goal = f"AND (g.goal_id IN {tree} OR p.achieves_goal_id IN {tree})"
            proc_goal = f"AND p.achieves_goal_id IN {tree}"

        q1 = pool.fetch(
            f"""WITH top_subs AS (
                   SELECT g.id, g.owner_id, COALESCE(g.goal_id, p.achieves_goal_id) AS goal_id,
                          g.goal_name, g.description, g.mode, g.status, g.created_at,
                          g.parent_procedure_id, p.price_paise, p.price_currency
                     FROM goal_submissions g
                     LEFT JOIN procedures p ON p.id = g.parent_procedure_id
                    WHERE g.status IN ('approved', 'ai_approved') AND g.hidden_at IS NULL
                      AND p.price_paise IS NOT NULL
                      {sub_search}
                      {sub_goal}
                    ORDER BY g.created_at DESC, g.id DESC
                    LIMIT $1 OFFSET $2
               )
               SELECT g.id::text AS id, g.owner_id AS owner_sub, g.goal_id::text AS goal_id,
                      g.goal_name, g.description, g.mode, g.status, g.created_at,
                      g.parent_procedure_id::text AS parent_procedure_id,
                      g.price_paise, g.price_currency,
                      th.thumb_sha, th.thumb_stored_in,
                      cr.display_name AS creator_name, cr.username AS creator_username,
                      (SELECT count(*) FROM goal_submission_steps s WHERE s.submission_id = g.id) AS steps
                 FROM top_subs g
                 LEFT JOIN LATERAL (
                     SELECT u.display_name, cp.username
                       FROM users u
                       LEFT JOIN contributor_profiles cp ON cp.user_id = u.id
                      WHERE u.id::text = g.owner_id OR u.external_subject = g.owner_id
                      LIMIT 1
                 ) cr ON true
                 {thumbs.ACTIVE_LATERAL}
                ORDER BY g.created_at DESC, g.id DESC""",
            *args)
        q2 = pool.fetch(
            f"""WITH top_procs AS (
                   SELECT p.id, p.owner_id, p.achieves_goal_id AS goal_id,
                          COALESCE(NULLIF(p.display_name, ''), NULLIF(p.goal, ''), p.name) AS goal_name,
                          COALESCE(p.display_description, p.goal) AS description,
                          p.created_at, p.price_paise, p.price_currency
                     FROM procedures p
                    WHERE p.approval_status IN ('approved', 'ai_approved')
                      AND p.visibility = 'public'
                      AND p.body_md IS NOT NULL
                      AND p.price_paise IS NOT NULL
                      {proc_search}
                      AND NOT EXISTS (SELECT 1 FROM goal_submissions g
                                       WHERE g.parent_procedure_id = p.id AND g.hidden_at IS NULL)
                      {proc_goal}
                    ORDER BY p.created_at DESC, p.id DESC
                    LIMIT $1 OFFSET $2
               )
               SELECT 'proc-' || p.id::text AS id, p.owner_id AS owner_sub,
                      p.goal_id::text AS goal_id, p.goal_name, p.description,
                      'publish_way' AS mode, 'approved' AS status, p.created_at,
                      p.id::text AS parent_procedure_id,
                      p.price_paise, p.price_currency,
                      cr.display_name AS creator_name, cr.username AS creator_username,
                      NULL AS thumb_sha, NULL AS thumb_stored_in,
                      0 AS steps
                 FROM top_procs p
                 LEFT JOIN LATERAL (
                     SELECT u.display_name, cp.username
                       FROM users u
                       LEFT JOIN contributor_profiles cp ON cp.user_id = u.id
                      WHERE u.id::text = p.owner_id OR u.external_subject = p.owner_id
                      LIMIT 1
                 ) cr ON true
                ORDER BY p.created_at DESC, p.id DESC""",
            *args)
        rows, extra = await asyncio.gather(q1, q2)
        if extra:
            rows = list(rows) + [dict(r) for r in extra]
            rows.sort(key=lambda r: (r.get("created_at") or 0, str(r.get("id"))), reverse=True)
            rows = rows[: lim]

        out = []
        missing = []
        ids_for_counts: list[str] = []
        for r in rows:
            row = _plain(dict(r))
            sha, where = row.pop("thumb_sha", None), row.pop("thumb_stored_in", None)
            row["creator"] = {"sub": row.pop("owner_sub", None),
                              "name": row.pop("creator_name", None),
                              "username": row.pop("creator_username", None)}
            row["thumb_url"] = thumbs.url_for(sha, where)
            if not sha:
                missing.append(row["id"])
            ids_for_counts.append(row["id"])
            out.append(row)
        # Slice 33 P0-3: Do not trigger LLM/image-gen thumbnail pipelines on public catalog reads.
        _ = missing

        counts_map = await way_social.batch_counts(pool, ids_for_counts)
        for row in out:
            row["counts"] = counts_map.get(row["id"], {"likes": 0, "reposts": 0, "saves": 0, "comments": 0})
        return await way_tiers.shown_prices(pool, out)

    return await singleflight_cached(cache_key, _load)
