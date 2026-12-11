# Slice 17 Spec: Creator-Verified Tool & Model Endpoints, Studio Catalog Overhaul & Sealed Way Execution

> **Status:** Spec (audited across all 4 layers: `routing_kell_frontend/`, `backend/`, `htn-kernel/`, and **Execution Harnesses** `agent_harnesses.py`)
> **Related specs:** [`CreatorEarnings_slice14spec.md`](./CreatorEarnings_slice14spec.md) (per-actor revenue ledger), [`ContextManagement_slice16_spec.md`](./ContextManagement_slice16_spec.md) (wire hygiene & budgets), [`docs/design.md`](../design.md), [`docs/ios_animation.md`](../ios_animation.md)

---

## 1. Cross-Layer Audit Findings (Why Slice 17 Exists)

Reviewing `routing_kell_frontend/`, `backend/`, and `htn-kernel/` surfaced **five concrete architectural gaps** that Slice 17 closes in one coherent design:

| Layer | Current Behavior (Verified in Code) | Gap / Risk |
| :--- | :--- | :--- |
| **`backend/` (`api/tools.py:585`, `submissions/review.py:162`)** | `GET /v1/tools/catalog` and `review.py` union `tool_registrations` with the stale 20k `tool_cards` snapshot (`mcp_registry.json.gz`, frozen 2026-10-30 from the uncurated `registry.modelcontextprotocol.io/v0/servers` meta-registry). | Uncurated `tool_cards` entries pass Way review but **cannot execute** in `htn-kernel` (`internal_tools.py` only executes `tool_registrations`). Meanwhile, brand-new raw `https://` tool/model URLs in `procedure.md` are rejected. |
| **`backend/` (`api/account_models.py:103`)** | `GET /v1/models/catalog` serves `auto`, `model_catalog`, and `custom_model_listings` — with no trust tier, no ZDR attestation, no live telemetry, no behavioral fingerprint, and no inline verification flow. | Creators cannot publish verified fine-tuned / custom OpenAI-compatible models with buyers trusting latency, identity, or data handling. |
| **`htn-kernel/` (`native_hal.rs:1424` vs `1148`)** | `Executor::Mcp` **refuses raw URLs** (`TOOL_UNREGISTERED`) and only dials `{tool_gateway}/v1/internal/tools/{reg}/call`. **However**, `Executor::Model` currently dials arbitrary `invocation.url` directly via `guarded_post_json`. | Direct model dialing bypasses keळ's vault credentials (`user_provider_keys`), `strict_zdr` gating, `trust_tier` quarantine, `model_attempts` telemetry, and Slice 14 `model_host` revenue attribution. |
| **`routing_kell_frontend/` (`CatalogExplorer.tsx`, `/account/tools`, `/account/models`)** | Studio's `/studio?tab=catalog` advertises *"Search 20,000+ tools"* with no trust/pricing/telemetry/inspect drawer. `/account/tools` dumps ~12 raw fields upfront; `/account/models` splits adding one model across **two separate forms** ("Add a key" + "Add a model"). | High creator drop-off, zero progressive disclosure, and exposes broken uncallable handles to creators. |
| **Execution Harnesses (`backend/app/services/agent_harnesses.py`)** | `kell-loop`, `pi`, `opencode`, `dsh`, `claude-code`, `codex`, `openhands` route LLM turns through keळ's gateway (good), but `kell-loop` hardcodes only 5 tools (`bash`, `web_fetch`, `web_search`, `read_file`, `write_file`) and harnesses don't inherit a Way's verified `tool_registrations` or `strict_zdr` / `custom:<listing_id>` policy bindings. | Tools & custom models verified in Studio cannot be seamlessly invoked by autonomous harness steps without leaking raw keys into sandboxes. |
| **`backend/` (`mcp_server/server.py:5765` `run_way`)** | `run_way` supports `mode="session"`, which returns `your_turn.do` (the step's prompt/instructions) to the external MCP caller; `find_ways` can also expose detailed procedure metadata. | If keळ publishes a public `SKILL.md` / MCP endpoint for external agents (Claude, Cursor, Gemini, ChatGPT), external callers or scrapers could extract step prompts and clone paid/proprietary Ways. |

---

## 2. The Moat: Creator-Verified Endpoint Passport (Tools *and* Models)

Existing platforms solve only one slice: OpenRouter routes models without custom tool verification; Monid wraps a closed set of commercial APIs; Composio manages SaaS OAuth; Glama grades unverified GitHub repos.

keळ's moat is the **Creator-Verified Endpoint Passport** — a unified, cryptographically pinned, live-monitored, revenue-earning trust contract covering **both** external MCP/OpenAPI **Tools** (`tool_registrations`) and custom OpenAI-compatible **Models** (`custom_model_listings`).

### 2.1 Six Orthogonal Proofs (Cannot Be Faked or Bought)

| Proof Pillar | For External Tools (`tool_registrations`) | For Custom Models (`custom_model_listings`) |
| :--- | :--- | :--- |
| **1. Cryptographic Pin & Drift Detection** | Canonical SHA-256 `manifest_hash` over sorted `{name, description, inputSchema}` from `tools/list` or OpenAPI. Any unapproved remote mutation immediately triggers `quarantined` (`manifest_hash_drift`) — defeating MCP rug-pull attacks. | **Model Identity & Capability Fingerprint:** Probes `GET /models`, JSON-mode/tool-calling support, and a deterministic low-temperature canary prompt signature (`fingerprint_hash`) + periodic re-check to catch silent model swaps, quantization downgrades, or endpoint hijacking. |
| **2. LLM-on-LLM Semantic Security Vetting** *(MCPTox / Line-Jumping Defense)* | An isolated verifier model scans every discovered tool `name`, `description`, and parameter schema for hidden directives, `<IMPORTANT>` / `<system>` tags, invisible Unicode, or exfiltration instructions *before* any primary agent context ever sees the tool. | Scans creator-supplied system wrapper metadata, `display_name`, and `notes` for prompt-injection payloads; verifies the endpoint returns clean OpenAI-schema responses without injected tool calls. |
| **3. Domain Ownership Proof** | One-click `https://<host>/.well-known/kell-verify.txt` or DNS `TXT` challenge (`kell-verify=<nonce>`) cryptographically binding the endpoint to the domain owner. | Same `/.well-known/kell-verify.txt` or DNS `TXT` challenge on the model inference host (`base_url`). |
| **4. Enforceable ZDR & Data-Residency Contract** | Machine-enforced `retention_policy` (`zero_data_retention` \| `ephemeral_30d` \| `retains_for_training` \| `unknown`) + `processing_region` + same-domain `privacy_url`. `strict_zdr` rooms hard-block non-ZDR endpoints at dispatch. | Identical `retention_policy`, `processing_region`, and `privacy_url` enforcement inside `backend/app/mcp_server/chat_routes.py` & `providers/registry.py`. |
| **5. Live Proof-of-Work Telemetry Card** | Automatically computed from real `tool_calls` (rolling 7d success rate, p50/p95 latency, schema-valid rate, total verified Way runs). | Automatically computed from real `model_attempts` (rolling 7d success rate, p50/p95 TTFT & latency, tokens/sec, verified Way runs). |
| **6. Economic Skin-in-the-Game (Slice 14)** | Verified tools earn `unit_price_paise` per call (`actor_role = 'tool_creator'`) whenever *any* creator's paid Way invokes them. | Verified custom models earn per-MTok (`input_per_mtok` / `output_per_mtok`, `actor_role = 'model_host'`) whenever *any* Way invokes them. |

### 2.2 Four-Tier Trust State Machine (Shared Across Tools & Models)

| `trust_tier` | Studio & Way Badge | How Reached | Execution & Catalog Policy |
| :--- | :--- | :--- | :--- |
| **`unreviewed`** | Amber pill: `Unreviewed` | Auto-probed from raw `https://` in `procedure.md` (passed `url_guard` SSRF + live probe + semantic poisoning scan). | Runnable in creator's own draft/private runs; **not listed** in public `/studio?tab=catalog`; public Ways show `Unreviewed external endpoint` warning; **hard-blocked** in `strict_zdr` rooms. |
| **`creator_attested`** | Cobalt pill: `Creator-Attested` | Creator completes the **Creator Verification Screen** (5-section disclosure + least-privilege allowlist + passing live smoke test). | Listed in `/studio?tab=catalog` under `Creator-Attested`; public Ways show expandable Verification Passport; eligible for Slice 14 payouts once creator KYC/payouts are active. |
| **`verified`** | Green pill: `Verified` | `creator_attested` + automated domain proof (`/.well-known/kell-verify.txt` or DNS `TXT`) **or** keळ moderator approval. | Highlighted in `/studio?tab=catalog` (`Verified`), eligible for `strict_zdr` rooms (when `retention_policy = 'zero_data_retention'`), full Slice 14 revenue share. |
| **`quarantined`** | Red pill: `Quarantined` | `manifest_hash` drift, model fingerprint mismatch, SSRF/DNS-rebinding failure, sustained >30% 5xx error spike, or abuse flag. | **Hard-blocked** at runtime across all rooms (`ENDPOINT_QUARANTINED`); creator notified with diff to re-probe and re-attest. |

---

## 3. Dropping Uncurated `tool_cards` from Callable Catalog & Way Review

1. **Callable-Only Catalog (`GET /v1/tools/catalog` in `backend/app/api/tools.py`):**
   - Remove the union against the stale 20k `tool_cards` table (`tools.py:656-706`).
   - Return **only callable, live-verified tools** from two sources:
     1. **Platform / Managed Gateway Tools** (`source = "platform"`): keळ native tools (`Kell Web`, `Exa`, `GitHub Fetch`, and any future Monid/Composio-style managed upstream providers) with transparent per-call pricing and zero buyer BYOK friction.
     2. **Creator-Verified Registrations** (`source = "creator"`): `tool_registrations` where `visibility = 'public' AND disabled_at IS NULL AND trust_tier IN ('creator_attested', 'verified')`, joined with `tool_manifest_pins` and rolling 7-day telemetry from `tool_calls`.
2. **Callable-Only Models (`GET /v1/models/catalog` in `backend/app/api/account_models.py`):**
   - Return `auto` + curated `model_catalog` (`origin = "PLATFORM"`) + public `custom_model_listings` where `visibility = 'public' AND revoked_at IS NULL AND trust_tier IN ('creator_attested', 'verified')`, enriched with `trust_tier`, `retention_policy`, `input_per_mtok`, `output_per_mtok`, `context_tokens`, and rolling 7-day telemetry from `model_attempts`.
3. **Way Review Alignment (`backend/app/submissions/review.py`):**
   - Stop accepting uncallable `tool_cards` names during Way review.
   - Accept: (a) platform/managed tools, (b) `tool_registrations` / `custom_model_listings`, (c) hosted GitHub `.py` scripts, and (d) **raw `https://` tool or model URLs** — which automatically trigger **Auto-Probe + Draft Registration + Creator Verification Screen** instead of failing with `kell knows no tool named ...`.
   - *(Note: `tool_cards` table and `tool_routing/` remain untouched in the DB for legacy MCP `discover_tools` compatibility until explicitly deprecated, never deleted.)*

---

## 4. Concrete Plan for `/studio?tab=catalog` (`routing_kell_frontend/`)

### 4.1 Component & File Changes

| File | Concrete Changes |
| :--- | :--- |
| [`components/studio/CatalogExplorer.tsx`](../../routing_kell_frontend/components/studio/CatalogExplorer.tsx) | 1. **Update copy & search:** Replace *"Search 20,000+ tools"* with *"Search verified tools & MCP endpoints…"* and *"Search platform & creator-verified models…"*.<br>2. **Filter pills (segmented with `useSlideHighlight`):** Add trust filter (`All` \| `Platform` \| `Verified` \| `ZDR Only`) beside the `Tools & MCP` \| `Models` tab bar.<br>3. **Monid-grade Capability Cards:** Each tool & model card displays:<br>   • **Trust Passport Badge** (`Platform` / `Verified` / `Creator-Attested`) + `ZDR` pill if `retention_policy === 'zero_data_retention'`.<br>   • **Transparent Pricing Pill** (`Free` / `₹0.25 / call` for tools; `₹X / ₹Y per MTok` for models).<br>   • **Live Telemetry Strip** (`99.4% ok · 420ms p50 · 1.2k runs` — omitted cleanly for newly listed endpoints with `"New"` pill).<br>   • **1-click Copy Handle** (`tool:<slug>/<tool>` or `[model][<id>]`) + **`Inspect`** button.<br>4. **Liquid Glass `Inspect` Drawer (`CatalogInspectDrawer.tsx`):** Clicking **Inspect** opens a right-side or modal Liquid Glass panel showing: full JSON input schema (for tools) or context/capabilities (for models), full Verification Passport (domain proof status, ZDR & region, maintainer contact, privacy link, `manifest_hash` fingerprint, last smoke-test timestamp), and a copyable `procedure.md` step snippet.<br>5. **Inline "+ Register & Verify" CTA:** Opens the new **Creator Verification Screen** (`EndpointVerificationModal.tsx`) directly inside Studio instead of navigating away to `/account/tools` or `/account/models` (keep secondary link to manage credentials/keys). |
| `components/studio/EndpointVerificationModal.tsx` *(new)* | The **Creator Verification Screen** (reusable from both `/studio?tab=catalog` and `SubmitWay.tsx` / `CreatorStudio.tsx` publish gate). Supports both **Tools** and **Custom Models** in one unified 5-section Liquid Glass sheet:<br>1. *Endpoint URL & Auto-Probe* (pre-filled when triggered from `procedure.md`).<br>2. *Identity & Ownership* (name, description, maintainer email, `privacy_url`, `docs_url`).<br>3. *Data Handling & ZDR* (`retention_policy`, `processing_region`, PII disclosure, creator attestation checkbox).<br>4. *Auth, Pricing & Limits* (`auth_mode`, `auth_url`, `unit_price_paise` or `input/output_per_mtok`, timeout, rate limit).<br>5. *Manifest Pin / Capability Check + Live Smoke Test + Optional Instant Domain Verify* (`/.well-known/kell-verify.txt` or DNS `TXT` → instant `verified`). |
| [`components/studio/CreatorStudio.tsx`](../../routing_kell_frontend/components/studio/CreatorStudio.tsx) & [`components/submit/SubmitWay.tsx`](../../routing_kell_frontend/components/submit/SubmitWay.tsx) | When `review.py` returns `unverified_endpoints[]` (tools or custom models), show a non-blocking banner in draft mode and automatically open `EndpointVerificationModal` before public publishing (with explicit *"Publish as Unreviewed third-party endpoint"* escape hatch). |
| [`components/studio/studio.css`](../../routing_kell_frontend/components/studio/studio.css) | Add styles for `.st-catalog-filters`, `.st-trust-badge` (`data-tier="platform|verified|creator_attested|unreviewed"`), `.st-price-pill`, `.st-telemetry-row`, `.st-inspect-drawer`, and `.st-verify-sheet`. |
| [`docs/design.md`](../design.md) | Register `EndpointVerificationModal.tsx` and `CatalogInspectDrawer.tsx` in §§2.2 (Buttons), 4.2 (Inputs), and 5.1 (Liquid Glass surfaces). |

### 4.2 Least-Friction Creator & Buyer UX Architecture (Industry-Benchmarked)

Drawing from **OpenRouter** (OpenAI-compatible contract + automated handshake), **Replicate / Fal.ai** (manifest-first auto-inference + instant playground), **Apify / Smithery** (URL-first auto-discovery + progressive disclosure), and **Monid / Composio** (unified wallet + OAuth popup + `Discover → Inspect → Run`), every onboarding and consumption surface collapses to **3 progressive levels** so creators publish in <60 seconds and buyers run with zero surprises:

#### A. `/account/tools` & Inline "Add Tool" — 3-Step Progressive Flow (Replaces 12-Field Wall)
| Level | What the Creator Sees | Auto-Filled / Hidden by Default |
| :--- | :--- | :--- |
| **Step 1: Paste URL** *(1 field)* | Single `https://...` endpoint input + **Probe** button (auto-fires on paste). | Auto-detects protocol (`remote_mcp` / `openapi`), name, description, RFC 9728 OAuth metadata, and `tools/list` schemas. |
| **Step 2: Access & Price** *(2 controls)* | Segmented **Who pays?** (`Free / Creator pays` \| `Pay-per-call ₹` \| `Buyer BYOK`) + **Visibility** (`Private` \| `Public in Catalog`). If BYOK/Creator-key, single credential input or 1-click OAuth connect. | `auth_url` auto-derived from endpoint origin; `execution_mode = sync`, `timeout = 30s`, `auth_header = Authorization` tucked inside **Advanced (Optional)** accordion. |
| **Step 3: Verify & Test** *(Passport)* | Tool allowlist checkboxes (all discovered tools pre-checked, flagged tools highlighted), **ZDR & Region** selector, **Run Smoke Test** button (inline mini-playground showing live JSON result + latency), and optional 1-click **Verify Domain** (`/.well-known/kell-verify.txt` or DNS `TXT`). | Private tools can click **Save Private** immediately after Step 2; Public tools see a 1-click **Attest & Publish** button. |

#### B. `/account/models` & Inline "Add Model" — Unified 1-Flow Wizard (Merges "Add a key" + "Add a model")
| Level | What the Creator Sees | Auto-Filled / Hidden by Default |
| :--- | :--- | :--- |
| **Step 1: Connect Endpoint** *(Preset or URL + Key)* | 1-click provider presets (DeepInfra, Together, Groq, Fireworks, Modal/vLLM/Self-hosted) or raw **Base URL** (`https://.../v1`) + **API Key** → **Probe Models**. | Calls `GET /models` automatically and detects streaming, JSON-mode, tool-calling, and context window — eliminating manual `provider` / `model_id` typing. |
| **Step 2: Pick Model(s) & Price** | Searchable checklist of discovered model IDs → select 1+ models, pick **Pricing** (`Creator pays` \| `₹ / MTok in & out` \| `Buyer BYOK`) and **Visibility** (`Private` \| `Public in Catalog`). | Display name & context window pre-filled from `/models`; per-run cap, daily spend cap, and Way-scoping tucked inside **Advanced (Optional)** accordion. |
| **Step 3: Verify & Test** *(Passport)* | **ZDR & Region** selector, `privacy_url`, **Run Canary Smoke Test** (validates live OpenAI Chat Completions response, TTFT, and records `fingerprint_hash`), and optional 1-click **Verify Domain**. | Existing keys remain manageable in a clean collapsed "Saved Provider Keys" section for rotation/revocation without splitting the add flow. |

#### C. Buyer / End-User Zero-Friction Experience (`WayRunPanel.tsx`)
1. **Pre-Flight Trust & Cost Strip (before clicking Start):** Compact pill row above Start showing e.g. `2 Verified tools · 1 Platform model · 0 keys needed · ZDR safe` (or `1 key needed — Connect before starting`). Clicking any pill opens the read-only **Verification Passport** (`CatalogInspectDrawer`).
2. **Zero-Key Default:** Platform and creator-paid/pay-per-call endpoints require **zero setup** from buyers; per-call/per-MTok costs are settled transparently from the buyer's Way run balance (credited to the creator via Slice 14).
3. **In-Room Liquid Glass Credential Sheet (for BYOK endpoints):** When `htn-kernel` pauses on `cred:<reg>:<tool>` (`native_hal.rs:1500`), `WayRunPanel` opens a Liquid Glass sheet with a 1-click OAuth popup (when RFC 9728 / OAuth 2.1 is supported) or a direct `auth_url` deep-link + paste field, then **automatically resumes the paused step** without leaving the room or losing state.

### 4.3 Design & Animation Contract (`docs/design.md` & `docs/ios_animation.md`)
- **Zero-Stroke Soft Elevation:** Every card (`.st-catalog-item`), pill, badge, and modal uses `border: 0` with tonal `--surface` on `--paper` and `--shadow-btn` / `--shadow-card` (hover `--shadow-btn-hover` + `translateY(-1px)`).
- **Liquid Glass Overlays:** `CatalogInspectDrawer` and `EndpointVerificationModal` use the shared Liquid Glass tokens from `globals.css` (`--liquid-glass-sheen`, `--liquid-glass-bg-strong`, `--liquid-glass-blur`, `--liquid-glass-shadow`) with `@supports not (backdrop-filter)` and `@media (prefers-reduced-transparency: reduce)` opaque fallbacks.
- **iOS Motion Physics:**
  - `useSlideHighlight` on the `Tools & MCP | Models` segmented control, the trust filter bar, and the multi-endpoint left rail inside `EndpointVerificationModal`.
  - GPU-only `transform` + `opacity` animations on `--dg-apple` (`cubic-bezier(.32, .72, 0, 1)`) and `--dg-micro` (`160ms`); never animate `blur` or layout geometry; row entrances are opacity-only so `useSlideHighlight` never misplaces the pill.
  - Scrollable catalog list and inspect drawer use `useSmoothScroll` / `data-lenis-prevent` and local `@media (prefers-reduced-motion: reduce)` guards.

---

## 5. Cross-Layer Execution Changes (`backend/` + `htn-kernel/`)

### 5.1 `htn-kernel/` (Rust — Closing the Model Direct-Dial Gap)
- **Tools (`Executor::Mcp` in `htn-kernel/crates/htn-runtime-native/src/native_hal.rs:1424`):**
  - Already enforces the exact right invariant: refuses raw URLs (`TOOL_UNREGISTERED`) and only dials `{tool_gateway}/v1/internal/tools/{registration}/call`.
  - **Addition:** Handle `403` error codes `ENDPOINT_QUARANTINED` and `ENDPOINT_ZDR_BLOCKED` cleanly as non-retryable `HalError::Protocol` with user-readable reason.
- **Models (`Executor::Model` in `htn-kernel/crates/htn-runtime-native/src/native_hal.rs:1100`):**
  - Currently allows `invocation.url` to be an arbitrary third-party URL.
  - **Change:** Enforce **Gateway-Only Model Dispatch** when `self.model_endpoint` is configured:
    - If `invocation.url` is not `self.model_endpoint` and not a `model://<listing_id>` / platform alias, reject with `MODEL_UNREGISTERED` (mirroring `TOOL_UNREGISTERED`).
    - When `review.py` compiles a `procedure.md` containing a raw custom model URL (`https://inference.example/v1::my-model`), it rewrites the compiled step to target keळ's gateway (`self.model_endpoint`) with `model: "custom:<listing_id>"`.
    - Result: `htn-kernel` **never** holds external model credentials and **never** dials an unvetted third-party model host directly.

### 5.2 `backend/` (Python — Gateway Enforcement, Auto-Probe & Verification)
1. **Additive SQL Migration (`backend/db/2XX_slice17_endpoint_verification.sql`):**
   - Add to **both** `tool_registrations` and `custom_model_listings`:
     - `trust_tier TEXT NOT NULL DEFAULT 'unreviewed' CHECK (trust_tier IN ('unreviewed', 'creator_attested', 'verified', 'quarantined'))`
     - `retention_policy TEXT NOT NULL DEFAULT 'unknown' CHECK (retention_policy IN ('zero_data_retention', 'ephemeral_30d', 'retains_for_training', 'unknown'))`
     - `processing_region TEXT`, `privacy_url TEXT`, `docs_url TEXT`, `maintainer_contact TEXT`
     - `domain_verified_at TIMESTAMPTZ`, `last_smoke_test_at TIMESTAMPTZ`, `last_smoke_test_ok BOOLEAN`, `quarantine_reason TEXT`
   - Add tool-specific: `manifest_hash TEXT`, `allowed_tools JSONB NOT NULL DEFAULT '[]'::jsonb`, `semantic_vet_json JSONB`.
   - Add model-specific: `base_url TEXT`, `fingerprint_hash TEXT`, `semantic_vet_json JSONB`.
   - Create immutable audit table `endpoint_verifications (id, endpoint_kind, endpoint_id, actor_id, from_tier, to_tier, manifest_or_fingerprint_hash, attestation_json, smoke_test_json, domain_proof_method, created_at)`.
   - Add `source_visibility TEXT NOT NULL DEFAULT 'sealed' CHECK (source_visibility IN ('sealed', 'open_source'))` on `procedures` / `goal_submissions` (for §6 IP protection).
2. **Semantic Poisoning Vet (`backend/app/services/endpoint_vetting.py`):**
   - Runs both deterministic Unicode/tag sanitization and an isolated LLM-on-LLM verifier check (DeepSeek/GLM flash) over tool descriptions + schemas and model listing metadata before storing `probed` drafts.
3. **Runtime Dispatch Gate:**
   - **Tools (`backend/app/api/internal_tools.py`):** Enforce `trust_tier != 'quarantined'`, `strict_zdr` room check, `allowed_tools` allowlist check, periodic `manifest_hash` drift check (quarantining on mismatch + notifying creator), and Slice 14 `tool_creator` ledger credit.
   - **Models (`backend/app/mcp_server/chat_routes.py` + `backend/app/services/user_models.py`):** Resolve `custom:<listing_id>` → enforce `trust_tier != 'quarantined'`, `strict_zdr` check, decrypt bound key from `user_provider_keys`, forward to `base_url` via `url_guard`, record `model_attempts` telemetry, and credit Slice 14 `model_host` ledger.
4. **Verification REST Endpoints (`api/tools.py` + `api/account_models.py`):**
   - `GET /v1/submissions/{submission_id}/endpoints`
   - `GET /v1/tools/catalog/{id}/inspect` and `GET /v1/models/catalog/{id}/inspect` (Monid-style `Inspect` payload: schema, pricing, Passport, live telemetry)
   - `POST /v1/endpoints/{kind}/{id}/attest`
   - `POST /v1/endpoints/{kind}/{id}/smoke-test`
   - `POST /v1/endpoints/{kind}/{id}/domain-challenge`
   - `POST /v1/endpoints/{kind}/{id}/verify-domain`

### 5.3 Execution Harness Layer (`backend/app/services/agent_harnesses.py` + `htn-kernel` `run_harness_agent`)

Autonomous coding & research harnesses (`pi`, `opencode`, `dsh`, `claude-code`, `codex`, `openhands`, `kell-loop`) execute inside isolated sandboxes (Agent37 / Modal / E2B / Daytona). Slice 17 extends the exact same verified-endpoint, ZDR, and billing guarantees into every harness:

1. **Policy-Bound Ephemeral Run Token:**
   - Every harness container receives a short-lived signed `KELL_RUN_TOKEN` scoped to `{run_id, room_id, strict_zdr, allowed_tool_registrations[], allowed_model_listings[], source_visibility}` — **raw upstream tool or model API keys never enter the sandbox**.
2. **Gateway-Proxied Verified Tools Inside Sandboxes:**
   - **MCP-native harnesses (`opencode`, `claude-code`, `codex`):** `agent_harnesses.py` writes an ephemeral `.mcp.json` / config pointing solely at keळ's scoped MCP proxy (`https://mcp.kell.org.in/v1/harness/mcp`), authenticated with `KELL_RUN_TOKEN`. The proxy exposes **only** the Way's allowlisted, non-quarantined `tool_registrations` (passing `strict_zdr` and `manifest_hash` checks on every call).
   - **Built-in `kell-loop` harness:** Dynamically injects OpenAI function schemas for the step's allowlisted `tool_registrations` into `TOOLS[]` alongside `bash`/`read_file`/`write_file`, forwarding tool calls to `POST /v1/harness/tools/{registration_id}/call` with `KELL_RUN_TOKEN`.
3. **Custom Verified Models Inside Harnesses:**
   - Harnesses already route all LLM turns through `api_base` (`/v1/chat/completions`). When a step specifies `- harness: pi` alongside `[model][custom:<listing_id>]`, `chat_routes.py` resolves `custom:<listing_id>` using the same `trust_tier`, `strict_zdr`, quarantine, `model_attempts` telemetry, and Slice 14 `model_host` attribution path as normal `[model]` steps.
4. **Sealed Way Protection Inside Harnesses:**
   - When an external agent invokes a `sealed` Way (`§6.1`) containing a harness step, the harness runs inside keळ's server-side sandbox; raw internal prompt transcripts and tool-call traces stay internal to the sandbox, and only opaque progress events + `/out/*` deliverables are returned to the external caller.

---

## 6. Anti-Scraping & Way IP Protection (External Agents / `SKILL.md` / MCP)

If external agents (Claude, Cursor, Gemini, ChatGPT) discover keळ via a public `SKILL.md` or MCP endpoint (`Discover → Inspect → Run`), we must guarantee **they can run a Way through keळ and pay the creator, never steal the `procedure.md` or scrape the catalog**.

### 6.1 Sealed Execution Model (Never Leak `procedure.md` or Step Prompts)
1. **Default `source_visibility = 'sealed'`:** Every published Way defaults to `sealed` (creators may optionally toggle `open_source` if they want to share their `procedure.md`).
2. **Opaque Capability Cards on `discover_ways` / `inspect_way`:**
   - Public MCP & REST discovery returns **only the Way's black-box interface contract**:
     - `way_id`, `title`, `summary`, `creator` (handle + avatar), `trust_badges`, `price_inr` / `pricing_model`, `p50_duration_sec`, `verified_runs_count`
     - `input_schema` (the Step 1 `- needs:` fields & file types)
     - `output_contract` (expected artifact formats, e.g., `pdf`, `html_deck`, `json`, plus creator-approved sample output preview)
   - **Strictly stripped from external responses:** raw `procedure.md`, step-by-step prompts (`- prompt:`), sub-procedure DAG structure, internal `- check:` assertions, and private hosted script contents.
3. **Gateway-Autonomous `run_way` for External Agents (`backend/app/mcp_server/server.py:5765`):**
   - External MCP / API / `SKILL.md` callers invoking a `sealed` Way are **forced into `mode="autonomous"`** (executed server-side by `htn-kernel` using keळ's managed/verified models & tools).
   - `mode="session"` (which hands step prompts to the external client via `your_turn.do`) is **refused** (`WAY_SEALED_EXECUTION_ONLY`) for any `sealed` Way unless the caller is the Way's own creator.
   - During execution, external callers receive only **opaque progress events** (`Step 2 of 5: Running…`) and, upon completion + settlement, the **final output artifacts** (with Slice 14 revenue split automatically credited to the Way creator, tool creators, and model hosts).

### 6.2 Anti-Scraping Controls on Public Catalog & `SKILL.md`
1. **No Bulk Export Endpoints:**
   - `GET /v1/tools/catalog`, `GET /v1/models/catalog`, and `discover_ways` enforce `limit <= 20` and a hard pagination depth cap (no `offset > 100`, no `GET /catalog/all`).
   - Empty-query requests return only a small curated featured slice (`<= 10` items); deeper results require a meaningful semantic search query.
2. **Tiered Rate Limiting & Behavioral Scrape Detection:**
   - Unauthenticated IPs: strict token bucket (`20 req/min`, burst `5`).
   - Authenticated API keys / MCP tokens: `120 req/min` with per-key daily discovery quota; sequential high-fanout enumeration (e.g., querying >50 distinct unrelated categories in 5 minutes with zero `run_way` / `inspect` follow-through) triggers automatic exponential backoff / `429`.
3. **Output & Metadata Guardrails:**
   - Public `SKILL.md` (`https://www.kell.org.in/SKILL.md`) documents *only* the `discover → inspect → run` protocol and authentication flow — zero embedded catalog listings.
   - Optional deterministic response watermarking (invisible per-token ordering/metadata tag) on authenticated discovery responses so unauthorized third-party catalog mirrors can be traced and revoked.

---

## 7. Phased Implementation Roadmap & Acceptance Tests

| Phase | Scope | Key Verification / Tests |
| :--- | :--- | :--- |
| **Phase A** | Additive SQL migration (`tool_registrations`, `custom_model_listings`, `endpoint_verifications`, `procedures.source_visibility`) + `endpoint_vetting.py` (LLM-on-LLM semantic scan) + `review.py` auto-probe (dropping `tool_cards` from Way review). | Pytest: raw `https://` tool & model URLs auto-probe into `unreviewed` drafts; private IP & MCPTox poisoned descriptions rejected. |
| **Phase B** | `htn-kernel` gateway-only model dispatch (`MODEL_UNREGISTERED`) + `backend` dispatch gating (`trust_tier`, `strict_zdr`, `manifest_hash` drift quarantine, model fingerprint check) + `/attest`, `/smoke-test`, `/domain-challenge`, `/verify-domain`, `/inspect` routes. | Cargo tests (`htn-runtime-native`) + Pytest: `strict_zdr` blocks `unreviewed`/non-ZDR; mutated `tools/list` triggers `quarantined`; domain proof upgrades to `verified`. |
| **Phase C** | `/studio?tab=catalog` overhaul (`CatalogExplorer.tsx` + `CatalogInspectDrawer.tsx`) + **Creator Verification Screen** (`EndpointVerificationModal.tsx`) + least-friction `/account/tools` & unified `/account/models` 3-step flows + `WayRunPanel` Pre-Flight Trust Strip & in-room Liquid Glass Credential Sheet + `docs/design.md` registry update. | `npx tsc --noEmit`, Vitest (`creator-studio.test.tsx`), visual & reduced-motion/reduced-transparency verification. |
| **Phase D** | Execution Harness integration (`agent_harnesses.py` scoped `KELL_RUN_TOKEN`, `/v1/harness/mcp` & `/v1/harness/tools/{id}/call` proxy, `custom:<listing_id>` routing) + Sealed Way execution enforcement in `mcp_server/server.py` (`run_way` refusing `mode="session"` on `sealed` Ways), opaque capability cards on `find_ways`/`discover_ways`, catalog rate-limits & depth caps, and public `SKILL.md`. | Pytest: harness invokes verified tool without raw keys in sandbox; external agent cannot read `procedure.md` or step prompts on a `sealed` Way, can run it autonomously and receive final artifacts, and triggers `429` on bulk scraping. |
