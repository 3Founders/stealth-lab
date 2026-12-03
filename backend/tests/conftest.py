"""
Session-wide guard against a real DATABASE_URL leaking into offline test
collection.

Root cause (see test_mcp_check_procedure_offline.py's docstring for the
original discovery): importing app.mcp_server.server runs a module-level
load_dotenv() that mutates os.environ process-wide -- setting DATABASE_URL
(and any other credential this worktree's backend/.env carries) even though
no test asked for it. Two files gate on that value as a MODULE-LEVEL
constant captured at their own collection time (test_procedures_e2e.py's
`DATABASE_URL = os.environ.get("DATABASE_URL")`, same in
test_schema_drift.py) rather than a live re-check, so whether they see the
leak -- and therefore try to run as real live-DB tests instead of skipping
-- depends entirely on collection order relative to server.py's import.
test_mcp_check_procedure_offline.py's own env-snapshot/restore guard
protects os.environ itself but runs too late to help: it can only restore
os.environ AFTER its own import, which is no help to a module-level
constant some other file already cached before that point.

pytest_configure runs exactly once, before any test module is collected --
unlike a per-file guard, it can't lose an ordering race. It replaces
dotenv.load_dotenv with a wrapper that still does a real load (server.py's
own construction needs other .env values -- e.g. STEALTHLAB_MCP_TOKEN, or
its module-level `_require_mcp_token()` raises and collection errors out;
a full no-op of load_dotenv was tried first and broke exactly that), but
then removes DATABASE_URL again unless it was already present in the
environment *before* any .env load happened for the process. That leaves
an explicitly-exported DATABASE_URL (a developer running
`DATABASE_URL=... pytest tests/` by hand to exercise the live-DB tests)
untouched, while making sure `.env`'s own DATABASE_URL can never reach
os.environ for a plain offline run, regardless of which file happens to
import server.py first.
"""
import os

import dotenv

# Point the live-DB suite at a throwaway Postgres without exporting the real
# DATABASE_URL.
#
# Every *_e2e.py here gates on os.environ["DATABASE_URL"] and, unset, skips.
# The obvious way to run them against a local `pgvector/pgvector:pg15`
# container instead of the production Supabase instance -- `DATABASE_URL=...
# pytest` -- also repoints anything else in the process that reads that var
# (app.config.settings, scripts imported transitively). TEST_DATABASE_URL is
# test-only: if it is set and DATABASE_URL is NOT already in the environment,
# promote it to DATABASE_URL here -- at conftest import, before
# DATABASE_URL_WAS_AMBIENT_AT_STARTUP is computed and before any .env load --
# so the whole suite sees it, the leak-guard below treats it as an explicit
# developer choice (not a .env regression), and nothing outside pytest is
# affected. An explicitly exported DATABASE_URL still wins.
#
# This is deliberately NOT an app.config setting: production code must never
# read a "test" database URL.
# Routing never fetches OpenRouter's live catalogue in a test (app/routing/catalog.py); its own tests pass a fetcher.
os.environ.setdefault("STEALTH_ROUTING_CATALOG", "off")
# Listing or publishing a Way never draws a thumbnail in the background during a test (it would call the image model);
# tests of app/services/way_thumbnails.py call generate() directly with a fake image function.
os.environ.setdefault("WAY_THUMBNAILS", "off")
os.environ.setdefault("STEP_CHECKS", "off")
os.environ.setdefault("RUN_JUDGE", "off")

if "DATABASE_URL" not in os.environ and os.environ.get("TEST_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]

# Captured once, at conftest import -- before pytest_configure, before any
# test module is collected, and before the wrapper below can run. True iff
# DATABASE_URL was ALREADY in the environment when this process started
# (an explicit `DATABASE_URL=... pytest` for the live-DB tests), as opposed
# to arriving later via a .env load. test_env_guard_offline.py uses this to
# distinguish "someone exported one by hand" (nothing for the guard to
# prove -- skip) from a real .env-leak regression (assert).
DATABASE_URL_WAS_AMBIENT_AT_STARTUP = "DATABASE_URL" in os.environ

# Same rationale, extended: an identity-provider config carried in
# backend/.env (SUPABASE_PROJECT_URL / OIDC_ISSUER / ...) must not silently
# change offline-test behaviour. app/api/deps.py::get_scope now branches on
# `oidc_configured(settings)` -- with a leaked SUPABASE_PROJECT_URL it would
# start REJECTING the X-Viewer-Id header that the header-driven offline
# router tests rely on. Strip these for a plain offline run; an explicitly
# exported value (a developer exercising the real auth path) is left alone.
_AUTH_ENV_KEYS = (
    "SUPABASE_PROJECT_URL", "SUPABASE_JWT_AUDIENCE",
    "OIDC_ISSUER", "OIDC_AUDIENCE", "OIDC_JWKS_URL",
)
_AUTH_ENV_AMBIENT_AT_STARTUP = {k for k in _AUTH_ENV_KEYS if k in os.environ}

_real_load_dotenv = dotenv.load_dotenv


# A plain offline run is HERMETIC: it never reads backend/.env, neither into os.environ (server.py's module-level load_dotenv) nor
# into the settings singleton (pydantic env_file). A developer's .env carries real service-token, provider and identity settings,
# and 23 tests failed on a machine with one and passed on a clean checkout. Export DATABASE_URL (or TEST_DATABASE_URL) to run the
# live-DB tests with the .env as before, or KELL_TEST_USE_DOTENV=1 to force it.
_HERMETIC = not os.environ.get("DATABASE_URL") and os.environ.get("KELL_TEST_USE_DOTENV") != "1"      # an empty DATABASE_URL= counts as unset


def _load_dotenv_without_leaking_database_url(*args, **kwargs):
    if _HERMETIC:
        return False
    had_database_url = "DATABASE_URL" in os.environ
    had_auth = {k for k in _AUTH_ENV_KEYS if k in os.environ}
    result = _real_load_dotenv(*args, **kwargs)
    if not had_database_url:
        os.environ.pop("DATABASE_URL", None)
    os.environ.pop("NEON_API_KEY", None)        # never provision real databases from a test
    for k in _AUTH_ENV_KEYS:
        if k not in had_auth and k not in _AUTH_ENV_AMBIENT_AT_STARTUP:
            os.environ.pop(k, None)
    return result


def pytest_configure(config):
    dotenv.load_dotenv = _load_dotenv_without_leaking_database_url
    # The shard connection-string fallback (shards.shard_dsn) must never reach the deployment's
    # backend/.neon_shards.env from a test: a test registering K002 expecting it unreachable would
    # otherwise connect to a real shard. Tests set the env vars they mean to use.
    os.environ["STEALTH_SHARDS_ENV_FILE"] = os.path.join(os.path.dirname(__file__), "_no_shards_env_file_in_tests")
    # ...and a test worker must never create real databases (storage_autoscale provisions Neon projects)
    os.environ["STEALTH_STORAGE_AUTOSCALE"] = "0"
    os.environ.pop("NEON_API_KEY", None)

    # pydantic-settings reads backend/.env DIRECTLY (env_file=), bypassing
    # dotenv.load_dotenv, so the wrapper above cannot stop SUPABASE_* /
    # OIDC_* from reaching `app.config.settings`. Null them on the singleton
    # for a plain offline run -- unless a developer exported one explicitly
    # to exercise the real auth path. get_scope()/authn read the singleton,
    # so this restores the pre-Supabase offline posture (X-Viewer-Id honoured)
    # without weakening any production check.
    try:
        from app import config as _cfg

        if _HERMETIC:
            # Offline tests that drive the OpenRouter client through a fake transport only need the setting to be NON-EMPTY; they used
            # to get a developer's real key from .env (and failed on any clean machine). A dummy keeps them hermetic and keeps the real
            # key out of the test process.
            os.environ.setdefault("OPENROUTER_API_KEY", "sk-or-test-not-a-real-key")
            _cfg.settings = _cfg.Settings(_env_file=None)       # defaults plus the real environment, never backend/.env
        for _k, _attr in (
            ("SUPABASE_PROJECT_URL", "supabase_project_url"),
            ("SUPABASE_JWT_AUDIENCE", "supabase_jwt_audience"),
            ("OIDC_ISSUER", "oidc_issuer"),
            ("OIDC_AUDIENCE", "oidc_audience"),
            ("OIDC_JWKS_URL", "oidc_jwks_url"),
        ):
            if _k not in _AUTH_ENV_AMBIENT_AT_STARTUP and hasattr(_cfg.settings, _attr):
                try:
                    setattr(_cfg.settings, _attr, None)
                except Exception:  # noqa: BLE001 - frozen model: leave it
                    pass
        # With the identity provider nulled above, a DEPLOYMENT_MODE=shared from a
        # developer's backend/.env (set so the local MCP server refuses the shared
        # token) would make the MCP module refuse to import. The offline posture
        # is single_user, like the auth settings; an exported value is left alone.
        if "DEPLOYMENT_MODE" not in os.environ and hasattr(_cfg.settings, "deployment_mode"):
            try:
                _cfg.settings.deployment_mode = "single_user"
            except Exception:  # noqa: BLE001 - frozen model: leave it
                pass
        # find_ways triage calls the real semantic chain (JEV/Vertex/Gemini from backend/.env); the
        # offline suite never reaches a real provider. Triage tests turn it back on with a fake judge.
        if "FIND_WAYS_TRIAGE" not in os.environ and hasattr(_cfg.settings, "find_ways_triage"):
            try:
                _cfg.settings.find_ways_triage = False
            except Exception:  # noqa: BLE001 - frozen model: leave it
                pass
    except Exception:  # noqa: BLE001 - config import failure surfaces elsewhere
        pass

    # Guardrail: the *_e2e.py suite WRITES fixture rows (problems, procedures,
    # evaluations, ...). Running it against the production database seeds junk
    # like "[staleness-eval-gap-e2e <run>] ..." into the live product. Refuse
    # to run when DATABASE_URL points at a managed/hosted Postgres unless the
    # operator has explicitly opted in. The throwaway path is TEST_DATABASE_URL
    # (promoted above) pointing at a local pgvector container -- see
    # backend/TESTING_DB.md.
    _db = os.environ.get("DATABASE_URL", "")
    _hosted_markers = ("supabase.co", "supabase.com", "neon.tech", "render.com",
                       "rds.amazonaws.com")
    if (
        _db
        and any(m in _db for m in _hosted_markers)
        and os.environ.get("STEALTH_ALLOW_PROD_E2E") != "1"
    ):
        import pytest as _pytest

        _pytest.exit(
            "Refusing to run the e2e suite against a hosted database "
            f"({_db.split('@')[-1].split('/')[0]}). Use a throwaway: "
            "`docker compose -f backend/docker-compose.test.yml up -d` then "
            "`TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5433/stealth_test pytest`. "
            "Override with STEALTH_ALLOW_PROD_E2E=1 only if you really mean it.",
            returncode=2,
        )


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_live_semantic_providers(monkeypatch):
    """No test may reach a live semantic provider (JEV / Gemini / Gemma).

    `SemanticJudge.from_settings()` builds its provider chain from the process
    environment, and a developer's backend/.env carries real keys (Gemini,
    JEV). Ingestion and retrieval code paths construct that judge internally,
    so without this guard an unrelated offline test could silently spend real
    quota with fake data. Here it returns an EMPTY chain (=> "no provider
    available", the safe path). Tests that exercise the chain inject their own
    mocked providers (tests/semantic_fakes.py) and are unaffected.
    """
    from app.services.semantic.chain import SemanticJudge
    from app.services.semantic.policy import RetryPolicy

    def offline(cls, settings=None, **kw):
        return cls([], kw.get("policy") or RetryPolicy())

    monkeypatch.setattr(SemanticJudge, "from_settings", classmethod(offline))


# ---- the fast default run -------------------------------------------------------------------------------------------------
# tests/slow_tests.txt lists tests that take more than a few seconds each (measured; see the header of that file). They get the
# `slow` marker here, so no test file is edited, and pytest.ini deselects the marker by default. A line is a node id prefix:
# `tests/test_x.py` marks the whole file, `tests/test_x.py::test_name` one test (and all its parametrized variants).
import pathlib  # noqa: E402

_SLOW_LIST = pathlib.Path(__file__).with_name("slow_tests.txt")


def _slow_prefixes() -> tuple[str, ...]:
    try:
        lines = _SLOW_LIST.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ()
    ids = (s.split("#", 1)[0].strip().replace("\\", "/") for s in lines)       # a trailing "# 84s" note is allowed
    return tuple(i for i in ids if i)


def pytest_collection_modifyitems(config, items):
    prefixes = _slow_prefixes()
    if not prefixes:
        return
    slow = pytest.mark.slow
    for item in items:
        nodeid = item.nodeid.replace("\\", "/")
        if any(nodeid == p or nodeid.startswith(p + "::") or nodeid.startswith(p + "[") for p in prefixes):
            item.add_marker(slow)
