# Slice S10 — Paid & Async Commercial Tools (Explee-Class) + No-Stroke Elevation Polish

**Last edited:** 2026-12-10
**Status:** ⬜ **Spec ready** *(depends on S04, S05, S09; design contract in [`docs/design.md`](../design.md) & [`docs/ios_animation.md`](../ios_animation.md))*

## 1. Goal & Measurable Success Criteria

1. **Self-serve paid & async SaaS tools (e.g., Explee explainer videos, commercial render/API tools):** Publishers register a public MCP or HTTPS tool, seal their own API key (`destination_host` bound), set a `per_call` or `metered` price in paise + daily spend/call caps, support long-running `202 Accepted` renders without hitting the 15 s HTTP timeout, stream finished media artifacts into `room_blobs` (`bb:sha256/...`), and get paid automatically via `creator_earnings(kind='tool_usage')`.
2. **No-stroke, soft-elevation UI overhaul ([`docs/design.md`](../design.md)):** Remove `1px` borders/strokes from all buttons across the site and from all cards/containers on Creator Studio (`/studio`), replacing them with layered soft drop shadows (`--shadow-btn`, `--shadow-card`) and tonal contrast (`--surface` on `--paper`, dark-mode parity), preserving `docs/ios_animation.md` motion rules.

## 2. Non-Goals

* Building a bespoke video editor inside kell (external tools render; kell ingests artifacts into `RunFilePanel`).
* Replacing RazorpayX or `creator_earnings` with a second payout engine.

## 3. Contracts

### 3.1 Schema (`backend/db/265_paid_async_tools.sql`, additive & idempotent)
* Extend `tool_registrations`:
  * Widen `pricing_model CHECK` to `('free', 'per_call', 'metered', 'byo_only')`.
  * Add `unit_label text NOT NULL DEFAULT 'call'`, `max_unit_price_paise bigint NOT NULL DEFAULT 0`, `execution_mode text NOT NULL DEFAULT 'sync' CHECK (execution_mode IN ('sync', 'async_poll', 'async_webhook'))`, `max_duration_s integer NOT NULL DEFAULT 60 CHECK (max_duration_s BETWEEN 5 AND 600)`, `daily_call_cap integer`, `daily_spend_cap_paise bigint`.
* Extend `tool_calls`:
  * Add `charged_paise bigint NOT NULL DEFAULT 0 CHECK (charged_paise >= 0)` and `units numeric(10,3)` so settlement uses exact integer paise (not float `cost_usd`).

### 3.2 Pre-Call Budget, Caps & Async `202 Accepted` Bridge (`internal_tools.py`, `tool_registry.py`, `htn-server`)
* **Pre-call entitlement guard:** Before dialing a paid `public` tool (`pricing_model IN ('per_call','metered')` and `unit_price_paise > 0`):
  1. Check publisher's `daily_call_cap` / `daily_spend_cap_paise` (protecting the publisher's Explee API balance from abuse).
  2. Verify the run's upfront paid budget covers `max_cost_paise` OR reserve atomically from the buyer's wallet (`pg_advisory_xact_lock("wallet:...")`); on insufficient balance, return typed `402 TOOL_BUDGET_REQUIRED` so the room parks with an inline top-up CTA.
* **Async render flow (`202 Accepted`):**
  * When an `async_poll` / `async_webhook` tool returns `202` with `job_id` / `poll_url` (validated by `url_guard` on the **same `destination_host`**), `internal_tools.py` returns `202` to `htn-server`, which parks the step (`SUSPENDED` with `wake_at_ms` + `max_duration_s` deadline) instead of holding a 15 s socket.
  * On completion, ingest returned media URLs (`.mp4`/`.png`/`.pdf`, size-capped) into `raw_objects` + `room_blobs` (`bb:sha256/...`), record exact `charged_paise` (clamped to `max_unit_price_paise`) in `tool_calls`, and wake the room.
  * **Failure = ₹0:** Refused, timed-out, or 5xx calls record `charged_paise = 0` and release any wallet reservation.
* **Settlement:** `procedure_billing.settle_run` sums `tool_calls.charged_paise` per tool owner into `creator_earnings(kind='tool_usage')` (platform clearing fee 10–15%, remainder to publisher). Require a configured payout account before setting `unit_price_paise > 0`.

### 3.3 No-Stroke / Soft-Elevation UI Overhaul (`docs/design.md`)
* Define `--shadow-btn`, `--shadow-btn-hover`, `--shadow-btn-active`, `--shadow-card`, `--shadow-card-hover` (light + dark mode) in `routing_kell_frontend/app/globals.css`.
* **Buttons everywhere:** Replace `border: 1px solid ...` strokes with `border: 0` + `box-shadow: var(--shadow-btn)` + `--dg-micro` lift/press transitions across `globals.css`, `chat.css`, `submit.css`, `review.css`, `moderation.css`, and `studio.css`.
* **Creator Studio (`/studio`):** Remove every box stroke on `.st-nav`, `.st-rail-links`, `.st-canvas`, `.st-card`, `.st-way-row`, `.st-insp-box`, `.st-code`, and `.sw-step`; rely on clean tonal layering (`--surface` over `--paper`) + soft drop shadows + whitespace.
* **`/account/tools` & `WayRunPanel`:** Add publisher pricing + async render settings (`per_call` / `metered`, `unit_price_paise`, `execution_mode`, `daily_call_cap`) on `/account/tools`, show live `"Rendering in <Tool>…"` progress during `202` park, and play ingested `.mp4`/`.pdf` in `RunFilePanel` (`Range: 206`) with per-file attribution (`Made by @<tool_owner>`).

### 3.4 Goal-First Catalogue Filtering (`goal_id` + `SPECIALIZES` Hierarchy) & Explicit Parent Goal Persistence
* **Backend (`backend/app/submissions/public_catalog.py`, `backend/app/mcp_server/submission_routes.py`):**
  * Extend `GET /v1/goals/submissions/public` and `public_catalog.list_public(..., goal_id: str = "")` to accept an optional `goal_id` UUID query parameter.
  * When `goal_id` is provided, collect the target Goal and all descendant Goals reachable via `goal_relations` (`relation_type = 'SPECIALIZES'`, bounded recursive CTE up to depth 5, cycle-safe) and return all approved `goal_submissions` (via `parent_procedure_id → procedures.achieves_goal_id` or `goal_submissions.goal_id`) and published `procedures` whose `achieves_goal_id` is in that set (combining with `q` if also supplied).
  * Update `domain_search._search_goals` `procedure_count` (or keep fast count) so Goal chips accurately reflect Ways under that Goal + its specializations.
* **Explicit `Specializes:` edge on submit (`backend/app/submissions/` & `routing_kell_frontend/lib/submissions-api.ts`):**
  * Accept optional `specializes: str` in `POST /v1/goals/submissions` (sent from `SubmitWay.tsx` when `draft.specializes` is set, including forks from `/studio?fork=<id>`).
  * When `specializes` is non-empty, resolve or create the parent Goal in `goals` and upsert a `(child_goal_id, 'SPECIALIZES', parent_goal_id)` edge in `goal_relations` (preventing self-loops/cycles).
* **Frontend (`routing_kell_frontend/lib/use-public-ways.ts`, `routing_kell_frontend/app/task/page.tsx`):**
  * Clicking a Goal chip on `/task` filters by `goal_id` (URL `/task?goal=<id>&q=<name>`), highlights the active Goal chip (`--soft` pill with clear `×` button), and shows every Way achieving that Goal or its `SPECIALIZES` sub-goals.

### 3.5 Multi-Provider Sandboxes (Agent37 / Modal / E2B / Daytona) + Safe Per-Step Internet Egress + Built-In GitHub Repo Fetch Tool
* **Unified Sandbox Provider Layer (`backend/app/services/sandbox_providers.py`, wired behind `backend/app/api/internal_sandbox.py`):**
  * Abstract `POST /internal/sandbox/exec` behind a single provider router selected by `SANDBOX_PROVIDER=agent37 | modal | e2b | daytona` (or optional per-request `provider` when allowed), with automatic fallback to the first configured provider.
  * Each adapter implements `exec_script(language, script, stdin, timeout_s, network_policy) -> {exit_code, stdout, stderr, wall_ms, provider}`:
    * **Agent37** (existing HTTP flow, `AGENT37_API_KEY`).
    * **Modal** (`MODAL_TOKEN_ID` + `MODAL_TOKEN_SECRET`, gVisor `block_network` toggle).
    * **E2B** (`E2B_API_KEY`, E2B REST/SDK sandbox exec).
    * **Daytona** (`DAYTONA_API_KEY` + `DAYTONA_API_URL`, Daytona workspace exec).
  * **Safe Per-Step Network Policy (`network: "deny-all" | "github" | "public_only"`):**
    * Default remains `"deny-all"`.
    * `"github"` allows HTTPS egress to `github.com`, `api.github.com`, `raw.githubusercontent.com`, and `codeload.github.com` only.
    * `"public_only"` allows public internet HTTPS egress while blocking private/RFC1918/loopback/cloud-metadata IP ranges (`url_guard` parity).
    * **IFC / ZDR invariant:** Whenever `data_class == "strict_zdr"` (or `PRIVATE` tainted inputs are present), `"public_only"` is refused with `403 ZDR_EGRESS_FORBIDDEN` — only `"deny-all"` (or `"github"` for pre-run repo clone) is permitted.
* **Built-In GitHub Repo Snapshot Tool (`backend/app/api/tools.py` — `GET/POST /v1/tools/github/fetch`, plus MCP parity):**
  * Expose a built-in Kell HTTPS tool (`GET /v1/tools/github/fetch` manifest + `POST /v1/tools/github/fetch` execution) that accepts `{repo_url, ref?, paths?, max_files?, max_bytes?}`:
    * Validates `repo_url` against `github.com` via `url_guard` (SSRF-safe).
    * Downloads the pinned commit tarball via GitHub API/codeload (using optional buyer GitHub OAuth token for private repos, or unauthenticated for public repos), skips binaries/`node_modules`/`.git`, caps size (`<= 256 KB` summary / `<= 50` key files), and returns `{owner, repo, commit_sha, tree, files: [{path, content}]}` directly into the step's blackboard output.
  * Seed/register this tool in `tool_registrations` as a public approved tool (and keep Remote GitHub MCP `https://api.githubcopilot.com/mcp/` available as a 1-click preset on `/account/tools` so Ways can use either the built-in zero-config GitHub Fetch tool or full GitHub MCP!).
* **Studio & Authoring (`routing_kell_frontend/lib/studio-markdown.ts`, `components/submit/LocatorField.tsx`):**
  * Allow optional `- network: deny-all | github | public_only` and `- sandbox: agent37 | modal | e2b | daytona` on automated/script steps in `procedure.md` + `KELL_WAY_AUTHOR_PROMPT`.

### 3.6 Symmetric 2-URL Self-Serve Tools & Models (`auth_url` + `destination_host` Reuse + `/v1/models/probe`)
* **Schema (`backend/db/269_tool_and_model_auth_urls.sql`, additive & idempotent):**
  * `ALTER TABLE tool_registrations ADD COLUMN IF NOT EXISTS auth_url text;`
  * `ALTER TABLE user_provider_keys ADD COLUMN IF NOT EXISTS auth_url text, ADD COLUMN IF NOT EXISTS destination_host text, ADD COLUMN IF NOT EXISTS daily_spend_cap_paise bigint;`
  * Add partial index on `tool_credentials (owner_id, destination_host) WHERE revoked_at IS NULL` (if `destination_host` column exists; else index on `tool_registrations (lower(url))`).
* **Same-Registrable-Domain Guard (`backend/app/services/url_guard.py` or helper):**
  * Helper `same_registrable_domain(usage_url, auth_url) -> bool`: both must be `https://`, pass `url_guard`, and share the same registrable domain (e.g. `mcp.exa.ai` and `dashboard.exa.ai` both end in `exa.ai`; `api.hinoki.ai` and `hinoki.ai` both end in `hinoki.ai`). Refuse cross-domain phishing URLs with `400 AUTH_URL_DOMAIN_MISMATCH`.
* **Tools (`/account/tools` + `tool_registry.py` + `tool_credentials.py` + `room_runs.py`):**
  * Accept optional `auth_url` on `POST /v1/tools/registrations` (validated via `same_registrable_domain`).
  * In `tool_credentials` lookup: if no credential row exists for `(owner_id, registration_id)`, fall back to the latest active credential owned by `owner_id` bound to the same `destination_host` so buyers connect a provider (e.g. Exa, Parallel, Monid) once and reuse it across Ways.
  * In `room_runs.py::_needs_credential()`: prefer the registration's stored `auth_url` (displaying its exact host, e.g. `Opens dashboard.exa.ai ↗`), falling back to `_provider_signup_info()`.
* **Models (`/account/models` + `user_models.py` + `POST /v1/models/probe`):**
  * Add `POST /v1/models/probe` (`{base_url}`) validated via `url_guard` (5 s timeout) that probes `GET {base_url}/models` and returns `{base_url, destination_host, models: [...], auth_required}`.
  * Accept optional `auth_url` (same-registrable-domain validated) and `daily_spend_cap_paise` on `user_models` registration; default `zdr_safe = false` for unknown custom hosts; reuse buyer credentials by `destination_host` when resolving BYO model connections.
  * Update `routing_kell_frontend/app/account/tools/page.tsx` and `app/account/models/page.tsx` to include the optional **Auth / API-keys URL** input (styled per `docs/design.md §4`) and **Detect** button on `/account/models`.

### 3.7 Zero-Friction Creator Upload & User Run Onboarding (Minimal-Step Flows)
* **Creator / Developer Upload Flow (`/studio` — `CreatorStudio.tsx`, `SubmitWay.tsx`, `LocatorField.tsx`):**
  1. **Inline Probe & Quick-Register (Zero Page Hops):** Pasting any unregistered `https://...` MCP/OpenAPI/HTTPS URL into `LocatorField.tsx` offers an inline **"Probe & Register"** action (`POST /v1/tools/probe` → `POST /v1/tools/registrations` with optional `auth_url`) and writes the resulting `tool://<reg>/<tool>` directly into the step without leaving `/studio`. Same inline **"Probe & Connect"** popover for custom model `base_url` via `POST /v1/models/probe`.
  2. **Live Preflight Lint before Submit:** Before hitting Submit, validate the draft live in `/studio` (goal + description + ≥1 step, every `tool://` resolves to an approved/owned registration, every `{{var}}` maps to a declared input or prior output, step budgets within ceiling) and render inline 1-click fix pills instead of failing after submission.
  3. **Progressive Disclosure + Draft Auto-Save:** Show only **Title, Kind (`Human / Model / Tool`), and Prompt / Needs** per step by default; fold `check:`, `outputs:`, `network:`, `sandbox:`, and pricing under a collapsible **Advanced** disclosure. Auto-save the in-progress draft to `localStorage` (`kell:studio-draft`) so page refreshes or auth redirects never lose work.
  4. **1-Click "Test in a room →" from Studio:** Immediately after submitting (and on any owned Way row in `/studio`), show a direct **"Test in a room →"** CTA that opens a fresh private room for that Way.
* **Buyer / End-User Run Flow (`/way/[id]` → `/chat` — `WayPage.tsx`, `WayRunPanel.tsx`, `room_runs.py`):**
  1. **Just-In-Time (JIT) Inline Credential Connect & Auto-Resume (Never Leave the Room):** When a run pauses on `CREDENTIAL_REQUIRED` (or `MODEL_UNAVAILABLE`), render an inline connect card inside the paused step using §3.6's `auth_url` + `destination_host`:
     * *API-key tools/models:* Deep link (`Opens <host> ↗`) + masked secret input + **"Save & Resume"** button that saves to `tool_credentials` / `user_provider_keys` (bound to `destination_host` for reuse across all Ways) and immediately resumes the paused step.
     * *OAuth tools:* 1-click **"Connect `<Provider>`"** button passing `return_to=/chat?room=<id>&auto_resume=1` so the OAuth callback returns straight to the room and auto-resumes the step.
  2. **Pre-Run Readiness Strip:** Above the room's **Start** button, show a 1-line readiness pill (`✓ Ready to run` or `Needs: Exa key · Est. ₹2`, with `✓ Exa connected` when a matching `destination_host` credential already exists) so users have zero mid-run surprises.
  3. **Input Draft Persistence & 1-Click Sample Prefill:** Persist typed room inputs in `localStorage` (`kell:room-draft:<roomId>`) across sign-in/OAuth redirects, and allow Ways to expose optional 1-click example input chips so first-time users can try a Way in 1 click.
  4. **Pre-Start Pace Option (`Auto | Step by step`):** Right beside the **Start** button (zero extra screens, defaulting to `Auto`), offer a compact segmented toggle (`Auto` vs `Step by step`). When `Step by step` is selected (`step_by_step: true` passed to `POST /api/rooms` and stored on the room), `room_worker.rs` parks the room cleanly (`SUSPENDED`) after each automated step finishes so the user can read, edit, or pin that step's output before clicking **Continue to Step N →** (or **Run rest automatically** to switch back to `Auto` mid-run) — with zero fake review steps added to the step list.

### 3.8 Public Problem Bank Page (`/problems`) & Auto-Linked `goal.md` for Mined Edge Cases
* **Auto-link mined edge cases to `goal.md` (`htn-server/src/problem_bank.rs`, `backend/app/api/problems.py`):**
  * When `mine_regression` records a new `problem_bank` entry (`difficulty_tier = 'REGRESSION'`), ensure it links to the parent `goals.id` (creating a `goals` row + generated `goal.md` if the Way's Goal does not yet have one) so every Goal's `goal.md` and detail view automatically surfaces its mined edge cases.
* **Backend (`GET /v1/problems`, `GET /v1/problems/{problem_id}`):**
  * Expose a public read endpoint over `problem_bank` joined with `goals` and `goal_submissions`, sortable by **Biggest / Hardest** (`attempt_count - pass_count` / lowest pass rate), **Most Demanded**, or **Newest**, returning `{problem_id, goal_id, goal_name, title, summary, difficulty_tier, attempt_count, pass_count, goal_md, created_at}` (with `PRIVATE` fields already redacted at mine time).
* **Frontend (`routing_kell_frontend/app/problems/page.tsx` + nav link on `/task`):**
  * Dedicated **Problem Bank (`/problems`)** page ("Biggest problems to solve") styled per `docs/design.md` (zero-stroke `--surface` cards, pass-rate / failure-count pills, Goal filter chips) with a 1-click **"Solve in Studio →"** button opening `/studio?goal=<goal_id>&problem=<problem_id>` pre-filled with the Goal's `goal.md` and mined edge cases.

### 3.9 First-Class Optional Fields End-to-End (`htn-kernel`, `backend`, `routing_kell_frontend`)
* **Root problem:** Omitting an optional input (e.g. `seed_doc (optional)` on Step 1 or `adjustments (optional)` on a mid-run HITL checkpoint) currently crashes the kernel with `no such path: $.seed_doc_text` (or forces `backend` to fake-seed empty `""` strings into `initial_fields`, polluting the Blackboard Inspector and still breaking on retries, resumed runs, and mid-run checkpoints).
* **Kernel (`htn-kernel/crates/htn-core/src/projection.rs`, `engine.rs`, `htn-server/src/routes.rs`):**
  1. **Optional path syntax (`$.key?`):** Extend `projection.rs` (`Node::Path { path, optional: bool }`) so a trailing `?` (e.g. `$.seed_doc_text?`, `$.crm_deals_csv_text?`) evaluates to `Value::Null` instead of `KernelError::NoSuchPath` when the key is absent from `doc.fields` or `ctx.root`, while still reporting the key in `reads_of()` for IFC sensitivity tracking when present. Keep bare `$.key` strict (`NoSuchPath`) so missing *required* fields and typos still fail loudly.
  2. **Clean prompt interpolation (`engine.rs`):** In `compose_chat_body` / `interpolate`, render `Value::Null` optional inputs as `""` (never literal `"null"`) so models never see bogus `"null"` tokens.
  3. **Optional-aware `auto_complete_intake` (`routes.rs`):** In `auto_complete_intake`, only require *non-optional* inputs (expressions without trailing `?`) to exist in `doc.fields` before auto-completing Step 1; omit absent optional keys from `answer` (or treat them as `Value::Null`) instead of leaving Step 1 suspended or requiring fake empty seeds.
  4. **Mid-run `human-callback` outputs:** In `complete_step` for `human` steps, skip writing absent `$.key?` optional outputs to the blackboard instead of failing with `NoSuchPath` or inserting empty strings.
* **Backend (`backend/app/services/room_runs.py`):**
  1. **`_kernel_document()`:** Preserve `required: bool` on every declared step input (both Step 1 and mid-run `human` checkpoints). Emit `$.{var}?` for every `required == False` input in human `- inputs:` / `- outputs:` and in every downstream `[model]` and `[tool]` step's `- inputs:` (including `$.{k}_text?` for optional `file` inputs like `seed_doc`).
  2. **Remove fake empty-string seeding:** In `_start_on_kernel()`, stop seeding `initial[k] = ""` / `initial[f"{k}_text"] = ""` for omitted optional fields once `htn-kernel` supports `$.key?`, so omitted optional inputs never pollute the Blackboard / Workspace Inspector.
  3. **Clean `resume()`:** In `room_runs.resume()`, never backfill `payload_obj[k] = note` for `required == False` inputs the user left blank on a mid-run HITL step; only pass optional keys the user actually filled/uploaded.
* **Frontend (`routing_kell_frontend/components/chat/WayRunPanel.tsx`, `lib/studio-markdown.ts`):**
  1. Render a clear `Optional` label on every `required === false` input across Step 1 intake and mid-run HITL checkpoints (`Guided`, `Your steps`, `Workspace`), and never block submit/resume when optional fields are empty.
  2. Omit untouched optional fields from the `start` / `resume` request payloads (do not send `""` or duplicate another field's text into an optional key).
  3. Hide null/absent optional fields in the Workspace Blackboard Inspector so only actually supplied or step-written fields appear.

### 3.10 Composable Sub-Procedures & Nested Ways (`[procedure]` / `[goal]` Steps)
* **What already exists in `htn-kernel`:** `parser.rs` already parses `Executor::Procedure` and `Executor::Goal`, and `room_worker.rs::spawn_child_room` already resolves `db://procedures/<id>`, `db://goals/<id>`, and `https://.../*.procedure.md`, slices escrow budget (`SubBudgetSliced`), enforces `MAX_RECURSION_DEPTH` + `RECURSION_CYCLE`, parks the parent on `waiting_child`, and resumes it when the child room completes.
* **Backend (`backend/app/submissions/intake.py`, `store.py`, `review.py`, `backend/app/services/room_runs.py`):**
  1. Extend `intake.LOCATOR_TYPES` to include `"procedure"` and `"goal"` (`{"type": "procedure", "value": "db://procedures/<submission_or_proc_id>"}` or `{"type": "goal", "value": "db://goals/<goal_id>"}`).
  2. In `review.py`, treat a step whose locator points to an approved public/owned `goal_submissions` / `procedures` / `goals` row as runnable (`_procedure_runnable`), rejecting broken/missing IDs or self-cycles at review time.
  3. In `room_runs.py::_kernel_document()`, add `elif is_procedure_step:` and `elif is_goal_step:` branches emitting:
     * `{order}. [{title}][procedure][db://procedures/{target_id}]` (or `[goal][db://goals/{goal_id}]`)
     * `- trust: PinnedDomain`, `- max_cost_inr: <child_budget>` (included in `total_step_budget`), `- inputs: { ... }` (forwarding parent buyer inputs + prior outputs, using `$.var?` for optional ones), and `- outputs: { step_{order}: $.body }` (or mapped child outputs).
  4. Ensure `htn-server`'s `load_document(DbKind::Procedure, caller, id)` resolves `goal_submissions.id` / `procedures.id` by compiling `_kernel_document()` (or serving the stored `.procedure.md`) and respects visibility (`public` approved or owned by `caller`).
* **Frontend (`routing_kell_frontend/components/submit/LocatorField.tsx`, `lib/studio-markdown.ts`, `components/chat/WayRunPanel.tsx`):**
  1. Add a **Way / Procedure** tab in `LocatorField.tsx` with a live search picker over `GET /v1/goals/submissions/public` + the creator's own approved Ways (writing `locator: { type: "procedure", value: "db://procedures/<id>" }`).
  2. Support `[Step title][procedure][db://procedures/<id>]` and `[Step title][goal][db://goals/<id>]` in `studio-markdown.ts` (`parseProcedureMd`, `serializeProcedureMd`, and `KELL_WAY_AUTHOR_PROMPT`).
  3. In `WayRunPanel.tsx`, when a step is parked on `waiting_child`, show a compact nested-run status row with a link to inspect the child room via `GET /v1/rooms/{id}/children`.

## 4. Allowed Files
* `backend/db/265_paid_async_tools.sql` *(new)*, `backend/db/269_tool_and_model_auth_urls.sql` *(new)*
* `backend/app/api/tools.py`, `backend/app/api/internal_tools.py`, `backend/app/services/tool_registry.py`, `backend/app/services/tool_credentials.py`, `backend/app/services/user_models.py`, `backend/app/services/procedure_billing.py`, `backend/app/services/room_runs.py`, `backend/app/submissions/intake.py`, `backend/app/submissions/store.py`, `backend/app/submissions/review.py`
* `htn-kernel/crates/htn-core/src/projection.rs`, `htn-kernel/crates/htn-core/src/engine.rs`, `htn-kernel/crates/htn-server/src/routes.rs`, `htn-kernel/crates/htn-server/src/room_worker.rs`
* `routing_kell_frontend/app/globals.css`, `app/chat/chat.css`, `components/studio/studio.css`, `components/studio/CreatorStudio.tsx`, `components/submit/submit.css`, `components/submit/SubmitWay.tsx`, `components/submit/LocatorField.tsx`, `components/way/WayPage.tsx`, `app/review/review.css`, `app/moderation/moderation.css`, `app/account/tools/page.tsx`, `app/account/models/page.tsx`, `components/chat/WayRunPanel.tsx`, `lib/studio-markdown.ts`

## 5. Exit Tests
1. Paid `public` `per_call` tool records `charged_paise` in `tool_calls` and credits `creator_earnings(kind='tool_usage')` on verified run; failed/5xx tool call charges `0`.
2. Free run calling a paid tool without wallet funds returns `402 TOOL_BUDGET_REQUIRED` before dialing the external host.
3. `202 Accepted` async render parks the room cleanly without 15 s timeout, ingests output `.mp4` into `room_blobs`, and wakes the room.
4. Publisher `daily_call_cap` / `daily_spend_cap_paise` stops runaway spend before dialing the host.
5. Creator pasting an unregistered tool URL in `/studio` can probe, register, and attach it inline without navigating away; buyer hitting a paused `CREDENTIAL_REQUIRED` step can paste an API key (or complete OAuth) and auto-resume the run in-place.
6. `npx vitest run`, `npx tsc --noEmit`, `npm run build` green; zero button/card strokes left on `/studio` and primary site buttons.
7. Optional field E2E (`§3.9`): Starting a Way with an optional `file` input (`seed_doc (optional)`) omitted auto-completes Step 1, never raises `no such path: $.seed_doc_text`, never writes empty `seed_doc`/`seed_doc_text` rows to the blackboard, and completes all downstream model/tool steps cleanly; resuming a mid-run HITL checkpoint with an optional field left blank succeeds without backfilling or crashing (`cargo test` in `htn-kernel`, `pytest` in `backend`, `vitest` in `routing_kell_frontend`).
8. Composable sub-procedure E2E (`§3.10`): A Way created in `/studio` with a step referencing another approved Way (`db://procedures/<id>`) compiles to `[procedure][db://procedures/<id>]`, spawns a child room via `htn-server`, returns the child's outputs to the parent room, and refuses self-cycles cleanly.
