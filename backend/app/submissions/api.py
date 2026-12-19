"""The calls every surface makes (HTTP routes in mcp_server/submission_routes.py, the MCP tools in server.py, the CLI),
so they cannot drift. Each returns plain JSON; a SubmissionError / RunError / LookupError message is what the person
reads.

Review runs right after a submit or a fix. It is awaited up to `wait` seconds; past that it keeps running in the
background and the answer says the steps are still `reviewing` (ask for the submission again).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Mapping, Optional

from app.api.http_range import ranged_response
from app.submissions import intake, public_catalog, review, runs, store

log = logging.getLogger(__name__)
REVIEW_WAIT = 90.0
_BACKGROUND: set[asyncio.Task] = set()


def preview(payload: Any) -> dict:
    return intake.preview(intake.parse(payload))


async def _refine_limit(pool: Any, owner_id: str) -> None:
    """A rewrite is one model call, so it has its own bucket: it stores nothing and runs no reviewer, so it must not
    spend the submission quota the person needs for the Way itself."""
    from datetime import timedelta

    from app.economy import constants as econ
    from app.services.governance import RateLimit, RateLimiter, RateLimitExceeded

    path = "goals/submissions/refine"
    limiter = RateLimiter(pool, limits={
        path: RateLimit(max_requests=econ.SUBMISSION_REFINE_RATE_LIMIT_MAX, window=timedelta(hours=1)),
    })
    try:
        await limiter.check_and_record(f"user:{owner_id}", path)
    except RateLimitExceeded as exc:
        raise intake.SubmissionError(f"too many rewrites; retry in {exc.retry_after_seconds}s") from exc


async def refine(pool: Any, owner_id: str, payload: Any, *, mode: str, instruction: str = "") -> dict:
    """Improve, specialize or abstract a draft (app/submissions/refine.py). Nothing is stored: the answer is shown and
    the person submits it through `submit`, so the normal review and limits apply to what they send."""
    from app.submissions import refine as refine_mod

    await _refine_limit(pool, owner_id)
    return await refine_mod.refine(payload, mode=mode, instruction=instruction)


async def _reviewed(pool: Any, submission_id: str, owner_id: str, wait: float) -> dict:
    task = asyncio.create_task(review.review_submission(pool, submission_id))
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=wait)
    except asyncio.TimeoutError:
        pass
    except Exception:  # noqa: BLE001 -- the submission is stored; review_pending() retries it
        log.exception("submission %s: review failed", submission_id)
    return await store.get(pool, submission_id, owner_id=owner_id)


async def _limit(pool: Any, owner_id: str) -> None:
    """Each submit or fix costs a reviewer call: the submit_way limits (per person per hour and per day, and one bucket for
    everyone). Checked before anything is written."""
    from datetime import timedelta

    from app.economy import constants as econ
    from app.services.governance import RateLimit, RateLimiter, RateLimitExceeded

    path = "goals/submissions"
    limiter = RateLimiter(pool, limits={
        path: RateLimit(max_requests=econ.SUBMISSION_RATE_LIMIT_MAX,
                        window=timedelta(hours=econ.SUBMISSION_RATE_LIMIT_WINDOW_HOURS)),
        path + "/day": RateLimit(max_requests=econ.SUBMISSION_DAILY_MAX, window=timedelta(days=1)),
        path + "/all": RateLimit(max_requests=econ.SUBMISSION_GLOBAL_HOURLY_MAX, window=timedelta(hours=1)),
    })
    try:
        await limiter.check_and_record(f"user:{owner_id}", path)
        await limiter.check_and_record(f"user:{owner_id}", path + "/day")
        await limiter.check_and_record("global:goal_submissions", path + "/all")
    except RateLimitExceeded as exc:
        raise intake.SubmissionError(f"too many submissions; retry in {exc.retry_after_seconds}s") from exc


async def submit(pool: Any, owner_id: str, payload: Any, *, wait: float = REVIEW_WAIT) -> dict:
    sub = intake.parse(payload)
    await _limit(pool, owner_id)
    stored = await store.submit(pool, owner_id, sub)
    out = await _reviewed(pool, stored["submission_id"], owner_id, wait)
    out["message"] = intake.preview(sub)["message"].replace("will be", "was")
    return out


async def fix_step(pool: Any, owner_id: str, submission_id: str, order: int, step: Any, *,
                   wait: float = REVIEW_WAIT) -> dict:
    # `inputs` is not part of the reviewed step (see fix_steps): take it out before parsing and write it afterwards, so
    # editing a step's inputs is not silently discarded.
    raw = dict(step) if isinstance(step, dict) else {}
    declared = raw.pop("inputs", None) if "inputs" in raw else None
    parsed = intake.parse({"goal": "-", "steps": [raw]}).steps[0]
    await _limit(pool, owner_id)
    await store.replace_step(pool, submission_id, owner_id, int(order), parsed)
    if declared is not None:
        await set_step_inputs(pool, owner_id, submission_id, int(order), declared)
    return await _reviewed(pool, submission_id, owner_id, wait)


async def fix_steps(pool: Any, owner_id: str, submission_id: str, steps: Any, *, wait: float = REVIEW_WAIT) -> dict:
    """Replace several steps at once ([{order, kind, title, description | prompt, locator}]) and review them together: what
    an AI rewrite (rewrite below) sends back once the person has read it. One limit check and one review for the lot."""
    if not isinstance(steps, list) or not steps:
        raise intake.SubmissionError("send the steps to change: [{order, kind, title, description | prompt, locator}]")
    parsed = []
    declared: dict[int, Any] = {}
    # Every step sent, not a prefix: `MAX_STEPS` is None now (intake.py), so slicing on it would either fail or, when it
    # was a number, drop fixes silently -- a person editing a long Way would see some steps unchanged with no reason.
    for raw in steps:
        if not isinstance(raw, dict):
            raise intake.SubmissionError("each step is an object with its order")
        try:
            order = int(raw.get("order"))
        except (TypeError, ValueError) as exc:
            raise intake.SubmissionError("each step needs its order (1, 2, ...)") from exc
        step = {k: v for k, v in raw.items() if k != "order"}
        # `inputs` is not part of the reviewed step, so `intake.parse` has nowhere to put it and used to drop it. Take it
        # out here and write it through the one writer below, or an author editing a step's inputs would be told it saved
        # and leave the OLD inputs in place (owner, 2026-12-02).
        if "inputs" in step:
            declared[order] = step.pop("inputs")
        try:
            parsed.append((order, intake.parse({"goal": "-", "steps": [step]}).steps[0]))
        except intake.SubmissionError as exc:
            raise intake.SubmissionError(f"step {order}: {exc}") from exc
    if await store.get(pool, submission_id, owner_id=owner_id) is None:
        raise LookupError("no submission of yours with that id")
    await _limit(pool, owner_id)
    for order, step in parsed:
        await store.replace_step(pool, submission_id, owner_id, order, step)
    # After the replace, so a refused fix never leaves inputs edited for a step that was not changed.
    for order, inputs in declared.items():
        await set_step_inputs(pool, owner_id, submission_id, order, inputs)
    return await _reviewed(pool, submission_id, owner_id, wait)


async def rewrite(pool: Any, owner_id: str, submission_id: str, instruction: str = "") -> dict:
    """kell rewrites the submission's steps from one sentence and the reviewer's reasons (submissions/rewrite.py). Nothing
    is stored: the answer is a proposal for the form, sent with fix_steps once the person agrees."""
    from app.submissions import rewrite as _rewrite

    sub = await store.get(pool, submission_id, owner_id=owner_id)
    if sub is None:
        raise LookupError("no submission of yours with that id")
    await _limit(pool, owner_id)
    return await _rewrite.propose(sub, instruction)


async def remove_step(pool: Any, owner_id: str, submission_id: str, order: int, *, wait: float = REVIEW_WAIT) -> dict:
    """Take a step out of a submission the person owns. Not rate-limited: removing a step costs no reviewer call of its
    own (the steps that remain are re-reviewed because the Way changed, which is the same review they would get anyway)."""
    await store.remove_step(pool, submission_id, owner_id, int(order))
    return await _reviewed(pool, submission_id, owner_id, wait)


async def suggestions(pool: Any, owner_id: str, submission_id: str) -> dict:
    """Better Ways for each rejected step, searched now rather than remembered (review.suggest_for_submission)."""
    from app.submissions import review

    return await review.suggest_for_submission(pool, submission_id, owner_id=owner_id)


async def get(pool: Any, owner_id: str, submission_id: str) -> dict:
    out = await store.get(pool, submission_id, owner_id=owner_id)
    if out is None:
        raise LookupError("no submission of yours with that id")
    out["pricing"] = await _pricing_for_parent(pool, out.get("parent_procedure_id"))
    return out


def _pricing_view(price_paise: Any, measured_runs: Any) -> dict:
    """What the author sees about the price. Derived, never typed (D3).

    `pricing` is the honest state while the sample runs that measure a Way are still going: the Way
    is free for those minutes, so the page says "pricing" rather than "free" and then charging.
    """
    runs = int(measured_runs or 0)
    if price_paise is None:
        return {"state": "pricing", "price_paise": None, "measured_runs": runs}
    price = int(price_paise)
    if price <= 0:
        return {"state": "free", "price_paise": 0, "measured_runs": runs}
    return {"state": "priced", "price_paise": price, "measured_runs": runs}


async def _pricing_for_parent(pool: Any, parent_id: Optional[str]) -> dict:
    """The price of the exact version this submission produced, or the reason there is none yet."""
    if not parent_id:
        return {"state": "not_approved", "price_paise": None, "measured_runs": 0}
    row = await pool.fetchrow(
        "SELECT price_paise, measured_runs FROM procedures WHERE id = $1::uuid AND t_invalid IS NULL",
        parent_id,
    )
    if row is None:
        return {"state": "not_approved", "price_paise": None, "measured_runs": 0}
    price_paise = row["price_paise"]
    if price_paise is None or int(price_paise) <= 0:
        try:
            from app.services import auto_price

            seeded = await auto_price.price_from_estimate(pool, str(parent_id))
            if seeded is not None:
                price_paise = seeded
            auto_price.ensure_soon(pool, str(parent_id))
        except Exception:  # noqa: BLE001
            pass
    return _pricing_view(price_paise, row["measured_runs"])


# Fields a stranger may see. Everything else in the row is either internal (ids that leak volume), the owner's
# identity, or review machinery that only makes sense to the person fixing it.
_PUBLIC_STEP_FIELDS = ("order", "kind", "title", "description", "prompt", "locator", "status",
                       "produces", "imports")


async def _price_and_licence(pool: Any, row: dict, viewer_id: Optional[str]) -> dict:
    """The version's price and THIS caller's licence (docs/procedure_billing.md §7.1).

    `price_paise` null/absent means free; `licence_status` is about the caller, so a signed-out
    reader is always "none". The price is read from the exact parent procedure row, never from
    the submission, so a later version cannot inherit an older price.
    """
    from app.services import procedure_billing

    parent = row.get("parent_procedure_id")
    if not parent or pool is None or not hasattr(pool, "fetchrow"):
        # The projection tests drive get_public with no database; a page with no pool is a page with no price.
        return {"price_paise": None, "price_currency": "INR",
                "purchase_status": "none", "licence_status": "none"}
    proc = await pool.fetchrow(
        "SELECT price_paise, price_currency, parameter_schema FROM procedures WHERE id::text = $1 AND t_invalid IS NULL",
        str(parent))
    if proc is None:
        return {"price_paise": None, "price_currency": "INR", "licence_status": "none"}
    price = proc["price_paise"]
    if price is not None and int(price) > 0:
        from app.services import way_tiers

        price = (await way_tiers.shown_prices(pool, [{"parent_procedure_id": parent, "price_paise": price}]))[0]["price_paise"]
    currency = proc["price_currency"] or "INR"
    purchase = "none"
    remaining = 0
    if price is not None and int(price) > 0 and viewer_id:
        purchase = await procedure_billing.purchase_status(
            pool, procedure_row_id=parent, buyer_user_id=viewer_id)
        remaining = await procedure_billing.runs_remaining(
            pool, procedure_row_id=parent, buyer_user_id=viewer_id)
    # The old field stays for clients that have not moved yet; "used" means the output was already
    # produced, so a new output needs a new purchase and the old field reads as "none".
    legacy = "purchased" if purchase == "paid" else ("refunded" if purchase == "refunded" else "none")
    return {"price_paise": price, "price_currency": currency,
            "purchase_status": purchase, "licence_status": legacy,
            "runs_remaining": remaining,
            # Declared inputs live on the procedure version, beside its price. Absent/empty = the Way takes nothing.
            "inputs": (proc["parameter_schema"] or {}).get("inputs", [])
            if isinstance(proc["parameter_schema"], dict) else []}


def _estimate_for(row: dict) -> dict:
    """The pre-run cost range for a submission's steps. Never raises: an estimate that breaks a page is worse than
    no estimate, and the page already renders an honest absence."""
    try:
        from app.submissions.cost_estimate import estimate_cost
        steps = [s for s in (row.get("steps") or []) if isinstance(s, dict)]
        if not steps:
            return {}
        return estimate_cost(steps).as_dict()
    except Exception:  # noqa: BLE001 -- an estimate must never take the page down
        return {}


async def _creator_info(pool: Any, owner_id: Optional[str]) -> Optional[dict]:
    """Public creator projection ({sub, display_name, username}); never exposes email or internal ids."""
    if not owner_id or pool is None or not hasattr(pool, "fetchrow"):
        return None
    try:
        row = await pool.fetchrow(
            """SELECT u.display_name, cp.username
                 FROM users u
                 LEFT JOIN contributor_profiles cp ON cp.user_id = u.id
                WHERE u.id::text = $1 OR u.external_subject = $1
                LIMIT 1""",
            str(owner_id),
        )
    except Exception:  # noqa: BLE001
        return {"sub": str(owner_id), "display_name": None, "username": None}
    if not row:
        return {"sub": str(owner_id), "display_name": None, "username": None}
    return {
        "sub": str(owner_id),
        "display_name": row.get("display_name"),
        "username": row.get("username"),
    }


async def _get_public_procedure(pool: Any, viewer_id: Optional[str], raw_id: str) -> Optional[dict]:
    """Fallback for S05 Ways published directly to `procedures` (id or `proc-<uuid>` from list_public),
    and for links carrying `procedures.id` (e.g. from recommendations) whose Way lives in `goal_submissions`."""
    if pool is None or not hasattr(pool, "fetchrow"):
        return None
    proc_id = raw_id[5:] if raw_id.startswith("proc-") else raw_id
    # If this procedure has an active goal_submission, resolve through get_public so the buyer gets its
    # full Way page (thumbnail, inputs, reviews, and Run button) instead of a 404 when body_md is NULL.
    try:
        sub = await pool.fetchrow(
            """SELECT id::text AS id FROM goal_submissions
                WHERE parent_procedure_id::text = $1 AND hidden_at IS NULL
                ORDER BY created_at DESC LIMIT 1""",
            str(proc_id),
        )
        if sub and sub.get("id") and str(sub["id"]) != str(raw_id):
            return await get_public(pool, viewer_id, str(sub["id"]))
    except Exception:  # noqa: BLE001
        pass
    try:
        proc = await pool.fetchrow(
            """SELECT id::text AS id, owner_id,
                      COALESCE(NULLIF(display_name, ''), NULLIF(goal, ''), name) AS goal_name,
                      COALESCE(display_description, goal, '') AS description,
                      approval_status, visibility, created_at, updated_at,
                      price_paise, price_currency
                 FROM procedures
                WHERE id::text = $1 AND t_invalid IS NULL AND body_md IS NOT NULL""",
            str(proc_id),
        )
    except Exception:  # noqa: BLE001
        return None
    if proc is None:
        return None
    proc = dict(proc)
    is_owner = bool(viewer_id and proc.get("owner_id") and str(proc["owner_id"]) == str(viewer_id))
    is_public = proc.get("approval_status") in ("approved", "ai_approved") and proc.get("visibility") == "public"
    if not (is_owner or is_public):
        return None
    billing = await _price_and_licence(pool, {"parent_procedure_id": proc["id"]}, viewer_id)
    created_at = proc.get("created_at")
    updated_at = proc.get("updated_at")
    return {
        "id": raw_id,
        "goal_name": proc.get("goal_name") or "Untitled Way",
        "description": proc.get("description") or "",
        "mode": "publish_way",
        "mode_label": "Published Way",
        "status": proc.get("approval_status") or "approved",
        "created_at": created_at.isoformat() if hasattr(created_at, "isoformat") else created_at,
        "updated_at": updated_at.isoformat() if hasattr(updated_at, "isoformat") else updated_at,
        "parent_procedure_id": proc["id"],
        "steps": [],
        "step_count": 0,
        **billing,
        "inputs": billing.get("inputs", []),
        "creator": await _creator_info(pool, proc.get("owner_id")),
        "can_edit_thumbnail": is_owner,
        "sample_run": await _sample_run_outcome(pool, proc["id"], creator_id=proc.get("owner_id")),
        "thumb_url": None,
    }


async def get_public(pool: Any, viewer_id: Optional[str], submission_id: str) -> Optional[dict]:
    """The Way as a buyer sees it (docs/procedure_outputs.md, docs/procedure_billing.md).

    A Way page is a sales page: it has to be readable by someone with no account, or nobody can decide to buy.
    So this returns a projection for a stranger — the goal, the description, the steps, the status — and NEVER
    the owner's id, the internal goal/procedure ids, or a rejected step's reason (which is feedback for the
    author, not information for the public).

    The owner still gets the full record: pass their subject as `viewer_id` and an owned submission is returned
    unprojected, so the author's own view is unchanged.
    """
    if str(submission_id).startswith("proc-"):
        return await _get_public_procedure(pool, viewer_id, str(submission_id))

    if viewer_id:
        owned = await store.get(pool, submission_id, owner_id=viewer_id)
        if owned is not None:
            owned = dict(owned)
            owned.update(await _price_and_licence(pool, owned, viewer_id))
            owned.update(await _thumb_view(pool, owned, owner=True))
            owned.update(await _hidden(pool, submission_id))
            owned["creator"] = await _creator_info(pool, owned.get("owner_id"))
            owned["can_edit_thumbnail"] = True
            owned["sample_run"] = await _sample_run_outcome(
                pool, owned.get("parent_procedure_id"), creator_id=owned.get("owner_id")
            )
            return owned

    row = await store.get(pool, submission_id, owner_id=None)
    if row is None:
        return await _get_public_procedure(pool, viewer_id, str(submission_id))
    # Only a published Way is public. A draft, a withdrawn one, or one still in review is the author's business.
    if row.get("status") not in ("approved", "ai_approved"):
        return None
    # Nor one hidden while kell's team reviews an objection (app/services/way_objections.py).
    if (await _hidden(pool, submission_id)).get("hidden"):
        return None

    # Price, licence and declared inputs are all about this exact procedure version (docs/procedure_billing.md
    # §7.1). `price_paise` null/absent means free; a signed-out reader is always "none"; no inputs = it takes nothing.
    billing = await _price_and_licence(pool, row, viewer_id)

    public = {
        "id": row["id"],
        "goal_name": row.get("goal_name"),
        "description": row.get("description") or "",
        "mode": row.get("mode"),
        "mode_label": row.get("mode_label"),
        "status": row.get("status"),
        "created_at": row.get("created_at"),
        "parent_procedure_id": row.get("parent_procedure_id"),
        # The steps are what a buyer pays for, so a stranger gets only how many there are (owner, 2026-12-04: "we don't
        # need to show the procedure here, why would people buy then"). The author sees them through the owned branch
        # above; a run shows its own step titles from the run itself.
        "steps": [],
        "step_count": len(row.get("steps") or []),
        **billing,
        "inputs": billing.get("inputs", []),
        # What this Way will probably cost to run, before anyone has run it: a RANGE, with its assumptions
        # (docs/pricingestimation.md §4). Absent once a run has measured the real figure.
        "cost_estimate": _estimate_for(row),
        "creator": await _creator_info(pool, row.get("owner_id")),
        "can_edit_thumbnail": False,
        "sample_run": await _sample_run_outcome(
            pool, row.get("parent_procedure_id"), creator_id=row.get("owner_id")
        ),
        **(await _thumb_view(pool, row, owner=False)),
    }
    return public


_REVIEW_STEP_RE = re.compile(
    r"\b(review|critique|audit|verify|verification|validate|validation|check|faults|rigor|rubric|grade|score|verdict|qa|edit\s+and\s+check|read\s+and\s+edit)\b",
    re.I,
)


def _classify_sample_text(text: str) -> tuple[str, str, str]:
    """Return `(kind, raw_content, html_doc)` for one step output."""
    kind = "markdown"
    html_doc = ""
    raw_content = text
    m_html = re.search(r"```html\s*\n([\s\S]*?)```", text, re.I)
    m_tex = re.search(r"```(?:latex|tex)\s*\n([\s\S]*?)```", text, re.I)
    m_json = re.search(r"```json\s*\n([\s\S]*?)```", text, re.I)
    m_csv = re.search(r"```csv\s*\n([\s\S]*?)```", text, re.I)
    html_cand = m_html.group(1).strip() if m_html else text
    tex_cand = m_tex.group(1).strip() if m_tex else text
    if re.match(r"^\s*(?:<!doctype\s+html\b|<html\b)", html_cand, re.I):
        kind = "html"
        html_doc = html_cand[:120_000]
        raw_content = html_doc
    elif re.match(r"^\s*\\documentclass\b", tex_cand):
        kind = "latex"
        raw_content = tex_cand[:120_000]
    elif m_json or (text.startswith(("{", "[")) and text.endswith(("}", "]"))):
        kind = "json"
        raw_content = (m_json.group(1).strip() if m_json else text)[:120_000]
    elif m_csv:
        kind = "csv"
        raw_content = m_csv.group(1).strip()[:120_000]
    else:
        raw_content = text[:120_000]
    return kind, raw_content, html_doc


def _pick_primary_sample_index(items: list[dict[str, Any]]) -> int:
    """Pick the primary deliverable to show first on `/way/[id]`.

    Multi-step Ways often end with a QA, verification, or peer-review step (e.g. a NeurIPS rigor review
    after writing the full research report, or a build report after generating LaTeX/HTML deliverables).
    Prefer the latest substantive non-review deliverable (prioritizing rich HTML/LaTeX or full reports)
    while keeping all other outputs switchable in the Canvas.
    """
    if len(items) <= 1:
        return 0
    non_review = [
        i for i, it in enumerate(items)
        if not _REVIEW_STEP_RE.search(str(it.get("title") or ""))
    ]
    pool = non_review if non_review else list(range(len(items)))
    # Prefer rich primary deliverables (html/latex) if any exist among non-review steps
    rich = [i for i in pool if items[i].get("output_kind") in ("html", "latex")]
    if rich:
        return rich[-1]
    # Otherwise prefer the latest substantive markdown/text deliverable (at least 40% of the longest non-review step)
    max_len = max(len(str(items[i].get("content") or "")) for i in pool)
    substantive = [
        i for i in pool
        if items[i].get("output_kind") != "json" and len(str(items[i].get("content") or "")) >= max(300, int(max_len * 0.4))
    ]
    if substantive:
        return substantive[-1]
    return pool[-1]


async def _extract_sample_run_dict(pool: Any, row: Any) -> Optional[dict[str, Any]]:
    live = dict(row)
    saved_outputs_json = live.get("outputs_json")
    if live.get("room_key"):
        try:
            from app.execution import way_runs as _wr

            snap = await _wr.kernel_snapshot(pool, live)
            if snap is not None:
                _wr.project_kernel(live, snap)
        except Exception:  # noqa: BLE001
            pass
    # Never let an empty kernel snapshot projection (e.g. `{}` or `"{}"`) wipe persisted `outputs_json`.
    def _non_empty_json_dict(raw: Any) -> bool:
        val = raw
        while isinstance(val, str):
            try:
                val = json.loads(val)
            except ValueError:
                return False
        return isinstance(val, dict) and len(val) > 0

    if not _non_empty_json_dict(live.get("outputs_json")) and _non_empty_json_dict(saved_outputs_json):
        live["outputs_json"] = saved_outputs_json
    raw_inputs = live.get("step_inputs")
    while isinstance(raw_inputs, str):
        try:
            raw_inputs = json.loads(raw_inputs)
        except ValueError:
            raw_inputs = {}
            break
    clean_inputs: dict[str, str] = {}
    if isinstance(raw_inputs, dict):
        for k, v in raw_inputs.items():
            if str(k).startswith("_"):
                continue
            label = re.sub(r"^\d+\.", "", str(k)).replace("_", " ").strip()
            if not label:
                continue
            if isinstance(v, dict):
                val = str(v.get("name") or "").strip()
            else:
                val = str(v or "").strip()
            if val and not val.startswith("bb:sha256/"):
                clean_inputs[label] = val[:240]
    raw_outputs = live.get("outputs")
    while isinstance(raw_outputs, str):
        try:
            raw_outputs = json.loads(raw_outputs)
        except ValueError:
            raw_outputs = []
            break

    deliverables: list[dict[str, Any]] = []
    if isinstance(raw_outputs, list) and raw_outputs:
        for idx, item in enumerate(raw_outputs):
            if not isinstance(item, dict):
                continue
            actor = str(item.get("actor") or "").lower()
            if actor == "human":
                continue
            txt = str(item.get("output") or item.get("text") or "").strip()
            if not txt or txt.startswith("bb:sha256/"):
                continue
            step_num = item.get("order") or (idx + 1)
            step_title = str(item.get("title") or f"Step {step_num}").strip()
            k, rc, hdoc = _classify_sample_text(txt)
            entry: dict[str, Any] = {
                "step": int(step_num) if str(step_num).isdigit() else idx + 1,
                "title": step_title[:100],
                "output_kind": k,
                "content": rc,
            }
            if hdoc:
                entry["html"] = hdoc
            if k == "latex":
                try:
                    # 1. Prefer a persisted `.pdf` artifact saved on this step.
                    step_arts = item.get("artifacts") if isinstance(item.get("artifacts"), list) else []
                    pdf_art = next(
                        (a for a in step_arts if isinstance(a, dict) and str(a.get("name") or "").lower().endswith(".pdf") and a.get("object_key")),
                        None,
                    )
                    if pdf_art:
                        from app.services import object_storage

                        store = object_storage.get_store()
                        if store is not None:
                            signed = await store.presign_get(str(pdf_art["object_key"]), ttl_seconds=3600)
                            if signed:
                                entry["pdf_url"] = signed
                    # 2. Otherwise use the cached/public compiled PDF URL if already compiled.
                    if "pdf_url" not in entry:
                        from app.services.latex_compiler import cached_pdf_url_for_source

                        cached_url = cached_pdf_url_for_source(rc, title=step_title)
                        if cached_url:
                            entry["pdf_url"] = cached_url
                except Exception:  # noqa: BLE001
                    pass
            deliverables.append(entry)

    if not deliverables:
        oj = live.get("outputs_json")
        while isinstance(oj, str):
            try:
                oj = json.loads(oj)
            except ValueError:
                oj = {}
                break
        if isinstance(oj, dict):
            input_keys_lower = {k.lower() for k in clean_inputs} | {k.lower().replace(" ", "_") for k in clean_inputs}
            step_entries: list[tuple[int, str, str]] = []
            for k, v in oj.items():
                if str(k).lower() in input_keys_lower or str(k).startswith("_"):
                    continue
                if isinstance(v, (dict, list)) and v:
                    s = json.dumps(v, ensure_ascii=False, indent=2).strip()
                elif isinstance(v, str):
                    s = v.strip()
                else:
                    s = ""
                if s and not s.startswith(("bb:sha256/", "bb://sha256/")):
                    m_num = re.match(r"^step_(\d+)", str(k))
                    ord_num = int(m_num.group(1)) if m_num else 999
                    step_entries.append((ord_num, str(k), s))
            step_entries.sort(key=lambda t: (t[0], t[1]))
            for ord_num, key_name, txt in step_entries:
                k, rc, hdoc = _classify_sample_text(txt)
                entry = {
                    "step": ord_num if ord_num != 999 else len(deliverables) + 1,
                    "title": key_name.replace("_", " ").title(),
                    "output_kind": k,
                    "content": rc,
                }
                if hdoc:
                    entry["html"] = hdoc
                if k == "latex":
                    try:
                        from app.services.latex_compiler import cached_pdf_url_for_source

                        cached_url = cached_pdf_url_for_source(rc, title=entry["title"])
                        if cached_url:
                            entry["pdf_url"] = cached_url
                    except Exception:  # noqa: BLE001
                        pass
                deliverables.append(entry)

    if not deliverables and not clean_inputs:
        return None

    primary_idx = _pick_primary_sample_index(deliverables) if deliverables else 0
    primary = deliverables[primary_idx] if deliverables else None
    kind = primary["output_kind"] if primary else "markdown"
    raw_content = primary["content"] if primary else ""
    html_doc = primary.get("html", "") if primary else ""
    preview = raw_content if kind != "html" else ""
    if kind == "html":
        plain = re.sub(r"<style[\s\S]*?</style>|<script[\s\S]*?</script>", " ", html_doc, flags=re.I)
        plain = re.sub(r"<[^>]+>", " ", plain)
        preview = re.sub(r"\s+", " ", plain).strip()
    return {
        "run_id": live["id"],
        "inputs": clean_inputs,
        "output_kind": kind,
        "preview": preview[:900],
        "content": raw_content,
        "html": html_doc or None,
        "outputs": deliverables,
        "primary_index": primary_idx,
        "finished_at": live["finished_at"].isoformat() if hasattr(live.get("finished_at"), "isoformat") else live.get("finished_at"),
    }


async def _sample_run_outcome(
    pool: Any,
    parent_procedure_id: Optional[str],
    *,
    creator_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Latest completed sample (or creator-verified) run's inputs and deliverables for the Way page."""
    if not parent_procedure_id or pool is None or not hasattr(pool, "fetchrow"):
        return None
    creator_aliases: list[str] = []
    cid = str(creator_id).strip() if creator_id else ""
    if cid:
        creator_aliases.append(cid)
        try:
            u = await pool.fetchrow(
                "SELECT id::text AS uid, external_subject FROM users WHERE id::text = $1 OR external_subject = $1 LIMIT 1",
                cid,
            )
            if u:
                for alias in (u.get("uid"), u.get("external_subject")):
                    if alias and str(alias).strip() and str(alias).strip() not in creator_aliases:
                        creator_aliases.append(str(alias).strip())
        except Exception:  # noqa: BLE001 -- test fakes without users table
            pass
    rows: list[Any] = []
    try:
        sql = """SELECT id::text AS id, room_id::text AS room_id, owner_id, room_key,
                        input, step_inputs, outputs, outputs_json, finished_at
                   FROM way_runs
                  WHERE procedure_row_id = $1::uuid
                    AND status IN ('done', 'verified')
                    AND (
                        owner_id = 'kell-sample-runs'
                        OR purpose = 'sample'
                        OR (cardinality($2::text[]) > 0 AND owner_id = ANY($2::text[]))
                    )
                  ORDER BY (owner_id = 'kell-sample-runs' OR purpose = 'sample') DESC,
                           (step_inputs ? '_source' AND step_inputs->>'_source' = 'author_example') DESC,
                           finished_at DESC NULLS LAST,
                           started_at DESC
                  LIMIT 5"""
        if hasattr(pool, "fetch"):
            rows = list(await pool.fetch(sql, str(parent_procedure_id), creator_aliases) or [])
        else:
            one = await pool.fetchrow(sql, str(parent_procedure_id), creator_aliases)
            rows = [one] if one else []
    except Exception:  # noqa: BLE001 -- older test fakes / schemas
        return None
    if not rows:
        return None
    fallback: Optional[dict[str, Any]] = None
    for row in rows:
        extracted = await _extract_sample_run_dict(pool, row)
        if not extracted:
            continue
        if extracted.get("outputs"):
            return extracted
        if fallback is None:
            fallback = extracted
    return fallback


async def _hidden(pool: Any, submission_id: str) -> dict:
    """{hidden, hidden_reason}: a Way taken off the catalogue while an objection is reviewed. Never takes the page down."""
    try:
        row = await pool.fetchrow("SELECT hidden_at, hidden_reason FROM goal_submissions WHERE id::text = $1",
                                  str(submission_id))
    except Exception:  # noqa: BLE001 -- not migrated yet: nothing is hidden
        return {"hidden": False}
    row = dict(row) if row else {}
    if not row.get("hidden_at"):
        return {"hidden": False}
    return {"hidden": True, "hidden_reason": row.get("hidden_reason") or "Hidden while our team reviews an objection."}


async def _thumb_view(pool: Any, row: dict, *, owner: bool) -> dict:
    """The Way's thumbnail (and, for its author, the state of their upload). Never takes the page down."""
    from app.services import way_thumbnails as thumbs

    try:
        # Slice 33 P0-3: Never trigger LLM+image-gen thumbnail pipelines on read paths; thumbnails are
        # generated once on approval (`review.py:983`) or explicit author regenerate.
        return await thumbs.view(pool, row["id"], owner=owner)
    except Exception:  # noqa: BLE001 -- e.g. the table is not migrated yet: the page shows its text tile
        return {"thumb_url": None}


async def mine(pool: Any, owner_id: str) -> list[dict]:
    rows = await store.list_for_owner(pool, owner_id)
    for row in rows:
        price_paise = row.pop("price_paise", None)
        measured_runs = row.pop("measured_runs", None)
        parent_id = row.get("parent_procedure_id")
        if (price_paise is None or int(price_paise) <= 0) and parent_id and row.get("status") in ("approved", "ai_approved"):
            try:
                from app.services import auto_price

                seeded = await auto_price.price_from_estimate(pool, str(parent_id))
                if seeded is not None:
                    price_paise = seeded
                auto_price.ensure_soon(pool, str(parent_id))
            except Exception:  # noqa: BLE001
                pass
        row["pricing"] = _pricing_view(price_paise, measured_runs)
    return rows


async def list_public(
    pool: Any,
    *,
    q: str = "",
    goal_id: str = "",
    limit: int = 12,
    offset: int = 0,
    cursor: Optional[str] = None,
) -> list[dict]:
    """The published-Ways catalogue: the same projection as one Way page, without per-caller licence state."""
    rows = await public_catalog.list_public(
        pool, q=q, goal_id=goal_id, limit=limit, offset=offset, cursor=cursor
    )
    out: list[dict] = []
    for row in rows:
        row = dict(row)
        row["mode_label"] = intake.MODE_LABEL.get(row.get("mode"), row.get("mode") or "")
        row["price_currency"] = row.get("price_currency") or "INR"
        row["step_count"] = int(row.get("steps") if row.get("steps") is not None else (row.get("step_count") or 0))
        out.append(row)
    return out


async def start_run(pool: Any, owner_id: str, submission_id: str, input: str = "", mode: str = "headless",
                    finder: Any = None, inputs: Any = None) -> dict:
    """Run a submission's approved Way on the Way executor (app/execution/way_runs.py). "headless" (the website: no
    session to hand steps to) has kell do every automated step; the MCP tool runs it in "session" mode.

    `inputs` is what the person supplies for the steps that declared any (a step's `inputs`, db/226), keyed
    `"{step}.{key}"` -- the same shape `way_runs.step_inputs` stores. The executor reads that column, never a live prompt,
    so a run cannot change its inputs after it starts.

    Before this took inputs, only a room could pass them: `way_runs.start()` accepted `step_inputs` but this call did not
    forward anything, so a Way started from `run_way` or the website ran with `{}` and every declared input reached its
    step blank. The required-check lives here rather than in the room path so all three callers refuse for the same
    reason (owner, 2026-12-01: "we want to take inputs, is that happening now?").
    """
    from app.execution import way_runs
    from app.services import room_runs

    row = await pool.fetchrow("SELECT status, parent_procedure_id::text AS parent FROM goal_submissions "
                              "WHERE id::text = $1", submission_id)
    if row is None:
        raise runs.RunError("no submission with that id")
    if row["status"] not in ("ai_approved", "approved") or not row["parent"]:
        raise runs.RunError(f"this Way is {row['status'].replace('_', ' ')}; only an approved Way runs")
    if (await _hidden(pool, submission_id)).get("hidden"):
        raise runs.RunError("this Way is hidden while our team reviews an objection; it cannot run until then")
    supplied = dict(inputs or {}) if isinstance(inputs, Mapping) else {}
    needed = await room_runs.inputs_needed(pool, submission_id=str(submission_id))
    # A file input outside a room. There is no room to read an upload from, so the caller supplies the bytes inline as
    # {name, b64} (the `run_way` tool documents this). It is normalised into the same {name, b64, sha256, size} shape
    # `resolve_supplied` produces for a room, so the executor has one thing to handle either way. A `{file_id}` is
    # refused by name: it belongs to a room, and guessing at one would write the wrong file.
    for ref, value in list(supplied.items()):
        if not isinstance(value, Mapping):
            continue
        if value.get("file_id") and not value.get("b64"):
            raise runs.RunError(f"{ref} is a room upload; outside a room, send its bytes as {{name, b64}}")
        if value.get("b64") and value.get("name"):
            import base64
            import hashlib

            from app.submissions import artifacts as art

            try:
                raw = base64.b64decode(str(value["b64"]), validate=True)
            except Exception as exc:  # noqa: BLE001 -- a bad payload is the caller's error, said plainly
                raise runs.RunError(f"{ref}: that is not valid base64") from exc
            supplied[ref] = {"name": art.safe_name(str(value["name"])), "b64": str(value["b64"]),
                             "sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}
    missing = room_runs.missing_required(needed, supplied)
    if missing:
        # Named as the person sees them, not as `2.topic`: the label is what the form showed them.
        by_ref = {f"{i['step']}.{i['key']}": i["label"] for i in needed}
        raise runs.RunError("this Way needs: " + ", ".join(by_ref.get(m, m) for m in missing))
    return await way_runs.start(pool, row["parent"], owner_id=owner_id, input=input, mode=mode, finder=finder,
                                step_inputs=supplied or None)


MAX_REPORT_BYTES = 30 * 1024 * 1024        # one report: the step's text plus its files, base64'd


async def report_step(pool: Any, owner_id: str, run_id: str, *, output: Any = None, failed: str = "",
                      files: Any = None) -> dict:
    """A session (the desktop app) did the step its run waits on: its output, or why it failed, and the files it
    wrote. Each file is [{name, b64}]; a name that is not a plain file name, bad base64 or an oversized file is a
    refusal of the whole report, so a half-stored step never happens."""
    import base64
    import binascii

    from app.execution import way_runs
    from app.submissions import artifacts as art

    decoded: list[tuple[str, bytes]] = []
    for f in files if isinstance(files, list) else []:
        if not isinstance(f, dict) or not isinstance(f.get("name"), str) or not isinstance(f.get("b64"), str):
            raise runs.RunError("each file is {name, b64}")
        try:
            data = base64.b64decode(f["b64"], validate=True)
        except (binascii.Error, ValueError) as exc:
            raise runs.RunError(f"{f['name']} is not valid base64") from exc
        if len(data) > art.MAX_ARTIFACT_BYTES:
            raise runs.RunError(f"{f['name']} is over the {art.MAX_ARTIFACT_BYTES // (1024 * 1024)} MB limit for one file")
        decoded.append((art.safe_name(f["name"]), data))
    if len(decoded) > art.MAX_ARTIFACTS_PER_STEP:
        raise runs.RunError(f"a step may hand back at most {art.MAX_ARTIFACTS_PER_STEP} files")
    return await way_runs.report(pool, run_id, owner_id=owner_id, output=output, failed=failed, files=decoded)


async def finish_step(pool: Any, owner_id: str, run_id: str, note: str = "", files: Any = None) -> dict:
    """The person did what the run waits on, or answered the question a step asked, with any files ([{name, b64}]).
    A run started before the Way executor continues on the older runner."""
    from app.execution import run_additions, way_runs

    try:
        return await way_runs.report(pool, run_id, owner_id=owner_id, done=True, note=note,
                                     given=files if isinstance(files, list) and files else None)
    except run_additions.AdditionError as exc:
        raise runs.RunError(str(exc)) from exc
    except LookupError:
        return await runs.finish_human_step(pool, run_id, owner_id=owner_id, note=note)


async def add_to_run(pool: Any, owner_id: str, run_id: str, text: str = "", files: Any = None) -> dict:
    """Anything the person adds to a running run: a note, files ([{name, b64}]), both."""
    from app.execution import run_additions, way_runs

    if files is not None and not isinstance(files, list):
        raise runs.RunError("files is a list of {name, b64}")
    try:
        return await way_runs.add(pool, run_id, owner_id=owner_id, text=str(text or ""), files=files)
    except run_additions.AdditionError as exc:
        raise runs.RunError(str(exc)) from exc


async def get_run(pool: Any, owner_id: str, run_id: str) -> dict:
    from app.execution import way_runs

    try:
        return await way_runs.get(pool, run_id, owner_id=owner_id)
    except LookupError:
        return await runs.get(pool, run_id, owner_id=owner_id)


async def my_runs(pool: Any, owner_id: str, *, open_only: bool = True) -> list[dict]:
    from app.execution import way_runs

    return await way_runs.mine(pool, owner_id, open_only=open_only)


async def related_ways(pool: Any, submission_id: str, *, limit: int = 12) -> dict[str, list[dict]]:
    """Ways related to this one, in two buckets the page labels separately.

    - **follows**: Ways that claim to apply after this one. There is no succession edge in the schema yet, so this
      is the honest approximation — another Way toward the same goal, or one published by the same author, that is
      not this Way. It is labelled "often done next", never "the next step", because kell cannot yet know.
    - **similar**: other published Ways toward the same goal.

    Both are discovery only. Nothing here is ranked by popularity: the ordering is the goal match, then recency.
    When those two buckets have fewer than `limit` items, recent published Ways fill the rest, labelled
    "another published Way", so the rail is useful instead of empty.
    """
    async def fetch(sql: str, *args, relation: str) -> list[dict]:
        try:
            rows = await pool.fetch(sql, *args)
        except Exception:  # noqa: BLE001 -- a rail that cannot read must not take the page down
            return []
        return [{"id": r["id"], "goal_name": r["goal_name"],
                 "description": r["description"] or "",
                 "price_paise": r["price_paise"],
                 "price_currency": r["price_currency"] or "INR",
                 "relation": relation,
                 "parent_procedure_id": r["parent"]} for r in rows]

    # The submission row and the "recent published Ways" fallback do not depend on each other; the two neighbour
    # lists do depend on the row. Each group is one round-trip instead of one per query: this rail is fetched on
    # every room switch, and the database is in another region, so each query pays the full latency.
    row, discover = await asyncio.gather(
        pool.fetchrow(
            """SELECT g.id::text AS id, g.goal_id::text AS goal_id, g.owner_id,
                      g.parent_procedure_id::text AS parent
               FROM goal_submissions g WHERE g.id::text = $1""", str(submission_id)),
        fetch(
            """SELECT g.id::text AS id, g.goal_name, g.description, p.price_paise,
                      p.price_currency, g.parent_procedure_id::text AS parent
               FROM goal_submissions g
               LEFT JOIN procedures p ON p.id = g.parent_procedure_id AND p.t_invalid IS NULL
               WHERE g.status IN ('approved', 'ai_approved') AND g.hidden_at IS NULL AND g.id <> $1::uuid
               ORDER BY g.created_at DESC LIMIT $2""",
            str(submission_id), int(limit), relation="another published Way"),
    )
    if row is None:
        return {"follows": [], "similar": []}

    similar, follows = await asyncio.gather(
        fetch(
            """SELECT g.id::text AS id, g.goal_name, g.description, p.price_paise,
                      p.price_currency, g.parent_procedure_id::text AS parent
               FROM goal_submissions g
               LEFT JOIN procedures p ON p.id = g.parent_procedure_id AND p.t_invalid IS NULL
               WHERE g.status IN ('approved', 'ai_approved') AND g.hidden_at IS NULL AND g.id <> $1::uuid
                 AND g.goal_id IS NOT DISTINCT FROM $2::uuid
               ORDER BY g.created_at DESC LIMIT $3""",
            str(submission_id), row["goal_id"], int(limit), relation="same Goal"),
        fetch(
            """SELECT g.id::text AS id, g.goal_name, g.description, p.price_paise,
                      p.price_currency, g.parent_procedure_id::text AS parent
               FROM goal_submissions g
               LEFT JOIN procedures p ON p.id = g.parent_procedure_id AND p.t_invalid IS NULL
               WHERE g.status IN ('approved', 'ai_approved') AND g.hidden_at IS NULL AND g.id <> $1::uuid AND g.owner_id = $2
               ORDER BY g.created_at DESC LIMIT $3""",
            str(submission_id), row["owner_id"], int(limit), relation="by the same author")
        if row["owner_id"] else [],
    )

    # One price query for every tile; the fallback fills whatever the two neighbour lists did not.
    from app.services import way_tiers

    await way_tiers.shown_prices(pool, [*similar, *follows, *discover], key="parent_procedure_id")
    seen = {r["id"] for r in similar} | {f["id"] for f in follows}
    follows = [f for f in follows if f["id"] not in {r["id"] for r in similar}]
    remaining = max(0, int(limit) - len(similar) - len(follows))
    similar.extend([d for d in discover if d["id"] not in seen][:remaining])

    # Every tile's thumbnail in one query; a tile without one stays a text tile (the page draws it).
    ids = [w["id"] for w in (*similar, *follows)]
    if ids:
        from app.services import way_thumbnails as thumbs
        try:
            rows = await pool.fetch(
                """SELECT DISTINCT ON (submission_id) submission_id::text AS id, sha256, stored_in
                   FROM way_thumbnails WHERE submission_id = ANY($1::uuid[]) AND status = 'ready'
                   ORDER BY submission_id, (source = 'custom') DESC, created_at DESC""", ids)
            by_id = {r["id"]: thumbs.url_for(r["sha256"], r["stored_in"]) for r in rows}
        except Exception:  # noqa: BLE001 -- no thumbnails is a text-only rail, not a broken page
            by_id = {}
        for w in (*similar, *follows):
            w["thumb_url"] = by_id.get(w["id"])

    return {"follows": follows, "similar": similar}


async def step_costs(pool: Any, submission_id: str) -> dict:
    """The Way's price split by step, so the page can show where the money goes and what a restart costs.

    A restart from step N re-runs only steps N..end, so the per-step split is what makes that restart priceable
    at all (`cost_estimate.per_step_prices` / `suffix_from`).
    """
    # A Way's steps live in goal_submission_steps (goal_submissions has no `steps` column). The existence check and
    # the rows do not depend on each other, so they are asked together: one round-trip, not two (the database is
    # remote and every query pays its latency).
    exists, rows = await asyncio.gather(
        pool.fetchval("SELECT 1 FROM goal_submissions WHERE id::text = $1", str(submission_id)),
        pool.fetch(
            """SELECT step_order AS "order", kind, title, prompt, description, locator, produces
               FROM goal_submission_steps WHERE submission_id::text = $1 ORDER BY step_order""", str(submission_id)),
    )
    if exists is None:
        raise intake.SubmissionError("no such Way", 404)
    steps = [dict(r) for r in rows]
    from app.submissions.cost_estimate import per_step_prices

    prices = per_step_prices([s for s in (steps or []) if isinstance(s, dict)])
    return {"steps": prices,
            "total_price_low_paise": round(sum(p["price_low_usd"] for p in prices) * 8400),
            "total_price_high_paise": round(sum(p["price_high_usd"] for p in prices) * 8400)}


async def set_step_inputs(pool: Any, owner_id: str, submission_id: str, order: int, inputs: Any) -> dict:
    """The author declares the inputs a step asks the buyer for.

    Prompts are frozen for the buyer (a run cannot change them), but inputs are exactly the part a person is meant to
    supply — so this is the author's editable surface, and the step's own `prompt` is untouched.
    """
    if inputs is not None and not isinstance(inputs, list):
        raise intake.SubmissionError("inputs must be a list (or null to declare none)")
    # One normaliser for the authoring route and the run (app/services/room_runs.py), so what an author saves is
    # exactly what the form is handed. Imported here to keep the module graph one-way.
    from app.services.room_runs import normalize_declared_input

    clean = []
    for item in inputs or []:
        if not isinstance(item, dict):
            raise intake.SubmissionError("each input must be an object")
        key = str(item.get("key") or "").strip()
        if not key or not re.match(r"^[a-zA-Z0-9_.-]{1,64}$", key):
            raise intake.SubmissionError("each input needs a key of letters, digits, dot, dash or underscore")
        try:
            one = normalize_declared_input(item)
        except ValueError as exc:
            raise intake.SubmissionError(str(exc)) from exc
        clean.append(one)
    owned = await pool.fetchval(
        "SELECT 1 FROM goal_submissions WHERE id::text = $1 AND owner_id = $2", str(submission_id), str(owner_id))
    if not owned:
        raise intake.SubmissionError("no such Way of yours", 404)
    import json as _json

    done = await pool.fetchval(
        """UPDATE goal_submission_steps SET inputs = $3::jsonb, updated_at = now()
           WHERE submission_id = $1::uuid AND step_order = $2 RETURNING 1""",
        str(submission_id), int(order), _json.dumps(clean) if clean else None)
    if not done:
        raise intake.SubmissionError(f"this Way has no step {order}", 404)
    return {"order": int(order), "inputs": clean}


async def cancel_run(pool: Any, owner_id: str, run_id: str) -> dict:
    from app.execution import way_runs

    return await way_runs.report(pool, run_id, owner_id=owner_id, cancel=True)


# ------------------------------------------------------------------------- downloading what a run produced

async def _run_artifacts(pool: Any, run_id: str, owner_id: str) -> tuple[dict, list[dict]]:
    """(the run, the files it produced), after checking the caller may read them.

    Two checks, in this order and both refusal-first: the run must be the caller's own, and its Way must be one they
    hold a licence for (a free Way passes). Only then are keys read out of the run — a stranger's run id must not
    reveal even a filename.
    """
    from app.execution.way_runs import _stored_artifacts
    from app.services import procedure_billing

    row = await pool.fetchrow(
        # `way_runs` has no submission_id column: a run points at the procedures row it executes (`procedure_row_id`)
        # and at the room it belongs to. Selecting a name that does not exist made this raise UndefinedColumnError
        # for EVERY download, so no file a Way produced could ever be fetched (2026-11-23).
        "SELECT procedure_row_id::text AS procedure_row_id, room_id::text AS room_id, owner_id, outputs "
        "FROM way_runs WHERE id = $1::uuid",
        str(run_id))
    if row is None:
        raise LookupError("no run with that id")
    if str(row["owner_id"] or "") != str(owner_id or "") or not procedure_billing._uuid(owner_id):
        raise LookupError("no run with that id")          # the same answer as a missing run: no probing
    # The licence is bought against the procedures row, which is what the run itself carries.
    if not await procedure_billing.may_download(pool, procedure_row_id=str(row["procedure_row_id"]),
                                                buyer_user_id=owner_id, run_id=str(run_id)):
        raise ProcedureNotPurchased(0, "INR")
    return {"room_id": row["room_id"]}, _stored_artifacts(row["outputs"])


async def _way_price_row(pool: Any, submission_id: str) -> str:
    """The procedures row id a submission runs, which is what a licence is bought against."""
    found = await pool.fetchval(
        "SELECT parent_procedure_id::text FROM goal_submissions WHERE id = $1::uuid", str(submission_id))
    return str(found or submission_id)


async def _artifact_bytes(artifact: dict) -> bytes:
    from app.services.object_storage import get_store

    store = get_store()
    if store is None:
        raise LookupError("the files for this run are not in storage")
    return await store.get(artifact["object_key"])


async def _signed_or_bytes(artifact: dict, *, filename: Optional[str] = None,
                           ttl_seconds: int = 300) -> Optional[str]:
    """A URL for these bytes if the store can sign one, else None (the caller proxies).

    The object-storage doc's rule (`docs/procedure_outputs.md` §4): a gated file is not streamed through FastAPI.
    Callers must have finished the licence check before calling this -- a signed URL is a capability, not an ACL.
    """
    from app.services.object_storage import get_store

    store = get_store()
    if store is None:
        raise LookupError("the files for this run are not in storage")
    try:
        return await store.presign_get(artifact["object_key"], ttl_seconds=ttl_seconds, filename=filename)
    except Exception:  # noqa: BLE001 -- an unavailable signer degrades to proxying, it does not fail the download
        return None


def _redirect(url: str, request: Any) -> Any:
    from starlette.responses import RedirectResponse

    from app.mcp_server.room_routes import cors_headers

    # 302, not 307: browsers re-issue GET, and the target is signed for exactly one method.
    return RedirectResponse(url, status_code=302, headers={**cors_headers(request), "Cache-Control": "no-store"})


async def download_artifact(pool: Any, owner_id: str, run_id: str, name: str, request: Any) -> Any:
    """One file, forced as a download (never rendered on kell's origin)."""
    from starlette.responses import Response

    from app.mcp_server.room_routes import cors_headers
    from app.submissions import artifacts as art

    try:
        _, files = await _run_artifacts(pool, run_id, owner_id)
    except LookupError as exc:
        return Response(str(exc), status_code=404, headers=cors_headers(request))
    except ProcedureNotPurchased:
        return Response("buy this Way before downloading its output", status_code=402,
                        headers=cors_headers(request))
    wanted = art.safe_name(name)
    match = next((a for a in files if a.get("name") == wanted), None)
    if match is None:
        return Response("this run produced no file with that name", status_code=404, headers=cors_headers(request))
    # `?mode=view` returns the bytes inline for the page's file reader. A redirect to a presigned URL cannot be read
    # by fetch(): the storage host sends no CORS headers for a cross-origin read, so "View" would fail silently.
    # A text artefact is small (MAX_ARTIFACT_BYTES), the licence was checked above, and no-store keeps it private.
    viewing = (request.query_params.get("mode") or "") == "view" if hasattr(request, "query_params") else False
    if viewing:
        data = await _artifact_bytes(match)
        # Files stored before the sandbox path applied the document rule are still JSON inside a `.md` (no backfill:
        # legacy rows stay as they are). The view is a reading aid, so the same rule is applied when the bytes are
        # read: the canvas shows the document, while the stored file and a download keep their exact bytes.
        # Prose is re-written, so its byte offsets are no longer the file's: a rendered text is sent whole. A video, a
        # PDF or an image is sent exactly as stored, which is what lets a browser seek it (Range, S02 §3.7).
        media = match.get("media_type") or "text/plain"
        if not _is_prose(media, match.get("name") or wanted):
            return ranged_response(data, header=request.headers.get("range"), media_type=media, headers={
                **cors_headers(request), "Cache-Control": "private, no-store",
                "Content-Disposition": "inline",   # read in place, not saved
                "X-Content-Type-Options": "nosniff",
            })
        data = art.document_bytes(data, match.get("name") or wanted)
        return Response(data, media_type=media, headers={
            **cors_headers(request), "Cache-Control": "private, no-store",
            "Content-Disposition": "inline",   # read in place, not saved
            "X-Content-Type-Options": "nosniff",
        })
    # Licence checked above. For non-browser clients (no Origin header), redirect to presigned storage.
    # For browser `fetch()` downloads (Origin header present), stream the bytes directly with CORS headers:
    # a 302 to S3/R2 fails with `TypeError: Failed to fetch` because the storage host sends no CORS headers.
    has_origin = bool(getattr(request, "headers", None) and request.headers.get("origin"))
    signed = None if has_origin else await _signed_or_bytes(match, filename=wanted)
    if signed:
        return _redirect(signed, request)
    data = await _artifact_bytes(match)
    # The licence check has already run (`_run_artifacts`), so a range narrows a response the caller may read — it is
    # never a way in. Every download says `Accept-Ranges`, so a client that asks for a slice of a video gets a `206`.
    return ranged_response(data, header=request.headers.get("range"),
                           media_type=match.get("media_type") or "application/octet-stream", headers={
        **cors_headers(request), "Content-Disposition": art.content_disposition(wanted),
        "Cache-Control": "private, max-age=0, must-revalidate",   # a paid file is never cached publicly
    })


def _is_prose(media_type: str, name: str) -> bool:
    """Whether a rendered file is re-written (and so has no meaningful byte offsets to range over)."""
    kind = (media_type or "").lower().split(";")[0].strip()
    return kind.startswith("text/") or kind in ("application/json", "application/javascript") or \
        name.lower().endswith((".md", ".markdown", ".txt", ".csv", ".json", ".tex"))


async def download_artifacts_zip(pool: Any, owner_id: str, run_id: str, request: Any) -> Any:
    """Every file the run produced, as one archive — what makes a multi-file Way feel like a finished thing.

    A ZIP is the one download still proxied when presigning works: signing each part would leave the browser
    fetching N objects to build an archive it cannot read. Its ceiling (60 files × 8 MB) is bounded and rare,
    unlike an every-download 10 MB stream.
    """
    from starlette.responses import Response

    from app.mcp_server.room_routes import cors_headers
    from app.submissions import artifacts as art

    try:
        run, files = await _run_artifacts(pool, run_id, owner_id)
    except LookupError as exc:
        return Response(str(exc), status_code=404, headers=cors_headers(request))
    except ProcedureNotPurchased:
        return Response("buy this Way before downloading its output", status_code=402,
                        headers=cors_headers(request))
    if not files:
        return Response("this run produced no files", status_code=404, headers=cors_headers(request))
    got: list[tuple[str, bytes]] = []
    for a in files:
        got.append((a.get("name") or "output.txt", await _artifact_bytes(a)))
    name = art.safe_name(f"{str(run_id)[:8]}-output.zip")
    return Response(art.zip_artifacts(got), media_type="application/zip", headers={
        **cors_headers(request), "Content-Disposition": art.content_disposition(name),
        "Cache-Control": "private, max-age=0, must-revalidate",
    })


from app.services.procedure_billing import ProcedureNotPurchased  # the paid-Way gate's named refusal

ERRORS = (intake.SubmissionError, runs.RunError, LookupError, ProcedureNotPurchased)
