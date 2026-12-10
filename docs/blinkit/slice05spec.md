# Slice S05 - One price, one room, one settlement, one published document, one canonical Goal

**Last edited:** 2026-12-10
**Status:** ✅ **Shipped & verified (`c87848f2` `db/255`+`256`, `7de949e2`, `c53592e3`, `e54a625e`, `cee8d983`, `e143c5d0`, `0b5e5316`).** *(Follow-on search/settlement/UI hardenings from `revision.md` are tracked in active slices `S06`–`S09`.)*

> Source: `docs/agents.md` §3 (Wave C). Deepened with Exa + Parallel research on payment webhook
> idempotency, the transactional outbox, saga compensation, catalogue versioning, and controlled
> vocabulary search.

## 1. Goal

A buyer pays one number, gets exactly one run, and is refunded automatically if that run cannot
produce. The Way that ran is stored as the document that produced it, so the run is reproducible
after the fact.

1. **One price.** The number the buyer sees is the number `tier_price` returns; nothing downstream
   re-prices, adds a fee at checkout, or asks the buyer to type an amount.
2. **One room per purchase.** The purchase id is the idempotency key for room creation. A retried
   `POST` returns the same room; a duplicate webhook returns the same purchase.
3. **One settlement per room.** `room_settlements` is keyed by `room_id` as the authoritative product ledger, and `registry_settlements` mirrors it idempotently by `room_id`.
4. **One published document.** `procedures.body_md` holds the exact `.procedure.md` that was
   approved and priced, with a content hash, so a later edit is a new version and never a silent
   change under a buyer.
5. **One canonical Goal.** Publishing resolves the Way to a `goals` row (`procedures.achieves_goal_id`,
   which already exists from db/83) instead of leaving `procedures.goal` as free text, and
   `/v1/search` can return Goals as a result type.

## 2. Non-Goals

- Do **not** change the price formula, the floor, the loading, or the tier count. Those live in
  `way_pricing.py` and are frozen by D6 (`approved -> sample -> measured -> price`).
- Do **not** add subscriptions, credits, or a second currency. `wallet.py` and `packs.py` are
  untouched.
- Do **not** build the creator payout UI. `creator_earnings.py` already accrues and pays; this slice
  only makes settlement exactly-once so accrual has one row to accrue from.
- Do **not** build a brand-new ontology schema. `goals` (db/83), `goal_hierarchy`, and `goals.body_md` already exist; use them progressively instead of requiring heavy schema upfront.
- Do **not** touch the tool registry (S04) or the human queue (S06).

## 3. Locked Boundary Contracts

### 3.1 Migrations `backend/db/255_purchase_room_and_published_document.sql` + `256_drop_upstream_inside_check.sql` (applied on prod)

```sql
-- The document is part of the product. A buyer runs the bytes that were priced.
-- `procedures.body_md` and `goals.body_md` already exist (db/238). We hash BOTH (`content_sha256`),
-- keep `author_source` JSONB (Simple Markdown / Guided Studio card tree so creators can re-edit
-- old procedures cleanly without losing high-level structure), and index `goal:<id>` step edges.
ALTER TABLE procedures ADD COLUMN IF NOT EXISTS content_sha256 text;
ALTER TABLE procedures ADD COLUMN IF NOT EXISTS author_source  jsonb;
ALTER TABLE goals      ADD COLUMN IF NOT EXISTS content_sha256 text;
ALTER TABLE trial_documents ADD COLUMN IF NOT EXISTS author_source jsonb;

-- Indexed child goal dependencies extracted on publish (makes "notify parent Ways when a sub-Goal
-- upgrades" an O(1) lookup instead of scanning every procedure's body_md markdown).
CREATE TABLE IF NOT EXISTS procedure_goal_deps (
    procedure_row_id uuid NOT NULL REFERENCES procedures (id) ON DELETE CASCADE,
    goal_id          uuid NOT NULL REFERENCES goals (id) ON DELETE CASCADE,
    step_coord       text NOT NULL,
    PRIMARY KEY (procedure_row_id, goal_id, step_coord)
);
CREATE INDEX IF NOT EXISTS idx_proc_goal_deps_goal ON procedure_goal_deps (goal_id);

-- One purchase, one room. This index is the idempotency key, enforced by the database.
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS purchase_id uuid;
CREATE UNIQUE INDEX IF NOT EXISTS uq_way_run_purchase
    ON way_runs (purchase_id) WHERE purchase_id IS NOT NULL;

ALTER TABLE procedure_purchases ADD COLUMN IF NOT EXISTS room_id uuid;
CREATE UNIQUE INDEX IF NOT EXISTS uq_purchase_room
    ON procedure_purchases (room_id) WHERE room_id IS NOT NULL;

-- Settlement, keyed by the room it settles. A retry updates nothing and inserts nothing.
-- `creator_paise + verifier_paise + upstream_paise` MUST remain bounded inside the 25% net-receipts
-- supply pool (`way_pricing.Terms.creator = 0.25`) so external or self-verification never dilutes platform margin.
CREATE TABLE IF NOT EXISTS room_settlements (
    room_id         uuid PRIMARY KEY,
    purchase_id     uuid NOT NULL,
    gross_paise     bigint NOT NULL CHECK (gross_paise >= 0),
    fee_paise       bigint NOT NULL CHECK (fee_paise >= 0),
    creator_paise   bigint NOT NULL CHECK (creator_paise >= 0),
    verifier_paise  bigint NOT NULL DEFAULT 0 CHECK (verifier_paise >= 0),
    upstream_paise  bigint NOT NULL DEFAULT 0 CHECK (upstream_paise >= 0),
    model_paise     bigint NOT NULL DEFAULT 0 CHECK (model_paise >= 0),
    tool_paise      bigint NOT NULL DEFAULT 0 CHECK (tool_paise >= 0),
    reviewer_paise  bigint NOT NULL DEFAULT 0 CHECK (reviewer_paise >= 0),
    platform_paise  bigint NOT NULL CHECK (platform_paise >= 0),
    settled_at      timestamptz NOT NULL DEFAULT now(),
    CHECK (fee_paise + creator_paise + verifier_paise + upstream_paise + model_paise + tool_paise + reviewer_paise + platform_paise = gross_paise)
);

-- Verification Market slots on unverified Ways: self-verification is harmless because the combined
-- supply share stays <= 25% of net receipts and vests strictly on future verified buyer runs.
ALTER TABLE procedures ADD COLUMN IF NOT EXISTS verification_tier text NOT NULL DEFAULT 'verified'
    CHECK (verification_tier IN ('unverified', 'verified'));
CREATE TABLE IF NOT EXISTS way_verifications (
    id                 uuid PRIMARY KEY,
    procedure_row_id   uuid NOT NULL REFERENCES procedures (id) ON DELETE CASCADE,
    verifier_user_id   text NOT NULL,
    run_id             uuid NOT NULL,
    measured_cost_paise bigint NOT NULL CHECK (measured_cost_paise >= 0),
    payout_cap_paise   bigint NOT NULL CHECK (payout_cap_paise >= 0), -- e.g. 10x verification spend
    earned_paise       bigint NOT NULL DEFAULT 0,
    created_at         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (procedure_row_id, verifier_user_id)
);

-- Goal search: `goals.aliases` is already a TEXT[] (db/83). A GIN index makes alias lookup a
-- lookup rather than a scan; db/131 dropped `goals.normalized_name` and already keys exact
-- dedup on `normalize_goal_name(canonical_name)` (`idx_goals_global_name_key` / `_local_name_key`).
CREATE INDEX IF NOT EXISTS idx_goals_aliases ON goals USING gin (aliases);
```

`way_pricing.waterfall()` already returns the split; `room_settlements` is where it lands. The
`CHECK` is the invariant a retry or a rounding bug would otherwise violate silently.

### 3.2 Room creation is keyed by purchase

```
POST /v1/ways/{id}/run   body: { purchase_id }
   INSERT INTO way_runs (..., purchase_id) VALUES (...)
   ON CONFLICT (purchase_id) WHERE purchase_id IS NOT NULL DO NOTHING
   RETURNING id
   -- no row returned -> SELECT the existing room and return it with 200, not 201
```

Order matters, and the current order is wrong: `bind_purchase` runs **after** the room exists, so
two parallel requests each create a room and only one bind succeeds - the loser leaves an orphan
room holding a lease and, in headless mode, a budget. Creating the room with the purchase id and
letting the unique index decide removes the race instead of detecting it.

`bind_purchase` keeps its existing shape (`used_by_run_id = $2 OR NULL`), so a retry of the same
room is still allowed and a second *different* room is still refused.

### 3.3 Settlement is exactly-once, and the refund is the compensation

```
room reaches done      -> INSERT INTO room_settlements ... ON CONFLICT (room_id) DO NOTHING
                          then creator_earnings.accrue()
room reaches failed x2 -> procedure_billing.fail_run() -> request_refund() (already built)
```

`htn-server`'s `POST /api/registry/settlements` currently writes `registry_settlements` with
`(procedure_id, buyer_id, amount_inr)` and no key, so a retried call records twice. It gains
`room_id` and `INSERT ... ON CONFLICT (room_id) DO NOTHING`, and the product's
`room_settlements` becomes the row of record for money. Two ledgers is acceptable only if one is
derived and the other is authoritative; the kernel's stays derived.

The compensation is the refund, not a rollback: a run that produced an output and then failed
verification is a *failed* run with an owed refund (`refund_state='due'`), not a deleted one.

### 3.4 Publish

```
POST /v1/submissions/{id}/publish
   normalize optional Simple Markdown shorthand (`Needs:`, 1-line `# Goal`, `- check:`, `- group:`) -> canonical `.procedure.md` / `.goal.md`
   parse the document with the kernel parser (POST /api/registry/procedures or htn-core parse)
   -> 400 on a parse error, naming the line
   -> INSERT INTO procedures (..., body_md, content_sha256, version)
   -> the published row is immutable: an edit creates version + 1, content_sha256 differs
```

- `content_sha256` is `sha256(body_md)`. A published version is never edited in place; the same
  rule as `db/` migrations, for the same reason.
- Publishing is what moves a document out of `trial_documents` and into `procedures` (migration
  240's comment already says so: "publishing is what moves it into the catalogue"), and it is what
  fills `procedures.body_md` for a Way authored in the UI rather than imported.
- A buyer's run copies the document into `way_runs.procedure_text` (the column exists) so an
  edit after purchase cannot change the run under them.
- **Cost-drift guard on `version + 1`:** Before publishing a revised version, compare its sampled `model_attempts` + `tool_calls` cost against `v1`'s priced tier; if it exceeds the current margin, require `auto_price` / `way_tiers` re-measurement rather than silently bleeding margin or hitting `BUDGET_EXCEEDED` for buyers.
- **Fork-to-specialize:** A creator can publish a revised Way either as `version + 1` under the same `achieves_goal_id` or fork a broad Way (`"Series A Readiness"`) into a narrower canonical Goal (`"Series A Readiness for Biotech"`, linked by `SPECIALIZES`), retaining upstream `upstream_licences` provenance.

### 3.5 Publishing to a canonical Goal (1-Line Floor, Semantic Specialization Over Time)

A non-technical user must be able to create or target a Goal with **one plain-English line** (for example, `"Make me a presentation"`) — **no schemas, `.wasm` files, or `## Verify` boilerplate required upfront**. Formalization happens progressively as Ways, reviewers, and regressions accumulate:

```
resolve_or_create_goal(canonical_name, aliases, goal_md?, scope)
  -> exact normalized_name match          -> that goal
  -> unique alias match                   -> that goal
  -> semantic JEV check (matching.py)     -> same: reuse; narrower/broader: create + SPECIALIZES edge (`place_goal`)
  -> ambiguous / judge unavailable        -> new goal + candidate list surfaced to publisher
```

- **Progressive `.goal.md` contracts (`goals.body_md`):** A newly created Goal may start as 1 line (`# Make me a presentation`). Over time, creators, reviewers, or `problem_bank.mine_regression` attach optional `## Inputs`, `## Verify`, or held-out regression checks to `goals.body_md` without breaking existing Ways (`problem_bank.rs` still requires machine-checkable `## Verify` only when minting formal benchmark problems, never to block a user from creating a simple Goal).
- **Taxonomy growth automatically:** Calling existing `place_goal` (`matching.py`) links specific Goals (`"Make a Series A pitch deck from CSV metrics"`) under broader parent Goals (`"Make a presentation"`) via `SPECIALIZES` edges so search and authoring improve as the catalog grows.
- **Dedup discipline:** Reuse `app/services/goals.py::normalize_goal_name` and its SQL twin (db/83); honor `goals.merged_into` tombstones so merged duplicates resolve to the survivor; add an `app/services/goals.py` merge hook/candidate queue (`submissions/matching.py`, `procedures.py`).
- A Way whose `achieves_goal_id` is null is still runnable but is not returned by a Goal search.

### 3.6 `/v1/search` returns Goals

`VALID_OBJECT_TYPES` in `app/services/domain_search.py:136` is `("procedure", "task", "claim", "goal")` (mounted on both `app.main` and `mcp_server/rest_routes.py` in `b00af080`). Asking for `object_types=goal` returns:

```json
{"results": {"goal": [{"id": "...", "canonical_name": "...", "aliases": ["..."], "procedure_count": 3,
                       "score": 0.9}]}}
```

- Exact `normalize_goal_name(canonical_name)` match ranks first (`1.0`), then a unique alias (`0.9`), then trigram/FTS (`0.5`).
- **Follow-on hardenings moved to active slices:** Search Spine tuning (`pgvector 0.8` `hnsw.iterative_scan`, `projection_outbox`, FTS Goal ranking) lives with `S09`/backend maintenance; immutable double-entry reconciliation & ledger alerts live in [`slice08spec.md`](./slice08spec.md); hiding Desktop V2 CTAs lives in [`slice09spec.md`](./slice09spec.md).
- Alias expansion is **guarded**. SKOS-style expansion improves recall but causes intent drift when
  a term is polysemous, so expansion only happens when the alias is unique across `goals`; an
  ambiguous term returns the candidate goals instead of silently expanding.
- `retrieval.goal_resolution` (already populated by `retrieval_service`) is untouched; this adds a
  searchable *object type*, not a second resolution path.

### 3.7 Checkout, Tier Selection & Confirmation

- Pre-payment checkout (`openCheckout`, `buy`, tier selector) stays inside [`WayPage.tsx`](../../routing_kell_frontend/components/way/WayPage.tsx); no amount input, no coupon field, and no "pay what you want" (derived from `auto_price`).
- [`routing_kell_frontend/app/way/[id]/paid/page.tsx`](../../routing_kell_frontend/app/way/%5Bid%5D/paid/page.tsx) remains the post-payment confirmation & room launch surface (polling webhook settlement, creating/reusing one room, gating/hiding Desktop V2 download cards behind a flag, and surfacing `422 InputExceedsTier` upgrade CTAs cleanly alongside `WayRunPanel.tsx`).
- **Ledger & Reconciliation Hardening (`revision.md`):** Keep `room_settlements` + `creator_earnings` postings strictly append-only (`DEBIT`/`CREDIT` reversals on refunds), verify Razorpay webhook HMACs on raw bytes, and add a daily Razorpay settlement CSV reconciliation cron.

- **Legacy input read compatibility (`room_runs.inputs_needed`):** Earlier procedures whose `goal_submission_steps.inputs` omit `key` or use legacy type names (`string`, `str`, `upload`, `bool`, etc.) must be normalized leniently on read (alias/fallback to `text`/`file` + deterministic slug `key`) rather than silently skipped by `continue`; keep strict `normalize_declared_input` checks on new authoring writes.
- **UI & Design/Motion:** Follow `app/globals.css` (`--paper`, `--ink`, `--surface`, `--rule`, `--yellow` CTA, dark-mode parity) and [`docs/ios_animation.md`](../ios_animation.md) across `/way/[id]/paid` ([`app/way/[id]/paid/page.tsx`](../../routing_kell_frontend/app/way/[id]/paid/page.tsx)) and `/task` ([`app/task/page.tsx`](../../routing_kell_frontend/app/task/page.tsx)) Goal groups (`dg-rise` / `--dg-smooth` entrances, `useSlideHighlight` on tier/search selectors, `--dg-micro` press transitions, `transform`/`opacity`-only motion, honoring `prefers-reduced-motion`).

- **Creator Byline & Creator-Only Thumbnails (`831b6324`):** Every procedure card, `/task` tile, and [`WayPage.tsx`](../../routing_kell_frontend/components/way/WayPage.tsx) displays the creator's avatar (`PersonAvatar` / `/v1/contributors/by-username/{username}/avatar`) + name below the title. Carry forward `can_edit_thumbnail` (`248_way_thumbnail_suggestions.sql`) ownership checks onto `procedures.owner_id` so only creators change thumbnails.
- **Anonymized Run-Name Specialization Signal:** Aggregate redacted/anonymized topic clusters from private `rooms.display_name` edits (`S02`) offline into Creator Studio `Fork to Specialize` suggestions without exposing raw buyer run titles.

### 3.8 Hard Input Capping & Tier Enforcement (Preventing Runaway Costs)

`way_tiers.py` + `run_preflight.py` already compute measured tiers (`pages`, `rows`, `items`, `files`, `words`) and `size_limit`, **but** kernel runs (`trials.py` / `room_routes.py` / `htn-server`) do not measure or enforce them yet. A ₹50 run must never ingest a 500-page PDF or 100-file repo.

1. **Measure at Intake AND Re-check Before Start (`POST /v1/ways/{id}/run` & `POST /v1/trials/{id}/run`):**
   - Measure all uploaded files (`bb://` PDFs/CSVs/zips), text fields (`words`), list inputs (`items`), repo imports (`repo_files`, `repo_kb`), and media duration (`duration_s`) via `way_tiers.quote(...)` before parsing/embedding.
   - Strip noisy/redundant metadata where needed and check measured size against `procedure_purchases.size_limit` (and default hard max file/upload caps: e.g., `25 MB` / unit cap per tier).
   - **Fail closed on excess (`422 InputExceedsTier`):** Return `{ measured, size_limit, unit, upgrade_tier, message }`; never silently truncate or start an uncapped run.
2. **Enforce Downstream Runtime Ceilings (`htn-server` & `chat.py`):**
   - Every `[model]` step passes strict `max_tokens`; every room enforces max step attempts, `cap_rupees` (`spending_cap_rupees`), and sandbox timeout bounds so runaway outputs or agent retry loops trip the circuit breaker before exceeding the purchase margin.

### 3.9 Verification Market Pool & Self-Verification Economics

1. **Supply Pool Invariant (`creator + verifier + upstream <= 25% * net_receipts`):** `way_pricing.Terms.creator` (`0.25`) becomes the **total supply pool**:
   - External verifier verified an untested Way (`verification_tier: unverified -> verified`): `20%` Creator + `5%` Verifier (`kind = 'verifier'`) up to `payout_cap_paise` (e.g., `10x` test spend or 50 runs), after which it reverts to Creator.
   - Author self-verified: total remains `25%` (`0%` extra dilution, self-purchases blocked by `creator_earnings.accrue`) — **₹0 Sybil gain**.
   - Upstream repo royalties (`upstream_licences.royalty_bps`) deduct inside this bounded pool (`<= 2500` bps of `N` or % of Creator cut) — claiming `10000` bps can never overflow `CHECK` math.
   - Any buyer failure triggering `refund_state = 'due'` reverses unpaid `verifier` + `sale` accruals (`creator_earnings.reverse_refunded`).
2. **Wholesale Zero-Key Tool Settlement (`tool_paise -> kind = 'tool_usage'`):** Every `tool_calls` row against a `public` wholesale registration (`S04 §3.8.1`) settles cleanly into `room_settlements.tool_paise` and credits `creator_earnings` (`kind = 'tool_usage'`). Buyers pay **one** Razorpay price rather than managing a separate Monid-style API wallet.

### 3.10 GitHub Import & Execution Upgrade (Fixing Current Crude Flow)

Current `github_importer.py` + `github_import.py` has 4 concrete bugs fixed here:
1. **`room_blobs` ACL parity (`S01`):** Write `room_blobs` row whenever `ref_script_bb` or repo archive is stored (stops kernel `404` on imported blobs).
2. **Real bounded repo fetch + runnable steps (not 6 KB `README.md` stub):** Fetch shallow pinned tree/tarball (`<= 25 MB` / `MAX_REPO_FILES`), scan `.procedure.md` / `.goal.md` / `htn.yaml` / `pyproject.toml` / `package.json`, and synthesize deterministic sandbox steps (`agent37`/`daytona`, offline post-fetch) + **machine-checkable `## Verify`** (fixing `synthesize_goal_md`'s `htn://human`-only gate that `problem_bank::validate_goal` refuses).
3. **Canonical URL + Goal attachment + URN hygiene:** Return `/chat?room={room_id}` (not `/trial/{room_id}` — note [`GithubImportDialog.tsx`](../../routing_kell_frontend/components/trial/GithubImportDialog.tsx#L78) still navigates to `/trial/${room_id}` and needs updating to `room_url || /chat?room=...`); `mode="publish_way"` resolves/creates a canonical Goal (`achieves_goal_id`) via §3.5 instead of stopping at an unattached draft. Accept clean colon URNs (`human:`, `goal:`, `tool:`, `bb:`) alongside legacy `scheme://` formats.
4. **Tight client bounds:** Reject `HttpGithubClient` cross-origin redirects cleanly and cap downloaded repo artifacts before upload.

### 3.11 Rollout, Failure Matrix, Observability & UI Wirestates

- **Expand-Contract Rollout & Rollback:** `255` & `256` applied (`c87848f2`), backend purchase/tier/goal search landed (`7de949e2`), remaining: publish (`procedures.body_md` + `resolve_or_create_goal` + Simple Markdown + creative `ai_approved` soft-check), `github_importer` (`room_blobs`, shallow tarball, real `## Verify`), legacy `inputs_needed` read-compat, structured `422 InputExceedsTier` in `RoomRunError`/`room_routes.py`, kernel `CreateRoom.purchase_id`, and frontend (`/way/[id]/paid`, `/task`, `GithubImportDialog.tsx`).
- **Failure Modes & Timeouts:** Razorpay webhook retry/out-of-order handled by `(purchase_id)` + `x-razorpay-event-id` dedupe; duplicate `record_settlement` is a no-op; `InputExceedsTier` (`422`) fails before touching LLM/purchase; GitHub API `403/404/429` returns structured `{code, message}` without creating empty orphan rooms.
- **Observability & Retention:** Track `verified_gmv_inr`, `input_tier_422_count`, `refund_rate`, and `p95_cogs_pct` (`metrics.md`). Retain `room_settlements` + `creator_earnings` permanently (accounting audit ledger); clean failed unpurchased trial uploads after 30 days.
- **UI Wirestates (`/way/[id]/paid`, `/task`, `GithubImportDialog`):** Cover `loading`, `signed-out`, `422 InputExceedsTier` upgrade banner (showing measured vs limit + next tier button), `403 LICENSE_REQUIRED` (distinct from generic error, with link to the created trial room), `empty` Goal search suggestions, and idempotent payment confirmation.

## 4. Allowed Files

- `backend/db/255_purchase_room_and_published_document.sql` & `256_drop_upstream_inside_check.sql` *(applied)*
- `backend/app/services/procedure_billing.py`, `creator_earnings.py`, `room_runs.py`, `backend/app/mcp_server/room_routes.py`
- `backend/app/services/way_pricing.py` (supply pool helper only; keep 40% target margin & formula intact)
- `backend/app/services/way_tiers.py` & `backend/app/services/run_preflight.py` (tier `size_limit` enforcement on kernel start)
- `backend/app/services/goals.py` & `backend/app/submissions/matching.py` (resolve-or-create + JEV specialization edges)
- `backend/app/services/github_importer.py` & `backend/app/api/github_import.py` (bounded repo import, `room_blobs`, real verify gate, `/chat?room=` URL)
- `backend/app/services/domain_search.py` (the `goal` object type)
- `backend/app/api/procedures.py`, `backend/app/services/publication.py`, `backend/app/api/search.py`, `backend/app/api/trials.py`
- `backend/app/mcp_server/billing_routes.py`
- `htn-kernel/crates/htn-server/src/db.rs` & `routes.rs` (`record_settlement`, `CreateRoom.purchase_id`)
- `backend/tests/test_purchase_room*.py`, `test_publish*.py`, `test_goal_search*.py`, `test_github_import*.py`, `test_room_runs_offline.py`
- `routing_kell_frontend/app/way/[id]/paid/page.tsx`, `app/task/page.tsx`, `components/way/WayPage.tsx` (creator byline), `components/trial/GithubImportDialog.tsx`

## 5. Exit Tests and Commands

1. **Same purchase, two POSTs.** Two concurrent run-starts with one `purchase_id` -> one room, one
   `way_runs` row, both callers get the same room id (one 201, one 200).
2. **Duplicate webhook.** Deliver the same `payment.captured` twice -> one paid purchase, one room,
   one `room_settlements` row. (`wallet.event_seen` already dedupes on `x-razorpay-event-id`; assert
   it still does after this change.)
3. **Late webhook on a spent purchase.** A `payment_link.paid` for an already-consumed purchase does
   not reactivate it and does not create a room.
4. **Settlement retry.** Call the kernel's `record_settlement` twice for one room -> one row.
5. **Refund is owed, not silent.** Two failed runs on one purchase -> `refund_state='due'`, no
   settlement row, and `request_refund` is called exactly once.
6. **Waterfall balances.** For every settlement row,
   `fee_paise + creator_paise + verifier_paise + upstream_paise + model_paise + tool_paise + reviewer_paise + platform_paise = gross_paise` (the table's own `CHECK`, asserted
   against `way_pricing.waterfall` / `settlement_split` for three prices: floor, mid, ceiling).
7. **Publish round trip.** Publish a `.procedure.md` -> `procedures.body_md` matches the input
   byte for byte, `content_sha256` matches `sha256`, and re-parsing it with `htn-core` yields the
   same step count.
8. **Publish refuses a bad document.** A document with no `## Steps` -> 400 naming the problem; no
   `procedures` row.
9. **Immutable version.** Editing a published document creates `version + 1` and leaves
   `version 1`'s `content_sha256` unchanged.
10. **The run uses the priced bytes.** `way_runs.procedure_text` equals the document that was
    published, not the current file on disk.
11. **Publish resolves a Goal.** Publishing with an exact `canonical_name` attaches the existing
    `goals` row; publishing a new name creates one; publishing an ambiguous alias returns the
    candidates rather than guessing.
12. **Merged Goal.** Publishing against a goal that was merged attaches the survivor, not the
    tombstone.
13. **Goal search.** `/v1/search?q=...&object_types=goal` returns a `goals` group; an exact
    `canonical_name` ranks above an alias hit; a polysemous alias returns candidates and does not
    expand.
14. **Goal count.** `procedure_count` in a goal result equals the number of published, visible
    `procedures` rows with that `achieves_goal_id`.
15. **Input cap enforced.** Submit a 60-page PDF against a `purchase_id` whose `size_limit = 25`
    pages -> `422 InputExceedsTier` before any LLM/embedding/sandbox call runs, purchase remains
    unconsumed, and a 20-page PDF runs cleanly within `cap_rupees`.

```powershell
cd backend; python -m pytest tests\test_purchase_room*.py tests\test_publish*.py tests\test_goal_search*.py tests\test_procedure_billing*.py -q
cd ..\htn-kernel; cargo test -p htn-server; cargo clippy -- -D warnings
cd ..\routing_kell_frontend; npx vitest run; npm run build
```

## 6. Evidence the evaluator must see

- `SELECT id, purchase_id, status FROM way_runs WHERE purchase_id = ...;` -> exactly one row after
  test 1.
- `SELECT count(*) FROM room_settlements WHERE room_id = ...;` -> 1 after test 4.
- The `EXPLAIN` showing `uq_way_run_purchase` is used by the insert, not a follow-up `SELECT`.
- `SELECT version, content_sha256 FROM procedures WHERE procedure_id = ...;` after test 9 -> two
  rows, two different hashes.
- `SELECT length(body_md), content_sha256 FROM procedures WHERE id = ...;` after test 7.
- `SELECT canonical_name, normalized_name, aliases FROM goals WHERE id = ...;` and the same goal's
  `achieves_goal_id` from `procedures` after test 11.
- `curl "/v1/search?q=...&object_types=goal"` showing the `goals` group and the ranking order for
  test 13.
- Pytest and cargo counts.

## 7. What this slice must not make worse

- **`bind_purchase`'s two-run refusal.** It must still refuse a *different* room for a spent
  purchase. Moving the check earlier must not weaken it.
- **The free path.** A Way priced at 0 has no purchase, no room settlement, and must still run. Every
  new query must tolerate `purchase_id IS NULL`.
- **Refund safety.** `WAY_AUTO_REFUND` stays opt-in. This slice must not start moving money
  automatically as a side effect of adding an index.
- **`way_pricing`'s floor.** `at_least_min` and `MAX_PRICE_PAISE` (Rs 10,000, db/249) are the
  boundaries; a settlement must never exceed what the buyer paid.
- **`normalize_goal_name` lock-step.** The SQL function and its Python twin must stay identical. A
  third normaliser in a new module is how the dedup index and the resolver start disagreeing.
- **Goal resolution in retrieval.** `retrieval_service` already resolves goals for a procedure
  search. Adding `goal` as a *search result type* must not change that path's behaviour.

## 8. Research notes

- Razorpay, *Webhooks best practices*: duplicate delivery is expected; use an idempotency key; a
  `unique_receipt` on the order and the same order on a retried payment.
- Razorpay, *Payment capture*: only `SUCCESS` is terminal; `payment.failed` is not final.
- CockroachDB, *Payments & callbacks*: at most one successful authorisation and one capture per
  order attempt; refunds never exceed captures; a payment that succeeded at the provider is never
  lost from your records.
- AWS Prescriptive Guidance, *Transactional outbox*: write the state change and the event in one
  transaction so the event cannot be lost after the commit.
- *Exactly-Once Payment Processing: Outbox and Idempotency*: exactly-once effect is at-least-once
  delivery plus processing that ignores repeats - only as good as the idempotency key.
- Temporal's warning, worth internalising: making every activity idempotent does not make the
  workflow idempotent. The key must be on the *room*, which is the durable thing.
- SKOS-based query expansion (WWW 2013, *Using SKOS vocabularies for improving web search*): expand
  at query time from a concept's labels and semantic relations - the model `goals.canonical_name` +
  `aliases` already implements.
- *Search with Synonyms: Problems and Solutions* (COLING 2010): synonym expansion easily causes
  intent drift; a practical guard is to expand only where the mapping is unambiguous and to fall
  back to suggesting the canonical form.
- PeerJ 2025, *Semantic approaches for query expansion*: taxonomy of expansion methods and the
  precision/recall trade-off that makes the guard necessary.
