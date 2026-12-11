# Kell Procedures, Execution Modes, Experts, Tools & Blackboard Reference

Exhaustive architecture and authoring reference covering every execution mode supported by Kell, custom endpoints, expert matching (`human:expert`), tool registration, the Blackboard (`workspace.html`) faithfulness audit, and the trace-extraction authoring prompt.

---

## 1. Execution Modes & `procedure.md` Syntax Mapping

Kell has **6 Creator Studio authoring patterns** that compile down to **13 `htn-core` kernel executors** (`Executor::ALL` in `htn-kernel/crates/htn-core/src/parser.rs`).

### 1.1 Creator Studio `procedure.md` Patterns

Every step heading uses three bracketed tags: `N. [Step Title][kind][target]`, followed by 3-space indented `- key: value` properties.

| Authoring Mode | `procedure.md` Syntax | Key Properties | Runtime Behavior |
|---|---|---|---|
| **Human Intake / HITL Checkpoint** | `1. [Title][human][human:self]` (buyer)<br>`7. [Title][human][human:expert]` (reviewer)<br>*(also `human:quiz`, `human:practice`)* | `- assignee: buyer \| reviewer`<br>`- do: <instructions>`<br>`- needs: Label, File (file:.pdf,.csv), Opt (optional)`<br>`- outputs: <key>`, optional `- ttl: 24h` | Leading `[human]` steps become the upfront **Start Run** form. Mid-run `[human]` steps pause the room, render their declared `- needs:` inputs inline (or route to `/review` for `human:expert`), and resume on submit. Never put `- prompt:` on a `[human]` step. |
| **AI Model (Auto or Custom/BYO)** | `2. [Title][model][auto]`<br>or `2. [Title][model][<model_id>]` | `- prompt: <instructions>`<br>`- outputs: <key>`<br>optional `- produces: <file.html\|.tex\|.md\|.csv\|.json>`, `- group: <ctx>`, `- check: <expr>` | Calls Kell's governed OpenAI-compatible gateway (`POST /v1/chat/completions`), routing automatically or to a pinned/BYO model (`/account/models`). HTML and LaTeX outputs auto-open in Canvas. |
| **Registered Tool / MCP / OpenAPI / Async** | `3. [Title][tool][tool:<reg_id>/<tool_name>]`<br>*(legacy `tool://` still accepted)* | `- prompt: <exact query & output fields>`<br>`- outputs: <key>`<br>*(never `- needs:` or raw keys)* | Dispatched through `kell-mcp`'s tool bridge (`POST /v1/internal/tools/{reg}/call`). Supports Remote MCP, OpenAPI/REST, `sync` / `async_poll` / `async_webhook` (`202 Accepted`), and `public`+`free`, `byo_only` (inline OAuth/API key pause), or creator-sealed `per_call` pricing. |
| **Sandboxed Script** | `4. [Title][model][auto]` + `- locator: https://.../script.py` *(or `.sh`, `.js`)* | `- locator: <public raw URL>`<br>optional `- network: deny-all \| github \| public_only`<br>optional `- sandbox: agent37 \| modal \| e2b \| daytona` | Runs inside the isolated script runner (`/internal/sandbox/exec`), never in the kernel process. Default network is `deny-all`; `public_only` is refused on `strict_zdr`. |
| **Nested Way (Sub-Procedure)** | `5. [Title][procedure][https://kell.org.in/way/<way_id>]`<br>*(legacy `db://procedures/<id>` still accepted)* | `- prompt: <delegation note>`<br>`- outputs: <key>` | Spawns the target Way as a child room via `kell-kernel`'s authenticated bridge (`GET /v1/internal/ways/{id}/procedure.md`), keeping paid prompts private. Child inputs bubble up to the parent's Start Run form, and nested steps stream live into the left step rail over WebSocket (`/v1/rooms/{id}/run/ws`). |
| **Sub-Goal** | `6. [Title][goal][goal:<id>]` *(or `db://goals/<id>`)* | optional `- budget_pct: 30`, `- outputs: <key>` | Resolves and verifies/delegates to a stored Goal contract in a child room. |

### 1.2 All 13 Kernel Executors (`htn-core`)

| # | Kernel Tag (Aliases) | Target / URL Shape | Trust & Execution Boundary |
|---|---|---|---|
| 1 | `[http]` (`[rest]`) | `https://api.example.com/endpoint` (default for bare URLs) | Guarded JSON `POST` of projected inputs; SSRF-guarded, `3xx` redirects refused. |
| 2 | `[wasm]` | `https://.../verifier.wasm` or local module | Capability-zero `WasmSandbox` (no network/FS); deterministic math/PII/proof checks. |
| 3 | `[model]` (`[llm]`) | `https://mcp.kell.org.in/v1/chat/completions` (or custom URL) | OpenAI-compatible chat body; deployment token sent **only** on exact `HTN_MODEL_ENDPOINT` match. |
| 4 | `[python]` (`[py]`) | `https://.../script.py` | Remote `HTN_SCRIPT_RUNNER_URL` sandbox; refused if unconfigured. |
| 5 | `[mcp]` | `tool://<reg_id>/<tool>` or `https://...#tool` | `HTN_TOOL_GATEWAY` (`/v1/internal/tools/{reg}/call`) with manifest pin & vault credentials, or Streamable HTTP MCP. |
| 6 | `[stdio]` | `mcp+stdio://server#tool` | Local allowlisted stdio MCP server (desktop/companion hosts only). |
| 7 | `[a2a]` | `https://.../agent-card.json` | Agent-to-Agent (A2A) protocol call via agent card. |
| 8 | `[langserve]` | `https://.../invoke` | Remote LangServe `/invoke` runnable endpoint. |
| 9 | `[webmcp]` | Browser/device tool URI | Client-side `navigator.modelContext` tool. |
| 10 | `[human]` | `human:self`, `human:expert`, `human:quiz`, `human:practice` | Suspends room with signed HMAC `htn://human` callback until answered or `ttl` expires. |
| 11 | `[db]` (`[database]`) | `db://procedures/<id>` or `db://goals/<id>` | Direct read from `HypertextStore` when attached. |
| 12 | `[procedure]` (`[proce]`) | `https://kell.org.in/way/<id>`, `db://procedures/<id>`, or `https://.../*.procedure.md` | Child execution room with bounded depth and cycle detection (`RECURSION_CYCLE`). |
| 13 | `[goal]` | `goal:<id>`, `db://goals/<id>`, or `https://.../*.goal.md` | Child Goal resolution/verification. |

---

## 2. Custom Endpoints (Tools, Models, and Raw HTTP)

**Yes — Kell supports custom endpoints across all three layers:**

1. **Custom Tool / API / MCP Endpoints (Symmetric 2-URL Registration — S10 §3.6):**
   - Any `https://` Remote MCP server, OpenAPI JSON/YAML spec, or custom REST endpoint can be registered via `/account/tools` or inline in `/studio` (**Probe & Register**) by supplying `usage_url` + optional `auth_url`.
   - Credentials are never written into `procedure.md`; they live encrypted in `tool_credentials` / `tool_oauth_tokens`, strictly bound to `destination_host` (enabling same-domain host reuse without re-authenticating).
2. **Custom Model Endpoints (BYO Models — S10 §3.6):**
   - Any OpenAI-compatible `/v1/chat/completions` endpoint (e.g., Hinoki, DeepInfra, Fireworks, vLLM, self-hosted DeepSeek) can be probed (`POST /v1/models/probe`) and registered in `/account/models` using the same symmetric `usage_url` + optional `auth_url` pattern, then referenced in `[model][<model_id>]`.
3. **Direct Kernel `[http]` / `[rest]` Endpoints:**
   - In raw kernel documents, `[Title][http][https://api.example.com/hook]` POSTs projected blackboard inputs directly with SSRF guard and redirect refusal (unauthenticated — for authenticated APIs, always use the Tool Registry so secrets stay out of documents).

---

## 3. Expert Matching (`human:expert`) — Current Architecture & Live Account Walkthrough

### 3.1 How Expert Matching Works Today
When a `[human][human:expert]` step (with `- assignee: reviewer`) suspends:
1. `backend/app/services/human_jobs.py::open_job()` inserts an idempotent row in `human_jobs` (`status = 'open'`, `tier = 'low' | 'normal' | 'high'`, default rewards ₹20 / ₹50 / ₹150, `due_at` SLA).
   - Steps with `human:self`, `human:quiz`, `human:practice`, or `- assignee: buyer` are explicitly blocked from entering `/review` (`buyer_assigned()` returns `True`).
2. **Matching today is a global risk-tier pull queue — NOT domain/specialty matching yet:**
   - `human_jobs.list_open(max_tier)` returns open jobs where `tier <= reviewer.max_tier`, ordered by highest risk tier first (`high > normal > low`), then earliest `due_at`.
   - When an expert clicks **Claim**, `human_jobs.claim()` uses `FOR UPDATE SKIP LOCKED` to atomically assign the job for a 20-minute lease and grants temporary read/answer ACL on that room.
   - A background `maintenance_loop` (every 60s) releases abandoned claims after 20 minutes and escalates SLA overruns once.
   - Submitting the expert's answer posts the signed `htn://human` callback to `kell-kernel`, resumes the buyer's room, appends an immutable row to `human_job_decisions`, and credits `reward_paise`.

### 3.2 What Happens Right Now in `chaitanyad3shkar@gmail.com`
Live audit of Neon (`2026-12-11`) for subject `0e2a3067-4ddd-4fef-831b-0bdb68343104` (`users.id = ece6e147-83c1-4a38-bc60-bc30424ebd8e`):
- `reviewer_profiles` currently has **0 rows** in production.
- `human_jobs` currently has **6 open `normal`-tier (₹50) jobs** waiting in the queue.
- **Result if you open `/review` right now as `chaitanyad3shkar@gmail.com`:**
  - Because you have no `reviewer_profiles` row yet, you are not enrolled at `normal` or `high` tier and cannot claim those open jobs until enrolled via `POST /v1/admin/reviewers` (setting `subject: "0e2a3067-4ddd-4fef-831b-0bdb68343104"`, `max_tier: "high"`).
  - Once enrolled as `high`, `/review` immediately displays all open `low`/`normal`/`high` jobs, lets you claim one, inspect the room's evidence and inputs, submit your expert decision, and resume the paused run.

### 3.3 Planned Upgrade for Expert Matching
- Replace the flat global tier queue with **specialty-routed matching**:
  1. Add `specialties` (e.g., `vc_legal`, `sre_incident`, `secops`, `cpa_tax`, `ml_research`) + verification credentials to `reviewer_profiles`.
  2. Tag `[human][human:expert]` steps with `- specialty: <tag>` (or infer from the Way's Goal embedding).
  3. Route jobs first to verified experts matching `(specialty, max_tier)` ranked by calibration accuracy and turnaround SLA, with push notifications (email/webhook/WebSocket) and fallback escalation.

---

## 4. Tool Registration Plan

### 4.1 Live Today
- **Symmetric 2-URL flow (`/account/tools` & inline Probe & Register in `/studio`):**
  1. Creator pastes `usage_url` (Remote MCP, OpenAPI JSON/YAML, or REST endpoint) and optional same-domain `auth_url`.
  2. Backend probes capabilities (`tools/list` or OpenAPI paths), pins schema hashes in `tool_manifest_pins`, and creates a `tool_registrations` row.
  3. Supports **3 access/monetization modes:**
     - `public` + `free` (zero buyer sign-in; e.g. Exa Web Search MCP `01a26346-a0da-7559-97b6-be2c7352359b`)
     - `byo_only` (pauses inline for buyer OAuth via RFC 9728 + RFC 7591 DCR or buyer API key, bound to `destination_host`)
     - Creator-sealed key + `per_call` pricing + daily spend caps
  4. Supports **3 execution modes:** `sync`, `async_poll`, `async_webhook` (`202 Accepted` parking + `tool_bridge.poller_loop`).
  5. Strict MCP JSON Schema adaptation (`_shape_mcp_arguments` in `internal_tools.py`).

### 4.2 Next Milestones
- One-click preset connectors (Composio, Linear, Notion, GitHub, Parallel, Slack, Stripe) with pre-verified OAuth metadata.
- Automated health & schema-drift monitoring (`tool_liveness` + `tool_manifest_pins` alerts).
- Per-Goal tool ranking (`goal_tool_rankings`) surfaced directly inside `/studio`'s tool picker.

---

## 5. The Blackboard (`workspace.html`) — What It Is & Honest Faithfulness Audit

### 5.1 What the Blackboard Is
In `htn-kernel/crates/htn-core/src/blackboard.rs`, the Blackboard is `BlackboardDoc`, serialized losslessly as a single self-contained HTML5 document (`workspace.html`):
- **`<meta name="htn-*">`**: `run_id`, `procedure`, `goal`, `revision`, `status`.
- **`#execution-status` table**: one `<tr>` per step with `data-step`, `data-status`, `data-reads`, `data-writes`, task/poll handles, callbacks, and actual cost.
- **`#blackboard-fields` table**: one `<data>` element per typed field with JSON type, `sensitivity`, `author`, and `pinned` flag.
- **`<script type="application/json" id="htn-ledger">`**: two-phase commit queue, escrow ledger, and copy-on-write revision snapshots.

### 5.2 How It Was Conceived
Two intellectual lineages:
1. **Classic AI Blackboard Architecture (Hearsay-II / Penny Nii, 1986):** A shared, structured, typed workspace where independent heterogeneous "knowledge sources" (LLMs, tools, deterministic scripts, Wasm verifiers, humans, sub-Ways) read and write facts without tight point-to-point coupling.
2. **Hypertext-as-State (`docs/blinkit/overview.md` & `slice02spec.md`):** `workspace.html` is not a log dump — it **is** the state. Editing a field in the HTML and submitting it back calls `BlackboardDoc::sync_from_edited_html()`, which **pins** that human edit and marks **only** the downstream steps whose `data-reads` depend on that field as `STALE`, recomputing just the invalidated subgraph.

### 5.3 Honest Faithfulness Audit

| Dimension | Status | Assessment |
|---|---|---|
| **Lossless HTML5 document-as-state** | **Faithful** | `from_html(to_html())` preserves exact JSON types, step order, sensitivity, pins, escrow, and commits (verified by conformance tests). |
| **Dependency-driven staleness & pinning** | **Faithful in kernel** | `data-reads`/`data-writes` + `sync_from_edited_html()` accurately pin edits and invalidate only downstream dependent steps. |
| **Heterogeneous actors on one board** | **Faithful** | Models, MCP tools, Python sandboxes, Wasm verifiers, humans, and nested child Ways all read/write the same blackboard. |
| **Opportunistic vs sequential control** | **Partial drift** | Studio's `_kernel_document()` compiles Ways into mostly linear step chains (`step_1` → `step_2` → `step_3`) rather than precondition-triggered knowledge sources. |
| **Granular typed facts vs opaque blobs** | **Partial drift** | Most LLM steps still write a single large Markdown/HTML string (`step_3`) rather than structured JSON fields that verifiers and downstream steps can selectively inspect. |
| **Human-in-the-loop direct board editing** | **Under-exposed in UI** | The Guided step deck dominates UX; direct inline field editing + pinning + partial subgraph rerun in the Workspace tab needs more prominence. |
| **Multi-agent concurrent board writes** | **In progress** | `/v1/rooms/{id}/run/ws` now provides live bidirectional agent messaging, but external agents do not yet directly PATCH/pin blackboard fields with revision CAS (`If-Match`). |

---

## 6. Trace-Extraction Authoring Prompt (Distilling Messy Chats into `procedure.md` + `goal.md`)

### 6.1 Research Priors in Trace Extraction Literature
This prompt is grounded in three key findings from trajectory-to-procedure distillation research:
1. **Agent Workflow Memory (AWM — Wang et al., CMU/MIT, 2024):** Distilling raw execution/chat trajectories into abstract, parameterized procedural workflows outperforms raw context replay and transfers across tasks.
2. **Skill-DisCo & Procedural Skill Compilation (2025–2026):** Stripping instance-specific noise (exact filenames, company names, dead-end turns) while preserving **branching conditions, tool boundaries, and validation checks** lets smaller/cheaper models reliably reproduce expert trajectories.
3. **Failure-to-Guardrail Conversion (Reflexion / ExpeL / Skill Distillation, 2024–2026):** Every dead end, hallucination, or user correction in a messy chat is high-value signal — instead of copying the dead end, distill it into an explicit constraint, `- check:`, or negative rule inside the relevant step.

### 6.2 Canonical Prompt (Wired in `/studio` `KELL_WAY_AUTHOR_PROMPT`)
The prompt in `routing_kell_frontend/lib/studio-markdown.ts` instructs Gemini / Claude / ChatGPT to act as a **Procedural Trace Distiller**:
- Read the user's messy multi-turn conversation (or workflow description).
- **Drop** all dead ends, retries, apologies, and instance-specific values.
- **Parameterize** every concrete input from the conversation into clean `- needs:` fields on Step 1 (marking optional items `(optional)` and uploads `(file:.ext)`).
- **Convert every user correction or mistake from the chat** into an explicit guardrail or `- check:` assertion in the step where it matters.
- **Exhaustively preserve** every real requirement (data sources, tool boundaries, calculations, schemas, citations, output format) in the **most concise** form possible (typically 3–7 crisp steps, zero filler).
- Output **ONLY** two fenced Markdown code blocks: `procedure.md` and `goal.md`.

---

## 7. Inputs Syntax & Supported Outputs (Hand-Editing `procedure.md`)

### 7.1 Declaring Inputs (`- needs:`)
Declare inputs on `[human]` steps using `- needs:` (comma-separated items). Never put `- needs:` on `[tool]` or `[model]` steps.

```markdown
1. [Provide research inputs][human][human:self]
   - assignee: buyer
   - do: Enter your topic, pick a depth, and optionally attach a seed paper.
   - needs: Research topic, Seed paper (file:.pdf,.md,.txt, optional), Target audience (optional)
   - outputs: intake
```

- **Plain text (required):** `Research topic` → key `research_topic`, `kind: "text"`, `required: true`
- **Optional field:** `Target audience (optional)` → `required: false` (compiles to `$.target_audience?` so leaving it blank evaluates to `null` instead of failing)
- **File upload:** `Seed paper (file:.pdf,.md,.txt)` → `kind: "file"`, `accept: ".pdf,.md,.txt"`
- **Optional file upload:** `Seed paper (file:.pdf,.md,.txt, optional)` → `kind: "file"`, `required: false`
- **Leading vs mid-run `[human]` steps:**
  - A `[human]` step **before** the first automated step populates the upfront **Start Run** form.
  - A `[human]` step **after** an automated step pauses the run mid-flight (HITL checkpoint) and renders its own `- needs:` fields inline.
- **All 8 normalized input kinds supported in Studio / API (`backend/app/services/room_runs.py::INPUT_KINDS`):**
  `text`, `file`, `choice` (single select), `multi` (multi-select), `url`, `repo` (GitHub `owner/repo`), `number` (`min`/`max`/`step_by`), `json`.
- **How inputs reach downstream steps:**
  - Text inputs → `$.<key>` (or `$.<key>?` if optional)
  - Step 1 file uploads → extracted text is injected into `$.<key>_text` (or `$.<key>_text?` if optional)
  - Nested Ways (`[procedure]`) → child Way inputs automatically bubble up into the parent's Start Run form and forward into the child room's blackboard.

### 7.2 Supported Outputs (`- outputs:` & `- produces:`)
Each automated step writes its result to the blackboard via `- outputs: <snake_case_key>` and can optionally name a downloadable artifact via `- produces: <filename>` (plain filename only, no paths):

| Output Format | How to Trigger (`- produces:` / content) | How Kell Renders It (Room Canvas & `/way/{id}` Sample Canvas) |
|---|---|---|
| **Interactive HTML** | `- produces: report.html` (or output starts with `<!DOCTYPE html>` / `<html>` or ````html` fence) | Auto-opens in a sandboxed `<iframe>` (`sandbox="allow-scripts"`) with **Preview \| Source**, **Copy**, and **Expand**. Supports self-contained slide decks, dashboards, and memos. |
| **LaTeX & Beamer Decks** | `- produces: deck.tex` (or output starts with `\documentclass` or ````latex` / ````tex` fence) | Auto-opens in native `<Latex />` renderer (KaTeX equations, sections, citations, and Beamer slide frames) with **Preview \| Source** toggle. |
| **Markdown + Math** | `- produces: brief.md` (default text format) | Rendered via `<Markdown />` with GFM tables, headings, fenced code blocks, clickable `https://` citations, and KaTeX math (`$...$`, `$$...$$`). |
| **CSV (Tabular Data)** | `- produces: model.csv` (or ````csv` fence) | Rendered as a clean formatted HTML table in Sample Canvas + downloadable `.csv` artifact. |
| **JSON (Structured Data)** | `- produces: audit.json` (or valid JSON object/array / ````json` fence) | Pretty-printed structured JSON viewer + directly queryable by downstream `- check:` assertions (e.g. `$.runway_months > 0`). |
| **PDF / Binary Artifacts** | Returned by an async render tool (e.g. PDF/video generator) or script step producing `.pdf` / `.png` / `.mp4` | Stored as sealed content-addressed blobs (`bb://sha256/<hex>`), downloadable from the room and rendered via the Way page artifact viewer. |

- **Verification gate (`- check:`):** Add `- check: $.<output_key> != ''` (or a numeric/boolean assertion like `$.margin_pct >= 60`) on any step or in `goal.md` under `## Verify`. Failed checks produce a typed `RefutationCard`.
