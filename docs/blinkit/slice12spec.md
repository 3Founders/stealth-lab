# Slice 12 — Universal Tool, Script, Agent & Model Onboarding

> **Goal:** Make Kell the single execution substrate where any creator can wire **tools they don't make** (third-party SaaS, public APIs, community MCPs, external A2A agents) AND **tools they do make** (hosted scripts, GitHub repos, plain REST/webhook microservices, custom MCP servers, local bridges, and fine-tuned models) — with zero friction in Creator Studio, zero secret leaks, deterministic sandboxing, and clean billing in Way Rooms.

---

## 1. Exhaustive Protocol & Source Taxonomy

What is already shipped vs. what completes the full universal onboarding surface:

### Track A — Tools Creators **Don't** Make (Third-Party SaaS, Public APIs, Community MCPs & Agents)

| # | Mechanism | Discovery / Standard | Status in Kell | When to use |
| :--- | :--- | :--- | :--- | :--- |
| A1 | **Zero-Key Built-In Platform Tools** | `tool:web/web_search`, `tool:web/web_fetch`, `tool:github/fetch_github_repo` | **Shipped** | Default web search, URL→Markdown fetch, and GitHub repo reading with zero API keys |
| A2 | **Remote MCP + OAuth 2.1** | Streamable HTTP `tools/list`, RFC 9728 `/.well-known/oauth-protected-resource`, `/.well-known/mcp.json` (MCP Server Card), OAuth 2.1 PKCE + DCR | **Shipped** (`/.well-known/mcp.json` & CIMD in 12.1) | Official SaaS MCPs (Exa, Tavily, Firecrawl, Perplexity, Parallel, Linear, Notion, Slack, GitHub, Hugging Face) |
| A3 | **OpenAPI 3.0 / 3.1 & `agents.json`** | Direct `/openapi.json`, `/swagger.json`, `/.well-known/agents.json` (curated agent flows over OpenAPI) | **OpenAPI shipped** (`agents.json` in 12.1) | REST APIs that publish OpenAPI specs (Explee, Stripe, Serper, internal REST APIs) |
| A4 | **GraphQL Introspection** | `POST <url>` `{ __schema { ... } }` → typed query/mutation actions | **Planned (12.1)** | Strongly typed GraphQL SaaS (Linear GraphQL, GitHub GraphQL, Shopify, Hasura) |
| A5 | **A2A External Agents** | `/.well-known/agent-card.json` (A2A Agent Card) → JSON-RPC / HTTP+JSON task delegation + SSE/async status | **Planned (12.1 + 12.3)** | Delegating a step to another autonomous agent service with capability negotiation |
| A6 | **Auth-Broker & Aggregator Gateways** | Composio MCP (250+ OAuth apps), Zapier MCP, n8n MCP, Smithery, Glama, Apify Actors | **Composio preset shipped** | Long-tail SaaS without native Remote MCP (CRM, email, calendars, ERP) |
| A7 | **WebMCP & Headless Browser Fallback** | Cloudflare Browser Rendering (`/markdown`, `/scrape`), Browserbase/Stagehand MCP, WebMCP (`document.modelContext.registerTool`) | **Catalog/BYO** (1-click preset in 12.1) | JS-heavy SPAs or web-UI-only apps without public APIs |
| A8 | **Human Checkpoint Fallback** | `[human][human:self]` / `[human][human:expert]` | **Shipped** | Gated/un-automatable UI steps or judgment sign-offs |

### Track B — Tools Creators **Do** Make (Scripts, Microservices, Repos, Local Tools & Models)

| # | Mechanism | How the creator ships it | Status in Kell | When to use |
| :--- | :--- | :--- | :--- | :--- |
| B1 | **Zero-Host Single-File Scripts** | Upload `.py`/`.sh`/`.js` to GitHub, Gist, GitLab, or public Google Drive → paste URL in Studio **Script** tab | **Shipped** (Agent37 + Modal + auto LaTeX image + `/out` capture) | Deterministic math, parsing, verification, LaTeX→PDF compilation, data transforms |
| B2 | **Zero-Host GitHub Repo / Package Runner** | Paste a GitHub repo (`pyproject.toml` / `requirements.txt` / `package.json`) or PyPI/npm package → Kell builds a cached Modal image and runs the entrypoint | **Planned (12.4)** | Multi-file creator tools or community `uvx`/`npx` stdio MCP servers without the creator paying for a server |
| B3 | **Creator-Hosted HTTPS REST / Webhook / FastMCP** | Deploy FastAPI, Cloudflare Worker, Modal Web Endpoint, or FastMCP → paste `https://...` in Studio **Probe & Register** (auto-discovers MCP/OpenAPI, or uses inline **Plain REST / Webhook** `manual_tools` + `Sync` / `Async 202`) | **Shipped** | Stateful services, GPU inference, long-running video/audio/CAD renders (`202 Accepted` + poll/webhook) |
| B4 | **Local / Desktop MCP Bridge** | Kell Desktop / CLI sidecar tunnels a local `stdio` MCP server strictly to the owner's own runs (never `public`) | **Planned (12.4)** | Local files, Xcode/CUDA workstations, private intranet DBs |
| B5 | **Creator-Hosted / Fine-Tuned Models** | Paste any OpenAI-compatible `/v1` base URL (vLLM, Modal, Hinoki, DeepInfra, Fireworks, Together, Groq, Cerebras) in `/account/models` → **Detect** (`/v1/models/probe`) → publish with `visibility: "public"` into `GET /v1/models/catalog` | **Shipped** (UI toggle in 12.2) | Domain fine-tunes, specialized security/coding/vision models, custom inference gateways |

---

## 2. Unified Credential, Billing & Trust Model (Track A & Track B)

Every registered tool or model declares **one** of four economic/auth modes — identical across Track A and Track B:

| Mode | `pricing_model` / Auth | Who provides credentials? | Who pays upstream? | Room UX when a user runs a Way |
| :--- | :--- | :--- | :--- | :--- |
| **1. Public / Keyless** | `free` + `visibility: public` | Nobody (zero keys) | Platform or free public API | Runs immediately with zero pauses (`tool:web/*`, `tool:github/*`) |
| **2. User BYO / OAuth** | `byo_only` + optional `auth_url` | Each user (OAuth 2.1 or pasted key in vault) | User's own SaaS account | Room pauses cleanly with 1-click **Connect with OAuth** or **Paste API key** card, then auto-resumes |
| **3. Creator-Keyed Metered** | `per_call` + `unit_price_paise` | Creator seals key once (AES-256-GCM bound to `destination_host`) | Creator's account; Kell bills user per call within run cost cap & pays creator | Runs seamlessly with zero user keys; pre-run quote includes estimated tool cost |
| **4. Platform Wholesale** | `free` or platform-billed | Kell platform vault | Kell pays upstream, rolled into Way price | Runs seamlessly with zero user keys (e.g., Kell-hosted Exa / search / sandbox) |

### Non-Negotiable Security & Governance Invariants
1. **SSRF & No-Redirect Credential Binding:** Every probe, manifest fetch, script download, and tool call passes `url_guard.check_endpoint`. Outbound tool calls run with `follow_redirects=False` so a 302 can never exfiltrate a sealed header to another host.
2. **Full-Definition Manifest Pinning:** `tool_manifest_pins` hashes `{name, description, inputSchema, outputSchema, annotations}`. Any upstream mutation returns `409 TOOL_DEFINITION_CHANGED` until re-approved.
3. **Zero Secrets in `procedure.md` or Sandboxes:** Raw API keys never enter `procedure.md` or container env vars. Sandboxes hold only the scoped run token; `strict_zdr` Ways refuse `network: public_only` (`403 ZDR_EGRESS_FORBIDDEN`).
4. **Machine-Readable Discovery:** `GET /v1/tools/catalog`, `GET /v1/models/catalog`, and `GET https://kell.org.in/llms.txt` stay public and unauthenticated so external LLMs (ChatGPT, Gemini, Claude, Cursor) always emit valid handles.

---

## 3. Horizontal Implementation Slices

### Slice 12.1 — Universal Probe Engine (`backend/app/api/tools.py`, `app/services/tool_registry.py`)
- Extend `POST /v1/tools/probe` discovery chain (strict 5s total budget, `url_guard` on every hop):
  1. RFC 9728 `/.well-known/oauth-protected-resource` + OAuth 2.1 metadata (DCR / CIMD detection)
  2. `/.well-known/mcp.json` (MCP Server Card) + Remote MCP `tools/list`
  3. Kell HTTPS manifest (`GET url -> {"tools": [...]}`)
  4. `/.well-known/agents.json` + OpenAPI 3.0/3.1 (`/openapi.json`, `/swagger.json`)
  5. `/.well-known/agent-card.json` (A2A Agent Card → `kind: "a2a"`, lists agent skills)
  6. GraphQL introspection (`POST { __schema { queryType { fields { name description } } } }` → `kind: "graphql"`)
  7. Plain HTTPS POST fallback (`manual_tools`)
- Add **Cloudflare Browser Rendering** and **Browserbase** 1-click presets to `/account/tools`.
- Add `POST /v1/tools/registrations/{id}/test` dry-run endpoint (authenticated owner-only, 10s timeout, returns status + redacted preview without starting a full Way run).

### Slice 12.2 — Creator Studio (`/studio` & `/account/models`) Upgrades
- **Inline "Test Tool" button inside `LocatorField.tsx` Probe & Register:** Lets creators fire one test call with sample JSON args and see the live response before publishing a Way.
- **Visual Parallelism & Sweep controls in Guided Mode (`SubmitWay.tsx`):**
  - Show fork-join parallel branch badges (`2a` / `2b` grouped visually side-by-side) and an inline `+ Parallel branch` button alongside `+ Add step`.
  - Surface optional `Sweep over` (`- sweep: $.items`) and `Outputs` (`- outputs: field_name`) inputs cleanly in step advanced options.
- **Script Runtime & Network chips in `LocatorField.tsx`:**
  - Compact `Network` (`None` | `GitHub` | `Public web`) and `Runtime` (`Python` | `Python + LaTeX` | `Node` | `Bash`) pills right under the Script URL input (synced bi-directionally with `procedure.md`).
- **Public Model Toggle on `/account/models`:**
  - Add `Private` | `Public catalog` toggle on the "Add custom model" form wired to `POST /v1/account/models/listings` (`visibility: "public"`).
- **Studio Catalog Explorer Drawer:**
  - Filterable by `Free / Keyless`, `Creator Published`, `MCP Catalog`, and `Models` with one-click copy of `tool:<slug>/<action>` or `[model][<id>]`.

### Slice 12.3 — Way Rooms (`/rooms`) & Canvas Upgrades
- **Parallel Branch Lanes & Sweep Progress in `.wr-rail` and `WayRunPanel.tsx`:**
  - Group sibling parallel coords (`2a`, `2b`) cleanly in the room sidebar and step header with simultaneous live pulsing indicators.
  - Display live sweep progress (`3 / 8 items complete`) on `- sweep:` steps.
- **Sandbox `/out` Artifact Persistence into `room_blobs` + Canvas:**
  - When `internal_sandbox.py` returns `artifacts: [{filename, content_type, b64}]` (e.g. `Exam_Guide.pdf`, `Material_Review.pdf`, `.png` charts), persist each file into `room_blobs` (`bb:sha256/...`) and attach it to the step's output so `RunFilePanel` opens compiled PDFs natively in Canvas.
- **Zero-Friction Pause Cards for BYO OAuth / API Keys & Async 202:**
  - When a tool step pauses with `TOOL_CREDENTIAL_MISSING` (`oauth_supported: true` vs API key) or `ToolJobPending` (`202 Accepted`), render an inline elevated card (no outer stroke, `docs/design.md`) with 1-click **Connect with OAuth** / masked key input or live async job progress timer, waking the run automatically via WebSocket.
- **A2A Step Streaming:**
  - Map A2A task states (`submitted`, `working`, `input-required`, `completed`, `failed`) onto Kell's native room events and human-pause callbacks.

### Slice 12.4 — Zero-Host Repo/Package Runner & Local Desktop Bridge
- **GitHub Repo / `uvx` / `npx` Runner:**
  - Allow `- locator: https://github.com/<owner>/<repo>@<ref>#<entrypoint>` on `[python]` / `[node]` steps; build and cache a Modal image from `requirements.txt` / `pyproject.toml` / `package.json` keyed by `(repo, commit_sha)` so creators ship multi-file tools without hosting a server.
- **Local Desktop MCP Bridge (Owner-Only):**
  - Opt-in authenticated WebSocket tunnel from Kell Desktop / CLI so an owner's own runs can call local `stdio` MCP tools without exposing any public endpoint.

### Slice 12.5 — Marketplace Trust, Health & Payout Ledger
- **Live Tool Health Signals:** Compute 7-day success rate and p95 latency from `tool_calls` and show a compact health pill in Studio's Tool picker and `/account/tools`.
- **Manifest-Drift Alerts:** Notify tool owners when a live manifest hash diverges from `tool_manifest_pins` with a 1-click diff & re-approve flow.
- **Creator `per_call` Payout Accounting:** Surface per-tool call counts and metered earnings in `/account/earnings` alongside Way earnings.

---

## 4. Exit Criteria

1. Pasting any Remote MCP, OpenAPI, `agents.json`, A2A Agent Card, GraphQL, or plain REST URL into Studio's **Probe & Register** discovers actions, passes a live 1-click dry-run test, and optionally publishes into `GET /v1/tools/catalog`.
2. A single Way combining `(image)` intake, parallel `2a`/`2b` tool calls (`tool:web/web_search` + `tool:exa/web_search_exa`), a `- sweep:` fan-out, a hosted Google Drive / GitHub `.py` script compiling LaTeX to `/out/*.pdf`, and a trailing QA step executes end-to-end with compiled PDFs opening directly in Canvas and the primary deliverable selected automatically on `/way/[id]`.
3. Zero regressions in `test_tools_registry_offline.py`, `test_user_models_offline.py`, `test_room_tools_offline.py`, `htn-core` tests, `tsc --noEmit`, and Vitest suites.
