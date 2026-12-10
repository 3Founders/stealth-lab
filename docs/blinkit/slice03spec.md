# Slice S03 - Multi-model gateway: DeepInfra default, three credential tiers, `auto` vs `pinned`

**Last edited:** 2026-12-10
**Status:** ✅ **Shipped & proven live (`ddb5b970`, `3b351472`, `685d1b78` `252_custom_model_listing_visibility.sql`, `12b045c9`, `14752c8c`, `89ea4556`, `f5767590` shared `_failure_response` + `params.model` fix + live creator/BYO probe).**

> Source: `docs/agents.md` §3 (Wave B). Deepened with Exa + Parallel research on gateway routing,
> BYOK key storage, per-key budgets, and recording why a fallback happened.

## 1. Goal

A buyer runs a Way on a model they did not choose and did not pay for directly, and a creator can
publish a Way that names the model it needs. Three credential tiers, one gateway, one record of what
actually ran.

1. **Platform tier.** kell's own key (DeepInfra by default). A normal buyer needs zero keys. Capped
   and public-data-only, which is what `app/providers/presets.py` already declares.
2. **Creator tier.** A Way may carry the creator's credential, usable **only for runs of that Way**,
   with a per-run cap, and never for chat or another Way.
3. **BYO tier.** A person's own key for their own runs, encrypted at rest, bound to one provider and
   one host, never passed to a sandbox.
4. **`auto` vs `pinned` is recorded, not implied.** Every attempt writes a row saying what was
   asked for, what ran, and why. A Way priced on model A must not silently run on model B.

## 2. Non-Goals

- Do **not** rebuild the gateway. `app/providers/chat.py` already does policy, the max-cost cap, the
  endpoint safety check, key rotation, failover, the ledger, and the data-class check. This slice
  adds credential ownership and the record; it does not add a second router.
- Do **not** change `way_pricing` or a Way's price.
- Do **not** weaken the existing `zdr` / `no_training` / `region` / `dpa_signed` declarations or the
  OpenRouter `request_extras.provider.zdr` rule in `registry.py:170`.
- Do **not** remove the browser vault (`lib/byok/vault.ts`, "mode 1: the key never reaches kell
  servers"). It stays for chat; see §3.5 for why a second mode is needed and what it costs.

## 3. Locked Boundary Contracts

### 3.1 Migration `backend/db/251_user_provider_keys.sql` (idempotent)

```sql
CREATE TABLE IF NOT EXISTS user_provider_keys (
    id            uuid PRIMARY KEY,
    owner_id      text NOT NULL,                 -- user:<subject>
    provider      text NOT NULL,                 -- deepinfra | openai | anthropic | ...
    base_url      text NOT NULL,                 -- the host this key may be sent to, and no other
    label         text NOT NULL DEFAULT '',
    scope         text NOT NULL DEFAULT 'runs'
                  CHECK (scope IN ('chat', 'runs', 'way')),
    way_row_id    uuid REFERENCES procedures (id) ON DELETE CASCADE,  -- set iff scope = 'way'
    per_run_cap_paise bigint CHECK (per_run_cap_paise IS NULL OR per_run_cap_paise >= 0),
    ciphertext    bytea NOT NULL,                -- secret_box; plaintext never stored
    key_hint      text NOT NULL DEFAULT '',      -- last 4 chars, for recognition only
    created_at    timestamptz NOT NULL DEFAULT now(),
    revoked_at    timestamptz,
    UNIQUE (owner_id, provider, label),
    CHECK (scope <> 'way' OR way_row_id IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS custom_model_listings (
    id              uuid PRIMARY KEY,
    owner_id        text NOT NULL,
    provider_key    uuid REFERENCES user_provider_keys (id) ON DELETE CASCADE,
    model           text NOT NULL,
    display_name    text NOT NULL DEFAULT '',
    visibility      text NOT NULL DEFAULT 'private' CHECK (visibility IN ('private', 'public')),
    allowed_data_classes text[] NOT NULL DEFAULT ARRAY['public'], -- IFC gate: ZDR/no_training required before 'internal'/'private'
    context_tokens  integer,
    input_per_mtok  numeric(12, 6),
    output_per_mtok numeric(12, 6),
    created_at      timestamptz NOT NULL DEFAULT now(),
    revoked_at      timestamptz,
    UNIQUE (owner_id, model)
);

-- The record the slice exists for. `provider_call_ledger` cannot hold it: its organization_id is
-- NOT NULL and references organizations, and a person's own run has no organisation.
CREATE TABLE IF NOT EXISTS model_attempts (
    id          bigserial PRIMARY KEY,
    run_id      uuid,
    step_coord  text,
    requested   text NOT NULL,                   -- a model id, or 'auto'
    mode        text NOT NULL CHECK (mode IN ('auto', 'pinned')),
    tier        text NOT NULL CHECK (tier IN ('platform', 'creator', 'byo')),
    connection  text NOT NULL,                   -- registry connection_id actually used
    provider    text NOT NULL,
    model       text NOT NULL,
    outcome     text NOT NULL CHECK (outcome IN ('ok', 'failed', 'refused')),
    reason      text NOT NULL DEFAULT '',        -- why THIS attempt happened
    latency_ms  integer,
    cost_usd    numeric(12, 6),
    at          timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_model_attempts_run ON model_attempts (run_id, at);
```

`base_url` on the key is the same idea as `tool_credentials.destination_host` (S04): a secret is
bound to its destination, so a key cannot be replayed against a host its owner never named.

### 3.2 The three tiers are registry `owner` values, not a new concept

`registry.py:137-142` already validates `owner` as `platform | org:<id> | user:<subject>` and
`credential_owner` as `customer | platform`. This slice stops making a person edit a registry file:

| Tier | Registry connection | Who may use it |
|---|---|---|
| platform | `owner = platform`, `credential_owner = platform` | anyone, within the pilot cap and data class |
| creator | `owner = user:<creator>`, `credential_owner = customer`, `scope = 'way'` | runs of that `way_row_id` only |
| byo | `owner = user:<subject>`, `credential_owner = customer`, `scope = 'runs'` | that subject's own runs only |

A creator-tier credential is looked up by `(way_row_id, tier)` at run start, never by the caller. A
buyer therefore cannot cause a creator's key to be used for a different Way, and the creator can see
every rupee spent on it (`model_attempts` filtered by `tier='creator'` and their `way_row_id`).

### 3.3 `auto` and `pinned`

```json
{"mode": "auto",   "order": ["deepinfra", "openai"], "sort": "cost"}
{"mode": "pinned", "model": "deepseek-v4.1-flash"}
```

- `auto` tries `order` in sequence and records each attempt with its reason
  (`"primary 503"`, `"primary timeout 12s"`, `"cost sort"`).
- `pinned` never substitutes. If the model is unavailable the step fails with `MODEL_UNAVAILABLE` and
  the attempt is recorded. A Way that names a model has a price built on that model.
- A budget cap is **not** a downgrade. At the cap the call is refused with `BUDGET_EXCEEDED`; it is
  not rerouted to a cheaper model, because the sample that produced the price would no longer match
  the run.

`chat.py` already fails over between `fallback_models`. The change is that `chat()` takes the mode
and tier and writes one `model_attempts` row per attempt, instead of only the final outcome.

### 3.4 Key handling

**The model path (added 2026-12-10, live).** A run's `[model]` step names the gateway as its URL —
`https://mcp.kell.org.in/v1/chat/completions` — and the kernel attaches its service token to exactly
that URL (`HTN_MODEL_ENDPOINT` + `HTN_MODEL_AUTH_HEADER=x-stealth-service-token`). The gateway reads
`X-HTN-Run-Id`, resolves the tier (creator for that Way, else the buyer's own key, else platform) and
writes one `model_attempts` row per attempt against the run and step. A step that names a provider
directly still runs, simply without a kell credential — so a document written to the old convention
(`[model][https://api.deepinfra.com/...]`) is now unauthenticated rather than platform-paid. No live
Way used that convention when the flip landed; new documents must name the gateway.

- Encrypted with `secret_box` - the same path as `app/services/org_keys.py::put_provider_key`. Do not
  fork it; reuse the module and add a `scope`/`way_row_id` parameter.
- The plaintext exists only inside the request that uses it (`chat.py`'s `open_(secret)` closure).
- A key for provider X presented for provider Y is a refusal, not a fallback.
- No key ever enters a sandbox. The run token (`app/execution/run_token.py`) remains the only
  credential a sandbox holds.

### 3.5 Why a server-side key exists at all, and what it costs

`lib/byok/vault.ts` is explicit: mode 1 keeps the key in the browser, encrypted under a
non-extractable device key, and it never reaches kell. That is the right default for chat.

A kernel run cannot use it. The Rust worker makes the model call, on a machine the browser is not
on. So mode 2 is a server-side key, and its honest cost is: **kell can decrypt it while a run is
using it.** The spec says so, the `/account/models` page says so in one sentence, and the mitigation
is the `base_url` binding plus `secret_box` at rest plus no sandbox exposure. A person who does not
want that keeps mode 1 and does not use a Way that needs their key.

### 3.6 `/account/models`

One page, three sections:

1. **Platform models** - `KELL_MODEL_IDS` from `lib/kell-models.ts`, read-only, with the pilot cap
   and the public-data-only rule stated once.
2. **Your keys** - add/list/revoke, with `scope` and `base_url` shown per key, and a per-key spend
   readout from `model_attempts`.
3. **Your models** - a custom listing (including Hugging Face Inference / small-model / Hinoki presets):
   model id, `visibility` (`private` vs `public` for zero-key buyer runs), `allowed_data_classes` / ZDR
   declaration, context, input/output price per Mtok. A listing without a price is allowed but marked
   `unpriced`, and a Way priced from an unpriced listing is refused at publish.

**Design & Motion:** Reuse `app/globals.css` tokens (`--paper`, `--ink`, `--surface`, `--rule`, `--yellow`, dark-mode parity), `--dg-micro` press/hover feedback on key/listing actions, `dg-rise`/`--dg-smooth` on section cards and new rows, and `useSlideHighlight` / `--dg-apple` on provider/tier pickers per [`docs/ios_animation.md`](../ios_animation.md) (respecting `prefers-reduced-motion`).

### 3.7 Step Isolation Default, Prefix Caching & Optional Sequential `context_group`

- **Default: 1 isolated prompt per step.** Each step starts fresh reading only `workspace.html` inputs (`$.field`) plus any static shared prefix. That eliminates cross-step context rot, keeps surgical `data-pinned` re-runs (`S02`) sound, and lets adjacent steps freely mix models (`auto` vs `pinned` specialist vs `.wasm`).
- **Concurrent steps (`InvokeParallelBatch`) stay isolated:** Parallel branches never share a mutable chat history; shared source docs sit at the leading prefix of every call so providers hit KV prefix caching cleanly.
- **Opt-in sequential `context_group`:** Adjacent sequential model steps targeting the *same* model may set `context_group: <name>` to pass a grouped message thread across those tight turns, provided every step still writes its declared `outputs` back onto `workspace.html` and re-running any step replays cleanly from that step.

### 3.8 Rollout, Failure Matrix, Observability & UI Wirestates

- **Expand-Contract Rollout & Rollback:** Apply `251_user_provider_keys.sql` first $\rightarrow$ deploy FastAPI (`account_models.py`, `chat.py`, `registry.py`) $\rightarrow$ deploy `htn-runtime-native` + frontend `/account/models`. Rollback stops reading `user_provider_keys` / sets feature flag off; existing platform keys (`DeepInfra`) stay untouched.
- **HTTP Contracts & Errors:** `POST /v1/account/models/keys` returns `{ id, provider, base_url, scope, way_row_id, key_hint, per_run_cap_paise }` (never echoes ciphertext); `400` invalid host/SSRF, `403` wrong owner, `409` wrong `base_url` mismatch, `422` non-ZDR endpoint on `PRIVATE` data, `402/403 BUDGET_EXCEEDED` at cap, `503 MODEL_UNAVAILABLE` on pinned outage.
- **Failure Modes & Timeouts:** Primary provider `5xx`/timeout (>12s/30s) on `auto` fails fast over to backup (recorded in `model_attempts`), **never** retries `4xx`, and **never** substitutes on `pinned`. Unreachable secret vault fails closed (never falls back to platform key for private runs).
- **Observability & Retention:** Emit `model_attempts` + OTel attributes (`requested`, `mode`, `tier`, `outcome`, `reason`, `cached_tokens`, `cost_usd`). Alert if `pinned` error rate > 5% or `non_zdr` refusals spike; archive raw `model_attempts` rows past 90 days into rollup views (`S08`).
- **UI Wirestates (`/account/models`):** Explicit `loading` skeleton, `signed-out` prompt, `empty` ("No custom keys yet; platform DeepInfra runs work with zero keys"), inline `400`/`422` host/ZDR validation errors, and `revoked` strike-through status without deleting spend history.

## 4. Allowed Files

- `backend/db/251_user_provider_keys.sql` *(new)*
- `backend/app/services/user_models.py` *(new)*
- `backend/app/api/account_models.py` *(new)*
- `backend/app/services/org_keys.py` (`scope`/`way_row_id` parameters only)
- `backend/app/providers/chat.py` (mode/tier parameters, `model_attempts` writes)
- `backend/app/providers/registry.py` (load `user:` connections from the table)
- `backend/app/api/chat_completions.py` (pass mode/tier; no shape change)
- `backend/app/main.py` (router registration only)
- `htn-kernel/crates/htn-runtime-native/src/native_hal.rs` (the model call path only)
- `backend/tests/test_user_models*.py` *(new)*, `backend/tests/test_model_attempts*.py` *(new)*
- `routing_kell_frontend/app/account/models/page.tsx` *(new)*,
  `routing_kell_frontend/lib/models-api.ts` *(new)*

## 5. Exit Tests and Commands

1. **Fallback recorded.** Primary returns 503, fallback succeeds -> one `failed` and one `ok` row,
   `reason = "primary 503"` on the second, `mode='auto'`.
2. **Pinned never substitutes.** A pinned model that is down -> `MODEL_UNAVAILABLE`, exactly one
   attempt row, `outcome='refused'`, no fallback row.
3. **Budget refuses.** A key at its cap -> `BUDGET_EXCEEDED`, no attempt against a cheaper model.
4. **BYO isolation.** Person A's key is never used for person B's run; a key for the wrong provider
   is refused; a key whose `base_url` differs from the connection's is refused.
5. **Creator scope.** A creator key with `scope='way'` is used for that Way's run and refused for a
   different Way and for `/v1/chat/completions`.
6. **Sandbox has no key.** After a run, grep the sandbox environment and files: only the run token.
7. **Cost attribution.** A run's `llm_spend` equals the sum of `model_attempts.cost_usd` for it.
8. **Unpriced listing.** Publishing a Way priced from an `unpriced` custom listing -> 400.
9. **ZDR preserved.** A connection declaring `zdr=true` on OpenRouter without
   `request_extras.provider.zdr` still raises at load (`registry.py:170`).
10. **Platform tier needs no key.** A signed-in person with no keys runs a platform-model Way end to
    end.

```powershell
cd backend; python -m pytest tests\test_user_models*.py tests\test_model_attempts*.py tests\test_providers*.py -q
cd ..\htn-kernel; cargo test -p htn-runtime-native; cargo clippy -- -D warnings
cd ..\routing_kell_frontend; npx vitest run; npx tsc --noEmit; npm run build
```

## 6. Evidence the evaluator must see

- `SELECT requested, mode, tier, provider, model, outcome, reason FROM model_attempts WHERE run_id = ...;`
  for tests 1 and 2 - two rows in one case, one row in the other.
- The refusal bodies for tests 2 and 3.
- `SELECT scope, base_url, key_hint FROM user_provider_keys WHERE owner_id = ...;` with no ciphertext
  printed.
- The sandbox grep output for test 6.

## 7. What this slice must not make worse

- **Pricing.** A Way's measured cost must still be the cost of the model it was priced on. If `auto`
  changes the model between runs, `way_tiers` must be able to see which model each sample used;
  `model_attempts` is that record.
- **Latency.** A fallback chain must not retry a 4xx. Fail fast on 4xx, retry only on 5xx and
  timeouts.
- **The run token.** It is the only credential a sandbox holds; do not widen it.
- **Mode 1 BYOK.** The browser vault's honest limits (XSS on this origin, per-profile, not
  cross-device) stay true. Adding mode 2 must not make the docs imply mode 1 is safe against
  everything.
- **`provider_call_ledger`.** Org-governed calls still go there. `model_attempts` is for personal
  runs; neither replaces the other, and a governed call must not lose its ledger row.

## 8. Research notes

- Vercel AI Gateway: an ordered `models` array with provider options, `only` as a hard allowlist,
  sort by cost / time-to-first-token / throughput, and dynamic provider choice by recent uptime and
  latency.
- Cloudflare AI Gateway Auto Router: build a pool of eligible models, exclude incompatible ones, pick
  per request.
- LiteLLM: `model_max_budget` per key; `budget_fallbacks` reroutes on exhaustion - the behaviour kell
  deliberately refuses, because a Way's price is derived from measured cost.
- *Per-key spending limits: what LiteLLM, OpenRouter and Portkey enforce*: the four leaks a cap does
  not close.
- DeepInfra's OpenAI-compatible surface (`https://api.deepinfra.com/v1/openai`) is already the
  default preset in `app/providers/presets.py:23`, with the note that zero data retention is a
  per-request setting (`request_extras.provider.zdr`), not an account property.
