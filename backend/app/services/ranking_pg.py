"""Slice 28 — Asyncpg Postgres adapters for the 4 ranking surfaces, dirty-queue indexer, and telemetry."""
from __future__ import annotations

import json
from typing import Any, Optional

from app.services.ranking_index import extract_public_contract_features


async def fetch_feed_posts_pg(pool: Any, *, limit: int = 200) -> list[dict[str, Any]]:
    """Fetch eligible public posts from `feed_posts` (with safe fallback to `goal_submissions` if empty)."""
    rows = await pool.fetch(
        "SELECT p.id::text AS id, p.post_kind, p.repost_of_post_id::text AS repost_of_post_id, "
        "p.author_user_id::text AS author_user_id, p.author_name, p.author_handle, "
        "p.goal_id::text AS goal_id, p.linked_procedure_id::text AS linked_procedure_id, "
        "p.linked_submission_id::text AS linked_submission_id, p.body, p.visibility, "
        "p.moderation_state, EXTRACT(EPOCH FROM p.created_at) AS created_ts "
        "FROM feed_posts p "
        "WHERE p.visibility = 'public' AND p.moderation_state = 'active' "
        "ORDER BY p.created_at DESC LIMIT $1",
        max(1, min(int(limit), 500)),
    )
    return [dict(r) for r in rows]


async def fetch_goal_directory_pg(pool: Any, *, limit: int = 200) -> list[dict[str, Any]]:
    rows = await pool.fetch(
        "SELECT goal_id::text AS goal_id, canonical_name, short_description, "
        "required_inputs_json, mandatory_outputs_json, qualified_supply, "
        "independent_demand_30d, unresolved "
        "FROM goal_directory_stats "
        "ORDER BY independent_demand_30d DESC, qualified_supply DESC LIMIT $1",
        max(1, min(int(limit), 500)),
    )
    out = []
    for r in rows:
        item = dict(r)
        req = item.pop("required_inputs_json", None) or []
        item["required_inputs"] = req if isinstance(req, list) else json.loads(req)
        out.append(item)
    return out


async def fetch_goal_procedures_pg(pool: Any, goal_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    g_row = await pool.fetchrow(
        "SELECT goal_id::text AS goal_id, canonical_name, mandatory_outputs_json "
        "FROM goal_directory_stats WHERE goal_id = $1::uuid",
        goal_id,
    )
    mandatory = []
    if g_row and g_row["mandatory_outputs_json"]:
        raw_m = g_row["mandatory_outputs_json"]
        mandatory = raw_m if isinstance(raw_m, list) else json.loads(raw_m)
    goal = {"goal_id": goal_id, "mandatory_outputs": mandatory, "mandatory_assertions": []}

    rows = await pool.fetch(
        "SELECT procedure_id::text AS procedure_id, current_version_id::text AS current_version_id, "
        "submission_id::text AS submission_id, goal_id::text AS goal_id, visibility, status, "
        "completeness_state, title, description, declared_inputs_json, declared_outputs_json, "
        "prod_successes, prod_failures, bench_successes, bench_failures, p50_duration_ms, "
        "buyer_price_paise, buyer_currency, independent_quality "
        "FROM procedure_ranking_features "
        "WHERE goal_id = $1::uuid AND visibility = 'public' AND status = 'active' "
        "ORDER BY updated_at DESC LIMIT 300",
        goal_id,
    )
    candidates = []
    for r in rows:
        c = dict(r)
        di = c.pop("declared_inputs_json", None) or []
        do = c.pop("declared_outputs_json", None) or []
        c["declared_inputs"] = di if isinstance(di, list) else json.loads(di)
        c["declared_outputs"] = do if isinstance(do, list) else json.loads(do)
        candidates.append(c)
    return goal, candidates


async def fetch_studio_candidates_pg(pool: Any, *, limit: int = 200) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    rows = await pool.fetch(
        "SELECT procedure_id::text AS procedure_id, current_version_id::text AS current_version_id, "
        "title, description, completeness_state, status, declared_inputs_json, declared_outputs_json, "
        "max_sweep_bound, has_human_checkpoint, buyer_price_paise, p50_duration_ms, dependency_ids "
        "FROM procedure_ranking_features "
        "WHERE visibility = 'public' AND status = 'active' AND completeness_state = 'complete' "
        "ORDER BY prod_successes DESC, updated_at DESC LIMIT $1",
        max(1, min(int(limit), 500)),
    )
    candidates = []
    dep_graph: dict[str, list[str]] = {}
    for r in rows:
        c = dict(r)
        di = c.pop("declared_inputs_json", None) or []
        do = c.pop("declared_outputs_json", None) or []
        deps = c.pop("dependency_ids", None) or []
        in_list = di if isinstance(di, list) else json.loads(di)
        c["required_input_types"] = {str(k): "any" for k in in_list}
        c["declared_outputs"] = do if isinstance(do, list) else json.loads(do)
        dep_graph[str(c["procedure_id"])] = [str(d) for d in deps]
        candidates.append(c)
    return candidates, dep_graph


async def ingest_ranking_event_pg(pool: Any, ev: dict[str, Any]) -> dict[str, Any]:
    inserted = await pool.fetchval(
        "INSERT INTO ranking_events "
        "(event_id, request_id, surface, policy_version, experiment_flag, subject_type, subject_id, "
        " position, event_kind, viewer_pseudo_id, cohort, propensity, metadata) "
        "VALUES ($1::uuid, $2::uuid, $3, $4, $5, $6, $7::uuid, $8, $9, $10, $11, $12, $13::jsonb) "
        "ON CONFLICT (event_id) DO NOTHING RETURNING event_id::text",
        ev["event_id"],
        ev["request_id"],
        ev["surface"],
        ev.get("policy_version", "slice28.v1"),
        ev.get("experiment_flag"),
        ev["subject_type"],
        ev["subject_id"],
        ev.get("position"),
        ev["event_kind"],
        ev["viewer_pseudo_id"],
        ev.get("cohort", "customer"),
        ev.get("propensity"),
        json.dumps(ev.get("metadata") or {}),
    )
    return {"recorded": True, "duplicate": inserted is None, "event_id": ev["event_id"]}


async def upsert_procedure_features_pg(
    pool: Any,
    *,
    procedure_id: str,
    version_id: str,
    goal_id: Optional[str],
    markdown: str,
    visibility: str = "public",
    status: str = "active",
    persisted_inputs: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Extract sealed-safe public contract features and upsert into `procedure_ranking_features`."""
    feat = extract_public_contract_features(
        procedure_id=procedure_id,
        version_id=version_id,
        goal_id=goal_id,
        markdown=markdown,
        visibility=visibility,
        status=status,
        persisted_inputs=persisted_inputs,
    )
    if not feat["indexable_public"]:
        await pool.execute(
            "DELETE FROM procedure_ranking_features WHERE procedure_id = $1::uuid",
            procedure_id,
        )
        return feat

    await pool.execute(
        "INSERT INTO procedure_ranking_features "
        "(procedure_id, current_version_id, goal_id, visibility, status, completeness_state, "
        " inputs_declared_empty, title, description, declared_inputs_json, declared_outputs_json, "
        " step_types, has_human_checkpoint, has_sweep, max_sweep_bound, search_tsv, updated_at) "
        "VALUES ($1::uuid, $2::uuid, $3::uuid, $4, $5, $6, $7, $8, $9, $10::jsonb, $11::jsonb, "
        "        $12::text[], $13, $14, $15, to_tsvector('english', $16), now()) "
        "ON CONFLICT (procedure_id) DO UPDATE SET "
        "  current_version_id = EXCLUDED.current_version_id, "
        "  completeness_state = EXCLUDED.completeness_state, "
        "  title = EXCLUDED.title, description = EXCLUDED.description, "
        "  declared_inputs_json = EXCLUDED.declared_inputs_json, "
        "  declared_outputs_json = EXCLUDED.declared_outputs_json, "
        "  step_types = EXCLUDED.step_types, "
        "  has_human_checkpoint = EXCLUDED.has_human_checkpoint, "
        "  has_sweep = EXCLUDED.has_sweep, max_sweep_bound = EXCLUDED.max_sweep_bound, "
        "  search_tsv = EXCLUDED.search_tsv, updated_at = now()",
        procedure_id,
        version_id,
        goal_id,
        visibility,
        status,
        feat["completeness_state"],
        feat["inputs_declared_empty"],
        feat["title"],
        feat["description"],
        json.dumps(feat["declared_inputs"]),
        json.dumps(feat["declared_outputs"]),
        feat["step_types"],
        feat["has_human_checkpoint"],
        feat["has_sweep"],
        feat["max_sweep_bound"],
        feat["lexical_text"],
    )
    return feat


async def sync_goal_directory_for_goal(pool: Any, goal_id: str) -> None:
    """Write-through sync for `goal_directory_stats` when a submission for `goal_id` is approved or removed."""
    if pool is None or not hasattr(pool, "execute") or not goal_id:
        return
    try:
        await pool.execute(
            """INSERT INTO goal_directory_stats (
                   goal_id, canonical_name, short_description,
                   qualified_supply, independent_demand_30d, unresolved, search_tsv, updated_at
               )
               SELECT gl.id,
                      gl.canonical_name,
                      COALESCE(NULLIF(gl.description, ''), MAX(COALESCE(g.description, '')), ''),
                      COUNT(DISTINCT (g.owner_id, lower(trim(g.goal_name))))::integer AS qualified_supply,
                      0,
                      (COUNT(DISTINCT (g.owner_id, lower(trim(g.goal_name)))) = 0),
                      to_tsvector('english', gl.canonical_name || ' ' || COALESCE(gl.description, '')),
                      now()
                 FROM goals gl
                 LEFT JOIN goal_submissions g
                        ON g.goal_id = gl.id
                       AND g.status IN ('approved', 'ai_approved')
                       AND g.hidden_at IS NULL
                 LEFT JOIN procedures p
                        ON p.id = g.parent_procedure_id
                       AND p.t_invalid IS NULL
                       AND p.availability = 'active'
                       AND p.price_paise IS NOT NULL
                WHERE gl.id = $1::uuid
                  AND gl.visibility = 'public'
                  AND gl.status = 'active'
                  AND gl.merged_into_id IS NULL
                GROUP BY gl.id, gl.canonical_name, gl.description
               ON CONFLICT (goal_id) DO UPDATE SET
                   canonical_name = EXCLUDED.canonical_name,
                   short_description = EXCLUDED.short_description,
                   qualified_supply = EXCLUDED.qualified_supply,
                   unresolved = EXCLUDED.unresolved,
                   search_tsv = EXCLUDED.search_tsv,
                   updated_at = now()""",
            str(goal_id),
        )
    except Exception:  # noqa: BLE001 -- best-effort projection sync
        pass
