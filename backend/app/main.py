"""FastAPI application entrypoint."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import observability
from app.api import admin, agent_store, agents, approval, chat, decompose, graph, ingest
from app.api import claims, goals, me, procedures, projects, repositories, search, solutions, tasks
from app.api import runs
from app.api import chat_completions
from app.api import org_admin
from app.api import admin_billing
from app.api import account_models
from app.api import (ads, admin_metrics, attribution, endpoints_verify, github_import, harness_proxy, internal_blobs, internal_sandbox, latex, recommendations,
                     review, room_canvas, studio, trials)
from app.api import internal_tools, internal_ways, tools
from app.api import publications, workspaces
from app.api import contributors as contributors_api
from app.api import profile as profile_api
from app.api.profile import avatar_router as profile_avatar_api
from app.api import trajectories
from app.api import economy
from app.api import goal_review as goal_review_api
from app.api import contact as contact_api
from app.api.deps import require_trustworthy_identity
from app.config import settings
from app.db.session import close_pool, create_pool
from app.services import ingestion_scheduler
from app.services.authn import assert_boot_posture, install_actor_middleware, oidc_configured

class _JsonLogFormatter(logging.Formatter):
    """Slice 37.15: Properly JSON-escaped structured logs (prevents quotes/newlines breaking log lines)."""

    def format(self, record: logging.LogRecord) -> str:
        import json as _json
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "component": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return _json.dumps(payload, ensure_ascii=False)


_root_handler = logging.StreamHandler()
_root_handler.setFormatter(_JsonLogFormatter())
logging.basicConfig(level=logging.INFO, handlers=[_root_handler], force=True)


async def _goal_rankings_loop(pool: Any) -> None:
    """Refresh the Goals the db/205 triggers marked stale; a burst is one refresh."""
    from app.tool_routing import ranking

    while True:
        try:
            await ranking.drain(pool, limit=8, min_age_s=5.0)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- one bad pass is not the loop's end
            logging.getLogger(__name__).warning("goal ranking drain failed", exc_info=True)
        await asyncio.sleep(15.0)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # V4-hardening T1 (K->T1, "NO SYNTHETIC FALLBACKS"): before anything
    # else, refuse to start STAGING/PRODUCTION on a fake embedder, a no-op
    # auth validator, or an in-memory/absent durable store. No-op under
    # environment == "TEST". Imported lazily so importing app.main for a
    # unit test never trips the guard.
    from app.services.runtime_guard import assert_production_safe

    assert_production_safe(settings)
    # Fail fast if private visibility is enabled without real auth --
    # that combination would expose private content to anyone who sets
    # an X-Viewer-Id header.
    require_trustworthy_identity()
    # Fail fast on a development-shaped config under ENVIRONMENT=production
    # (default localhost/wildcard CORS origin) -- see
    # Settings.assert_production_config's docstring.
    settings.assert_production_config()
    # Band 2.9 frozen posture: multi-user exposure / real_auth_enabled
    # without OIDC configured refuses to boot -- the identity gate cannot
    # silently slip to a later band.
    # oidc_configured() accounts for BOTH the generic OIDC_ISSUER/OIDC_AUDIENCE
    # path and the Supabase Auth preset (SUPABASE_PROJECT_URL +
    # SUPABASE_JWT_AUDIENCE) — a Supabase-only deployment must count as
    # "identity configured", and a half-configured preset raises here so the
    # bad posture fails at boot rather than silently degrading to anonymous.
    assert_boot_posture(
        private_visibility_enabled=settings.private_visibility_enabled,
        real_auth_enabled=settings.real_auth_enabled,
        oidc_configured_=oidc_configured(settings),
        multi_user_exposure_enabled=settings.multi_user_exposure_enabled,
        hosted_execution_enabled=settings.hosted_execution_enabled,
    )
    app.state.pool = await create_pool()
    # Goal ranking is local (app/tool_routing/goal_catalog.py). Warm the 30 Goals and their
    # ways at startup so the first request is not the one that pays for loading them.
    try:
        from app.tool_routing import goal_catalog as _goal_catalog

        _warm = asyncio.create_task(_goal_catalog.load(app.state.pool))
        _warm.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        app.state.goal_catalog_warm = _warm
    except Exception:  # noqa: BLE001 -- a warm-up failure is not a startup failure
        logging.getLogger(__name__).warning("goal catalog warm-up skipped", exc_info=True)
    # Per-Goal tool ranking (db/200): db/205 marks a Goal stale when its cards, ways or
    # evidence change; this loop recomputes the marked Goals every 15 s.
    app.state.goal_rankings_task = asyncio.create_task(_goal_rankings_loop(app.state.pool))
    from app.services import org_keys as _org_keys
    # companies' own provider keys -> the governed gateway (/v1/chat/completions)
    _org_keys.install(lambda: getattr(app.state, "pool", None))
    # The seam this directive closes: without this, "user does normal
    # agent work" never becomes "a procedure candidate exists in storage"
    # unless a human remembers to curl /v1/admin/ingestion/process on a
    # timer. INGESTION_AUTO_ENABLED=false (tests, some dev setups) skips
    # starting the task but still sets app.state.ingestion_scheduler so
    # the status endpoint always has something to report.
    ingestion_scheduler.start(app)
    from app.services import search_projection as _sp
    _drain_task = _sp.start_background_drain(app.state.pool)   # keeps the global search projections fresh
    # The review queue's clock (S06): release claims nobody answered, escalate SLA overruns. A task, not a
    # request, so the queue keeps moving even when nobody has the page open.
    from app.services import human_jobs as _human_jobs

    _review_task = asyncio.create_task(_human_jobs.maintenance_loop(app.state.pool))
    # S10: poll long-running (202) tool jobs until they finish, fail or expire.
    from app.services import tool_bridge as _tool_bridge

    _tool_poll_task = asyncio.create_task(_tool_bridge.poller_loop(app.state.pool))
    try:
        yield
    finally:
        _pending = [t for t in (_drain_task, _review_task, _tool_poll_task,
                                getattr(app.state, "goal_rankings_task", None)) if t is not None]
        for _task in _pending:
            _task.cancel()
        # Await the cancellations before closing the pool: a task still unwinding can touch it during
        # close and raise "pool is closed" on shutdown (S08 A3A.2).
        if _pending:
            await asyncio.gather(*_pending, return_exceptions=True)
        await ingestion_scheduler.stop(app)
        # The room canvas keeps one pooled kernel client (S06 latency); close it before the loop ends.
        from app.api import room_canvas as _room_canvas

        await _room_canvas.aclose_kernel_client()
        from app.utils.tls import aclose_pooled_clients

        await aclose_pooled_clients()
        await close_pool()


# Before the app object exists, so an error raised during middleware or
# router import is still reported. No-op without SENTRY_DSN.
observability.init("api")

app = FastAPI(title="Workflow Debate Platform", version="0.1.0", lifespan=lifespan)

# Shared per-replica rate guard for the expensive user routes (import, tools, run start). Counters live
# in Postgres (`rate_windows`, migration 263), so a second worker does not double the real budget.
from app.middleware.rate_guard import SharedRateLimitMiddleware

app.add_middleware(SharedRateLimitMiddleware)

# Band 2.9 identity gate: bearer-token validation + actor propagation on
# every request. Pass-through no-op while OIDC is unconfigured; the boot
# posture guard above is what keeps that honest.
#
# Registered BEFORE CORSMiddleware below on purpose. Starlette's
# add_middleware() inserts at the front of the stack, and the stack is
# built by wrapping in reverse -- so whichever middleware is added LAST
# ends up OUTERMOST and runs FIRST on every incoming request. With the
# order reversed (as it was before), this actor middleware ran before
# CORSMiddleware and 401'd cross-origin browser preflight OPTIONS
# requests (which never carry Authorization) before CORS ever got a
# chance to short-circuit them -- the preflight's response then had no
# Access-Control-Allow-Origin header, so the browser blocked the real
# request too. Confirmed live against the deployed Vercel frontend +
# Railway backend on 2026-09-23. CORS must be outermost.
install_actor_middleware(app, settings)

# CORS: a separately-hosted frontend (e.g. Vercel) is a different origin
# from the API (e.g. Railway/Render), so the browser blocks requests here
# by default without this. FRONTEND_ORIGIN (comma-separated for more than
# one origin) is read through Settings, not os.environ directly, so it's
# covered by assert_production_config()'s boot-time check above.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.frontend_origins,
    # PUT: /v1/me/profile; DELETE/OPTIONS: browser preflight for the same. No
    # allow_credentials -- auth is a bearer token, never a cookie, so there is
    # no CSRF surface and the origin allow-list is the only browser gate.
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

app.include_router(ingest.router)
app.include_router(github_import.router)
app.include_router(room_canvas.router)
app.include_router(trials.router)
app.include_router(internal_sandbox.router)
app.include_router(internal_blobs.router)
app.include_router(approval.router)
app.include_router(admin.router)
app.include_router(trajectories.router)
app.include_router(graph.router)
app.include_router(chat.router)
app.include_router(decompose.router)
app.include_router(agents.router)
app.include_router(agent_store.router)

# Backend Master Build Wave 1 (2026-09-01): read-only domain API layer,
# pure composition over the existing substrate -- no new schema. See
# .scratch/backend_architecture_audit.md §4 for what each router composes.
app.include_router(claims.router)
app.include_router(procedures.router)
app.include_router(goals.router)
app.include_router(solutions.router)
app.include_router(repositories.router)
app.include_router(projects.router)
app.include_router(tasks.router)
app.include_router(me.router)
app.include_router(org_admin.mine_router)
app.include_router(org_admin.router)
app.include_router(admin_billing.router)
app.include_router(org_admin.join_router)
app.include_router(search.router)

# Final-V1 product layer (migration 35, folded into Goal by migration 110):
# Benchmark / Solution / Evaluation + evidence-derived leaderboard. All
# routes delegate to app.services.product_model -- REST and MCP share that
# one service. goals.router itself was already included above (line 137);
# these two carry the product-layer routes that used to live in the now-
# retired app/api/problems.py, kept as separate router objects only
# because they sit at different path prefixes (/v1/best-way, /v1/benchmarks,
# /v1/solutions/associate, /v1/evaluations -- none nested under /v1/goals).
from app.api.goals import _best_way_router, _products_router  # noqa: E402

app.include_router(_best_way_router)
app.include_router(_products_router)

# Final-V1 §2: retry/resume REST surface over the durable-run service
# (app/execution/durable_run.py, migrations 36/37). Thin -- delegates to
# app.execution.durable_resume; no retry logic in the router.
app.include_router(runs.router)
app.include_router(publications.router)
app.include_router(workspaces.router)
app.include_router(contributors_api.router)
app.include_router(profile_api.router)
app.include_router(profile_avatar_api)
app.include_router(economy.router)
app.include_router(goal_review_api.router)
app.include_router(contact_api.router)
# OpenAI-compatible /v1/chat/completions and /v1/models over the governed provider connections, so a coding
# harness can use a routed model as its main model (app/providers/chat.py).
app.include_router(chat_completions.router)
app.include_router(account_models.router)
app.include_router(account_models.probe_router)
app.include_router(tools.router)
app.include_router(endpoints_verify.router)
app.include_router(latex.router)
app.include_router(harness_proxy.router)
app.include_router(internal_tools.router)
app.include_router(internal_ways.router)
app.include_router(internal_ways.public_router)
# The Human Review Queue (S06): the queue, the claim/answer routes and the verification slots.
app.include_router(review.router)
app.include_router(review.admin)
# S09: discovery cards and self-serve ads. Mounted here AND on the MCP server (rest_routes), because
# the deployed service is the MCP one.
app.include_router(recommendations.router)
from app.api import channel_adapters as _channel_adapters_api, discussions as _discussions_api, ranking as _ranking_api  # noqa: E402
app.include_router(_discussions_api.router)
app.include_router(_ranking_api.router)
app.include_router(_channel_adapters_api.router)
app.include_router(ads.router)
# S07 Studio rollout + S08 metrics. /v1/admin/margins stays where it is (procedure_billing_routes).
app.include_router(studio.router)
app.include_router(admin_metrics.router)
app.include_router(attribution.router)
from app.api import coding_agent_api as _coding_agent_api, github_app as _github_app_api  # noqa: E402
app.include_router(_coding_agent_api.router)
app.include_router(_github_app_api.router)


@app.get("/health")
async def health():
    return {"status": "ok"}
