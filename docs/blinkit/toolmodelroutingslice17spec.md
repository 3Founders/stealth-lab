# Slice 17 Spec: Zero-Friction Tool & Model Endpoint Routing + Creator Verification Screen

> **Status:** Spec (ready for implementation)
> **Scope:** `backend/app/submissions/`, `backend/app/api/tools.py`, `backend/app/api/account_models.py`, `backend/app/tool_routing/`, `backend/app/providers/`, `routing_kell_frontend/components/studio/`, `routing_kell_frontend/components/submit/`
> **Related specs:** [`CreatorEarnings_slice14spec.md`](./CreatorEarnings_slice14spec.md) (revenue split for tool/model providers), [`ContextManagement_slice16_spec.md`](./ContextManagement_slice16_spec.md) (wire hygiene & budgets), [`docs/design.md`](../design.md), [`docs/ios_animation.md`](../ios_animation.md)

---

## 1. Problem & Goal

Today, `backend/app/submissions/review.py` accepts built-in tools, the 20k+ `tool_cards` catalog, already-registered `tool_registrations`, and hosted GitHub `.py` scripts — but rejects brand-new raw `https://...` MCP/OpenAPI tool URLs and custom OpenAI-compatible model endpoints written directly inside `procedure.md`, forcing creators to leave Studio and pre-register them on `/account/tools` or `/account/models`.

Conversely, blindly executing arbitrary third-party URLs pasted into `procedure.md` creates four production hazards (the exact failure modes documented across OpenRouter's provider routing and MCP gateway literature):

1. **SSRF & DNS rebinding** against internal cloud metadata or private networks.
2. **MCP tool-poisoning & rug-pulls** where a remote server returns prompt-injection instructions inside `tools/list` descriptions, or silently mutates its tool schema after a Way is published.
3. **Silent data-retention / ZDR violations** where an unreviewed endpoint logs or trains on buyer inputs inside a privacy-sensitive room.
4. **Opaque cost, auth, and identity** where buyers hit unexpected auth walls, latency spikes, or spoofed model IDs.

**Slice 17 Goal:** Let creators paste raw `https://` tool URLs and custom OpenAI-compatible model endpoints directly in `procedure.md` with **zero pre-registration friction**, automatically probe and pin them on save, and present a dedicated **Creator Verification Screen** in Studio that collects structured disclosures, ZDR/data-handling attestations, least-privilege tool allowlists, and a live smoke test before public publishing.

---

## 2. Syntax in `procedure.md`

Creators can reference external endpoints inline using the existing step header or `- locator:` syntax:

### 2.1 External Tool Endpoint (Remote MCP or OpenAPI)
```markdown
3. [Fetch live SEC filings][tool][https://mcp.sec-filings.example.com/mcp]
   - tool: get_10k_filing
   - prompt: Fetch the latest 10-K filing for {{company_ticker}}.
```
Or via `- locator:`:
```markdown
3. [Fetch live SEC filings][tool][auto]
   - locator: https://mcp.sec-filings.example.com/mcp
   - tool: get_10k_filing
```

### 2.2 Custom OpenAI-Compatible Model Endpoint
```markdown
4. [Run fine-tuned legal classifier][model][https://inference.legal-ai.example.com/v1::legal-bert-v3]
   - prompt: Classify clauses in {{filing_text}} into risk buckets.
```
Or via `- locator:` on a `[model]` step:
```markdown
4. [Run fine-tuned legal classifier][model][legal-bert-v3]
   - locator: https://inference.legal-ai.example.com/v1
```

---

## 3. Endpoint Trust Tier State Machine

Every external tool registration (`tool_registrations`) and custom model endpoint (`user_models`) carries a `trust_tier`:

| Tier | Badge in UI | How Reached | Allowed Execution Scope |
| :--- | :--- | :--- | :--- |
| **`unreviewed`** | Amber pill: `Unreviewed` | Auto-probed directly from `procedure.md` (passed `url_guard` SSRF check + live probe + tool-poisoning scan). | Creator's own draft/private runs immediately; public Ways show an explicit `Unreviewed external endpoint` warning banner; **hard-blocked** in `strict_zdr` / enterprise rooms. |
| **`creator_attested`** | Cobalt pill: `Creator-Attested` | Creator completes the **Creator Verification Screen** (identity, data-retention/ZDR attestation, auth/pricing disclosure, manifest pin, passing smoke test). | Public Ways without alarming warning (shows expandable Verification Card with creator's disclosures); allowed in `strict_zdr` only if org policy permits creator-attested ZDR. |
| **`verified`** | Green pill: `Verified` | `creator_attested` + automated domain-ownership proof (`/.well-known/kell-verify.txt` or DNS TXT) OR keळ moderation sign-off. | Full catalog listing, eligible for `strict_zdr` rooms (when `zdr_verified = true`), eligible for Slice 14 revenue-share payouts on third-party invocations. |
| **`quarantined`** | Red pill: `Quarantined` | Runtime `manifest_hash` drift (rug-pull detected), SSRF/DNS-rebinding refusal, sustained >30% 5xx error spike, or moderation flag. | **Hard-blocked** at dispatch in all rooms until the creator re-probes, reviews the diff, and re-attests. |

```mermaid
stateDiagram-v2
    [*] --> unreviewed: Auto-probe from procedure.md
    unreviewed --> creator_attested: Creator Verification Screen + smoke test
    creator_attested --> verified: Domain proof (.well-known / DNS) or Moderator OK
    unreviewed --> quarantined: Poisoning / SSRF / 5xx spike
    creator_attested --> quarantined: Manifest drift / SSRF / Abuse flag
    verified --> quarantined: Manifest drift / SSRF / Abuse flag
    quarantined --> creator_attested: Re-probe + diff review + re-attest
```

---

## 4. End-to-End Flow

### Phase 1 — Auto-Probe on `procedure.md` Intake (`review.py`)
When a creator pastes or uploads `procedure.md` in Studio (`POST /v1/submissions` or re-review):

1. **Extract unknown `https://` targets:** Scan `[tool]` and `[model]` steps for `https://` URLs not already present in `tool_registrations` / `tool_cards` / `user_models`.
2. **SSRF & scheme guard:** Run `app.providers.url_guard.check_endpoint(url)` (HTTPS-only, rejects private CIDRs, loopback, link-local, cloud metadata IPs). Failures immediately flag the step with a clear, actionable reason.
3. **Live protocol probe (5 s deadline):**
   - **Tools** (reusing `POST /v1/tools/probe` logic in `backend/app/api/tools.py`): Probe RFC 9728 protected-resource metadata → MCP `tools/list` → OpenAPI/Swagger JSON/YAML. Compute canonical SHA-256 `manifest_hash` over sorted `{name, description, inputSchema}` entries.
   - **Models** (reusing `POST /v1/models/probe` logic in `backend/app/api/account_models.py`): Probe `GET <base_url>/models` to verify the requested `model_id` exists (or record `unlisted_model_id` warning if the provider omits `/models`).
4. **Tool-poisoning & prompt-injection scan:** Run lightweight deterministic + classifier checks on every discovered tool's `name`, `description`, and parameter descriptions to catch hidden instructions (`ignore previous instructions`, credential exfiltration directives, hidden `<system>` tags). Any hit blocks auto-registration and flags the step.
5. **Draft registration:** Upsert a draft row in `tool_registrations` or `user_models` with `trust_tier = 'unreviewed'`, `manifest_hash`, `probed_at`, and `discovered_tools_json`. Return `unverified_endpoints[]` in the submission review response so Studio knows to surface the **Creator Verification Screen**.

---

### Phase 2 — Creator Verification Screen (Studio UI)

Instead of leaving external endpoints stuck as opaque `Unreviewed` badges, Studio presents a dedicated **Verify External Endpoints** screen (accessible inline as a guided modal/sheet before clicking **Publish**, or anytime from **My Ways → Endpoint Verification**).

#### 4.1 Screen Layout & Flow
- **Left rail (when >1 endpoint detected):** Vertical list of detected endpoints (tools + custom models) with status dots (`Needs info`, `Smoke test ready`, `Attested ✓`), driven by `useSlideHighlight` (`docs/ios_animation.md` §4.2).
- **Main verification pane:** Structured, progressive 5-card form for the selected endpoint:

| Section | Fields Collected | Validation / Security Purpose |
| :--- | :--- | :--- |
| **1. Identity & Ownership** | • Display name (pre-filled from probe)<br>• Short description (1–2 lines)<br>• Maintainer contact email<br>• Documentation / Privacy Policy URL | `privacy_url` / `docs_url` must be `https://` (same registrable domain preferred; cross-domain flagged). |
| **2. Data Handling & ZDR** | • Retention policy: `Zero Data Retention (ZDR)` / `Ephemeral (≤30 days)` / `May retain or train` / `Unknown`<br>• Processing region (e.g., `IN`, `US`, `EU`, `Global`)<br>• Handles PII / uploaded files? (`Yes` / `No`)<br>• Attestation checkbox: *"I confirm these disclosures accurately reflect this endpoint's behavior."* | Feeds buyer trust badges and `strict_zdr` room policy gating. |
| **3. Auth, Pricing & Limits** | • Auth mode: `No auth` / `Creator key (I pay)` / `Buyer BYOK` / `OAuth 2.1 (PKCE)`<br>• Credential instructions URL (`auth_url`, same-domain checked by `url_guard` if BYOK)<br>• Unit price (`₹` / paise per call for tools, or input/output per MTok for models)<br>• Timeout (`5–300s`) & expected rate limit (req/min) | Wires directly into Slice 14 (`CreatorEarnings_slice14spec.md`) payout ledger and prevents surprise buyer failures. |
| **4. Least-Privilege Manifest Pin** *(Tools)* | • Read-only list of tools discovered via `tools/list` / OpenAPI<br>• Checkboxes to allowlist **only** the tools this Way actually uses<br>• Displayed SHA-256 `manifest_hash` fingerprint<br>• Security scan badge (`Clean` / flagged warnings) | Prevents rug-pulls and over-privileged MCP servers; runtime rejects any tool outside the allowlist or when `manifest_hash` drifts. |
| **5. Live Smoke Test & Domain Proof** | • **Run Smoke Test** button (optional sample JSON args for a tool, or minimal `"ping"` completion for a model) → displays live HTTP status, latency (ms), and schema validity.<br>• **Optional Instant Verify (Fast-Track):** Shows a one-line verification token (`kell-verify=<nonce>`) to place at `https://<host>/.well-known/kell-verify.txt` or as a DNS `TXT` record + **Verify Domain Now** button to jump straight from `creator_attested` → `verified`. | Proves the endpoint actually works end-to-end before buyers ever hit it, and lets domain owners self-verify without waiting on manual moderation. |

#### 4.2 Publishing Gate & Escape Hatch
- **Private / Draft runs:** Creator can skip the screen and run immediately as `unreviewed` (only visible to themselves).
- **Public publishing:** Studio opens the **Creator Verification Screen** by default when any endpoint is `unreviewed`.
  - Completing the form + passing smoke test upgrades the endpoint to **`creator_attested`** (or **`verified`** if domain proof succeeds).
  - Creators who are referencing a third-party public endpoint they do not own can choose **"Publish as Unreviewed (third-party endpoint)"** after acknowledging that buyers will see an `Unreviewed` disclosure banner and `strict_zdr` rooms will block it.

#### 4.3 UI / Motion Contract (`docs/design.md` & `docs/ios_animation.md`)
- **Surface:** Liquid Glass sheet (`--liquid-glass-sheen`, `--liquid-glass-bg-strong`, `--liquid-glass-blur`, `--liquid-glass-shadow`, `border: 0`, `border-radius: 18px`) with `@supports not (backdrop-filter)` and `prefers-reduced-transparency: reduce` opaque fallbacks.
- **Controls:** Canonical no-stroke shadow Pill buttons (`docs/design.md` §2.1) and tonal inset-focus fields (`docs/design.md` §4.1).
- **Motion:** Sheet enters via `--dg-apple` (`transform` + `opacity` only, never animating `blur`); endpoint switcher uses `useSlideHighlight`; `prefers-reduced-motion: reduce` disables all animations.
- **Usage Registry:** When implemented, register the new `EndpointVerificationModal.tsx` (and its CSS) in `docs/design.md` §§2.2, 4.2, and 5.1.

---

## 5. Runtime Routing & Security Enforcement

### 5.1 Dispatch Gate (`backend/app/tool_routing/` & `backend/app/providers/registry.py`)
Before every runtime call to a custom tool or model endpoint:

1. **Trust & Quarantine Check:** If `trust_tier == 'quarantined'`, fail fast with structured error `ENDPOINT_QUARANTINED` (never silently fall back to an untrusted host).
2. **Room Policy Check (`strict_zdr`):** If the room has `strict_zdr = true` and the endpoint is `unreviewed` or `retention_policy != 'zero_data_retention'`, refuse with `ENDPOINT_ZDR_BLOCKED` and surface the exact endpoint name to the user.
3. **Manifest Pin Verification (Tools):** On periodic TTL (e.g., every 15 min or first call after cold start), verify the remote server's `tools/list` SHA-256 against `manifest_hash`. If the schema or description changed without creator re-attestation:
   - Transition `trust_tier` → `quarantined` (`quarantine_reason = 'manifest_hash_drift'`).
   - Notify the creator via `notifications` so they can inspect the diff and re-attest.
4. **OpenRouter-Style Model Routing & Attribution:**
   - Custom model endpoints receive `X-Kell-Run-Id` (opaque, no PII) and respect the creator's declared `timeout_sec` and `per_run_cap_paise`.
   - Model responses record `provider_endpoint_id`, `trust_tier`, `latency_ms`, and token usage in `model_attempts`.
   - When a `verified` or `creator_attested` custom tool/model is invoked in a paid Way run, its `unit_price_paise` / per-MTok fee is credited to the endpoint owner in `creator_earnings` (`actor_role = 'tool_creator' | 'model_host'`) per [`CreatorEarnings_slice14spec.md`](./CreatorEarnings_slice14spec.md).

---

## 6. Database Schema Changes (Additive Migration)

### 6.1 Columns Added to `tool_registrations` and `user_models`
```sql
ALTER TABLE tool_registrations
  ADD COLUMN IF NOT EXISTS trust_tier TEXT NOT NULL DEFAULT 'unreviewed'
    CHECK (trust_tier IN ('unreviewed', 'creator_attested', 'verified', 'quarantined')),
  ADD COLUMN IF NOT EXISTS manifest_hash TEXT,
  ADD COLUMN IF NOT EXISTS allowed_tools JSONB NOT NULL DEFAULT '[]'::jsonb,
  ADD COLUMN IF NOT EXISTS retention_policy TEXT NOT NULL DEFAULT 'unknown'
    CHECK (retention_policy IN ('zero_data_retention', 'ephemeral_30d', 'retains_for_training', 'unknown')),
  ADD COLUMN IF NOT EXISTS processing_region TEXT,
  ADD COLUMN IF NOT EXISTS privacy_url TEXT,
  ADD COLUMN IF NOT EXISTS maintainer_contact TEXT,
  ADD COLUMN IF NOT EXISTS domain_verified_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS last_smoke_test_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS last_smoke_test_ok BOOLEAN,
  ADD COLUMN IF NOT EXISTS quarantine_reason TEXT;

-- Mirror trust/ZDR/verification columns on user_models (custom OpenAI-compatible endpoints)
ALTER TABLE user_models
  ADD COLUMN IF NOT EXISTS base_url TEXT,
  ADD COLUMN IF NOT EXISTS trust_tier TEXT NOT NULL DEFAULT 'unreviewed'
    CHECK (trust_tier IN ('unreviewed', 'creator_attested', 'verified', 'quarantined')),
  ADD COLUMN IF NOT EXISTS retention_policy TEXT NOT NULL DEFAULT 'unknown'
    CHECK (retention_policy IN ('zero_data_retention', 'ephemeral_30d', 'retains_for_training', 'unknown')),
  ADD COLUMN IF NOT EXISTS processing_region TEXT,
  ADD COLUMN IF NOT EXISTS privacy_url TEXT,
  ADD COLUMN IF NOT EXISTS maintainer_contact TEXT,
  ADD COLUMN IF NOT EXISTS domain_verified_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS last_smoke_test_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS last_smoke_test_ok BOOLEAN,
  ADD COLUMN IF NOT EXISTS quarantine_reason TEXT;
```

### 6.2 Immutable Verification Audit Log (`endpoint_verifications`)
```sql
CREATE TABLE IF NOT EXISTS endpoint_verifications (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  endpoint_kind TEXT NOT NULL CHECK (endpoint_kind IN ('tool', 'model')),
  endpoint_id UUID NOT NULL,
  actor_id TEXT NOT NULL,
  from_tier TEXT NOT NULL,
  to_tier TEXT NOT NULL,
  manifest_hash TEXT,
  attestation_json JSONB NOT NULL DEFAULT '{}'::jsonb,
  smoke_test_json JSONB,
  domain_proof_method TEXT, -- 'well_known' | 'dns_txt' | 'moderator' | NULL
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_endpoint_verifications_lookup
  ON endpoint_verifications (endpoint_kind, endpoint_id, created_at DESC);
```

---

## 7. API Surface

| Method & Path | Auth | Purpose |
| :--- | :--- | :--- |
| `GET /v1/submissions/{submission_id}/endpoints` | Creator | Lists all external tool & model endpoints detected in `procedure.md` with their `trust_tier`, discovered manifest, scan warnings, and verification status. |
| `POST /v1/endpoints/{kind}/{id}/attest` | Creator (owner) | Submits the **Creator Verification Screen** form (identity, ZDR/retention, auth/pricing, `allowed_tools`, manifest pin). Upgrades `unreviewed` → `creator_attested` (or keeps `unreviewed` if required disclosures are incomplete) and appends an `endpoint_verifications` row. |
| `POST /v1/endpoints/{kind}/{id}/smoke-test` | Creator (owner) | Runs a bounded (5 s) live smoke test against the tool or model via `url_guard`, returning `{ok, status_code, latency_ms, schema_valid, preview}` and updating `last_smoke_test_*`. |
| `POST /v1/endpoints/{kind}/{id}/domain-challenge` | Creator (owner) | Issues a signed `kell-verify=<nonce>` challenge token for `/.well-known/kell-verify.txt` or DNS `TXT`. |
| `POST /v1/endpoints/{kind}/{id}/verify-domain` | Creator (owner) | Fetches `https://<host>/.well-known/kell-verify.txt` (via `url_guard`) or resolves DNS `TXT`; on match, sets `domain_verified_at` and upgrades `creator_attested` → `verified`. |

---

## 8. Implementation Plan & Acceptance Criteria

### Phase A — Migration & Backend Auto-Probe (`review.py`)
- Apply additive migration for `tool_registrations`, `user_models`, and `endpoint_verifications`.
- Update `backend/app/submissions/review.py` so raw `https://` tool/model URLs in `procedure.md` trigger `url_guard` + live probe + tool-poisoning scan + draft `unreviewed` registration instead of hard-failing with `kell knows no tool named ...`.

### Phase B — Verification & Domain-Proof Endpoints (`tools.py`, `account_models.py`)
- Implement `/attest`, `/smoke-test`, `/domain-challenge`, `/verify-domain`, and `GET /v1/submissions/{id}/endpoints`.
- Enforce `trust_tier`, `strict_zdr`, and `manifest_hash` drift quarantine in runtime dispatch.

### Phase C — Creator Verification Screen (`routing_kell_frontend/components/studio/`)
- Build `EndpointVerificationModal.tsx` (Liquid Glass sheet, 5-section form, `useSlideHighlight` endpoint rail, live smoke test, one-click domain verify).
- Wire into `CreatorStudio.tsx` & `SubmitWay.tsx` publish flow and render trust badges (`Unreviewed` / `Creator-Attested` / `Verified`) on `WayPage.tsx` and `WayRunPanel.tsx`.
- Register all new UI surfaces in `docs/design.md`.

### Acceptance Tests
1. **Zero-friction intake:** Submitting `procedure.md` with `[tool][https://valid-mcp.example/mcp]` auto-probes, pins `manifest_hash`, creates an `unreviewed` draft, and returns it in `unverified_endpoints`.
2. **SSRF & poisoning defense:** Private IP (`https://169.254.169.254/mcp`) and poisoned tool descriptions are rejected at intake with clear step-level reasons.
3. **Creator Verification Screen:** Submitting `/attest` + passing `/smoke-test` upgrades the endpoint to `creator_attested` and records an immutable `endpoint_verifications` row; passing `/verify-domain` upgrades to `verified`.
4. **Runtime safety:** A `strict_zdr` room blocks `unreviewed` or non-ZDR endpoints with `ENDPOINT_ZDR_BLOCKED`; a mutated remote `tools/list` triggers `quarantined` (`manifest_hash_drift`) and blocks dispatch.
