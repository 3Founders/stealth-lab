# Tool Authoring, Registration & Execution Contract (`docs/blinkit/tool_execution.md`)

> Single source of truth for how MCP servers, OpenAPI/HTTPS tools, and built-in tools are registered, referenced in `procedure.md`, reviewed, compiled by `_kernel_document()`, authenticated, and executed by `htn-kernel` + `kell-mcp`.

---

## 1. End-to-End Lifecycle of a Tool Step

```
Creator pastes https://… URL in /studio (Tool / MCP tab)
   │  └─ Inline "Probe & Register" -> POST /v1/tools/probe + POST /v1/tools/registrations
   ▼
Stored in `tool_registrations` (manifest_sha256 pinned, optional same-domain `auth_url`)
   │  └─ Step locator becomes `tool://<registration_uuid>/<tool_name>`
   ▼
Submission Review (`backend/app/submissions/review.py`)
   │  ├─ Deterministic check: `_tool_runnable()` verifies `tool://<uuid>/<name>` in `tool_registrations`
   │  └─ AI review: approves clear, goal-relevant tool steps with title + prompt
   ▼
Kernel Document Compilation (`backend/app/services/room_runs.py::_kernel_document`)
   │  ├─ Detects tool steps when `kind == "tool"` OR `locator.type == "tool"` OR `locator.value` starts with `tool://`
   │  ├─ Emits `N. [Title](tool://<reg>/<tool>)` with `- trust: PinnedDomain`, `- max_cost_inr: 5`, `- inputs: {...}`, `- outputs: { step_N: $.body }`
   │  └─ Sanitizes any undeclared `{{var}}` in downstream model prompts so `htn-core` never refuses a run on named-output aliases
   ▼
Kernel Execution (`htn-server/src/room_worker.rs` -> `POST /internal/tools/call`)
   │  ├─ Validates `manifest_sha256` pin (pauses on rug-pull drift)
   │  ├─ Resolves credentials by `(owner_id, registration_id)` -> fallback to `(owner_id, destination_host)` (S10 §3.6)
   │  ├─ If missing: pauses room with `CREDENTIAL_REQUIRED` + `auth_url` deep link (or RFC 9728/8707 OAuth connect)
   │  ├─ Pre-call budget & daily cap guard (`402 TOOL_BUDGET_REQUIRED` if unpaid)
   │  └─ Executes sync (`200`) or durable async park (`202 Accepted` -> `WAITING_TOOL_JOB` -> HMAC callback / poll)
   ▼
Output written to blackboard (`step_N`) and projected into Guided Deck + Workspace Inspector
```

---

## 2. Authoring Rules (Guaranteed Zero Parse / Review Errors)

1. **Always register the tool (`tool://<registration_uuid>/<tool_name>`):**
   - Raw `https://...` URLs are refused by the Rust kernel (`TOOL_UNREGISTERED`) to prevent unpinned SSRF and rug-pull tool poisoning.
   - In `/studio`, switch the step's locator to **Tool / MCP**, paste any `https://...` MCP/OpenAPI URL, and click **Probe & Register** — Studio registers it inline and writes `tool://<id>/<action>`.
2. **Always include a 1–2 sentence `- prompt:` on `[tool]` steps:**
   - State *what* to search/pass and *what* structured facts/URLs to return.
   - Do **not** put `{ query: $.topic }` under `- needs:` — `- needs:` is strictly for buyer form inputs on `[human]` intake steps. (`parseProcedureMd` ignores `{ ... $.var ... }` maps so they never create bogus buyer fields like `3.query_topic`.)
3. **Downstream `{{var}}` interpolation safety:**
   - In `goal_submission_steps`, step outputs are compiled to `step_2`, `step_3`, …, and attached automatically under `Provided context:` for every downstream `[model]` step.
   - `_kernel_document()` keeps declared `{{var}}` interpolations live and flattens any undeclared alias (like `{{exa_results}}`) to plain text so `htn-core` never rejects the run with a parse error.
4. **Mid-run HITL checkpoints vs. Step 1 intake:**
   - Only leading intake steps (Step 1) are required before starting a run (`room_runs.inputs_needed()`).
   - Mid-run `[human][human:self]` checkpoints (after an automated step) pause the run when reached — they are never demanded before Step 1 starts.

---

## 3. Auth & Credential Modes Supported

| Tool Auth Type | Example | How Kell Handles It |
| :--- | :--- | :--- |
| **No auth / keyless MCP** | Public OpenAPI / demo tools | Runs immediately after `manifest_sha256` pin. |
| **Remote MCP OAuth (RFC 9728 + 8707)** | Hugging Face (`https://hf.co/mcp`), GitHub MCP | Discovers authorization server via `.well-known/oauth-protected-resource`, binds token to RFC 8707 `resource`, stores per buyer. |
| **Buyer API key (`byo_only`)** | Exa, Parallel, Firecrawl, Tavily, Monid | Registration carries same-domain `auth_url` (`dashboard.exa.ai`); buyer saves key once per `destination_host` and reuses it across all Ways (S10 §3.6). |
| **Publisher-paid (`per_call` / `metered`)** | Explee-class render APIs, n8n workflows | Publisher seals their own key (`destination_host`-bound), sets `unit_price_paise` + daily caps, supports `202 Accepted` async renders, earns via `creator_earnings(kind='tool_usage')`. |

---

## 4. Common Pitfalls & Invariants Checked by Tests

- **JSON-stringified `locator` in Postgres:** `goal_submission_steps.locator` may be returned as a JSON string (`'{"type":"tool","value":"tool://..."}'`). `_kernel_document()` always decodes JSON strings before checking `type` and `value`.
- **`goal_submission_steps.kind` is `"automated"`, not `"tool"`:** Submitted tool steps are stored as `kind = 'automated'` with `locator.type = 'tool'` (or `value` starting with `tool://`). `_kernel_document()` checks all three conditions so tool steps always compile to `N. [Title](tool://...)`, never to a `[model]` step.
- **Test coverage:** `backend/tests/test_s10_cutover_adapter_offline.py` (`test_kernel_document_compiles_tool_steps_and_sanitizes_undeclared_vars`) + `backend/tests/test_room_runs_offline.py`.
