# Slice S05 - One price, one room, one settlement, one published document, one canonical Goal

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
3. **One settlement per room.** `registry_settlements` stops being append-only-by-accident and
   becomes keyed by `room_id`.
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
- Do **not** build a new Goal ontology. `goals` (db/83) is deliberately lightweight - `canonical_name`,
  `aliases`, `status`, `merged_into` - and this slice uses it as it is.
- Do **not** touch the tool registry (S04) or the human queue (S06).

## 3. Locked Boundary Contracts

### 3.1 Migration `backend/db/253_purchase_room_and_published_document.sql` (idempotent)

```sql
-- The document is part of the product. A buyer runs the bytes that were priced.
-- `procedures.body_md` already exists (db/238) and is the document column; this adds only the
-- hash that makes a published version identifiable. `goals.body_md` likewise already exists.
ALTER TABLE procedures ADD COLUMN IF NOT EXISTS content_sha256 text;

-- One purchase, one room. This index is the idempotency key, enforced by the database.
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS purchase_id uuid;
CREATE UNIQUE INDEX IF NOT EXISTS uq_way_run_purchase
    ON way_runs (purchase_id) WHERE purchase_id IS NOT NULL;

ALTER TABLE procedure_purchases ADD COLUMN IF NOT EXISTS room_id uuid;
CREATE UNIQUE INDEX IF NOT EXISTS uq_purchase_room
    ON procedure_purchases (room_id) WHERE room_id IS NOT NULL;

-- Settlement, keyed by the room it settles. A retry updates nothing and inserts nothing.
CREATE TABLE IF NOT EXISTS room_settlements (
    room_id        uuid PRIMARY KEY,
    purchase_id    uuid NOT NULL,
    gross_paise    bigint NOT NULL CHECK (gross_paise >= 0),
    fee_paise      bigint NOT NULL CHECK (fee_paise >= 0),
    creator_paise  bigint NOT NULL CHECK (creator_paise >= 0),
    model_paise    bigint NOT NULL DEFAULT 0 CHECK (model_paise >= 0),
    tool_paise     bigint NOT NULL DEFAULT 0 CHECK (tool_paise >= 0),
    reviewer_paise bigint NOT NULL DEFAULT 0 CHECK (reviewer_paise >= 0),
    platform_paise bigint NOT NULL CHECK (platform_paise >= 0),
    settled_at     timestamptz NOT NULL DEFAULT now(),
    CHECK (fee_paise + creator_paise + model_paise + tool_paise + reviewer_paise + platform_paise = gross_paise)
);

-- Goal search: `goals.aliases` is already a TEXT[] (db/83). A GIN index makes alias lookup a
-- lookup rather than a scan, and the normalized name gets its own index for exact resolution.
CREATE INDEX IF NOT EXISTS idx_goals_aliases ON goals USING gin (aliases);
CREATE INDEX IF NOT EXISTS idx_goals_normalized ON goals (normalized_name);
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

### 3.5 Publishing to a canonical Goal

`procedures.goal` is free text and `procedures.achieves_goal_id` already references `goals`
(db/83). Publishing resolves one to the other:

```
resolve_or_create_goal(canonical_name, aliases, scope)
  -> exact normalized_name match          -> that goal
  -> a unique alias match                 -> that goal (and the alias is kept)
  -> ambiguous alias, or none             -> a NEW goal, and the publisher is shown the candidates
```

- Resolution reuses `app/services/goals.py::normalize_goal_name` and its SQL twin
  (`normalize_goal_name()` in db/83). The two are already required to stay in lock-step; this slice
  must not introduce a third normaliser.
- `goals.merged_into` is honoured: a merged goal resolves to its survivor, so a publish never
  attaches a Way to a tombstone.
- A Way whose `achieves_goal_id` is null is still runnable but is not returned by a Goal search.

### 3.6 `/v1/search` returns Goals

`VALID_OBJECT_TYPES` in `app/services/domain_search.py:136` is `("procedure", "task", "claim")`.
It gains `"goal"`, with a result group shaped like the others:

```json
{"goals": [{"id": "...", "canonical_name": "...", "aliases": ["..."], "procedure_count": 3,
            "score": 0.82}]}
```

- Exact `normalized_name` match ranks first, then an alias match, then a trigram/full-text match on
  `canonical_name || ' ' || aliases`.
- Alias expansion is **guarded**. SKOS-style expansion improves recall but causes intent drift when
  a term is polysemous, so expansion only happens when the alias is unique across `goals`; an
  ambiguous term returns the candidate goals instead of silently expanding.
- `retrieval.goal_resolution` (already populated by `retrieval_service`) is untouched; this adds a
  searchable *object type*, not a second resolution path.

### 3.7 The checkout page

`routing_kell_frontend/app/way/[id]/paid/page.tsx` shows: the price, the tier and what it covers,
and one button. No amount input, no coupon field, no "pay what you want". A price is derived
(`auto_price`), so a buyer who can type a number can underpay a measured cost.

### 3.8 Hard Input Capping & Tier Enforcement (Preventing Runaway Costs)

`way_tiers.py` + `run_preflight.py` already compute measured tiers (`pages`, `rows`, `items`, `files`, `words`) and `size_limit`, **but** kernel runs (`trials.py` / `room_routes.py` / `htn-server`) do not measure or enforce them yet. A ₹50 run must never ingest a 500-page PDF or 100-file repo.

1. **Measure at Intake AND Re-check Before Start (`POST /v1/ways/{id}/run` & `POST /v1/trials/{id}/run`):**
   - Measure all uploaded files (`bb://` PDFs/CSVs/zips), text fields (`words`), list inputs (`items`), repo imports (`repo_files`, `repo_kb`), and media duration (`duration_s`) via `way_tiers.quote(...)` before parsing/embedding.
   - Strip noisy/redundant metadata where needed and check measured size against `procedure_purchases.size_limit` (and default hard max file/upload caps: e.g., `25 MB` / unit cap per tier).
   - **Fail closed on excess (`422 InputExceedsTier`):** Return `{ measured, size_limit, unit, upgrade_tier, message }`; never silently truncate or start an uncapped run.
2. **Enforce Downstream Runtime Ceilings (`htn-server` & `chat.py`):**
   - Every `[model]` step passes strict `max_tokens`; every room enforces max step attempts, `cap_rupees` (`spending_cap_rupees`), and sandbox timeout bounds so runaway outputs or agent retry loops trip the circuit breaker before exceeding the purchase margin.

## 4. Allowed Files

- `backend/db/253_purchase_room_and_published_document.sql` *(new)*
- `backend/app/services/procedure_billing.py`
- `backend/app/services/way_pricing.py` (read-only use; no formula change)
- `backend/app/services/way_tiers.py` & `backend/app/services/run_preflight.py` (tier `size_limit` enforcement on kernel start)
- `backend/app/services/creator_earnings.py` (settlement hook only)
- `backend/app/services/goals.py` (resolve-or-create only)
- `backend/app/services/domain_search.py` (the `goal` object type)
- `backend/app/api/procedures.py`, `backend/app/api/publications.py`
- `backend/app/api/search.py` (the `goal` group in the response)
- `backend/app/api/trials.py` (the run-start path only)
- `backend/app/mcp_server/billing_routes.py` (the procedure-licence arm only; dedupe already exists)
- `htn-kernel/crates/htn-server/src/db.rs` (`record_settlement`)
- `htn-kernel/crates/htn-server/src/routes.rs` (`record_settlement` handler)
- `backend/tests/test_purchase_room*.py` *(new)*, `backend/tests/test_publish*.py` *(new)*,
  `backend/tests/test_goal_search*.py` *(new)*
- `routing_kell_frontend/app/way/[id]/paid/page.tsx`,
  `routing_kell_frontend/app/search/page.tsx` (the Goal group)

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
   `fee_paise + creator_paise + model_paise + tool_paise + reviewer_paise + platform_paise = gross_paise` (the table's own `CHECK`, asserted
   against `way_pricing.waterfall` for three prices: floor, mid, ceiling).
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
