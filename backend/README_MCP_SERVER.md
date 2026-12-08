# kell MCP Server — v1

Exposes kell's bi-temporal knowledge/task graph, procedure lifecycle,
Goal/Procedure/Implementation Registry, the Problem/Benchmark/Solution/
Evaluation product model, and a retrieval-grounded coding agent as MCP
tools.

> **`find_best_way` is DEPRECATED (2026-09-28, founder decision). Do not
> extend it or add new callers.** It predates the current v1 architecture
> (`final_architecture.md`: the server only KNOWS, the local planner agent
> plans and does) and its tier-2 behavior -- the server running its own
> sandboxed agent loop against a repo over `repo_path` -- contradicts that
> split outright. Use `find_ways` (knowledge lookup) + `submit_way`
> (propose a Procedure) instead; both are on the default v1 MCP surface
> (see below). There is no like-for-like replacement for tier-2 today --
> that capability was removed by design, not yet reimplemented elsewhere.
> `find_best_way` stays registered, v2-surface-only
> (`STEALTHLAB_MCP_SURFACE=v2`), because real internal callers and tests
> still exercise it (`app/execution/durable_run.py`, `route_decision.py`,
> ~80 files under `backend/tests/`) -- removing it is a separate, larger
> change. Every call now logs a deprecation warning
> (`app/mcp_server/server.py::find_best_way`). Everything below this
> notice describing `find_best_way` as current/recommended predates this
> decision.

> **Debate/decomposition MCP surface removed (2026-09-16, founder
> directive).** `propose_synthesis`, `detect_conflict_trigger`,
> `decompose_task`, `decide_decomposition`, `submit_approval` are no
> longer registered MCP tools. The underlying `app/debate/`,
> `app/api/approval.py`, `app/api/decompose.py` modules and their own REST
> routes are UNTOUCHED (still real, still working over HTTP) -- this
> removed only their MCP exposure, per explicit scope decision. **No MCP
> tool mutates the knowledge graph (`knowledge_nodes`/`edges`) today** --
> a real, disclosed gap, not an oversight, pending a replacement gated
> write path for the Goal-centric model. Every mention of these five
> tools below this point describes REMOVED functionality, kept as
> historical record of what v1 once exposed via MCP -- not current
> behavior.

> **Post-freeze security hardening (`v1-final-2026-09-03.1`).**
> `apply_change_set` was **removed as a public MCP tool**. It was an
> ungated arbitrary knowledge-graph write with no persisted approval and
> no audit row. Graph mutation from MCP THEN went only through the gated
> `submit_approval` (debate scorecards) and `decide_decomposition`
> (decomposition proposals) paths -- both since removed per the notice
> above. See `docs/final-v1.md` § "POST-FREEZE SECURITY HARDENING" and
> `.scratch/final-v1-postfreeze-hardening.md`.

> **Final-V1 update (2026-09-03).** Two changes to what is below:
> 1. **Six product-model tools** were added — `find_problem`,
>    `inspect_problem`, `list_problem_solutions`, `compare_solutions`,
>    `inspect_evaluation`, `find_best_solution` — all read-only, all
>    converging on `app/services/product_model.py` (the same service the
>    `/v1/problems…` REST routes use). `find_best_solution` answers "which
>    known Solution is measurably best for this goal" from completed-
>    Evaluation lineage and a Wilson lower bound; it executes nothing and
>    is distinct from `find_best_way`.
> 2. **`find_best_way` tier-2 and `reproduce_procedure` now execute on the
>    durable substrate** (`app/execution/durable_graph.run_graph_durably`
>    over `execution_runs` / `execution_run_nodes`, migrations 36–37),
>    not the in-memory `execute_task_graph`. `find_best_way` gained a
>    `resume_run_id` parameter: pass the run id of an interrupted run and
>    it resumes through the same tool — completed nodes are not re-run, a
>    `succeeded` node is fenced against stale-worker writes, a concurrent
>    resume is refused. `durable_run` appends the one immutable
>    `executions` row itself on terminal (implementation_id pinned), so
>    those two tools no longer call `record_plan_execution` separately.
>    `inspect_implementation` / `resolve_implementation` now emit the
>    canonical **execution descriptor** (also `GET
>    /v1/implementations/{id}/descriptor`). Full account:
>    `docs/final-v1.md`.

## Setup

1. `pip install -r requirements.txt --break-system-packages` (or `uv run
   --with-editable .` for the Inspector, which picks up `pyproject.toml`
   automatically). Note: `tree-sitter-language-pack` is a real dependency
   introduced by `find_best_way` -- make sure it's actually installed, not
   just listed.
2. `backend/.env` needs real values for at minimum: `DATABASE_URL`,
   `VOYAGE_API_KEY`. (The debate panel's own provider keys --
   `ANTHROPIC_API_KEY`/`FIREWORKS_API_KEY`/`OPENAI_API_KEY`, or
   `USE_GENERAL_COMPUTE=true` + `GENERAL_COMPUTE_API_KEY` -- only matter
   for `app/api/admin.py`/`app/services/human_participation.py`'s debate
   paths now; no MCP tool needs them since the debate MCP surface was
   removed, see the notice above. `diagnose_panel_connectivity.py` still
   confirms the panel responds if you're using those non-MCP paths.)
3. `experiments/swebench_pro/` must exist as a real sibling directory of
   `backend/` -- `find_best_way` imports `Agent`/`RepoSandbox` from there.

## The tools

_This table has never tracked the full live `@server.tool()` list 1:1 (a
pre-existing doc-drift gap, not fixed here) -- see `app/mcp_server/
server.py` for the authoritative list. The five debate/decomposition rows
that used to appear here (`decompose_task`, `decide_decomposition`,
`detect_conflict_trigger`, `propose_synthesis`, `submit_approval`) were
removed 2026-09-16 along with the tools themselves -- see the notice at
the top of this file._

| Tool | What it does | Writes to the graph? |
|---|---|---|
| `retrieve_precedent` | Find prior solved patterns relevant to a query | No -- read-only |
| `check_procedure` | Audit-mode ALLOW/WOULD_REFUSE verdict on reusing a named procedure right now, with evidence | No -- read-only, informs the caller, never blocks |
| `find_best_way` **(DEPRECATED, see notice above)** | Retrieval-grounded coding agent against a real repo on disk | Yes -- to the filesystem, not the graph |
| `search_procedures` | Find procedures applicable to a task/state -- lookup only, nothing executes | No -- read-only |
| `get_procedure` | Fetch one procedure's full current detail by its stable handle | No -- read-only |
| `check_applicability` | Is this NAMED procedure applicable right now, given this state? | No -- read-only |
| `report_execution` | Report a real execution outcome for a NAMED procedure | Yes -- appends evidence/verification stats |
| `submit_procedure` | Submit a new candidate procedure | Yes -- lands as `system_pending_review` by default |
| `decide_procedure` | The real human sign-off action for a candidate procedure: approve/reject | **Yes, gated** |
| `reproduce_procedure` | Re-run an EXISTING procedure's own steps against a real repo (optionally a different, transfer-tier repo) to test whether it still reproduces its claimed result | Yes -- appends reproduction evidence |
| `resolve_implementation` | Which concrete, durable implementation should satisfy this task node? | No -- read/resolve only (as a standalone tool call; see the wiring note below the table) |
| `inspect_implementation` | Fetch one durable implementation row by id | No -- read-only |
| `list_task_implementations` | Every implementation linked to a task_node | No -- read-only |
| `get_implementation_capability` | Capability estimate for one durable implementation | No -- read-only |
| `get_claim_graph` | The current claim graph -- nodes (live claims + lifecycle state) and claim-to-claim relation edges -- the same feed the `/claim-graph` web page renders | No -- read-only |

## MCP primitives: Tools, Resources, Prompts

The server now uses all three MCP primitives, so a host can practise
**progressive disclosure** — start from one Prompt and a couple of
discovery Tools, and pull detail through Resources — instead of reasoning
over ~30 tools every turn.

| Primitive | What it is here | Mutates? |
|---|---|---|
| **Tools** | actions, computation, and mutation. The debate/decomposition tools (`propose_synthesis`, `decompose_task`, `decide_decomposition`, `submit_approval`, `detect_conflict_trigger`) were removed 2026-09-16 -- see the notice at the top of this file. Remaining mutating ones: `find_best_way`, `reproduce_procedure`, `report_execution`, `submit_procedure`, `decide_procedure`, `resume_execution_run`, `retry_run_node`. The rest are read / discovery / computation. | some |
| **Resources** | canonical, id-addressable, read-only knowledge objects, rendered as Markdown. | never |
| **Prompts** | reusable host workflows — orchestration policy text, not business logic and not autonomous execution. | never |

### Resources (read-only)

Each resolves the caller's visibility scope exactly like the tools
(`_caller_access_scope()` — never `unrestricted`), calls the same
underlying service function a tool would, and returns Markdown. An unknown
or out-of-scope id returns a short `# Not found` body. Verification /
approval / staleness state is shown verbatim — a `candidate` procedure is
never rendered as "verified".

| URI | Object | Backed by |
|---|---|---|
| `stealth://procedures/{procedure_id}` | one procedure: capability, use-when, steps, preconditions, constraints, failure modes, evidence summary, verification/approval state, provenance. Accepts the stable handle or a version row id. | `procedure_graph_api.get_procedure_detail` |
| `stealth://problems/{problem_id}` | a Problem + benchmarks + associated solutions + evidence-derived leaderboard | `product_model.get_problem` / `list_problem_benchmarks` / `list_problem_solutions` / `problem_leaderboard` |
| `stealth://problems/{problem_id}/solutions` | association rows for a Problem's Solutions | `product_model.list_problem_solutions` |
| `stealth://claims/{claim_id}` | one structured claim + its live evidence | `claim_graph_api.get_claim` / `get_claim_evidence_api` |
| `stealth://evaluations/{evaluation_id}` | one version-pinned Evaluation: metrics, verification summary, status, linked executions | `product_model.get_evaluation` |
| `stealth://implementations/{implementation_id}` | one durable implementation's **secret-free** descriptor | `implementation_registry.get_descriptor` |
| `stealth://tasks/{task_node_id}/implementations` | active implementations linked to a TaskNode | `implementation_registry.get_for_task` |
| `stealth://runs/{run_id}` | a durable execution run: status, per-node attempt history | `durable_resume.run_status_by_id` / `node_history_by_id` |

> **Not the same thing:** the *resources* inside an imported `SKILL.md`
> package (files, scripts, references) are source-package assets. **MCP
> Resources** are protocol-level readable objects. Different concept,
> same word.

There is also a `resolve_node_resources(node, environment, *, scope)`
helper in `app/mcp_server/resources.py` — the documented seam for future
**node-scoped** context (return only the Procedures / Claims /
Implementations relevant to one TaskNode instead of global context). It
is a thin aggregator over three existing reads and is **not wired into
the execution path yet**.

### Prompts (recommended workflows)

| Prompt | Arguments | Policy it teaches |
|---|---|---|
| `solve_with_stealth` | `task`, `repo_path?` | reuse a verified procedure when one applies (search → read `stealth://procedures/<id>` → `check_applicability` → adapt), else solve it yourself with your own reasoning/tools; `report_execution` when done |
| `debug_with_stealth` | `symptom`, `repo_path?` | pull debugging precedents + failure evidence, form competing hypotheses, use minimum claim context, verify the fix, `report_execution` |
| `research_with_stealth` | `question` | read Procedures / Claims / Problems / Evaluations; separate evidence-backed from hypothesis; surface contradictions and gaps; never present a candidate as fact |
| `improve_with_stealth` | `problem_id?`, `goal?` | inspect the incumbent + its benchmark, name one measurable weakness, `submit_procedure` a challenger, `compare_solutions` under the same benchmark |
| `verify_with_stealth` | `procedure_id` | read stated pre/postconditions, `check_applicability`, `reproduce_procedure`, compare expected vs observed, `report_execution` |
| `contribute_learning` | `summary?` | after novel successful work, capture the reusable method with provenance; distinguish observation / claim / verified procedure; don't submit noise |

### Compact host example (Claude Desktop / Cursor style)

```
load prompt  solve_with_stealth(task="migrate the repo off DataFrame.append", repo_path="/work/app")
  → tool     search_procedures(task="replace DataFrame.append")        # discovery
  → resource read  stealth://procedures/<id>                           # detail, on demand
  → tool     check_applicability(procedure_id=<id>, state={...})       # is it usable here?
  → (adapt + do the work)
  → tool     report_execution(procedure_id=<id>, success=true, context_key="repo:app", success_criteria={...})
```

For a Problem: `improve_with_stealth` → `find_problem` → read
`stealth://problems/<id>` and `stealth://problems/<id>/solutions` →
`compare_solutions`.

Resources and Prompts respect the **same** auth / scope boundaries as the
tools; a public/global object is readable, a private one is invisible
unless the caller's resolved identity can see it.

### `report_execution`'s `success_criteria` is a structured object, not a JSON string

`success_criteria` is a real JSON object argument -- `{"predicate": "...",
"metrics": {...}}` -- sent by the client exactly as any other structured MCP
argument, never JSON-encoded into a string first. The public schema
advertises it as `object | null`.

```json
{
  "procedure_id": "…",
  "success": true,
  "context_key": "repo:my-repo",
  "success_criteria": {
    "predicate": "tests pass",
    "metrics": {"tests_passed": 42, "tests_failed": 0}
  }
}
```

- At least one of `predicate` (non-empty string) or `metrics` (non-empty
  object) is required whenever the field IS supplied -- `{}` or
  `{"predicate": ""}` is REFUSED (invariant #13:
  `app/execution/evidence.py::_check_success_criteria`, backed by the
  DB-level `evidence_success_criteria_chk`).
- Omitting the field entirely on a real success is different from sending
  an empty object: omission lets `record_execution_outcome()` synthesize
  criteria from what the call itself measured (`steps_used`/`match_cost`/
  `realised_savings`); a caller-supplied empty/blank object is refused
  outright. Either way, a success is never recorded on a bare, unexplained
  "it worked" -- the synthesized criteria is a real recorded measurement,
  not a rubber stamp, and an explicitly empty criteria object is rejected
  rather than silently accepted.
- `success=false` reports never carry `success_criteria` -- omit it; the
  service classifies failures via `failure_class` instead (§36).

### Implementation Registry is now wired into the real hot path (2026-09-02)

`resolve_implementation` used to be reachable only as its own standalone MCP
call. As of this pass, `_bind_plan_to_registry()` in `server.py` calls
resolve→bind internally at all four real production call sites that compile
a plan -- `find_best_way`'s tier-1 lookup, plan-only mode, and tier-2, plus
`reproduce_procedure` -- after `compile_plan()` and before
`persist_compiled_plan()`, via the existing `procedures.migrated_from_task_
node_id` link (no new column). A plan-pinning guard checks `find_plan_for_
task(procedure_row_id, task_description)` before any resolve, so replaying
an already-bound plan reuses it verbatim instead of re-resolving to a newer
implementation registered since.

### Graph mutation via MCP: currently none

Historically two tool pairs mutated the knowledge graph from MCP --
`decompose_task`→`decide_decomposition` and `propose_synthesis`→
`submit_approval`, both via the internal `KnowledgeUpdater`, reachable
only from `app/api/approval.py::decide` and `app/api/decompose.py::decide`
(a persisted proposal, a state gate, actor resolution, an audit write).
All five tools were removed from this MCP surface 2026-09-16 (see the
notice at the top of this file). **No MCP tool mutates the knowledge
graph today.** The underlying `app/api/approval.py`/`app/api/decompose.py`
endpoints and `KnowledgeUpdater` are untouched and still real over HTTP --
only their MCP exposure is gone. A manually built change_set for testing
goes through the service layer directly, never the MCP surface (true
before this change too -- `apply_change_set` was already removed in the
post-freeze hardening above).

## Claim-graph viewer (`/claim-graph`)

The HTTP transport also serves a plain, read-only web page for looking at
the live claim graph -- no build step, no CDN, no extra install:

```
uvicorn app.mcp_server.server:app --host 127.0.0.1 --port 8765 --workers 1
# then open http://127.0.0.1:8765/claim-graph
```

- `GET /claim-graph` -- a self-contained HTML page (inline canvas
  force-directed graph). Nodes are live claims, coloured by real
  lifecycle state (`current` / `supported` / `stale` / `disputed` /
  `contradicted` / `retired`); dashed red edges are belief-revision
  relations (`SUPERSEDES` / `CONTRADICTS`), grey edges are the general
  epistemic/structural relations. Click a node for its full statement,
  triple, scope, and relations. Controls: statement filter, node cap,
  "show retired", refresh.
- `GET /claim-graph/data?limit=&include_retired=&q=&with_status=` -- the
  JSON feed (`{nodes, edges, counts, truncated, generated_at}`) the page
  fetches. Same shape as the `get_claim_graph` MCP tool and the REST
  endpoint `GET /v1/claims/graph`.

Both routes are **unauthenticated** (the MCP SDK reserves
`@server.custom_route` for public health-check-style endpoints) and
strictly read-only. That fits the loopback-only default posture; if the
server is ever exposed past `127.0.0.1`, put it behind a reverse
proxy/auth the same as any other read endpoint. `include_retired=false`
(the default) shows only claims still believed. `with_status=false` skips
the per-node lifecycle read for a faster raw dump.

## Quickstart -- MCP Inspector

```
cd backend
MCP_SERVER_REQUEST_TIMEOUT=300000 mcp dev app/mcp_server/server.py:server --with-editable .
```
(Windows cmd: `set MCP_SERVER_REQUEST_TIMEOUT=300000 && mcp dev ...`, or
just raise the timeout in the Inspector's own Configuration panel after
it opens -- the Inspector's default is a real 10s/60s, far too short for
a genuine multi-round debate.)

Test order, cheapest/safest first: `retrieve_precedent` → only then
`find_best_way`, since it costs real API spend. (The debate/decomposition
tools formerly listed here -- `detect_conflict_trigger`, `propose_
synthesis`, `submit_approval`, `decompose_task` -- were removed from the
MCP surface 2026-09-16, see the notice at the top of this file.)

## Health and shutdown (`/healthz`, `/readyz`)

`GET /healthz` is liveness: it returns 200 whenever the event loop answers. `GET /readyz` is readiness:
- it returns 200 only when the pool exists, `SELECT 1` answers within 2 s, the newest control migration
  shipped in the image is applied, and shutdown has not begun;
- otherwise it returns 503, naming the failed check, never a connection string.

Both are unauthenticated and rate-limited per process. On SIGTERM (SIGBREAK on Windows), readiness turns 503
first. Uvicorn (`--timeout-graceful-shutdown 25` in the container) then drains in-flight requests, and the
lifespan closes the pool and flushes Sentry and OpenTelemetry. Code: `app/mcp_server/health.py`. Tests:
`tests/test_mcp_health_offline.py`, plus the live check `scripts/live_shutdown_check.py` (loopback scratch
database only).

## Hosting -- Streamable HTTP, for real clients (Claude Code included)

The Inspector quickstart above uses **stdio** (a subprocess Claude Code or
`mcp dev` spawns and talks to over stdin/stdout). This section is for
**hosting** the same `server` object over HTTP so any Streamable HTTP client
can connect to it, including a Claude Code instance on a different machine
on your network.

**Requires `mcp[cli]>=2.0.0`** (`pyproject.toml`/`requirements.txt` are
already pinned to it). The 1.x line ships `FastMCP`/`Server`, not the
`MCPServer` class this file uses -- confirmed by a real failing import
against 1.29.0, not assumed from changelogs.

**Why this stays loopback-only.** `DATABASE_URL` is a local Postgres
instance -- a cloud-hosted server could not reach it. More importantly,
`find_best_way`'s `repo_path` is caller-controlled (see "Known v1
limitations" below); a bearer token gates *who* can call these tools, it
does not make every tool safe against *anyone* holding a valid token.
Treat this as a way to reach the server from
another process/machine you already trust, not as a public deployment.

### Identity: what gets attributed on `approved_by`/`created_by`/`author`

**Default posture (no extra config): every caller looks the same.** The
bearer token below gates *whether* a caller may reach the server at all; it
does not by itself distinguish *which* caller is calling. Every write-path
tool (`decide_procedure`, etc.) attributes to a caller-supplied,
self-asserted parameter (`approver_id` and
similar) unless a real identity resolves -- fine for local/single-user use,
but in a real shared deployment any caller holding the one shared token can
claim to be anyone via that parameter.

**Real per-caller identity, when you want it: configure OIDC.** Set
`OIDC_ISSUER` + `OIDC_AUDIENCE` (and optionally `OIDC_JWKS_URL`) in
`backend/.env` -- the exact same settings fields
`app.services.authn.install_actor_middleware` already reads for the REST
app (`app/main.py`, port 8000). This server's token verifier
(`OidcAwareTokenVerifier`, `app/mcp_server/server.py`) then tries OIDC
validation FIRST on every bearer it's handed: a caller presenting a real,
signed token from that IdP gets attributed under that token's real `sub`
claim, and a caller-supplied `approver_id`/`actor_id`-shaped parameter is
ignored for trust purposes whenever a real identity resolved this way --
proven against a real Postgres, with two distinct signed identities, by
`test_mcp_server_identity_e2e.py::test_two_distinct_oidc_identities_
attribute_to_distinct_rows_and_ignore_spoofed_approver_id`. A bearer that
does not validate as an OIDC token for that issuer/audience still falls
back to the shared `STEALTHLAB_MCP_TOKEN` check below, unchanged -- OIDC
support is additive, never a replacement for the loopback gate.

No second auth model was invented for this: it is the same OIDC
validation code (`app.services.authn.validate_token_async`/`OidcConfig`/
`FetchingJwks`) the REST app already uses, reused here rather than
reimplemented.

**Remote sign-in (OAuth 2.1 via Supabase Auth).** With the Supabase Auth
preset set (`SUPABASE_PROJECT_URL` + `SUPABASE_JWT_AUDIENCE`, the same
project prod_frontend signs users in with), remote MCP clients (Claude,
Cursor, VS Code, MCP Inspector) sign in on their own:

1. A call with no token gets `401` with
   `WWW-Authenticate: Bearer ..., resource_metadata=".../.well-known/oauth-protected-resource/mcp"`.
2. That document (RFC 9728) names `https://<ref>.supabase.co/auth/v1` as
   the authorization server and advertises `openid email profile`.
3. The client registers itself (dynamic client registration) and opens the
   browser at Supabase's `/authorize` (PKCE S256).
4. Supabase sends the user to prod_frontend's `/oauth/consent`; they sign in
   if needed and click Allow or Deny. Allowed apps are listed, and can be
   removed, at `/account/connections`.
5. The client exchanges the code for a Supabase access + refresh token and
   sends the access token on every call; this server validates it against
   the project's JWKS.

Code: `app/mcp_server/oauth_resource.py` (flow, metadata, the anonymous-read
default), `prod_frontend/app/oauth/consent/`, `prod_frontend/lib/oauth-consent.ts`.
Tests: `tests/test_mcp_oauth_resource_offline.py` (drives the 401 →
metadata → authenticated call through a real SDK app) and
`prod_frontend/tests/oauth-consent.test.ts`.

To turn it on:

- Set `STEALTHLAB_MCP_PUBLIC_URL` to the server's public origin (for example
  `https://mcp.example.com`) and the Supabase preset in `backend/.env`.
- In the Supabase dashboard, open **Authentication → OAuth Server**: enable
  the OAuth 2.1 server, enable dynamic client registration, and set the
  authorization path to `/oauth/consent` (Site URL = prod_frontend's origin).

Anonymous reads: a token-less client never sees a 401, so it would never
start sign-in. Whenever the Supabase preset is configured -- hosted or on
this machine -- they are therefore **off** by default: a client connects
with no token, gets the 401, and the person signs in in the browser. The
client stores the Supabase access + refresh token and refreshes it itself,
so no static token belongs in its config. Without the preset (the
stealthlab-connect package, a bare checkout) anonymous reads stay on.
`STEALTHLAB_MCP_ANONYMOUS_READS=1` or `0` overrides.

Limits, stated plainly: Supabase supports only the standard scopes, so
there is no per-tool scope step-up (a 403 asking for more); `stealthlab:tools`
is granted server-side to every validated token and per-tool scopes are
enforced as before. Supabase does not document RFC 8707 resource binding and
its tokens carry `aud="authenticated"`, so audience can't tell services apart.
Instead tokens are split by origin (`SPLIT_SUPABASE_TOKENS`, on by default):
this server accepts only tokens from the OAuth flow (they carry the app's
`client_id`), the REST API only website sessions (no `client_id`). A token
leaked from one side can't act on the other. Removing an app stops refreshes at once; a token it already
holds stays valid until it expires (one hour by default).

### 1. Generate a token and set it

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Add it to `backend/.env` (gitignored -- confirmed via `git check-ignore`,
never commit this) as `STEALTHLAB_MCP_TOKEN=...`. The server fails at
**import time**, not on the first tool call, if this is unset -- same
discipline as `lifespan`'s existing `DATABASE_URL` check.

### 2. Run it

```bash
cd backend
uvicorn app.mcp_server.server:app --host 127.0.0.1 --port 8765 --workers 1
```

**Windows, multiple Python installs:** if this fails with
`ModuleNotFoundError: No module named 'mcp'` even though step 1's install
succeeded, the bare `uvicorn` on `PATH` is resolving to a *different*
Python install than the one `pip`/`python` point at (verified 2026-08-28:
`uvicorn.exe` on `PATH` came from a separate Python 3.11 install with no
project deps, while `pip install -r requirements.txt` had gone to a 3.14
install). Use `python -m uvicorn ...` instead -- it always runs under
whichever `python` resolves to.

`app` is `server.streamable_http_app()`, exposed at module level; it serves
`/mcp`. The server is stateless over HTTP and does not register the Tasks
extension, so `--workers` may be more than 1. `backend/Dockerfile.mcp-server`
defaults to two workers and `railway.mcp.json` runs two replicas. Each worker
keeps its own `find_ways` governor windows/cache, triage memo and DB pool, so
per-worker rate limits are looser by the worker count; keep
workers x `DB_POOL_MAX_SIZE` x replicas under the database's connection limit.
Port 8765 avoids colliding with `app/main.py`'s FastAPI app, which already uses
uvicorn's conventional 8000.

Confirm auth is actually enforced before connecting anything to it:

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8765/mcp
# expect 401

curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8765/mcp \
  -H "Authorization: Bearer $STEALTHLAB_MCP_TOKEN"
# expect NOT 401
```

A 200 on the *unauthenticated* call means the token check did not take
effect and the endpoint is open to anything that can reach that port.

### 3. Connect Claude Code

**The repo already ships a committed `.mcp.json`** registering this server
at `http://127.0.0.1:8765/mcp`, so a fresh clone needs no `claude mcp add`
at all. It carries no secret -- the header is written as

```json
"Authorization": "Bearer ${STEALTHLAB_MCP_TOKEN}"
```

and Claude Code expands `${VAR}` from the environment at load time. The
only requirement is that **`STEALTHLAB_MCP_TOKEN` is exported in the shell
you launch `claude` from** -- putting it in `backend/.env` is enough for
the server, but NOT for the client, which never reads that file.

```bash
export STEALTHLAB_MCP_TOKEN=...   # same value the server was started with
claude   # `/mcp` should now list stealthlab as connected
```

If you would rather register it yourself instead of using the committed
file, use **`--scope local`, not `project`**:

```bash
claude mcp add --transport http stealthlab http://127.0.0.1:8765/mcp \
  --header "Authorization: Bearer $STEALTHLAB_MCP_TOKEN" \
  --scope local
```

`--scope project` would have the CLI write your **literal, expanded** token
into `.mcp.json` and overwrite the env-var placeholder above -- committing
a live credential. Local scope keeps the entry in `~/.claude.json` instead.
That is also where an existing local registration lives, and a local entry
takes precedence over the committed one, so if `/mcp` shows a stale URL or
token, check `~/.claude.json` first.

`find_best_way` is genuinely long-running; raise the
per-server tool timeout past Claude Code's default by adding a `timeout`
(milliseconds) field to the server's entry in `~/.claude.json`:

```json
"stealthlab": {
  "type": "http",
  "url": "http://127.0.0.1:8765/mcp",
  "headers": { "Authorization": "Bearer ..." },
  "timeout": 600000
}
```

Then `claude mcp list` should show `stealthlab ✔ Connected`. `! Needs
authentication` means the header did not land; `✘ Failed to connect` means
either uvicorn or the database is not actually up.

## Example workflow -- knowledge-conflict governance loop (HISTORICAL)

This workflow described the debate/decomposition MCP tools removed
2026-09-16 (see the notice at the top of this file) -- kept as a record
of what v1 once did, not something callable via MCP today. The underlying
mechanism (`app/api/decompose.py`, `app/api/approval.py`, `app/debate/`)
still works exactly as described below, just over HTTP/direct import, not
MCP:

1. `decompose_task("we updated our vacation policy to 20 days")` → proposal
2. `decide_decomposition(<decomposition_id>, approver_id, "approved")` →
   commits the new node
3. `detect_conflict_trigger(<new_node_id>)` → finds the old "15 days" node,
   opens a real trigger
4. `propose_synthesis(<trigger_id>)` → real debate, produces a scorecard
   recommending "20 supersedes 15, effective [date]"
5. A human reviews the scorecard
6. `submit_approval(<scorecard_id>, approver_id, "approved")` → applies +
   audits + closes the debate, atomically

For the coding-assistant use case, it's just one call:
`find_best_way(task_description, repo_path)` -- internally does its own
retrieval grounding, no multi-step governance loop needed.

## Getting collector traces into Postgres

None of the 20 tools above load `.claude/traces/*.jsonl` collector files into
the database themselves. Run `scripts/run_ingestion.py` for that:

```bash
cd backend
python scripts/run_ingestion.py --once
```

Free (no model calls); drives collector files through
`process_collector_file()`/`process_pending_jobs()` into `trace_events` and
`observations`. It stops there today — episode assembly is bypassed
entirely and the break is at observation → claim, so `retrieve_precedent`
won't see anything new from a run of this script alone (see `demo.md`'s C2
entry-point note and §3 reuse-demonstration checklist item for the
engine-verified measurement).

## Known v1 limitations, stated plainly

- **The debate/decomposition MCP tools no longer exist** (`propose_
  synthesis`, `detect_conflict_trigger`, `decompose_task`, `decide_
  decomposition`, `submit_approval` -- removed 2026-09-16, see the notice
  at the top of this file). The historical limitations they carried
  (Layer 2 empirical replay evaluation was never wired into `propose_
  synthesis`; only knowledge-vs-knowledge conflicts were ever covered, not
  the metric-threshold trigger detector) are now moot for MCP specifically
  -- both remain real, disclosed limitations of the underlying `app/
  debate/` module for anyone calling it directly/over HTTP.
- **Bulk/bootstrap ingestion isn't exposed.** `Onboarder.seed()` (hand-authored
  workflow specs), `POST /v1/traces` (OTel-shaped agentic workflow trace
  ingestion), and `POST /v1/admin/failure-routes/process` (real production
  consumer for `fetch_route_queue()`, landed 2026-09-02) are all real,
  working REST endpoints, just not MCP-wrapped -- going around the MCP
  server directly is required to reach any of them.
- **The Tasks extension is not wired into the served MCP app.** `server.py`
  registers no extensions (the v1 transport is stateless); `tasks_extension.py`
  remains as a reference implementation. Multiple workers and replicas are
  therefore safe. Per-worker caches (`find_ways` governor windows, triage memo)
  make per-process rate limits looser by the worker count, never tighter.
- **`repo_path` in `find_best_way` is caller-controlled.** `RepoSandbox` prevents
  edits from escaping `repo_path` itself, but nothing stops a caller from
  pointing `repo_path` at a sensitive real directory in the first place.
  Fine for trusted/internal use (this project's current, explicit posture),
  not for untrusted multi-tenant deployment.
- **Rule extraction / SHADOW→ENFORCE lifecycle status is unconfirmed** --
  no code for this was found in this session's review. Worth checking
  whether it exists at all before treating it as an "MCP gap" specifically.
- **Closed post-freeze (`v1-final-2026-09-03.1`):** the raw ungated
  `apply_change_set` write primitive was **removed from the public MCP
  surface**. It is no longer in `tools/list` and is not callable by any
  token holder. Graph mutation from MCP was then gated through
  `submit_approval`/`decide_decomposition` -- both since ALSO removed
  (2026-09-16, see the top of this file). **No MCP tool mutates the
  knowledge graph today** -- a real, disclosed gap pending a replacement
  gated write path for the Goal-centric model, not an oversight.

## Test scripts included

Each one documents exactly what it does and doesn't verify (most are
honestly stubbed around real network walls this dev sandbox couldn't
reach -- Supabase, Voyage, and your LLM panel providers -- re-run them on
real infra to close that gap):

- `test_apply_change_set_live.py` (probe for the now-removed public tool;
  retained only as a historical marker, does not run)
- `test_tasks_extension_live.py`
- `test_find_best_way_live.py`
- `cleanup_orphaned_debate.py` -- utility, not a test (for `app/debate/`
  directly, e.g. via `app/api/admin.py`'s debate path -- not MCP-specific)
- `diagnose_panel_connectivity.py` -- utility, not a test

(`test_propose_synthesis_live.py`, `test_detect_conflict_trigger_live.py`,
`test_decompose_decide_live.py`, `test_orphan_cleanup_live.py`, and
`test_submit_approval_live.py` were DELETED 2026-09-16 along with the MCP
tools they probed -- see the notice at the top of this file.)
