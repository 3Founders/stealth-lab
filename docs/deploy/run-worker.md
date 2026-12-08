# Running Way runs outside the web process

`app/execution/run_worker.py` advances `way_runs` rows that need a sandbox. A sandboxed step takes
minutes, longer than a web request may stay open, so the API writes `status = 'queued'` and returns.
The worker claims the row, takes a lease, and calls `way_runs.advance`.

## Why a worker and not a background task

The old path (`way_runs._go_on`) created an `asyncio` task in the API process. A deploy, a crash, or a
scale-in lost the run; every replica could also start its own. The row is already durable
(`way_runs.plan`, `next_step`, `outputs`), so the worker resumes from the last finished step instead of
starting over.

## Railway service

Create a second service from this repo and set its **config file path** to `railway.run-worker.json`.
That file:

* builds the same `backend/Dockerfile.mcp-server` image (it already contains the backend),
* runs in US East (`us-east4-eqdc4a`), one replica by default,
* starts `python -m app.execution.run_worker --loop`.

Set the same `DATABASE_URL` (and, if used, `MIGRATE_DATABASE_URL`) as the MCP service. The worker does
not serve HTTP, so it has no healthcheck path. It runs migrations only through the image's default
`CMD`; `railway.run-worker.json` overrides the start command, so run migrations from the API/MCP service
or a release step before the worker starts.

Scale replicas, not workers: one process advances `WAY_RUN_CONCURRENCY` runs at once (default 1).
Several replicas claim different rows with `FOR UPDATE SKIP LOCKED`; no coordinator is needed.

## Local

```bash
cd backend
python -m app.execution.run_worker --loop
python -m app.execution.run_worker --once          # drain what is due, then exit
python -m app.execution.run_worker --loop --concurrency 2
```

For local work without a worker, leave `WAY_RUN_QUEUE` unset (off). That falls back to the old
in-process task. In production, set `WAY_RUN_QUEUE=on` on the API and MCP services only after the worker
service is running; otherwise a sandboxed run is queued with nothing to claim it.

## Environment

| Variable | Default | Why |
|---|---|---|
| `WAY_RUN_LEASE_SECONDS` | `900` | How long a claim is held before another worker may take it after a crash |
| `WAY_RUN_HEARTBEAT_SECONDS` | `60` | How often the holder renews the lease |
| `WAY_RUN_POLL_SECONDS` | `2` | How long an idle worker waits before asking for work |
| `WAY_RUN_CONCURRENCY` | `1` | Runs one process advances at once |
| `WAY_RUN_WORKER_ID` | host-pid-random | Stable lease owner id (useful in logs) |
| `WAY_RUN_QUEUE` | `off` (API side) | `on` sends sandboxed runs to this worker; leave `off` until the worker service exists |

## What to watch

```sql
SELECT status, count(*)
  FROM way_runs
 WHERE started_at > now() - interval '1 day'
 GROUP BY status;

SELECT id, status, attempt_count, lease_owner, lease_expires_at_ms, left(error, 200)
  FROM way_runs
 WHERE status IN ('queued', 'running')
 ORDER BY started_at
 LIMIT 20;
```

A `queued` row older than a minute means no worker is running, or the worker cannot reach the database.
A `running` row with an expired `lease_expires_at_ms` is picked up on the next poll. A failed row keeps
its `error`; the page already reads it.

## Honest limits

* A finder-based MCP run (`run_way` with a live `way_lookups.Lookup`) still runs in its own process:
  the finder is a callback, not serializable. `way_runs.start` keeps the old path for those.
* The worker is at-least-once. A step killed mid-flight runs again after the lease expires. The
  purchase is bound once, before the first step, so a retry cannot charge twice.
* There is no dead-letter queue. A failed run is `status = 'failed'` with `error` and `last_error`.
