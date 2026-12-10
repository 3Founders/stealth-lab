"""The published-Ways catalogue: the public list behind the homepage and the task search.

Kept out of `store.py` so the catalogue query does not ride on the submission-store module's
uncommitted work. Only approved/ai_approved Ways; the owner, the reviewer and the internal goal
ids are never in the projection. The exact version's price comes from its parent procedure.
"""
from __future__ import annotations

import uuid
from typing import Any

GOAL_TREE_DEPTH = 5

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


async def list_public(pool: Any, *, q: str = "", goal_id: str = "", limit: int = 12, offset: int = 0) -> list[dict]:
    from app.services import way_thumbnails as thumbs

    gid = clean_goal_id(goal_id)
    # When filtering by a Goal chip (`goal_id`), return every Way achieving that Goal or any of its
    # `SPECIALIZES` descendants — do not intersect with the parent Goal's exact title string, which
    # otherwise drops specialized Ways whose titles don't repeat the parent Goal's name verbatim.
    term = "" if gid else (q or "").strip()
    extra_args: tuple = (gid,) if gid else ()
    sub_goal = f"AND (g.goal_id IN {_GOAL_TREE} OR p.achieves_goal_id IN {_GOAL_TREE})" if gid else ""
    proc_goal = f"AND p.achieves_goal_id IN {_GOAL_TREE}" if gid else ""
    rows = await pool.fetch(
        f"""SELECT g.id::text AS id, g.owner_id AS owner_sub, g.goal_name, g.description, g.mode, g.status, g.created_at,
                  g.parent_procedure_id::text AS parent_procedure_id,
                  p.price_paise, p.price_currency,
                  th.thumb_sha, th.thumb_stored_in,
                  cr.display_name AS creator_name, cr.username AS creator_username,
                  count(s.*) AS steps
           FROM goal_submissions g
           LEFT JOIN goal_submission_steps s ON s.submission_id = g.id
           LEFT JOIN procedures p ON p.id = g.parent_procedure_id
           -- The byline the /task and /search tiles draw (S06 parity): the creator's display name and
           -- public ke? username, never their email or internal ids beyond the subject the Way already
           -- carries. `owner_id` is a bare uuid here, so match both the internal id and the external
           -- subject a Supabase token carries.
           LEFT JOIN LATERAL (
               SELECT u.display_name, cp.username
                 FROM users u
                 LEFT JOIN contributor_profiles cp ON cp.user_id = u.id
                WHERE u.id::text = g.owner_id OR u.external_subject = g.owner_id
                LIMIT 1
           ) cr ON true
           {thumbs.ACTIVE_LATERAL}
           WHERE g.status IN ('approved', 'ai_approved') AND g.hidden_at IS NULL
             AND ($1 = '' OR (
                   lower(regexp_replace(trim(g.goal_name || ' ' || COALESCE(g.description, '')), '\\s+', ' ', 'g'))
                       LIKE '%' || lower($1) || '%'
                   OR word_similarity(lower($1), lower(regexp_replace(
                          trim(g.goal_name || ' ' || COALESCE(g.description, '')), '\\s+', ' ', 'g'))) > 0.35
                   OR to_tsvector('english', COALESCE(g.goal_name, '') || ' ' || COALESCE(g.description, ''))
                       @@ websearch_to_tsquery('english', $1)
                   OR EXISTS (SELECT 1 FROM regexp_split_to_table(lower($1), '[^a-z0-9]+') AS tok
                               WHERE tok <> '' AND lower(g.goal_name) LIKE '%' || tok || '%')
                 ))
             {sub_goal}
           GROUP BY g.id, g.owner_id, p.price_paise, p.price_currency, th.thumb_sha, th.thumb_stored_in,
                    cr.display_name, cr.username
           ORDER BY g.created_at DESC, g.id DESC LIMIT $2 OFFSET $3""",
        term, int(limit), max(0, int(offset)), *extra_args)
    # S05 publishes a DOCUMENT: a `procedures` row with `body_md`, approved, public, and no
    # `goal_submissions` row at all. Without this the /task page never shows a Way published that way.
    # `NOT EXISTS` is the dedupe: a procedure that a submission already points at is that submission's
    # card, not a second one.
    extra = await pool.fetch(
        f"""SELECT 'proc-' || p.id::text AS id, p.owner_id AS owner_sub,
                  COALESCE(NULLIF(p.display_name, ''), NULLIF(p.goal, ''), p.name) AS goal_name,
                  COALESCE(p.display_description, p.goal) AS description,
                  'publish_way' AS mode, 'approved' AS status, p.created_at,
                  p.id::text AS parent_procedure_id,
                  p.price_paise, p.price_currency,
                  cr.display_name AS creator_name, cr.username AS creator_username,
                  NULL AS thumb_sha, NULL AS thumb_stored_in,
                  0 AS steps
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
              AND ($1 = '' OR (
                    lower(regexp_replace(trim(COALESCE(NULLIF(p.display_name, ''), p.name) || ' '
                         || COALESCE(p.display_description, p.goal, '')), '\\s+', ' ', 'g'))
                        LIKE '%' || lower($1) || '%'
                    OR word_similarity(lower($1), lower(regexp_replace(trim(
                         COALESCE(NULLIF(p.display_name, ''), p.name) || ' '
                         || COALESCE(p.display_description, p.goal, '')), '\\s+', ' ', 'g'))) > 0.35
                    OR to_tsvector('english', COALESCE(p.display_name, '') || ' ' || COALESCE(p.name, '') || ' '
                         || COALESCE(p.display_description, '') || ' ' || COALESCE(p.goal, ''))
                        @@ websearch_to_tsquery('english', $1)
                    OR EXISTS (SELECT 1 FROM regexp_split_to_table(lower($1), '[^a-z0-9]+') AS tok
                                WHERE tok <> '' AND lower(COALESCE(NULLIF(p.display_name, ''), p.name)) LIKE '%' || tok || '%')
                  ))
              AND NOT EXISTS (SELECT 1 FROM goal_submissions g
                               WHERE g.parent_procedure_id = p.id AND g.hidden_at IS NULL)
              {proc_goal}
            ORDER BY p.created_at DESC, p.id DESC LIMIT $2 OFFSET $3""",
        term, int(limit), max(0, int(offset)), *extra_args)
    if extra:
        rows = list(rows) + [dict(r) for r in extra]
        rows.sort(key=lambda r: (r.get("created_at") or 0, str(r.get("id"))), reverse=True)
        rows = rows[: int(limit)]

    out = []
    missing = []
    for r in rows:
        row = _plain(dict(r))
        sha, where = row.pop("thumb_sha", None), row.pop("thumb_stored_in", None)
        # `creator` is what a card renders: the subject it already has, plus a name and a username
        # when the person has one. Nulls are honest - an unclaimed import has no byline yet.
        row["creator"] = {"sub": row.pop("owner_sub", None),
                          "name": row.pop("creator_name", None),
                          "username": row.pop("creator_username", None)}
        row["thumb_url"] = thumbs.url_for(sha, where)
        if not sha:
            missing.append(row["id"])
        out.append(row)
    # A Way published before thumbnails existed (or whose picture failed) gets one drawn now, in the background;
    # this page shows its text tile meanwhile.
    thumbs.ensure_soon(pool, missing)
    from app.services import way_tiers

    return await way_tiers.shown_prices(pool, out)     # what checkout charges, not the raw stored price
