"""The Human Review Queue (docs/blinkit/slice06spec.md), without a database.

Ordering by risk then SLA, the atomic claim and its ACL grant, the twenty-minute reaper, the
one-shot escalator, a validated answer that pays the reviewer, and the verification slot.
"""
from __future__ import annotations

import pytest

from app.services import human_jobs as hj


class _Pool:
    def __init__(self, *, fetch=None, fetchrow=None, fetchval=None):
        self._fetch = fetch or (lambda sql, *a: [])
        self._fetchrow = fetchrow or (lambda sql, *a: None)
        self._fetchval = fetchval or (lambda sql, *a: None)
        self.executed: list[tuple[str, tuple]] = []

    @staticmethod
    async def _maybe(value):
        import inspect

        return await value if inspect.isawaitable(value) else value

    async def fetch(self, sql, *args):
        return await self._maybe(self._fetch(sql, *args))

    async def fetchrow(self, sql, *args):
        return await self._maybe(self._fetchrow(sql, *args))

    async def fetchval(self, sql, *args):
        return await self._maybe(self._fetchval(sql, *args))

    async def execute(self, sql, *args):
        self.executed.append((sql, args))
        return "OK"


@pytest.mark.asyncio
async def test_the_queue_is_risk_first_then_the_nearest_deadline():
    seen = {}

    async def fetch(sql, *args):
        seen["sql"], seen["args"] = sql, args
        return [{"id": "j1", "tier": "high", "rank": 2}]

    jobs = await hj.list_open(_Pool(fetch=fetch), max_tier="normal")
    assert jobs and jobs[0]["id"] == "j1"
    assert "CASE tier WHEN 'high' THEN 2" in seen["sql"]
    assert "ORDER BY" in seen["sql"] and "due_at ASC NULLS LAST" in seen["sql"]
    assert seen["args"][0] == ["low", "normal"], "a normal-tier reviewer is never shown `high`"


@pytest.mark.asyncio
async def test_a_claim_is_atomic_and_grants_the_run_acl():
    async def fetchrow(sql, *args):
        if "UPDATE human_jobs j" in sql:
            return {"id": "j1", "run_id": "r1", "room_id": "room1", "coord": "2.1",
                    "callback_id": "tok", "tier": "normal", "reward_paise": 5000,
                    "claim_expires_at": "2026-12-10T10:00:00Z", "form_schema": {}, "evidence": {},
                    "title": "t", "brief": "b"}
        return None

    pool = _Pool(fetchrow=fetchrow)
    job = await hj.claim(pool, job_id="j1", subject="user:r", max_tier="normal")
    assert job["run_id"] == "r1"
    acl = [sql for sql, _ in pool.executed if "way_run_acl" in sql]
    decision = [sql for sql, _ in pool.executed if "human_job_decisions" in sql]
    assert acl and "ON CONFLICT (run_id, subject)" in acl[0]
    assert decision, "a claim is recorded, so the queue has a history"


@pytest.mark.asyncio
async def test_a_claim_that_lost_the_race_is_a_conflict():
    with pytest.raises(hj.ReviewError) as caught:
        await hj.claim(_Pool(), job_id="j1", subject="user:r", max_tier="normal")
    assert caught.value.status_code == 409


@pytest.mark.asyncio
async def test_the_reaper_and_the_escalator_report_what_they_moved():
    async def fetch(sql, *args):
        if "SET status = 'open'" in sql:
            return [{"id": "j1"}, {"id": "j2"}]
        if "escalated_at = now()" in sql:
            return [{"id": "j3"}]
        return []

    pool = _Pool(fetch=fetch)
    assert await hj.release(pool) == 2
    assert await hj.escalate(pool) == 1


@pytest.mark.asyncio
async def test_escalation_happens_once_and_never_downgrades():
    seen = {}

    async def fetch(sql, *args):
        seen["sql"] = sql
        return []

    await hj.escalate(_Pool(fetch=fetch))
    assert "escalated_at IS NULL" in seen["sql"]
    assert "WHEN 'low' THEN 'normal' ELSE 'high'" in seen["sql"]


@pytest.mark.asyncio
async def test_an_answer_validates_the_form_and_refuses_a_partial_one():
    async def fetchrow(sql, *args):
        if "FROM human_jobs WHERE id" in sql:
            return {"id": "j1", "status": "claimed", "claimed_by": "user:r", "run_id": "r1",
                    "room_id": "room1", "coord": "2.1", "callback_id": "tok", "reward_paise": 5000,
                    "form_schema": {"fields": [{"key": "decision"}, {"key": "note", "required": False}]},
                    "evidence": {}, "title": "t", "brief": "b"}
        return None

    with pytest.raises(hj.ReviewError) as caught:
        await hj.answer(_Pool(fetchrow=fetchrow), job_id="j1", subject="user:r", payload={})
    assert caught.value.status_code == 422
    assert "decision" in str(caught.value)


@pytest.mark.asyncio
async def test_a_job_claimed_by_somebody_else_cannot_be_answered():
    async def fetchrow(sql, *args):
        if "FROM human_jobs WHERE id" in sql:
            return {"id": "j1", "status": "claimed", "claimed_by": "user:someone-else", "run_id": "r1",
                    "room_id": "room1", "coord": "2.1", "callback_id": "tok", "reward_paise": 5000,
                    "form_schema": {}, "evidence": {}}
        return None

    with pytest.raises(hj.ReviewError) as caught:
        await hj.answer(_Pool(fetchrow=fetchrow), job_id="j1", subject="user:r", payload={})
    assert caught.value.status_code == 409


@pytest.mark.asyncio
async def test_a_valid_answer_delivers_logs_and_pays_the_reviewer():
    async def fetchrow(sql, *args):
        if "FROM human_jobs WHERE id" in sql and "FOR" not in sql and "UPDATE" not in sql:
            return {"id": "j1", "status": "claimed", "claimed_by": "user:r", "run_id": "r1",
                    "room_id": "room1", "coord": "2.1", "callback_id": "tok", "reward_paise": 5000,
                    "form_schema": {"fields": [{"key": "decision"}]}, "evidence": {}}
        if "UPDATE human_jobs" in sql:
            return {"id": "j1", "reward_paise": 5000, "tier": "normal", "procedure_row_id": "p1"}
        return None

    pool = _Pool(fetchrow=fetchrow)
    delivered: list[dict] = []

    async def deliver(answer):
        delivered.append(answer)
        return True

    out = await hj.answer(pool, job_id="j1", subject="user:r", payload={"decision": "approve"},
                          deliver=deliver)
    assert out["status"] == "answered" and out["reward_paise"] == 5000
    assert delivered and delivered[0]["job"]["run_id"] == "r1"
    kinds = [sql for sql, _ in pool.executed if "creator_earnings" in sql]
    assert kinds and "'reviewer'" in kinds[0], "the reviewer is paid through the shared ledger"
    assert any("human_job_decisions" in sql for sql, _ in pool.executed)


@pytest.mark.asyncio
async def test_a_kernel_refusal_keeps_the_job_claimed():
    async def fetchrow(sql, *args):
        if "FROM human_jobs WHERE id" in sql and "UPDATE" not in sql:
            return {"id": "j1", "status": "claimed", "claimed_by": "user:r", "run_id": "r1",
                    "room_id": "room1", "coord": "2.1", "callback_id": "tok", "reward_paise": 5000,
                    "form_schema": {"fields": [{"key": "decision"}]}, "evidence": {}}
        if "UPDATE human_jobs" in sql:
            return {"id": "j1", "reward_paise": 5000, "procedure_row_id": "p1"}
        return None

    async def deliver(answer):
        raise hj.ReviewError("the kernel refused", 409)

    with pytest.raises(hj.ReviewError) as caught:
        await hj.answer(_Pool(fetchrow=fetchrow), job_id="j1", subject="user:r",
                        payload={"decision": "approve"}, deliver=deliver)
    assert caught.value.status_code == 409


@pytest.mark.asyncio
async def test_a_second_verifier_slot_on_one_way_is_refused():
    async def fetchrow(sql, *args):
        if "FROM procedures" in sql:
            return {"id": "p1", "name": "Way", "measured_cost_paise": 500}
        return None                     # the INSERT ... ON CONFLICT DO NOTHING returned no row

    with pytest.raises(hj.ReviewError) as caught:
        await hj.claim_verification(_Pool(fetchrow=fetchrow), procedure_row_id="p1", subject="user:v")
    assert caught.value.status_code == 409


def test_a_reviewer_tier_must_be_one_of_three():
    import asyncio

    with pytest.raises(hj.ReviewError):
        asyncio.run(hj.register_reviewer(_Pool(), subject="u", max_tier="god"))
