"""
Central configuration (MVP plan, Section 12).

All secret/environment access routes through this object rather than
scattered os.environ[] calls -- one seam to change when secrets move from
env vars to a dedicated manager.

Secrets are Optional with None defaults so importing any module for tests
or offline work doesn't require a populated .env. Call settings.require()
at the point of actual use instead, which fails loudly with a useful
message rather than an opaque None.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic_settings import BaseSettings, SettingsConfigDict

# V4-hardening Testing §T1 ("NO SYNTHETIC FALLBACKS"): the only three
# runtime environments the substrate recognises. Anything else is a
# misconfiguration and is treated as PRODUCTION (strictest) by
# `Settings.environment` below -- fail closed, never fail open.
_RUNTIME_ENVIRONMENTS = ("TEST", "STAGING", "PRODUCTION")

# backend/, i.e. the directory that actually holds .env.
#
# env_file was a bare ".env", which pydantic-settings resolves against the
# CURRENT WORKING DIRECTORY, not this package. That silently produced a
# fully-default Settings for anything launched from the repo root -- every
# secret None, every require() failing with "set it in your .env" while the
# populated .env sat one directory away. The failure surfaces only at the
# first API call, which for a long ingestion job is after the expensive part
# has already run.
_BACKEND_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    # Later entries win, so a .env in the working directory still overrides
    # the packaged one -- the previous behaviour, kept.
    model_config = SettingsConfigDict(
        env_file=(_BACKEND_ROOT / ".env", ".env"), extra="ignore"
    )

    database_url: Optional[str] = None
    # Control project B ("search/log database", docs/sharding.md): procedure/claim
    # search projections, retrieval/identity decision logs and llm_spend. Unset =
    # everything stays on the control database (single-database deployments).
    search_database_url: Optional[str] = None

    # --- CORS (app/main.py) ---
    # Comma-separated list of allowed browser origins. Single-origin default
    # matches the previous hardcoded dev behavior (http://localhost:3000);
    # production deployments must set this explicitly via the FRONTEND_ORIGIN
    # env var to their real frontend URL(s) -- never "*", since the API
    # accepts credentialed/authenticated requests. See
    # assert_production_config() below, which refuses to boot with
    # ENVIRONMENT=production and a still-default/localhost value here.
    frontend_origin: str = "http://localhost:3000"

    # The website's "Contact" form (POST /v1/contact; app/services/contact.py). All optional so imports work without a
    # .env: with no Turnstile secret the endpoint refuses (503) unless CONTACT_ALLOW_UNVERIFIED=true, which is for local
    # development only. Notification is best-effort email through Resend; the stored row is the source of truth.
    contact_turnstile_secret: Optional[str] = None
    contact_allow_unverified: bool = False
    contact_notify_to: Optional[str] = None      # a shared team alias, never a visitor-supplied address
    contact_notify_from: Optional[str] = None    # an address on a domain verified with the email provider
    resend_api_key: Optional[str] = None

    # Heterogeneous debate panel (Section 7): three distinct model families.
    anthropic_api_key: Optional[str] = None
    fireworks_api_key: Optional[str] = None   # Kimi K3
    openai_api_key: Optional[str] = None      # third seat
    groq_api_key: Optional[str] = None        # Experiment 4 SLM arm -- OpenAI-compatible

    # Judge (Section 8.1 / Nirnaya) must be independent of the panel
    # (enforce_independence checks model family). The panel already uses
    # all three of the above families, so the judge needs a fourth,
    # distinct provider -- Gemini via its OpenAI-compatible endpoint.
    google_api_key: Optional[str] = None
    # GitHub REST token for the ingestion sources (license lookups, PR mining). `backend/.env` names it
    # PERSONAL_GITHUB_TOKEN; declaring it here is what makes a `.env`-only token reach a process that never exported it.
    personal_github_token: Optional[str] = None
    github_token: Optional[str] = None

    # Base64 of 32 random bytes: encrypts the provider keys an organisation's admins enter in the dashboard
    # (app/services/secret_box.py, db/151). Unset means those routes refuse; there is no built-in default key.
    org_key_encryption_key: Optional[str] = None
    # The public URL developers' agents use to reach this API (the governed /v1 gateway), returned by join so the
    # client needs no flag. Unset means join refuses rather than guessing from the request's Host header.
    public_api_url: Optional[str] = None
    voyage_api_key: Optional[str] = None
    # Comma-separated additional Voyage keys, rotated in order on a per-key
    # failure -- same pattern as gemini_api_keys below (embeddings.py::_embed_voyage).
    voyage_api_keys: Optional[str] = None
    # DeepInfra: the tool router's own embedder and reranker (app/tool_routing/providers.py)
    deepinfra_key: Optional[str] = None
    gemini_api_key: Optional[str] = None
    # Comma-separated list of Gemini API keys, rotated in order when a key
    # hits its quota (429). Two free-tier keys double the effective TPM
    # ceiling -- task_008 died in phaseJ precisely because four concurrent
    # simulations exhausted a single key's 30K tokens/minute mid-sweep.
    gemini_api_keys: Optional[str] = None

    # --- Local model provider (development / unblocked testing) ---
    # Any OpenAI-compatible local server (Ollama, LM Studio, llama.cpp's
    # server, vLLM). This exists so the full loop can be exercised with
    # real model output when paid API access isn't available -- the
    # pipeline's genuine unknowns (does a real model emit parseable JSON?
    # does it cite in the expected format?) can't be answered by mocks.
    #
    # Not a production substitute: small local models reason materially
    # worse than frontier ones, so a debate that converges locally says
    # the plumbing works, not that the panel's judgement is sound.
    use_local_models: bool = False
    local_base_url: str = "http://localhost:11434/v1"
    local_panel_models: str = "llama3.2,qwen2.5,mistral"
    local_judge_model: str = "gemma2"
    local_embedding_model: str = "mxbai-embed-large"  # 1024-dim, matches the schema

    # --- Trial synthesis ---
    # The endpoint a synthesized trial's `model` step calls, and the model it asks for. Unset means
    # the trial's first step is a human review instead — the shape every trial had before a
    # deployment configured one. The kernel sends no credential unless its own HTN_MODEL_ENDPOINT
    # names the same URL, so pointing this at a provider also means giving the kernel that key (or
    # putting a gateway in front).
    kell_model_endpoint: Optional[str] = None
    kell_model_name: str = "gpt-4o-mini"

    # --- General Compute (hosted open-weight, OpenAI-compatible) ---
    # An alternative to both the paid closed-model roster and local
    # Ollama: real hosted inference, open-weight models, materially
    # cheaper than the closed frontier roster. Model names are filled in
    # per account (check https://docs.generalcompute.com for the current
    # catalog) rather than hardcoded, since availability changes.
    use_general_compute: bool = False
    general_compute_api_key: Optional[str] = None
    # Comma-separated additional keys, rotated in order when a key hits its
    # quota (429) or is otherwise rejected -- same convention as
    # gemini_api_keys above. general_compute_api_key (if set) is always
    # tried first; these are extra capacity/failover, not a replacement.
    general_compute_api_keys: Optional[str] = None
    # Confirmed via General Compute's own docs (Vercel AI SDK example),
    # not their homepage marketing snippet, which omits the /v1 and is
    # wrong. Get this wrong and every call 404s before it ever reaches a
    # model.
    general_compute_base_url: str = "https://api.generalcompute.com/v1"
    # asyncpg pool per process. Direct Neon connections are capped by the compute's max_connections, so
    # (instances x db_pool_max_size) must stay under it -- or use the -pooler endpoint (see db/session.py).
    db_pool_min_size: int = 1
    db_pool_max_size: int = 10
    # Comma-separated, must be genuinely distinct model families -- the
    # heterogeneity check enforces this at construction, not just at
    # request time, so a bad configuration fails loudly before spending
    # anything.
    general_compute_panel_models: str = ""
    general_compute_judge_model: str = ""
    # Optional second model for transient extraction/provider failures. The
    # same OpenAI-compatible client/base URL is used for both models.
    general_compute_fallback_model: str = ""

    # docs/knowledge_side_improvements.md changes 1-2: keep the verified solution a Procedure was extracted from
    # (procedures.source_locator + source_artifacts role 'verified_solution', migration 124) and return it with the
    # Procedure from find_ways. Off by default: apply migration 124 everywhere first.
    knowledge_verified_examples: bool = False
    # DS-1000 round 4 diagnosis (experiments/ds1000/PREREGISTRATION_4.md): variants of a known task are
    # (correctly) different Goals, so find_ways answered ambiguous/no_match and delivered nothing on ~half of
    # the requests where Kel held the neighbouring verified solution. `related_examples`: on EVERY outcome, up
    # to `limit` verified solutions of judged-similar Goals, labelled "not verified to apply". Needs
    # knowledge_verified_examples (the solutions live on the provenance model). Off until round 5 confirms.
    knowledge_related_examples: bool = False
    knowledge_related_examples_limit: int = 3
    knowledge_related_examples_drop_confidence: float = 0.8
    # On an ambiguous answer, name ONE suggested candidate (the best-scored one that has a way) so the agent
    # does not have to arbitrate between candidates itself. Off until round 5 confirms.
    knowledge_suggested_candidate: bool = False

    # find_ways governor (app/mcp_server/find_ways_governor.py): the server, not the calling model, bounds how
    # it is used -- identical requests are served from cache, a request repeated more than
    # `find_ways_identical_limit` times in the window is refused (tool-call loops), a caller is capped at
    # `find_ways_max_calls_per_window` calls per window, and a request under `find_ways_min_words` words is
    # answered "handle this yourself". Per process (best effort across instances).
    find_ways_governor: bool = True
    find_ways_window_seconds: int = 600
    find_ways_identical_limit: int = 3
    find_ways_max_calls_per_window: int = 30
    find_ways_min_words: int = 3
    # find_ways triage (app/mcp_server/find_ways_triage.py): one semantic-chain judgment (JEV first -- add
    # "triage" to JEV_CAPABILITIES -- then the fallbacks) decides before any search whether the request is a
    # reusable task worth a lookup. Other kinds get `outcome: "not_needed"` at once. Fails toward the lookup:
    # no verdict within `find_ways_triage_timeout_ms`, or a skip below `find_ways_triage_min_confidence`, runs it.
    # MCP tool listing (app/mcp_server/server.py): "progressive" lists only find_ways, discover_tools and
    # use_tool -- the others are found with discover_tools and run with use_tool (and stay
    # callable by name); "all" lists every tool as before.
    mcp_tool_discovery: str = "progressive"
    find_ways_triage: bool = True
    # a hang guard: the same judgment says whether a request asks for a change now (work), and a dispatching client
    # sends nothing to its cheap models without that verdict -- a slow judge must not be cut off at a few seconds
    find_ways_triage_timeout_ms: int = 20000
    find_ways_triage_min_confidence: float = 0.6
    # How find_ways fits a Goal's candidate Procedures to the caller's repo facts (.kell/claims.md):
    # "pairwise" = the claim-conditioned judge scores each candidate on its own (repo_facts.py);
    # "listwise" = one LLM ranks all candidates together over numbered fact sentences
    # (execution/sentence_ranker.py). Pairwise stays the default until listwise is measured.
    find_ways_ranker: str = "pairwise"

    # --- Vertex AI (OAuth2/ADC, no API key) ---
    # The Cloud Run job's own attached service account already has
    # roles/editor (includes aiplatform.endpoints.predict) on this
    # project -- confirmed 2026-09-22, no IAM grant needed. Real IAM-based
    # Vertex AI quota, not a free-tier API-key cap that's shared across
    # every key issued from the same project (the actual root cause of the
    # 429 storms general_compute/gemini key rotation kept hitting). Empty
    # vertex_project disables this tier entirely -- google.auth.default()
    # failing (no ADC available, e.g. plain local dev with no `gcloud auth
    # application-default login`) does too, never fails the job.
    vertex_project: str = ""
    vertex_region: str = "us-central1"
    # Default stays "google/gemini-2.5-flash", which is served from the regional endpoint. The newer
    # Flash models (gemini-3.5/3.6/3.7/3.8-flash, listed in the publisher catalog) are NOT served regionally:
    # on us-central1 they 404 "Publisher model ... not found" (what was seen on 2026-09-22), but they answer
    # on the `global` location. Use them with VERTEX_LLM_LOCATION=global, e.g.
    #   VERTEX_MODEL=google/gemini-3.8-flash  VERTEX_LLM_LOCATION=global
    # (verified live 2026-09-29 through ADC: HTTP 200, bare JSON reply).
    vertex_model: str = "google/gemini-2.5-flash"
    # Location for the chat/extraction models only. Empty = same as vertex_region (unchanged behaviour).
    # Embeddings keep using vertex_region: `gemini-embedding-001` is served regionally.
    vertex_llm_location: str = ""
    # The one model every ingestion pipeline uses (app/ingest/common/llm.py). A `google/...` name must equal
    # vertex_model (served by Vertex); anything else is served by General Compute. Read from .env like every
    # other setting -- it was read from the process environment only, so a value in .env was ignored.
    ingest_model: str = ""
    goal_relation_second_judge_model: str = ""   # empty = ingest_model

    # --- OpenRouter (WAVE-3 debate panel wiring) ---
    # Fourth provider posture next to local / General Compute / the paid
    # closed roster: ONE OpenRouter account serves all four debate seats
    # from OPENROUTER_API_KEY in backend/.env, so scan -> debate -> approve
    # runs end-to-end locally without any other vendor credential.
    # The defaults below are the CHEAP four-family roster PROBED LIVE on
    # the founder account (2026-08-26): every slug answered a tiny
    # completion before being pinned here. Two lessons from that probe,
    # both now load-bearing knowledge:
    #   - catalog listing != endpoint availability: deepseek-chat-v3.2 was
    #     listed by GET /models yet rejected as "not a valid model ID" on
    #     chat; anthropic/claude-3-5-haiku had simply been retired.
    #   - ox-alpha is a REASONING model: give it real max_tokens or it
    #     spends the whole budget thinking and returns empty content
    #     (app/debate/panel.py's OpenRouterAgent passes max_tokens through;
    #     seats default to 2000, ample for this).
    # A slug the account stops serving degrades to a RECORDED skipped turn
    # with its HTTP status in the failure trail -- never silent. Override
    # OPENROUTER_PANEL_MODELS / OPENROUTER_JUDGE_MODEL to taste
    # (https://openrouter.ai/models). Backoff/retry constants live in
    # app/debate/panel.py, not here, so tests prove them retunable without
    # rebuilding Settings.
    use_openrouter: bool = False
    openrouter_api_key: Optional[str] = None
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    # Comma-separated; must be genuinely distinct model families -- the
    # heterogeneity check enforces this at construction, before any spend.
    openrouter_panel_models: str = (
        "ox-alpha,openai/gpt-4o-mini,anthropic/claude-haiku-4.5"
    )
    openrouter_judge_model: str = "google/gemini-2.5-flash"

    # --- Trajectory semantic extraction (trajectory-ingestion-hardening
    # task) cost-aware model routing (app/services/extraction_routing.py) ---
    # Provider-neutral by construction: these two fields only name WHICH
    # model within whichever provider is already configured above
    # (General Compute / OpenRouter / local) counts as "cheap" vs
    # "strong" for this one pipeline -- no new vendor/SDK/API key is
    # introduced. Escalation thresholds are real, tunable numbers (not
    # inlined literals) consulted at call time, same discipline as
    # TRIVIAL_MERGE_MAX_EVENTS/OVERSIZE_SUBDIVIDE_EVENTS in trace_worker.py.
    trajectory_extraction_cheap_model: str = "gemma-4-31B-it"
    trajectory_extraction_strong_model: str = "claude-sonnet-4-6"
    trajectory_extraction_escalation_min_confidence: float = 0.5
    trajectory_extraction_escalation_max_events: int = 60

    # --- Semantic judge provider chain (app/services/semantic) ---
    # ONE provider order for every JEV-style semantic judgment (claim-
    # conditioned applicability/NLI, context retention, summarization,
    # claim-relation). JEV is the preferred fast judge; it is never the only
    # path. Secrets stay in env -- nothing here is ever written to .kell.
    semantic_provider_primary: str = "jev"
    # "vertex" first: real IAM-based Vertex AI quota (OAuth2/ADC), tried
    # before "gemini"'s free-tier API keys, which share one project-level
    # quota bucket regardless of how many distinct keys are configured --
    # confirmed live 2026-09-22 as the actual cause of sustained
    # SemanticJudgmentUnavailable storms even with a healthy key pool.
    semantic_provider_fallbacks: str = "vertex,gemini,gemma"
    # JEV = TypeSafe AI's hosted System One model ("Jev"). ONE endpoint,
    # POST {url}/v1/systemone, body {state, model, questions}, typed
    # choice/score/noul answers back -- see RemoteHTTPJudge in
    # applicability_judge.py. Comma-separated capabilities it really
    # exposes; anything else skips JEV and goes to the next provider.
    jev_base_url: Optional[str] = None
    jev_api_key: Optional[str] = None
    jev_model: str = "jev-latest"
    jev_capabilities: str = "applicability"
    # Gemini over its OpenAI-compatible endpoint; keys reuse gemini_api_key(s)
    # above. Default is a free-tier-eligible flash model.
    semantic_gemini_model: str = "gemini-2.5-flash"
    semantic_gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    # Gemma via the existing local OpenAI-compatible server (local_base_url).
    # LOCAL_MODEL_NAME falls back to local_judge_model when unset.
    local_model_provider: str = "ollama"
    local_model_name: Optional[str] = None
    semantic_provider_timeout_ms: int = 15000
    # How many calls ONE fallback provider (Vertex / Gemini / Gemma) serves at once, across every request in this
    # process. The provider objects live as long as the process, so this is a process-wide cap: at the old fixed 4,
    # the fifth concurrent judgment waited behind four others. JEV is not capped here (it has its own connection
    # pool: JEV_HTTP_MAX_CONNECTIONS). Raise it only as far as the provider's own rate limit allows.
    semantic_provider_concurrency: int = 16
    semantic_provider_retries: int = 2      # attempts per provider
    semantic_job_max_retries: int = 3       # requeue rounds
    semantic_backoff_base_ms: int = 500
    semantic_backoff_max_ms: int = 8000
    semantic_requeue_delay_seconds: int = 60
    # Compaction triggers (don't compact after every tiny event).
    context_compaction_token_threshold: int = 60000
    context_compaction_large_result_tokens: int = 4000
    # Trace ingestion: raw trace_events -> compactor -> extraction prompt.
    # Runs on EVERY episode (no size gate -- short episodes carry junk too);
    # this flag is only a kill switch.
    trace_ingestion_compaction_enabled: bool = True

    # --- Agent execution: file upload/output handling ---
    agent_upload_dir: str = "/tmp/agent_uploads"
    agent_output_dir: str = "/tmp/agent_outputs"
    max_upload_bytes: int = 20 * 1024 * 1024  # 20MB per file -- generous for a
                                                # scanned medical report, still a
                                                # real bound against resource exhaustion

    # Model IDs, overridable without touching code.
    anthropic_model: str = "claude-sonnet-4-6"
    fireworks_model: str = "accounts/fireworks/models/kimi-k3"
    openai_model: str = "gpt-4.1"
    gemini_model: str = "gemini-2.5-pro"
    groq_model: str = "qwen/qwen3.6-27b"  # Experiment 4 SLM arm -- dense, real,
                                            # hosted; confirmed the strongest coding
                                            # option Groq currently serves (the true
                                            # sparse Qwen3.6-35B-A3B isn't available
                                            # via any pay-per-token hosted API as of
                                            # this writing, only self-hosted/on-demand)
    groq_base_url: str = "https://api.groq.com/openai/v1"
    experiment_4_llm_model: str = "deepseek-v3.2"  # switched from gpt-oss-120b:
                                            # real SWE-Bench Verified data shows
                                            # DeepSeek V3.2 clearly ahead on
                                            # practical coding (67.8% vs 62.4%),
                                            # the benchmark closest in shape to
                                            # what this experiment actually tests.
                                            # gpt-oss-120b led on unrelated
                                            # benchmarks (CodeForces, GPQA) but
                                            # those aren't what we're measuring.
                                            # UNCERTAIN: General Compute's exact
                                            # model string wasn't directly
                                            # confirmed from their own docs --
                                            # "deepseek-v3.2" is the most common
                                            # naming convention across other
                                            # providers, but if this 400s, the
                                            # error should list valid model names;
                                            # update this field with whatever that
                                            # says. Still a frontier-ADJACENT
                                            # open-weight model, not a true
                                            # closed-lab frontier system -- same
                                            # honest limit as gpt-oss-120b had.
    embedding_model: str = "voyage-3-large"
    embedding_dimension: int = 1024  # must match VECTOR(n) in 01_ontology.sql

    # Provider chain for embeddings -- tried in order, first success wins.
    # "gemini" needs GEMINI_API_KEY; "voyage" needs VOYAGE_API_KEY. A
    # provider that fails (missing key, 429, outage) falls through to the
    # next instead of starving callers -- the exact failure mode that took
    # down substrate_search mid-phaseH when Voyage's 3-RPM free tier ran dry.
    embedding_provider_chain: str = "gemini,voyage"
    gemini_embedding_model: str = "gemini-embedding-001"
    # EMBEDDING_PROVIDER_CHAIN=openrouter: the same Google model through OpenRouter's /embeddings (OPENROUTER_API_KEY).
    # Empty = "google/" + gemini_embedding_model.
    openrouter_embedding_model: str = ""
    openrouter_embed_max_retries: int = 4
    # Vertex embedding pacing (app/services/embeddings.py::_VertexBatcher). Measured on a new project 2026-09-29:
    # the published `gemini-embedding` quota is 5 requests/min, ~17/min was sustained, and 429s follow beyond that.
    # Every text goes through one queue that sends up to `vertex_embed_max_batch` texts per request, so the quota
    # is spent on requests, not on texts. Raise these when Google grants a higher quota for the project.
    vertex_embed_rpm: int = 12
    vertex_embed_tpm: int = 40_000
    vertex_embed_max_batch: int = 64
    vertex_embed_max_retries: int = 6
    # gemini-embedding-2: location=global, `:embedContent`, its own vector space, 300,000 requests/min on this project.
    # Switch with GEMINI_EMBEDDING_MODEL=gemini-embedding-2 -- and RE-EMBED everything already stored (a different model
    # is a different space; `embedding_model_id` is recorded per row so mixed rows are detectable, not comparable).
    vertex_embed_rpm_gen2: int = 6000
    vertex_embedding_location: str = ""      # "" = global for gemini-embedding-2
    # Shared cross-process TPM budget for Gemini embed calls -- all callers
    # (tau2 sweeps, backfills, smoke tests) draw from one rolling-minute
    # window kept in backend/logs/gemini_bucket.json. Default leaves ~17%
    # headroom under the free tier's 30K tokens/min ceiling. 0 disables.
    embed_tpm_budget: int = 25000
    gemini_usage_log: bool = True
    # Voyage's own AsyncClient ships a real tenacity-based retry/backoff
    # controller (exponential + jitter, capped at 16s/attempt) restricted to
    # RateLimitError | ServiceUnavailableError | Timeout -- exactly the
    # transient-only discipline this codebase already applies by hand in
    # embed_batched. It sits UNUSED at max_retries=0 (the SDK's own default)
    # unless a caller passes a higher value: a single 429 (e.g. the
    # reduced-tier "3 RPM" billing throttle) then fails on the first and only
    # attempt, with no retry at all. This is that value -- bounded, and never
    # applied to a non-transient failure (bad key, malformed request) because
    # the SDK's own retry predicate already excludes those.
    voyage_max_retries: int = 5

    # Debate parameters (Section 7).
    max_debate_rounds: int = 5
    min_supporters_for_eval: int = 2

    # Layer 1 eval gate (Section 8.1).
    groundedness_threshold: float = 0.5

    # Phase 1 P0: hosted execution mode. Default False preserves the
    # local/loopback posture exactly: repo_path stays caller-provided and
    # everything behaves as before. When True, repo-executing entry points
    # refuse any repo_path that is not a registered workspace's
    # server-side storage_path (services/workspace_registry.py) — the
    # caller-controlled filesystem path stops being the authorization
    # mechanism. Refuses to boot in hosted mode without OIDC identity
    # (assert_boot_posture), because hosted mode with anonymous callers
    # would be an authorization boundary with no one to authorize.
    hosted_execution_enabled: bool = False

    # --- Phase 1: Supabase Auth (canonical identity provider) ---
    # Supabase Auth is OIDC-shaped: issuer is {project_url}/auth/v1 and
    # the JWKS lives at {issuer}/.well-known/jwks.json. Setting
    # supabase_project_url (with supabase_jwt_audience) is the
    # zero-issuer-spelling preset: OidcConfig.from_settings derives the
    # rest. Signing keys on Supabase are asymmetric (ES256/RS256) — the
    # preset NEVER allows HS256, because HS256 verification against a
    # leaked anon key would be signature-validation theater. The legacy
    # shared-secret JWT mode is intentionally unsupported by this
    # preset; projects still on it must rotate to asymmetric keys first.
    supabase_project_url: Optional[str] = None
    supabase_jwt_audience: Optional[str] = None
    # Supabase issues every token with aud="authenticated", so one token would work on every service that trusts
    # the project. Tokens from the OAuth flow MCP clients use carry the app's `client_id`; website sessions don't.
    # With this on, the MCP server accepts only client_id tokens and the REST API only tokens without one, so a
    # token leaked from one side can't act on the other. (services/authn.py: supabase_token_allowed)
    split_supabase_tokens: bool = True

    # --- V2 access control ---
    # Private visibility is off until real authentication exists. These
    # two flags are checked together at startup (app/api/deps.py):
    # enabling private content while identity is still an unverified
    # header would expose private data to anyone who sets it.
    private_visibility_enabled: bool = False
    real_auth_enabled: bool = False

    # --- Band 2.9 identity gate (services/authn.py) ---
    # OIDC-only authN: issuer + audience configure token validation; the
    # JWKS URL defaults to <issuer>/.well-known/jwks.json. Both required
    # before any exposure flag may turn on -- assert_boot_posture refuses
    # to boot on half-enabled identity. No user management ships with
    # this: subjects arrive pre-provisioned from the IdP.
    oidc_issuer: Optional[str] = None
    oidc_audience: Optional[str] = None
    oidc_jwks_url: Optional[str] = None
    multi_user_exposure_enabled: bool = False

    # --- Admin API access control (backend/app/api/admin.py) ---
    # REAL GAP FOUND AND CLOSED (2026-09-15): /v1/admin/* had NO auth
    # dependency at all -- app.api.deps.get_scope resolves anonymous by
    # design ("the normal case on a public commons, not a failure"), so
    # without this, anyone reaching the server could trigger real LLM
    # spend (ingestion/process's extract_limit, reextract) or register
    # arbitrary extractors. A shared API key is the coarse, interim gate
    # this founder directive asked for -- no per-caller identity, no
    # audit trail, one secret every real caller must hold, same posture
    # STEALTHLAB_MCP_TOKEN already uses for the MCP server. Env var is
    # ADMIN_API_KEY (this class has no env_prefix -- same plain
    # uppercase-of-field-name convention as database_url/
    # general_compute_api_key). Optional (None) so import/local dev
    # without a .env still works; require_admin_api_key (app/api/deps.py)
    # fails closed (401) on every /v1/admin/* request when this is unset,
    # rather than silently leaving the surface open.
    admin_api_key: Optional[str] = None

    # --- Auth hardening (docs/auth_architecture.md) ---
    # AUTH_ENVIRONMENT names the environment every credential this process
    # accepts was minted for (test|staging|production). When set it MUST equal
    # the runtime environment (runtime_guard) and it is bound into service
    # tokens (`env` claim), so a staging credential can never authenticate to
    # production even with a shared signing key.
    auth_environment: Optional[str] = None
    # Upper bound on how stale cached authorization state (service registry,
    # revocation set) may be. Human identity state (users.is_active,
    # memberships) is NOT cached: it is re-read on every request.
    auth_cache_ttl: float = 30.0
    # Service (worker) credentials: short-lived signed JWTs, separate issuer
    # and audience from Supabase. SERVICE_TOKEN_KEYS is "kid:secret[,kid:secret]"
    # so a rotation can overlap two keys; the alg is pinned (HS256 default).
    service_token_issuer: Optional[str] = None
    service_token_audience: Optional[str] = None
    service_token_keys: Optional[str] = None
    service_token_alg: str = "HS256"
    service_token_max_ttl_seconds: int = 3600
    # Local-project-sync device credentials: a THIRD, distinct trust domain
    # from both the human Supabase/OIDC identity and worker service tokens
    # above -- a local sync device acting on behalf of one signed-in
    # account, scoped to sync:upload only. Own issuer/audience/keys so a
    # token minted here can never verify against either other domain.
    # See docs/local_project_sync_security.md's Implementation Closure §1.
    # Project sync is retired by default (2026-10-08): the /v1/me sync routes answer 404 and the MCP server's
    # /local-sync/* bridge refuses, unless this is true. The frontend needs NEXT_PUBLIC_PROJECT_SYNC=on as well.
    project_sync_enabled: bool = False
    sync_device_token_issuer: Optional[str] = None
    sync_device_token_audience: Optional[str] = None
    sync_device_token_keys: Optional[str] = None
    sync_device_token_alg: str = "HS256"
    sync_device_token_max_ttl_seconds: int = 2_592_000  # 30 days
    # Local sync bridge (app/mcp_server/local_sync_bridge.py): the exact,
    # comma-separated allowlist of browser origins permitted to call the
    # local bridge's /local-sync/* routes. Checked server-side on every
    # request, never delegated to CORS headers alone -- see
    # docs/local_project_sync_security.md §C. Empty/unset means the bridge
    # accepts no browser at all (fails closed, not open).
    sync_bridge_allowed_origins: str = ""
    # The REST API base URL the LOCAL process uploads ongoing encrypted
    # deltas to (app.stealth.ongoing_sync) -- a different concern from
    # sync_bridge_allowed_origins above (that's who may call INTO this
    # local process; this is where this local process calls OUT to).
    # Empty means ongoing sync uploads are disabled on this machine
    # (fails closed -- never guesses a URL).
    sync_upload_api_url: str = ""
    # The legacy static X-Admin-Api-Key. Kept for compatibility; every use is
    # audit-logged and it can be switched off once operators hold scoped
    # identities (admin:ops).
    # None = "not decided": enabled only outside PRODUCTION (see legacy_admin_key_enabled).
    admin_api_key_legacy_enabled: Optional[bool] = None

    # --- MCP server deployment-mode guard (backend/app/mcp_server/server.py) ---
    # OidcAwareTokenVerifier's shared-STEALTHLAB_MCP_TOKEN fallback (no
    # per-caller .subject) is fine for local/single-user dev -- it is
    # exactly what runs when OIDC_ISSUER/OIDC_AUDIENCE are unset. Nothing
    # about that fallback stops a real hosted/multi-user deployment from
    # running on it by accident, silently losing per-user attribution.
    # "single_user" (default, unchanged behavior) leaves the shared-token
    # fallback allowed regardless of OIDC config. "shared" is the explicit
    # hosted/multi-user opt-in: assert_deployment_mode_posture (app/
    # services/authn.py, called at MCP server import time) refuses to boot
    # in this mode unless BOTH OIDC_ISSUER and OIDC_AUDIENCE are set --
    # same "refuse to boot on a bad combination" discipline as
    # assert_boot_posture (REST app, Band 2.9) and
    # tasks_extension.assert_single_worker. Default "single_user" keeps
    # every existing dev setup working unchanged -- this flag must be set
    # explicitly to change behavior, never inferred.
    deployment_mode: str = "single_user"

    # --- V2 governance ---
    # On by default: an unprotected public endpoint that spends money per
    # call is the kind of thing that should require deliberate opt-out,
    # not deliberate opt-in.
    governance_enabled: bool = True
    daily_llm_budget_usd: float = 10.0
    per_viewer_daily_budget_usd: float = 1.0

    # Single-tenant placeholder (Section 12 auth seam).
    default_tenant_id: str = "00000000-0000-0000-0000-000000000001"

    # --- Automatic ingestion loop (app/services/ingestion_scheduler.py) ---
    # The in-process scheduler that turns normal agent work into procedure
    # candidates on a timer, so nothing has to remember to trigger it.
    #
    # ingestion_auto_mode (V1 default "local"): where automatic learning
    #   lands.
    #     "local"  -- P0-1: read the local trace collector output
    #                 (.claude/traces/<session>.jsonl) and write PRIVATE
    #                 candidates into the workspace LocalProcedureStore.
    #                 DB-free. A raw local trace is NEVER uploaded to the
    #                 global server just because auto-learning is on;
    #                 crossing to global stays the explicit publish path.
    #     "global" -- the shared substrate path (POST
    #                 /v1/admin/ingestion/process: trace_events ->
    #                 observations -> claims -> shared procedures). For a
    #                 deliberate shared/company deployment only; needs a DB.
    # Defaults are small and positive so the automatic path does bounded
    # real work; INGESTION_AUTO_ENABLED=false disables it entirely (tests,
    # dev that must do no automatic work).
    ingestion_auto_enabled: bool = True
    ingestion_auto_mode: str = "local"
    ingestion_auto_interval_seconds: int = 60
    # local mode:
    ingestion_auto_workspace: Optional[str] = None      # default: CLAUDE_PROJECT_DIR or cwd
    ingestion_auto_trace_dir: Optional[str] = None       # default: <workspace>/.claude/traces
    ingestion_auto_max_sessions: int = 5
    # global mode:
    ingestion_auto_promote_limit: int = 5
    ingestion_auto_extract_limit: int = 5
    ingestion_auto_job_limit: int = 500

    # --- MCP task-state single-worker guard (Phase 34 / MCP TASK STATE) ---
    # TasksExtension's task store is in-memory and single-process (see
    # app/mcp_server/tasks_extension.py's module docstring: a tasks/get poll
    # routed to a different worker than the one that created the task 404s).
    # This is the explicit, operator-declared MCP server worker count --
    # checked at boot by tasks_extension.assert_single_worker(), mirroring
    # app/services/authn.py's assert_boot_posture(): an explicit settings
    # check that refuses to boot on a bad combination, not runtime process
    # introspection (which uvicorn's --workers does not expose to the app
    # by default). Default 1 matches the documented, load-bearing
    # `uvicorn app.mcp_server.server:app --workers 1` deployment command
    # (README_MCP_SERVER.md, server.py). Set MCP_WORKER_COUNT to whatever a
    # deployment actually launches with -- a mismatch between this and the
    # real `--workers` flag is a deployment-config bug this guard cannot see
    # (see its own docstring's honest limit), but a value >1 here is always
    # refused.
    mcp_worker_count: int = 1

    # --- Game MCP (backend/app/game_mcp/server.py) ---
    # Base URL of the already-running `pokemon-agent` HTTP server (a
    # separate process, not started by this repo) that this MCP server
    # is a thin pass-through client for. Follows the same
    # "central Settings field, Optional/defaulted, overridable via env"
    # convention as local_base_url/general_compute_base_url above --
    # POKEMON_AGENT_BASE_URL overrides it. Defaults to the emulator's
    # documented local dev address; the Game MCP server itself uses no
    # port of its own (stdio transport only, see that module's docstring).
    pokemon_agent_base_url: str = "http://localhost:8765"

    # --- Recursive child ProcedureRuns (MCP hardening B9-B13) ---
    # Explicitly configurable, never hardcoded in the recursion-guard code
    # itself (per the hardening spec's own instruction: "Make sure you
    # don't hardcode these things, and discuss before implementing").
    # Defaults are deliberately conservative -- a genuinely deep/wide
    # legitimate recursive workflow should raise these via config, not by
    # this code silently having no limit.
    procedure_run_max_recursion_depth: int = 5
    procedure_run_max_child_executions: int = 20
    # Wall-clock budget for a whole recursive chain, measured from the
    # ROOT run's started_at. None disables the check entirely -- an
    # explicit opt-out, not an accidental one (the field must be set to
    # None, not merely omitted, since the default below is a real number).
    procedure_run_max_wall_clock_seconds: Optional[int] = 3600
    # Token/tool-call/cost budgets for a whole recursive chain (summed
    # across every execution_runs row sharing the chain's root_run_id,
    # recursion_guard.py::check_recursion_limits) -- the three named
    # budgets B12 lists beyond depth/children/wall-clock. None disables
    # the respective check entirely, same explicit-opt-out discipline as
    # `procedure_run_max_wall_clock_seconds` above. Real usage is
    # accumulated by `durable_run.record_run_usage`, called by the ONE
    # real caller that already aggregates real AgentRun.usage/tool_calls
    # counts (server.py's tier-2 execution path) -- never a hardcoded or
    # estimated figure.
    procedure_run_max_tokens: Optional[int] = None
    procedure_run_max_tool_calls: Optional[int] = None
    procedure_run_max_cost_usd: Optional[float] = None

    # --- Way run execution queue (app/execution/run_worker.py) ---
    # A sandboxed website run takes minutes, longer than a web request may stay open. It used to run in a
    # background task inside the API process; it can now go to the run worker (status 'queued' on way_runs,
    # claimed with a lease). Off by default so a deploy cannot queue runs before the worker service exists:
    # set WAY_RUN_QUEUE=on on the API and MCP services once railway.run-worker.json is deployed.
    way_run_queue: bool = False

    # --- Observability (app/observability.py) ---
    # Optional like every other secret here: absent DSN means Sentry stays
    # off and init() is a no-op, so nothing about local or offline work
    # changes. PRODUCTION_READINESS.md's "What does not exist at all"
    # names observability first -- a hosted failure is currently silent.
    sentry_dsn: Optional[str] = None
    # Sampled, not 1.0: traces are the expensive half and the useful
    # signal here is errors. Overridable per deployment.
    sentry_traces_sample_rate: float = 0.1
    # Tags every event so api/mcp/worker errors are separable in one
    # project rather than three. `environment` is now a computed property
    # (see below): the tri-state TEST/STAGING/PRODUCTION reading doubles as
    # Sentry's environment tag, which is strictly more informative than the
    # former literal "local".
    release: Optional[str] = None

    # --- OpenTelemetry tracing (app/telemetry.py) ---
    # Off by default and vendor-neutral: spans only leave the process when an
    # OTLP endpoint (or the console backend) is configured. Canonical state
    # stays in Postgres either way; traces only reference its ids.
    observability_enabled: bool = False
    # "none" | "console" | "otlp" | "phoenix" (phoenix = otlp with Phoenix's
    # default local endpoint http://localhost:6006).
    observability_backend: str = "none"
    otel_exporter_otlp_endpoint: Optional[str] = None
    otel_service_name: str = "stealthlab"
    # Fraction of routine SUCCESSFUL traces exported in full. Failed runs,
    # failed verification and benchmark runs are always exported in full.
    # Canonical execution_run_events are never sampled.
    stealth_trace_sample_rate: float = 0.1
    stealth_benchmark: bool = False
    # Label for the DB / vector index a retrieval hit (stealth.shard_id).
    stealth_shard_id: str = "primary"
    # JSON {"model-prefix": [usd_per_1M_input, usd_per_1M_output]}. Empty by
    # default: cost is omitted, never guessed.
    stealth_model_prices: Optional[str] = None

    # --- Explicit runtime environment (V4-hardening T1 / K->T1) ----------
    # Tri-state: TEST | STAGING | PRODUCTION. Deliberately a COMPUTED
    # PROPERTY, not a stored pydantic field:
    #   1. it must re-read os.environ on every access so the pytest bypass
    #      (rule 4 below) needs no conftest/fixture change touching every
    #      test in the suite;
    #   2. fail closed -- an unset OR unrecognised value resolves to
    #      PRODUCTION, the strictest reading, never to a permissive guess.
    #      Blanking an env var must never be a way to unlock TEST-only
    #      fakes (mock embedder, no-op auth, in-memory storage).
    #
    # Resolution precedence, first hit wins:
    #   1. STEALTHLAB_ENV env var, upper-cased, if one of the tri-state;
    #   2. ENVIRONMENT env var (legacy fallback), same normalisation;
    #      -- for 1 and 2, an explicit but UNRECOGNISED value yields
    #         PRODUCTION (fail closed) and does NOT fall through to pytest
    #         detection: a garbled explicit signal is a misconfiguration,
    #         not licence to run as TEST;
    #   3. PYTEST_CURRENT_TEST present in os.environ  -> TEST (pytest sets
    #      this per test; keeps the offline suite green with zero edits);
    #   4. otherwise                                  -> PRODUCTION.
    # A recognised explicit value ALWAYS beats the pytest heuristic, so a
    # test may still exercise STAGING/PRODUCTION by exporting STEALTHLAB_ENV.
    @property
    def environment(self) -> str:
        for _var in ("STEALTHLAB_ENV", "ENVIRONMENT"):
            _raw = os.environ.get(_var)
            if _raw and _raw.strip():
                _norm = _raw.strip().upper()
                return _norm if _norm in _RUNTIME_ENVIRONMENTS else "PRODUCTION"
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return "TEST"
        return "PRODUCTION"

    @property
    def is_test(self) -> bool:
        return self.environment == "TEST"

    @property
    def is_staging(self) -> bool:
        return self.environment == "STAGING"

    @property
    def is_production(self) -> bool:
        return self.environment == "PRODUCTION"

    @property
    def legacy_admin_key_enabled(self) -> bool:
        """The static admin key is opt-IN outside TEST: an explicit ADMIN_API_KEY_LEGACY_ENABLED wins, otherwise it
        works only in TEST. (It used to default to on everywhere except PRODUCTION, so a hosted service started with
        STEALTHLAB_ENV=STAGING accepted it -- securityp1.md residual risk #10.)"""
        if self.admin_api_key_legacy_enabled is not None:
            return bool(self.admin_api_key_legacy_enabled)
        return self.environment == "TEST"

    def require(self, field: str) -> str:
        value = getattr(self, field, None)
        if not value:
            raise RuntimeError(
                f"Missing required setting '{field}'. Set {field.upper()} in your .env "
                f"(see .env.example)."
            )
        return value

    @property
    def frontend_origins(self) -> list[str]:
        """FRONTEND_ORIGIN split on commas, for CORSMiddleware's allow_origins."""
        return [origin.strip() for origin in self.frontend_origin.split(",") if origin.strip()]

    def assert_production_config(self) -> None:
        """Refuse to boot with a development-shaped config under ENVIRONMENT=production.

        Mirrors app/services/authn.py's assert_boot_posture: an explicit,
        named check at startup rather than a silent inherited default.
        ENVIRONMENT itself defaults to "local" and is never inferred --
        Railway (or any production host) must set ENVIRONMENT=production
        for this to run at all, so no existing local/dev/CI setup is
        affected by adding this check.
        """
        # `environment` is upper-case (TEST|STAGING|PRODUCTION); the original
        # comparison against lower-case "production" made this whole check dead code.
        if self.environment != "PRODUCTION":
            return
        bad_origins = [
            origin
            for origin in self.frontend_origins
            if "localhost" in origin or "127.0.0.1" in origin
        ]
        if not self.frontend_origins or bad_origins:
            raise RuntimeError(
                "ENVIRONMENT=production but FRONTEND_ORIGIN is unset or still "
                "points at a localhost/127.0.0.1 origin. Set FRONTEND_ORIGIN "
                "to your real frontend URL(s) (comma-separated for more than "
                "one) before deploying."
            )
        if "*" in self.frontend_origins:
            raise RuntimeError(
                "ENVIRONMENT=production but FRONTEND_ORIGIN is \"*\". The API "
                "accepts credentialed requests, so a wildcard origin is not "
                "safe in production -- list the exact frontend origin(s)."
            )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
