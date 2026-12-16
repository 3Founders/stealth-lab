"""The Way run worker: advances queued `way_runs` rows outside the web process.

Why this exists
---------------
A sandboxed Way run takes minutes a step, longer than a web request may stay open. It used to be a
background task in the API process (`way_runs._go_on`): a restart lost it, and every replica could run
one. The row is already the durable state (`way_runs.plan` / `next_step` / `outputs`, db/206, db/226,
db/238), so the fix is a worker, not a new queue table.

The contract
------------
* A run that needs a sandbox is written `status='queued'`, `next_wake_at_ms=now` (way_runs._enqueue).
* A worker claims one row with `FOR UPDATE SKIP LOCKED`, writes `lease_owner` and `lease_expires_at_ms`,
  and calls `way_runs.advance`.
* `advance` saves after every step, so a crash resumes from `next_step`, not from the start.
* The heartbeat renews the lease. If the process dies, the lease expires and another worker claims it.
* A run parked on a person (`waiting_human`) or a session (`waiting_session`) releases its lease; the
  answer path (`way_runs.report`) re-queues it when it needs the sandbox again.

Run it
------
    python -m app.execution.run_worker --loop          # a service
    python -m app.execution.run_worker --once          # drain what is due, then exit
    python -m app.execution.run_worker --loop --concurrency 2

Environment: `WAY_RUN_LEASE_SECONDS` (900), `WAY_RUN_HEARTBEAT_SECONDS` (60), `WAY_RUN_POLL_SECONDS`
(2), `WAY_RUN_CONCURRENCY` (1), `WAY_RUN_WORKER_ID`.

Honest limits
-------------
* A finder-based MCP run (`run_way` with a `way_lookups.Lookup`) still runs in its own process: the
  finder is a live callback, not serializable. `way_runs.start` keeps the old path for those.
* The worker is at-least-once. A step killed mid-flight runs again after the lease expires; every step
  is a model/script call, not a payment, and the purchase is bound once before the first step.
* There is no dead-letter queue: a run that fails is `status='failed'` with `last_error`/`error`, which
  is what the page and the operator already read.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import socket
import time
import uuid
from typing import Any, Optional

from app.db.session import close_pool, create_pool
from app.execution import way_runs

log = logging.getLogger("execution.run_worker")

LEASE_SECONDS = int(os.environ.get("WAY_RUN_LEASE_SECONDS", "900"))
HEARTBEAT_SECONDS = float(os.environ.get("WAY_RUN_HEARTBEAT_SECONDS", "60"))
POLL_SECONDS = float(os.environ.get("WAY_RUN_POLL_SECONDS", "2"))
CONCURRENCY = int(os.environ.get("WAY_RUN_CONCURRENCY", "1"))
SANDBOX_RECONCILE_SECONDS = float(os.environ.get("KELL_SANDBOX_RECONCILE_SECONDS", "300"))


def default_worker_id() -> str:
    return os.environ.get("WAY_RUN_WORKER_ID") or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"


async def claim(pool: Any, worker_id: str, *, lease_seconds: int = LEASE_SECONDS) -> Optional[str]:
    """Claim one due run. Returns its id, or None.

    `queued` is a new run. `running` with an expired lease is a worker that died mid-run; its row is
    resumable because `advance` saved `next_step` after the last finished step. A live lease is left
    alone. `FOR UPDATE SKIP LOCKED` lets replicas claim different rows without a coordinator.
    """
    now_ms = int(time.time() * 1000)
    row = await pool.fetchrow(
        """WITH due AS (
               SELECT id
                 FROM way_runs
                WHERE room_key IS NULL
                  AND (status = 'queued'
                       OR (status = 'running'
                           AND lease_expires_at_ms IS NOT NULL
                           AND lease_expires_at_ms < $1))
                ORDER BY COALESCE(next_wake_at_ms, 0), started_at
                FOR UPDATE SKIP LOCKED
                LIMIT 1)
           UPDATE way_runs r
              SET status = 'running',
                  lease_owner = $2,
                  lease_epoch = lease_epoch + 1,
                  lease_expires_at_ms = $3,
                  next_wake_at_ms = NULL,
                  attempt_count = attempt_count + 1,
                  updated_at = now()
             FROM due
            WHERE r.id = due.id
        RETURNING r.id::text""",
        now_ms, worker_id, now_ms + lease_seconds * 1000)
    return row["id"] if row is not None else None


async def _heartbeat(pool: Any, run_id: str, worker_id: str) -> None:
    while True:
        await asyncio.sleep(HEARTBEAT_SECONDS)
        try:
            await pool.execute(
                """UPDATE way_runs
                      SET lease_expires_at_ms = $3, updated_at = now()
                    WHERE id = $1::uuid AND lease_owner = $2""",
                run_id, worker_id, int(time.time() * 1000) + LEASE_SECONDS * 1000)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- a failed renewal is logged; the lease may expire and the run be retried
            log.warning("run %s: could not renew its lease", run_id, exc_info=True)


async def _release(pool: Any, run_id: str, worker_id: str) -> None:
    try:
        await pool.execute(
            """UPDATE way_runs
                  SET lease_owner = NULL, lease_expires_at_ms = NULL
                WHERE id = $1::uuid AND lease_owner = $2""",
            run_id, worker_id)
    except Exception:  # noqa: BLE001 -- the lease expires anyway
        log.warning("run %s: could not release its lease", run_id, exc_info=True)


async def run_one(pool: Any, run_id: str, worker_id: str) -> Optional[dict[str, Any]]:
    """Advance one claimed run to its next pause or terminal state. Never raises."""
    beat = asyncio.create_task(_heartbeat(pool, run_id, worker_id))
    try:
        run = await way_runs._load(pool, run_id, None)
        if run["status"] != "running":
            return way_runs.view(run)
        result = await way_runs.advance(pool, run)
        await way_runs._settle_purchase(pool, result)
        return result
    except Exception as exc:  # noqa: BLE001 -- a worker must record why, not die with the row leased
        log.exception("way run %s failed in the worker", run_id)
        try:
            run = await way_runs._load(pool, run_id, None)
            run["status"] = "failed"
            run["error"] = f"kell could not finish the run: {exc}"[:600]
            run["waiting"] = None
            await way_runs._save(pool, run)
            from app.execution import run_sandbox

            await run_sandbox.close(pool, run)
            await way_runs._settle_purchase(pool, run)
        except Exception:  # noqa: BLE001
            log.exception("way run %s: could not record the failure", run_id)
        return None
    finally:
        beat.cancel()
        try:
            await beat
        except asyncio.CancelledError:
            pass
        await _release(pool, run_id, worker_id)


async def drain(pool: Any, worker_id: str, *, concurrency: int = 1) -> int:
    """Claim and run everything due now, then return how many rows this worker ran."""
    done = 0
    sem = asyncio.Semaphore(max(1, concurrency))

    async def one(rid: str) -> None:
        try:
            await run_one(pool, rid, worker_id)
        finally:
            sem.release()

    tasks: set[asyncio.Task] = set()
    while True:
        await sem.acquire()
        try:
            rid = await claim(pool, worker_id)
        except Exception:  # noqa: BLE001 -- a database blip must not kill the worker
            sem.release()
            log.warning("could not claim a run", exc_info=True)
            break
        if rid is None:
            sem.release()
            break
        done += 1
        task = asyncio.create_task(one(rid))
        tasks.add(task)
        task.add_done_callback(tasks.discard)
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    return done


async def _sandbox_reconcile_loop(pool: Any, stop: asyncio.Event) -> None:
    """Periodically reap orphaned/sleeping Agent37 `kell-run-*` VMs every `SANDBOX_RECONCILE_SECONDS`."""
    from app.services import sandbox_providers

    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=max(30.0, SANDBOX_RECONCILE_SECONDS))
            break
        except asyncio.TimeoutError:
            pass
        try:
            summary = await sandbox_providers.reconcile_orphan_sandboxes(pool)
            if summary.get("deleted"):
                log.info("sandbox reconciler reaped %s orphan VM(s): %s", summary["deleted"], summary.get("deleted_ids"))
        except Exception:  # noqa: BLE001 -- reconciler must never crash the worker
            log.debug("sandbox reconciler cycle failed", exc_info=True)


async def work(pool: Any, worker_id: str, stop: asyncio.Event, *, concurrency: int = 1) -> None:
    """Poll for due runs until `stop` is set, then let the runs already claimed finish."""
    sem = asyncio.Semaphore(max(1, concurrency))
    tasks: set[asyncio.Task] = set()
    reconciler = asyncio.create_task(_sandbox_reconcile_loop(pool, stop))

    async def one(rid: str) -> None:
        try:
            await run_one(pool, rid, worker_id)
        finally:
            sem.release()

    try:
        while not stop.is_set():
            await sem.acquire()
            try:
                rid = await claim(pool, worker_id)
            except Exception:  # noqa: BLE001 -- a database blip must not kill the worker
                sem.release()
                log.warning("could not claim a run", exc_info=True)
                await asyncio.sleep(POLL_SECONDS)
                continue
            if rid is None:
                sem.release()
                await asyncio.sleep(POLL_SECONDS)
                continue
            task = asyncio.create_task(one(rid))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
    finally:
        reconciler.cancel()
        await asyncio.gather(reconciler, return_exceptions=True)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


def _parse(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m app.execution.run_worker",
        description="Advance queued Way runs outside the web process.",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--once", action="store_true", help="drain what is due, then exit")
    group.add_argument("--loop", action="store_true", help="poll forever (SIGTERM/SIGINT stop gracefully)")
    parser.add_argument("--concurrency", type=int, help="runs this process may advance at once")
    parser.add_argument("--worker-id", help="stable id for lease ownership (default: host-pid-random)")
    return parser.parse_args(argv)


async def _amain(args: argparse.Namespace) -> int:
    pool = await create_pool()
    worker_id = args.worker_id or default_worker_id()
    concurrency = max(1, args.concurrency or CONCURRENCY)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):  # Windows / no signal support
            pass
    log.info("run worker %s starting (concurrency=%s)", worker_id, concurrency)
    try:
        if args.once:
            done = await drain(pool, worker_id, concurrency=concurrency)
            log.info("run worker %s drained %s run(s)", worker_id, done)
        else:
            await work(pool, worker_id, stop, concurrency=concurrency)
            log.info("run worker %s stopped", worker_id)
        return 0
    finally:
        await close_pool()


def main(argv: Optional[list[str]] = None) -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    raise SystemExit(asyncio.run(_amain(_parse(argv))))


if __name__ == "__main__":
    main()
