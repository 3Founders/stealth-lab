"""Storing a submission: every step its own goal and one-step Way, kept out of retrieval until approved.

A step's goal is an existing public goal with the same name when there is one (so a step approved once is one more Way
for that goal), else a new goal private to the submitter. Each step's Way is written by the real writer
(`capture_procedure`) as `submitted`, quarantined and private: retrieval reads only active Ways, so it never returns
them. review.py publishes them when they pass.

A human step's Way is bound to `runtime: human`: the general plan executor has no executor for it and fails loudly, so
no model ever stands in for the person; app/submissions/runs.py is what pauses on it.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any, Optional

from app.submissions.intake import Step, Submission, SubmissionError

log = logging.getLogger(__name__)

PROVENANCE = "system_pending_review"
CREATED_BY = "goal_submission"
RUN_MODEL = "deepseek-v4.1-flash"


def _judge_mode() -> str:
    """The goal writer's own identity pass is exact-name only: matching.py has already decided (retrieve, rerank, judge)."""
    return "none"


_CHECK_EXPR_READY = False


async def _ensure_check_expr(conn: Any) -> None:
    global _CHECK_EXPR_READY
    if _CHECK_EXPR_READY:
        return
    try:
        await conn.execute("ALTER TABLE goal_submission_steps ADD COLUMN IF NOT EXISTS check_expr TEXT")
        await conn.execute("ALTER TABLE goal_submission_steps ADD COLUMN IF NOT EXISTS input_bindings JSONB")
        _CHECK_EXPR_READY = True
    except Exception:  # noqa: BLE001
        pass


def step_binding(step: Step) -> Optional[dict]:
    """How a step's Way is executed (services/source_locators.py binding)."""
    if step.kind == "human":
        return {"kind": "runtime", "runtime": "human"}
    params = {"prompt": step.prompt} if step.prompt else {}
    loc = step.locator or {}
    kind, value = loc.get("type"), loc.get("value")
    if kind == "url":
        return {"kind": "http_api", "http_api": "web_fetch", "endpoint": value, "parameters": params}
    if kind == "tool":
        return {"kind": "tool", "tool": value, "parameters": params}
    if kind == "script":
        return {"kind": "command", "command": value, "locator": {"uri": value}, "parameters": params}
    if kind == "file":
        return {"kind": "model", "model": RUN_MODEL, "locator": {"path": value}, "parameters": params}
    return {"kind": "model", "model": RUN_MODEL, "parameters": params}


def step_record(step: Step, submission_id: str) -> dict:
    """The one step of a step's Way, as procedures.steps stores it."""
    source = {"source_id": f"goal_submission:{submission_id}", "anchor": f"step-{step.order}", "granularity": "section"}
    if step.locator and step.locator["type"] == "url":
        source["uri"] = step.locator["value"]
    rec: dict[str, Any] = {"order": 1, "actor": "human" if step.kind == "human" else "ai", "title": step.title,
                           "source_locator": source, "binding": step_binding(step)}
    if step.description:
        rec["instruction"] = step.description
    if step.prompt:
        rec["prompt"] = step.prompt
    if step.locator:
        rec["locator"] = step.locator
    if step.produces:
        rec["produces"] = step.produces        # the file(s) this step hands back (db/222, submissions/artifacts.py)
    return rec


async def resolve_goal(pool: Any, name: str, *, owner_id: str, description: str = "") -> tuple[dict, bool, dict]:
    """-> (goal {id, canonical_name, home_shard_id}, publish, match). The public goal matching.py judges to be the same
    goal, else a new goal private to the submitter (published when its Way is approved). Global goal names are
    unique, so the same name already held by a goal nobody has had approved yet (this person's or someone else's) is
    that goal: `publish` is true for it too, and whichever Way is approved first makes it public (without the other
    person's description, see review._publish_goal)."""
    from app.services.goals import GoalQualityRejected, find_or_create_goal
    from app.submissions.matching import match_goal

    match = await match_goal(pool, name, description)
    if match["goal"] is not None:
        return match["goal"], False, _match_record(match)
    try:
        made = await find_or_create_goal(
            pool, canonical_name=name, scope_type="global", provenance=PROVENANCE, description=description or None,
            owner_id=owner_id, visibility="private", created_from="goal_submission", created_by=CREATED_BY,
            judge_mode="none", on_unavailable="create")
    except GoalQualityRejected as exc:
        raise SubmissionError(f"goal {name!r}: {exc}") from exc
    row = await pool.fetchrow("SELECT home_shard_id, visibility::text AS visibility FROM goals WHERE id = $1::uuid",
                              made["id"])
    return ({"id": str(made["id"]), "canonical_name": made.get("canonical_name") or name,
             "home_shard_id": row["home_shard_id"]},
            bool(made.get("created")) or row["visibility"] != "public", _match_record(match))


def _match_record(match: dict) -> dict:
    goal = match.get("goal") or {}
    out = {"decision": match["decision"], "goal": goal.get("canonical_name"), "reason": match.get("reason", ""),
           "candidates": match.get("candidates", [])[:8], "relations": match.get("relations", [])}
    if match.get("possible_duplicate"):
        out["possible_duplicate"] = match["possible_duplicate"]
    return out


async def write_step_way(pool: Any, submission_id: str, step: Step, *, owner_id: str) -> dict:
    """The step's goal and its quarantined one-step Way. -> {goal_id, created_goal, procedure_row_id}."""
    from app.services.goals import normalize_goal_name
    from app.services.procedures import capture_procedure

    goal, created, match = await resolve_goal(pool, step.title, owner_id=owner_id,
                                              description=step.description or step.prompt)
    mode = _judge_mode()
    cache = {("global", None, normalize_goal_name(step.title), mode): goal}   # the Way achieves exactly this goal
    out = await capture_procedure(
        pool, name=step.title, goal=step.title, steps=[step_record(step, submission_id)],
        provenance=PROVENANCE, created_by=CREATED_BY, owner_id=owner_id, visibility="private",
        scope_type="global", availability="quarantined", goal_cache=cache, judge_mode=mode,
        source_locator={"source_id": f"goal_submission:{submission_id}", "anchor": f"step-{step.order}"},
        display_description=step.description or step.prompt or None,
        domain_payload={"goal_submission": submission_id, "step_order": step.order, "actor": step.kind})
    await pool.execute("UPDATE procedures SET approval_status = 'submitted' WHERE id = $1::uuid", out["id"])
    return {"goal_id": goal["id"], "created_goal": created, "procedure_row_id": str(out["id"]), "goal_match": match}


async def link_specializes(pool: Any, child_goal_id: str, specializes: str, *, owner_id: str) -> Optional[str]:
    """Persist `(child SPECIALIZES parent)` in goal_relations. `specializes` is a Goal id or a Goal name (an unknown
    name becomes a new private Goal, like any submitted Goal). Self-loops and cycles are refused (returns None).
    -> the parent Goal id when the edge now exists."""
    import uuid as _uuid

    ref = (specializes or "").strip()
    if not ref:
        return None
    try:
        parent_id = str(_uuid.UUID(ref))
        if await pool.fetchval("SELECT id FROM goals WHERE id = $1::uuid", parent_id) is None:
            return None
    except ValueError:
        parent, _, _ = await resolve_goal(pool, ref, owner_id=owner_id)
        parent_id = parent["id"]
    child_id = str(child_goal_id)
    if parent_id == child_id:
        return None
    # A cycle if the parent is already below the child (the child is an ancestor of the parent).
    cyc = await pool.fetchval(
        """WITH RECURSIVE down(goal_id, depth) AS (
               SELECT r.specific_goal_id, 1 FROM goal_relations r
                WHERE r.abstract_goal_id = $1::uuid AND r.relation_type = 'SPECIALIZES' AND r.status <> 'rejected'
               UNION
               SELECT r.specific_goal_id, down.depth + 1 FROM down
                 JOIN goal_relations r ON r.abstract_goal_id = down.goal_id
                  AND r.relation_type = 'SPECIALIZES' AND r.status <> 'rejected'
                WHERE down.depth < 20)
           SELECT 1 FROM down WHERE goal_id = $2::uuid LIMIT 1""", child_id, parent_id)
    if cyc:
        return None
    await pool.execute(
        """INSERT INTO goal_relations (
               specific_goal_id, abstract_goal_id, relation_type, status, provenance,
               scope_type, decided_by, decided_at, decision_metadata
           )
           VALUES (
               $1::uuid, $2::uuid, 'SPECIALIZES', 'accepted', 'submission_specializes',
               'global', $3, now(), '{"source":"submission_specializes"}'::jsonb
           )
           ON CONFLICT (specific_goal_id, abstract_goal_id, relation_type)
           DO UPDATE SET
               status = 'accepted',
               scope_type = COALESCE(goal_relations.scope_type, 'global'),
               decided_by = COALESCE(NULLIF(BTRIM(goal_relations.decided_by), ''), EXCLUDED.decided_by),
               decided_at = COALESCE(goal_relations.decided_at, now()),
               decision_metadata = COALESCE(NULLIF(goal_relations.decision_metadata, '{}'::jsonb), EXCLUDED.decision_metadata),
               updated_at = now()""",
        child_id,
        parent_id,
        str(owner_id or "submission_specializes"),
    )
    return parent_id


async def submit(pool: Any, owner_id: str, sub: Submission) -> dict:
    """Store a parsed submission. -> {submission_id, mode, steps: [...]}. Nothing is reviewed here (review.py)."""
    if not owner_id:
        raise SubmissionError("sign in to kell to submit a goal")
    goal, created, match = await resolve_goal(pool, sub.goal, owner_id=owner_id, description=sub.description)
    if sub.specializes:
        try:
            await link_specializes(pool, goal["id"], sub.specializes, owner_id=owner_id)
        except SubmissionError:
            raise
        except Exception:       # the edge is an enrichment; a failure must not lose the submission
            log.warning("specializes edge for goal %s failed", goal["id"], exc_info=True)
    submission_id = str(await pool.fetchval(
        """INSERT INTO goal_submissions (owner_id, goal_id, goal_name, description, created_goal, mode, goal_match)
           VALUES ($1, $2::uuid, $3, $4, $5, $6, $7::jsonb) RETURNING id""",
        # ::jsonb wants JSON text, not a Python dict (see the note in goals.py: the same bug broke every Way submission).
        owner_id, goal["id"], sub.goal, sub.description, created, sub.mode, json.dumps(match)))
    if sub.forked_from_id and sub.forked_from_id != submission_id:
        try:
            exists = await pool.fetchval(
                "SELECT id::text FROM goal_submissions WHERE id = $1::uuid", sub.forked_from_id)
            if exists:
                await pool.execute(
                    "UPDATE goal_submissions SET forked_from_id = $2::uuid WHERE id = $1::uuid",
                    submission_id, exists)
                await pool.execute(
                    """INSERT INTO procedure_relations
                         (source_submission_id, relation_type, target_submission_id, created_by)
                       VALUES ($1::uuid, 'FORKED_FROM', $2::uuid, $3)
                       ON CONFLICT DO NOTHING""",
                    submission_id, exists, owner_id)
        except Exception:
            log.warning("FORKED_FROM edge for submission %s -> %s failed", submission_id, sub.forked_from_id, exc_info=True)
    await _ensure_check_expr(pool)
    steps = []
    for step in sub.steps:
        way = await write_step_way(pool, submission_id, step, owner_id=owner_id)
        await pool.execute(
            """INSERT INTO goal_submission_steps (submission_id, step_order, kind, title, description, prompt, locator,
                                                  goal_id, created_goal, procedure_row_id, goal_match, produces,
                                                  step_coord, sweep, model_name, harness, inputs, check_expr,
                                                  input_bindings)
               VALUES ($1::uuid, $2, $3, $4, $5, $6, $7::jsonb, $8::uuid, $9, $10::uuid, $11::jsonb, $12::jsonb,
                       $13, $14, $15, $16, $17::jsonb, $18, $19::jsonb)""",
            submission_id, step.order, step.kind, step.title, step.description, step.prompt,
            step.locator, way["goal_id"], way["created_goal"],     # the pool's jsonb codec encodes it; None -> NULL
            way["procedure_row_id"], json.dumps(way["goal_match"]),
            json.dumps(step.produces) if step.produces else None,
            step.coord, step.sweep, step.model, step.harness,
            json.dumps(step.inputs) if step.inputs else None,
            step.check,
            step.input_bindings or None)
        steps.append({**step.as_dict(), **way, "status": "reviewing"})
    return {"submission_id": submission_id, "goal_id": goal["id"], "goal_match": match, "mode": sub.mode,
            "status": "reviewing",
            "steps": steps}


async def replace_step(pool: Any, submission_id: str, owner_id: str, order: int, step: Step) -> dict:
    """The submitter changes one step, rejected or approved: its old Way is retired, a new one written, and the step
    goes back to review. The other steps are left alone. The whole Way gets its new version when the review passes
    (review.settle), or leaves retrieval if it fails."""
    row = await pool.fetchrow(
        """SELECT s.id, s.status, s.procedure_row_id::text AS procedure_row_id, s.revision, s.goal_id::text AS goal_id
           FROM goal_submission_steps s JOIN goal_submissions g ON g.id = s.submission_id
           WHERE s.submission_id = $1::uuid AND s.step_order = $2 AND g.owner_id = $3""", submission_id, order, owner_id)
    if row is None:
        raise SubmissionError(f"no step {order} in a submission of yours with that id")
    step.order = order
    way = await write_step_way(pool, submission_id, step, owner_id=owner_id)
    async with pool.acquire() as conn, conn.transaction():
        if row["procedure_row_id"]:
            await conn.execute("UPDATE procedures SET t_invalid = now(), approval_status = 'rejected' "
                               "WHERE id = $1::uuid AND t_invalid IS NULL", row["procedure_row_id"])
        await _ensure_check_expr(conn)
        await conn.execute(
            """UPDATE goal_submission_steps SET kind = $2, title = $3, description = $4, prompt = $5, locator = $6::jsonb,
                      goal_id = $7::uuid, created_goal = $8, procedure_row_id = $9::uuid, goal_match = $10::jsonb,
                      produces = $11::jsonb, step_coord = $12, sweep = $13, model_name = $14, harness = $15,
                      inputs = $16::jsonb, check_expr = $17, input_bindings = $18::jsonb,
                      status = 'reviewing',
                      reason = '', checks = '{}', reviewer = '', reviewed_at = NULL, revision = revision + 1,
                      updated_at = now()
               WHERE id = $1""",
            row["id"], step.kind, step.title, step.description, step.prompt,
            step.locator, way["goal_id"], way["created_goal"],
            way["procedure_row_id"], way["goal_match"],
            json.dumps(step.produces) if step.produces else None,
            step.coord, step.sweep, step.model, step.harness,
            json.dumps(step.inputs) if step.inputs else None,
            step.check,
            step.input_bindings or None)
        if row["goal_id"] and row["goal_id"] != way["goal_id"]:
            await _retire_unused_goal(conn, row["goal_id"], owner_id)
        kinds = [r["kind"] for r in await conn.fetch(
            "SELECT kind FROM goal_submission_steps WHERE submission_id = $1::uuid", submission_id)]
        from app.submissions.intake import mode_of

        await conn.execute("UPDATE goal_submissions SET status = 'reviewing', mode = $2, updated_at = now() "
                           "WHERE id = $1::uuid", submission_id, mode_of(kinds))
    return {**step.as_dict(), **way, "status": "reviewing", "revision": row["revision"] + 1}


async def remove_step(pool: Any, submission_id: str, owner_id: str, order: int) -> dict:
    """The submitter takes one step out of a submission. Its own Way is retired, the steps after it move up one so the
    numbering stays 1..n, the mode is worked out again (a submission can stop being Human+AI when its last human step
    goes), and what is left goes back to review: a Way that lost a step is not the Way that was approved.
    A submission cannot be emptied: the last step stays, because a Way with no steps is not a Way.
    The parent Way is quarantined like a changed step's (review.settle does the same when a change fails review)."""
    row = await pool.fetchrow(
        """SELECT s.id, s.procedure_row_id::text AS procedure_row_id, s.goal_id::text AS goal_id
           FROM goal_submission_steps s JOIN goal_submissions g ON g.id = s.submission_id
           WHERE s.submission_id = $1::uuid AND s.step_order = $2 AND g.owner_id = $3""", submission_id, order, owner_id)
    if row is None:
        raise SubmissionError(f"no step {order} in a submission of yours with that id")
    count = await pool.fetchval("SELECT count(*) FROM goal_submission_steps WHERE submission_id = $1::uuid", submission_id)
    if (count or 0) <= 1:
        raise SubmissionError("a Way needs at least one step; change this one instead of removing it")
    async with pool.acquire() as conn, conn.transaction():
        if row["procedure_row_id"]:
            await conn.execute("UPDATE procedures SET t_invalid = now(), approval_status = 'rejected' "
                               "WHERE id = $1::uuid AND t_invalid IS NULL", row["procedure_row_id"])
        await conn.execute("DELETE FROM goal_submission_steps WHERE id = $1", row["id"])
        # Close the gap: everything after the removed step moves up one, in order, so no two rows collide in between.
        await conn.execute(
            """UPDATE goal_submission_steps SET step_order = step_order - 1
               WHERE submission_id = $1::uuid AND step_order > $2""", submission_id, order)
        if row["goal_id"]:
            await _retire_unused_goal(conn, row["goal_id"], owner_id)
        kinds = [r["kind"] for r in await conn.fetch(
            "SELECT kind FROM goal_submission_steps WHERE submission_id = $1::uuid ORDER BY step_order", submission_id)]
        from app.submissions.intake import mode_of

        # The Way as a whole no longer matches what was approved: quarantine it, as a failed change would.
        await conn.execute(
            """UPDATE procedures SET availability = 'quarantined', t_invalid = now()
               WHERE id = (SELECT parent_procedure_id FROM goal_submissions WHERE id = $1::uuid)
                 AND t_invalid IS NULL""", submission_id)
        await conn.execute(
            """UPDATE goal_submissions SET parent_procedure_id = NULL, status = 'reviewing', mode = $2, updated_at = now()
               WHERE id = $1::uuid""", submission_id, mode_of(kinds))
    return await _plain_submission(pool, submission_id)


async def _plain_submission(pool: Any, submission_id: str) -> dict:
    """What get() returns, without the owner filter: the caller has already checked who is asking."""
    out = await get(pool, submission_id)
    if out is None:
        raise SubmissionError("the submission is gone")
    return out


async def _retire_unused_goal(conn: Any, goal_id: str, owner_id: str) -> None:
    """A fixed step moved to another goal: the goal it left is retired when this person made it, it never went public,
    and nothing else uses it (no live Way, no other submission or step)."""
    await conn.execute(
        """UPDATE goals g SET t_invalid = now() WHERE g.id = $1::uuid AND g.t_invalid IS NULL
             AND g.visibility <> 'public' AND g.owner_id = $2 AND g.created_from = 'goal_submission'
             AND NOT EXISTS (SELECT 1 FROM procedures p WHERE p.achieves_goal_id = g.id AND p.t_invalid IS NULL)
             AND NOT EXISTS (SELECT 1 FROM goal_submission_steps s WHERE s.goal_id = g.id)
             AND NOT EXISTS (SELECT 1 FROM goal_submissions s WHERE s.goal_id = g.id)""",
        goal_id, owner_id)
    await conn.execute("UPDATE goal_search_index SET status = 'merged' WHERE goal_id = $1::uuid AND EXISTS "
                       "(SELECT 1 FROM goals WHERE id = $1::uuid AND t_invalid IS NOT NULL)", goal_id)


async def get(pool: Any, submission_id: str, *, owner_id: Optional[str] = None) -> Optional[dict]:
    """One submission and its steps (each with its state and the reason it was rejected). owner_id limits it to the
    submitter's own; None is the reviewer's view."""
    sub = await pool.fetchrow(
        """SELECT id::text AS id, owner_id, goal_id::text AS goal_id, goal_name, description, mode, status,
                  parent_procedure_id::text AS parent_procedure_id, goal_match, created_at, updated_at, notified_at
           FROM goal_submissions WHERE id = $1::uuid AND ($2::text IS NULL OR owner_id = $2)""",
        submission_id, owner_id)
    if sub is None:
        return None
    await _ensure_check_expr(pool)
    steps = await pool.fetch(
        # `inputs` is selected so an author can READ BACK what they declared. It was written but never returned, so
        # GET /v1/goals/submissions/{id} showed no inputs at all and there was no way to check a save had landed.
        """SELECT step_order AS "order", step_coord AS coord, sweep, model_name AS model, harness,
                  check_expr AS "check", input_bindings,
                  kind, title, description, prompt, locator, produces, inputs,
                  goal_id::text AS goal_id,
                  procedure_row_id::text AS procedure_row_id, goal_match, status, reason, reviewer, revision, reviewed_at
           FROM goal_submission_steps WHERE submission_id = $1::uuid ORDER BY step_order""", submission_id)
    out = _plain(dict(sub))
    out["mode_label"] = {"fully_human": "Fully Human", "human_ai": "Human+AI", "fully_ai": "Fully AI"}[out["mode"]]
    plain_steps = []
    for s in steps:
        ps = _plain(dict(s))
        rb = ps.get("input_bindings")
        for _ in range(2):
            if isinstance(rb, str) and rb.strip():
                try:
                    rb = json.loads(rb)
                except ValueError:
                    break
            else:
                break
        if isinstance(rb, dict):
            ps["input_bindings"] = rb
        plain_steps.append(ps)
    out["steps"] = plain_steps
    return out


async def list_for_owner(pool: Any, owner_id: str, limit: int = 200) -> list[dict]:
    from app.services import way_thumbnails as thumbs

    rows = await pool.fetch(
        f"""SELECT g.id::text AS id, g.goal_name, g.description, g.mode, g.status, g.created_at,
                   g.hidden_at, g.parent_procedure_id::text AS parent_procedure_id,
                   max(p.price_paise) AS price_paise, max(p.measured_runs) AS measured_runs,
                   count(s.*) AS steps, count(s.*) FILTER (WHERE s.status = 'rejected') AS rejected,
                   th.thumb_sha, th.thumb_stored_in, th.thumb_source
            FROM goal_submissions g
            LEFT JOIN goal_submission_steps s ON s.submission_id = g.id
            LEFT JOIN procedures p ON p.id = g.parent_procedure_id AND p.t_invalid IS NULL
            {thumbs.ACTIVE_LATERAL}
            WHERE (
                  g.owner_id = $1
                  OR g.owner_id IN (
                      SELECT u.external_subject FROM users u WHERE u.id::text = $1 AND u.external_subject IS NOT NULL
                      UNION
                      SELECT u.id::text FROM users u WHERE u.external_subject = $1
                  )
            ) AND g.status <> 'withdrawn'
            GROUP BY g.id, th.thumb_sha, th.thumb_stored_in, th.thumb_source
            HAVING count(s.*) > 0 OR g.status IN ('reviewing', 'approved', 'ai_approved')
            ORDER BY g.created_at DESC LIMIT $2""", owner_id, limit)
    out = []
    for r in rows:
        item = _plain(dict(r))
        sha = item.pop("thumb_sha", None)
        where = item.pop("thumb_stored_in", None)
        item["thumb_url"] = thumbs.url_for(sha, where) if sha else None
        out.append(item)
    return out


async def update_listing(
    pool: Any,
    submission_id: str,
    owner_id: str,
    *,
    description: Optional[str] = None,
    hidden: Optional[bool] = None,
) -> dict:
    """Update creator-editable listing fields (description, catalog visibility) without re-reviewing frozen steps."""
    row = await pool.fetchrow(
        "SELECT id::text AS id, description, hidden_at FROM goal_submissions WHERE id = $1::uuid AND owner_id = $2",
        submission_id, owner_id)
    if row is None:
        raise SubmissionError("no such Way owned by you")
    new_desc = row["description"] if description is None else str(description).strip()[:4000]
    if hidden is None:
        await pool.execute(
            "UPDATE goal_submissions SET description = $2, updated_at = now() WHERE id = $1::uuid",
            submission_id, new_desc)
    elif hidden:
        await pool.execute(
            """UPDATE goal_submissions
                  SET description = $2, hidden_at = COALESCE(hidden_at, now()),
                      hidden_reason = 'creator_unlisted', updated_at = now()
                WHERE id = $1::uuid""",
            submission_id, new_desc)
    else:
        await pool.execute(
            """UPDATE goal_submissions
                  SET description = $2, hidden_at = NULL, hidden_reason = NULL, updated_at = now()
                WHERE id = $1::uuid""",
            submission_id, new_desc)
    updated = await pool.fetchrow(
        "SELECT id::text AS id, goal_name, description, hidden_at, updated_at FROM goal_submissions WHERE id = $1::uuid",
        submission_id)
    return _plain(dict(updated))


async def withdraw(pool: Any, submission_id: str, owner_id: str) -> dict:
    """Soft-delete (withdraw) a creator's Way/procedure while keeping its Goal and all graph edges intact.

    Never deletes `goals`, `goal_relations` (SPECIALIZES), `procedure_relations` (FORKED_FROM),
    or historical `way_runs`; only marks the submission withdrawn and retires its procedures from retrieval.
    """
    row = await pool.fetchrow(
        "SELECT id::text AS id, parent_procedure_id::text AS parent_procedure_id "
        "FROM goal_submissions WHERE id = $1::uuid AND owner_id = $2",
        submission_id, owner_id)
    if row is None:
        raise SubmissionError("no such Way owned by you")
    async with pool.acquire() as conn, conn.transaction():
        if row["parent_procedure_id"]:
            await conn.execute(
                "UPDATE procedures SET availability = 'quarantined', t_invalid = COALESCE(t_invalid, now()) "
                "WHERE id = $1::uuid AND t_invalid IS NULL",
                row["parent_procedure_id"])
        await conn.execute(
            """UPDATE procedures SET availability = 'quarantined', t_invalid = COALESCE(t_invalid, now())
               WHERE id IN (
                   SELECT procedure_row_id FROM goal_submission_steps
                   WHERE submission_id = $1::uuid AND procedure_row_id IS NOT NULL
               ) AND t_invalid IS NULL""",
            submission_id)
        await conn.execute(
            """UPDATE goal_submissions
                  SET status = 'withdrawn',
                      hidden_at = COALESCE(hidden_at, now()),
                      hidden_reason = 'creator_deleted',
                      updated_at = now()
                WHERE id = $1::uuid""",
            submission_id)
    try:
        from app.submissions import public_catalog
        public_catalog._PUBLIC_CACHE.clear()
    except Exception:  # noqa: BLE001
        pass
    return {"id": submission_id, "status": "withdrawn"}


def _plain(row: dict) -> dict:
    for k, v in list(row.items()):
        if hasattr(v, "isoformat"):
            row[k] = v.isoformat()
        elif isinstance(v, str) and k in ("locator", "produces"):
            row[k] = json.loads(v)
    return row
