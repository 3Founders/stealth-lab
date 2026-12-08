# Hosting the kell MCP server

Users connect with `irm https://<site>/install.ps1 | iex`,
`curl -fsSL https://<site>/install.sh | bash` or `npx -y kell-mcp install`.
Each of these points their agent at **one hosted MCP endpoint**. Nothing
kell-side runs on the user's machine. This page covers standing that
endpoint up.

## 1. Create the service (Railway)

1. New service from this repo, and set its **config file path** to
   `railway.mcp.json`. That file builds `backend/Dockerfile.mcp-server`, runs
   two replicas in US East (`us-east4-eqdc4a`), and health-checks `GET /readyz`
   (readiness: the database answers, migrations are current, and the process is
   not shutting down).
2. The container runs migrations first -- as `MIGRATE_DATABASE_URL` when it is set (the owner role, which may run
   DDL), else as `DATABASE_URL` -- and then starts uvicorn on `$PORT`
   with `--workers ${WEB_CONCURRENCY:-2}`. Two workers per replica is the shipped
   shape. The old single-worker pin existed only for an in-memory task store; that
   store is no longer wired (the transport is stateless), so more workers are allowed
   -- see "Concurrency" below before raising it.
   `--timeout-graceful-shutdown 25` lets in-flight requests finish on SIGTERM.
   Keep the host's stop grace period above 25 s.

**Probes:**

| Endpoint | Checks | Who uses it |
|---|---|---|
| `GET /healthz` | Liveness only: the event loop answers, no dependency checks | Docker `HEALTHCHECK` (`scripts/docker_healthcheck.py`), so a database blip never restarts the container |
| `GET /readyz` | 200 when the pool exists, `SELECT 1` answers within 2 s, the newest control migration in the image is applied, and the process is not draining. Otherwise 503, with the failed check named and no connection details | The host health check (Railway `healthcheckPath`), so traffic is withheld while the process is not ready |
| `GET /` | Unchanged static `ok` | Anything that still probes it |

On SIGTERM, `/readyz` turns 503 at once, uvicorn stops accepting connections and
waits up to 25 s for in-flight requests, and the shutdown then closes the
database pool and flushes Sentry and OpenTelemetry. Model and embedding providers
are not part of readiness: `find_ways` degrades to lexical search without them.

`python -m app.ingestion.admin ledger-settle-abandoned [--apply]` closes
provider-call reservations that a dead process left open. It settles them at
their reserved worst case, so budgets never under-count. Run it after a crash,
or on a schedule. `scripts/live_shutdown_check.py --dsn <loopback scratch DB>`
re-runs the live drain test.
3. Add a custom domain, for example `mcp.<your-domain>`.

Any other container host (Cloud Run, Render, Fly) works the same way: build
`backend/Dockerfile.mcp-server` from the repo root, give it `PORT`, and start with
one or more instances behind the host's load balancer.

## 2. Environment

| Variable | Value | Why |
|---|---|---|
| `DATABASE_URL` | the production Postgres (pgvector) | Goals, Procedures, claims |
| `STEALTHLAB_MCP_PUBLIC_URL` | `https://mcp.<your-domain>` | **Required when hosted.** Without it the MCP SDK only accepts `localhost` Host headers, so every request through the real domain is refused with 421. It also sets the advertised issuer and resource URL. |
| `STEALTHLAB_MCP_TOKEN` | random secret (`python -c "import secrets;print(secrets.token_urlsafe(32))"`) | Required at boot. It is an operator/service credential, not something users need; reads are anonymous. |
| `DEPLOYMENT_MODE` | `shared` | Multi-user posture; requires the two OIDC variables below |
| `OIDC_ISSUER` | `https://<project>.supabase.co/auth/v1` | Signed-in users (needed by `report_discovery`) |
| `OIDC_AUDIENCE` | `authenticated` | same |
| `WEB_CONCURRENCY` | `2` (default) | Worker processes per replica; see "Concurrency" |
| `MIGRATE_DATABASE_URL` | the owner-role URL (optional) | Migrations run as it when set; needed once `DATABASE_URL` is the restricted `stealth_app` role, which cannot run DDL |
| `MCP_TOOL_DISCOVERY` | `progressive` (default) or `all` | `progressive` lists only `find_ways`, `discover_tools` and `use_tool` (about 1,300 tokens of definitions per turn, against about 5,800 for `all`); agents find the rest, `report_result` included, with `discover_tools` and run them with `use_tool` (hidden tools stay callable by name). `find_ways`' long description is the resource `stealth://guides/find_ways`. `all` lists every tool |
| `DB_POOL_MAX_SIZE` | `20`-`40` behind a `-pooler` endpoint | Connections **per worker**. One `find_ways` uses several at once (search legs run concurrently), so the default of 10 starves at about ten simultaneous calls |
| `JEV_BASE_URL` and/or `GEMINI_API_KEY` | judge provider | Contextual Goal and Procedure judgment. Without it, `find_ways` still answers, but with `goal_judgment.mode = "lexical_fallback"` |
| `VOYAGE_API_KEY` (or `GEMINI_API_KEY`) | embeddings | vector leg of Goal and Procedure search |

## 3. Check it

```bash
curl -s https://mcp.<your-domain>/            # {"service":"kell","status":"ok",...}
npx -y kell-mcp doctor --url https://mcp.<your-domain>/mcp
```

`doctor` must print `server : stealthlab 1.0.0` and `ok`.

## 4. Point the installers at it

**Website one-liners (`curl | bash`, `irm | iex`):** set
`NEXT_PUBLIC_KEL_MCP_URL=https://mcp.<your-domain>/mcp` on the website
deployment and rebuild it. The build step (`prod_frontend/scripts/sync-installers.mjs`)
writes it into the served `install.sh` and `install.ps1` as their default
endpoint. No repository edit is needed.

**`npx -y kell-mcp install` with no `--url`** reads the default baked into
the npm package. Set the same URL in the three places below, then release:

1. `packaging/npm/package.json` → `stealthlab.defaultMcpUrl`
2. `packaging/npm/install/install.sh` → `DEFAULT_URL`
3. `packaging/npm/install/install.ps1` → `$DefaultUrl`

`npm publish` refuses to run until all three match. Push the tag
`kell-mcp-v<version>` to publish (this needs the `NPM_TOKEN` repository
secret). The website serves `install.sh` and `install.ps1` from
`prod_frontend/public/`, which is copied from `packaging/npm/install/` at build
time.

## 5. Ingestion

The hosted MCP server only reads and records discoveries. Goals, Procedures,
hierarchy placement and Benchmark transfers are produced by the ingestion
workers (`deploy/ingestion/`, `python -m app.ingestion.worker --loop`). The
workers need the same `DATABASE_URL` and the judge and embedding providers
listed above. Without a judge or embedder they refuse to start instead of
guessing. Each worker loop also re-enqueues Goal placement for any recent Goal
whose placement job was lost.

## 6. Way runs

Sandboxed Way runs are advanced by a separate service, not by a background task in the API process.
Its Railway config is `railway.run-worker.json`; the contract, environment and crash recovery are in
[run-worker.md](run-worker.md). The API side writes `status = 'queued'` and returns; the worker claims
the row with a lease.

## 7. Concurrency

`find_ways` is I/O-bound: one worker serves hundreds of requests in flight as long as nothing blocks the event
loop. The shipped shape is two workers per replica and two replicas (`railway.mcp.json`). What limits it, in the
order it bites:

1. **Provider quota and billing**, long before anything here. At 2,000 users every `find_ways` that passes triage makes
   one embedding call and several judge calls.
2. **Judge capacity.** JEV is the primary judge and is called first -- before any embedding -- by `find_ways`
   (the triage judgment) and by the hook's `POST /triage`. Its connection pool is `JEV_HTTP_MAX_CONNECTIONS` (default
   200). Each fallback provider (Vertex, Gemini, Gemma) serves `SEMANTIC_PROVIDER_CONCURRENCY` calls at once per
   process (default 16; it was a fixed 4).
3. **Database connections**: workers x `DB_POOL_MAX_SIZE` x replicas must stay under the database's limit; use the
   pooler endpoint.
4. **One event loop per worker.** CPU-bound work (JSON building, the routing plan) shares it. When a profile shows the
   loop saturated, raise `WEB_CONCURRENCY`.

Per-process state, which `WEB_CONCURRENCY` > 1 makes per-worker: the `find_ways` governor's repeat/rate windows and
reply cache, the triage verdict memo and the `/triage` rate window. Limits are therefore up to `WEB_CONCURRENCY` times
looser, never tighter, and a repeated query may miss a cache another worker holds. Live room-document WebSockets
(`room_doc_ws.py`) are also per-process: two collaborators can land on different replicas and not see each other's
cursors until a reload, while the document itself stays durable. The local-sync capability bridge is loopback-only
and per-process by design. The run worker (`app/execution/run_worker.py`) is a separate service and does not share
these windows. Not yet load tested.

## 8. Measuring latency

Every `find_ways` call writes one `retrieval_decisions` row (mode `find_ways`) with `total_ms` and a `stages` map: the
wall time of each pipeline stage (`governor`, `triage_judge`, `goal_search`, `catch_up`, `embed`, `goal_search_legs`,
`judge_goal`, `hierarchy`, `resolve_tree`, `procedure_tier`, `procedure_fetch`, `procedure_rank`, `selector_judge`,
`related_examples`, `attribution`, `model_plan`, ...). The recorder is `backend/app/utils/stage_timer.py`; a stage's `ms` is
the sum over its calls, so overlapping calls can add up to more than `total_ms`. Only stage names and numbers are stored,
never a query. Read it with:

```
python scripts/find_ways_latency_report.py                       # last 7 days: p50/p90/p99 per stage, share of total
python scripts/find_ways_latency_report.py --outcome resolved    # one outcome (resolved, ambiguous, no_match, not_needed)
python scripts/find_ways_latency_report.py --json                # compare two releases
```

It reads the database the server logs to (`SEARCH_DATABASE_URL`, else `DATABASE_URL`) and only reads. Decide latency work
from this table, not from estimates.

