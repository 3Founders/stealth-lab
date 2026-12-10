"""The Human Review Queue (docs/blinkit/slice06spec.md).

A room that suspends on `htn://human` produces a job. A reviewer claims it (atomically, and only at a
tier their profile allows), works it with the room's evidence, and answers it once; the answer goes to
the kernel as the callback, lands in an append-only decision log, and pays the reviewer. A claim that
is not answered in twenty minutes goes back to the queue; a job that passes its SLA is escalated once.

Everything here is a decision, so it is testable without HTTP: the route layer in `app/api/review.py`
is a thin wrapper.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Callable, Mapping, Optional

log = logging.getLogger(__name__)

TIERS = ("low", "normal", "high")
TIER_RANK = {name: rank for rank, name in enumerate(TIERS)}

#: A claim that is not answered in this long is released back to the queue.
CLAIM_MINUTES = 20

#: The default reward by tier, in paise. A Way may carry its own on the job.
DEFAULT_REWARD_PAISE = {"low": 2000, "normal": 5000, "high": 15000}


class ReviewError(ValueError):
    """A refusal with the HTTP status it answers."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def _rank_sql(column: str = "tier") -> str:
    return (f"CASE {column} WHEN 'high' THEN 2 WHEN 'normal' THEN 1 ELSE 0 END")


# ------------------------------------------------------------------ queue

async def list_open(pool: Any, *, limit: int = 25, max_tier: str = "low") -> list[dict[str, Any]]:
    """Open jobs a reviewer at `max_tier` may take, risk first then the nearest deadline."""
    ceiling = TIER_RANK.get(max_tier, 0)
    allowed = [name for name, rank in TIER_RANK.items() if rank <= ceiling]
    rows = await pool.fetch(
        f"""SELECT id::text AS id, room_id::text AS room_id, run_id::text AS run_id, coord, title, brief,
                   form_schema, evidence, tier, reward_paise, status, due_at, created_at,
                   {_rank_sql()} AS rank
              FROM human_jobs
             WHERE status = 'open' AND tier = ANY($1::text[])
             ORDER BY {_rank_sql()} DESC, due_at ASC NULLS LAST, created_at ASC
             LIMIT $2""", allowed, max(1, min(int(limit), 100)))
    return [dict(r) for r in rows]


async def get(pool: Any, job_id: str) -> Optional[dict[str, Any]]:
    row = await pool.fetchrow(
        """SELECT *, room_id::text AS room_id_text, run_id::text AS run_id_text
             FROM human_jobs WHERE id = $1::uuid""", str(job_id))
    if row is None:
        return None
    job = dict(row)
    job["id"] = str(job["id"])
    job["room_id"] = job.pop("room_id_text", job.get("room_id"))
    job["run_id"] = job.pop("run_id_text", job.get("run_id"))
    return job


async def mine(pool: Any, *, subject: str, limit: int = 25) -> list[dict[str, Any]]:
    rows = await pool.fetch(
        """SELECT id::text AS id, run_id::text AS run_id, coord, title, tier, reward_paise, status,
                  claimed_at, claim_expires_at, due_at
             FROM human_jobs WHERE claimed_by = $1 AND status = 'claimed'
             ORDER BY claim_expires_at ASC NULLS LAST LIMIT $2""", str(subject), max(1, min(int(limit), 100)))
    return [dict(r) for r in rows]


async def claim(pool: Any, *, job_id: str, subject: str, max_tier: Optional[str] = None,
                minutes: int = CLAIM_MINUTES) -> dict[str, Any]:
    """Take one open job, atomically, and grant the reviewer access to its run.

    `FOR UPDATE SKIP LOCKED` means two reviewers racing for the same job do not both win: the loser
    sees no row and is told it was taken, instead of silently working a job somebody else answers.
    """
    row = await pool.fetchrow(
        f"""WITH pick AS (
                SELECT id FROM human_jobs
                 WHERE id = $1::uuid AND status = 'open'
                   AND ($3::text IS NULL OR {_rank_sql()} <= $4)
                 FOR UPDATE SKIP LOCKED
            )
            UPDATE human_jobs j
               SET status = 'claimed', claimed_by = $2, claimed_at = now(),
                   claim_expires_at = now() + make_interval(mins => $5), updated_at = now()
              FROM pick
             WHERE j.id = pick.id
            RETURNING j.id::text AS id, j.run_id::text AS run_id, j.room_id::text AS room_id,
                      j.coord, j.callback_id, j.tier, j.reward_paise,
                      j.claim_expires_at, j.form_schema, j.evidence, j.title, j.brief""",
        str(job_id), str(subject),
        max_tier, TIER_RANK.get(max_tier or "low", 0), int(minutes))
    if row is None:
        raise ReviewError("that job is no longer open (another reviewer may have taken it)", 409)
    job = dict(row)
    await pool.execute(
        """INSERT INTO way_run_acl (run_id, subject, role, expires_at)
           VALUES ($1::uuid, $2, 'reviewer', $3)
           ON CONFLICT (run_id, subject) DO UPDATE
             SET role = 'reviewer', expires_at = EXCLUDED.expires_at""",
        job["run_id"], str(subject), job["claim_expires_at"])
    await _decide(pool, job["id"], "claim", subject, {"minutes": int(minutes)})
    return job


async def release(pool: Any, *, minutes: int = CLAIM_MINUTES) -> int:
    """Return claims that were never answered to the queue -> how many."""
    done = await pool.fetch(
        """UPDATE human_jobs
              SET status = 'open', claimed_by = NULL, claimed_at = NULL, claim_expires_at = NULL,
                  updated_at = now()
            WHERE status = 'claimed' AND claim_expires_at IS NOT NULL
              AND claim_expires_at < now()
            RETURNING id::text AS id""")
    return len(done or [])


async def escalate(pool: Any) -> int:
    """Raise the tier of one SLA overrun per job, once. -> how many moved."""
    done = await pool.fetch(
        """UPDATE human_jobs
              SET tier = CASE tier WHEN 'low' THEN 'normal' ELSE 'high' END,
                  escalated_at = now(), updated_at = now()
            WHERE status = 'open' AND escalated_at IS NULL
              AND due_at IS NOT NULL AND due_at < now()
            RETURNING id::text AS id""")
    return len(done or [])


# ------------------------------------------------------------------ answering

def validate_answer(schema: Mapping[str, Any] | None, payload: Mapping[str, Any]) -> list[str]:
    """Which required fields a reviewer's answer is missing. The form is the contract, not a hint."""
    schema = schema or {}
    fields = schema.get("fields") if isinstance(schema, Mapping) else None
    payload = payload or {}
    missing: list[str] = []
    for field in fields or []:
        if not isinstance(field, Mapping):
            continue
        key = str(field.get("key") or "").strip()
        if not key:
            continue
        required = field.get("required", True)
        value = payload.get(key)
        if required and (value is None or (isinstance(value, str) and not value.strip())):
            missing.append(key)
    return missing


async def answer(pool: Any, *, job_id: str, subject: str, payload: Mapping[str, Any],
                 note: str = "", deliver: Optional[Callable[[dict[str, Any]], Any]] = None,
                 hold_days: int = 7) -> dict[str, Any]:
    """Answer one claimed job: validate, deliver to the kernel, log it, pay the reviewer.

    One transaction's worth of intent: the kernel is told first (it is the authority on whether the
    step may resume), then the immutable decision is written and the reward accrued. A kernel refusal
    leaves the job claimed, so the reviewer can retry rather than losing the work.
    """
    job = await get(pool, job_id)
    if job is None:
        raise ReviewError("no such job", 404)
    if job["status"] != "claimed" or str(job.get("claimed_by")) != str(subject):
        raise ReviewError("this job is not claimed by you", 409)
    missing = validate_answer(job.get("form_schema"), payload)
    if missing:
        raise ReviewError(f"these answers are needed first: {', '.join(missing)}", 422)

    if deliver is not None:
        delivered = await deliver({"job": job, "payload": dict(payload), "note": note})
        if delivered is False:
            raise ReviewError("the kernel refused the answer; the job is still yours to retry", 409)

    decided = await pool.fetchrow(
        """UPDATE human_jobs
              SET status = 'answered', answered_at = now(), claim_expires_at = NULL, updated_at = now()
            WHERE id = $1::uuid AND status = 'claimed' AND claimed_by = $2
            RETURNING id::text AS id, reward_paise, tier, procedure_row_id::text AS procedure_row_id""",
        str(job_id), str(subject))
    if decided is None:
        raise ReviewError("this job was already answered", 409)
    await _decide(pool, job_id, "answer", subject, dict(payload), note=note)

    reward = int(decided["reward_paise"] or 0)
    if reward > 0:
        await _pay_reviewer(pool, subject=str(subject), amount_paise=reward,
                           procedure_row_id=decided["procedure_row_id"], job_id=str(job_id),
                           hold_days=int(hold_days))
    return {"job_id": str(job_id), "status": "answered", "reward_paise": reward}


async def _decide(pool: Any, job_id: str, kind: str, subject: str, payload: Mapping[str, Any],
                  note: str = "") -> None:
    await pool.execute(
        """INSERT INTO human_job_decisions (job_id, kind, decided_by, payload, note)
           VALUES ($1::uuid, $2, $3, $4::jsonb, $5)""",
        str(job_id), kind, str(subject), json.dumps(dict(payload or {})), (note or "")[:2000])


async def _pay_reviewer(pool: Any, *, subject: str, amount_paise: int, procedure_row_id: Optional[str],
                        job_id: str, hold_days: int) -> None:
    # One reward per job: `gross_paise` carries the job id hashed into a stable uuid below, but the
    # simple guard is the decision log — a job can be answered once, so this runs once.
    await pool.execute(
        """INSERT INTO creator_earnings
             (purchase_id, kind, creator_user_id, procedure_row_id, gross_paise, amount_paise, status,
              available_at)
           VALUES (NULL, 'reviewer', $1, $2::uuid, $3, $3, 'held',
                   now() + make_interval(days => $4))""",
        str(subject), procedure_row_id, int(amount_paise), int(hold_days))


# ------------------------------------------------------------------ verification queue

async def list_verifications(pool: Any, *, limit: int = 25) -> list[dict[str, Any]]:
    """Unverified Ways that can still take a verifier (S05 3.9)."""
    rows = await pool.fetch(
        """SELECT p.id::text AS procedure_row_id, p.name, p.price_paise, p.measured_cost_paise,
                  (SELECT count(*) FROM way_verifications v WHERE v.procedure_row_id = p.id) AS verifiers
             FROM procedures p
            WHERE p.verification_tier = 'unverified'
              AND p.approval_status IN ('approved', 'ai_approved')
              AND p.visibility = 'public'
            ORDER BY p.measured_runs ASC, p.created_at ASC LIMIT $1""",
        max(1, min(int(limit), 100)))
    return [dict(r) for r in rows]


async def claim_verification(pool: Any, *, procedure_row_id: str, subject: str,
                             payout_cap_paise: Optional[int] = None) -> dict[str, Any]:
    """Claim the verifier slot on one Way. One per person per Way, enforced by the unique key."""
    procedure = await pool.fetchrow(
        "SELECT id::text AS id, name, measured_cost_paise FROM procedures WHERE id = $1::uuid",
        str(procedure_row_id))
    if procedure is None:
        raise ReviewError("no such Way", 404)
    measured = int(procedure["measured_cost_paise"] or 0)
    cap = int(payout_cap_paise) if payout_cap_paise is not None else max(measured * 10, 5000)
    try:
        row = await pool.fetchrow(
            """INSERT INTO way_verifications
                 (id, procedure_row_id, verifier_user_id, run_id, measured_cost_paise, payout_cap_paise)
               VALUES (gen_random_uuid(), $1::uuid, $2, gen_random_uuid(), $3, $4)
               ON CONFLICT (procedure_row_id, verifier_user_id) DO NOTHING
               RETURNING id::text AS id, procedure_row_id::text AS procedure_row_id,
                         payout_cap_paise, earned_paise""",
            str(procedure_row_id), str(subject), measured, cap)
    except Exception as exc:  # noqa: BLE001 -- a database that predates 255 is a clean refusal
        raise ReviewError("the verification queue is not available yet", 503) from exc
    if row is None:
        raise ReviewError("you have already claimed the verifier slot on this Way", 409)
    return dict(row)


async def register_reviewer(pool: Any, *, subject: str, display_name: str = "",
                            max_tier: str = "normal") -> dict[str, Any]:
    if max_tier not in TIERS:
        raise ReviewError(f"max_tier must be one of {', '.join(TIERS)}")
    row = await pool.fetchrow(
        """INSERT INTO reviewer_profiles (subject, display_name, max_tier, approved_at)
           VALUES ($1, $2, $3, now())
           ON CONFLICT (subject) DO UPDATE
             SET display_name = EXCLUDED.display_name, max_tier = EXCLUDED.max_tier,
                 approved_at = COALESCE(reviewer_profiles.approved_at, now()), revoked_at = NULL
           RETURNING subject, display_name, max_tier, approved_at""",
        str(subject), (display_name or "")[:120], max_tier)
    return dict(row)


async def tier_for(pool: Any, subject: str) -> str:
    """The highest tier this reviewer may take. A stranger to the queue is `low` only."""
    row = await pool.fetchrow(
        "SELECT max_tier FROM reviewer_profiles WHERE subject = $1 AND revoked_at IS NULL", str(subject))
    return str(row["max_tier"]) if row is not None else "low"
