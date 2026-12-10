# Slice S06 - The human queue: jobs, reviewers, SLA, and an append-only decision log

**Last edited:** 2026-12-10
**Status:** 🟡 **Kernel + UI complete (`b00af080` `db/257`, `e54a625e`, `32179bb5`, `ce1dc16b`, `f8cafc60` SSE/lease/`human:`, `4a90a697` stream backoff/room reset). Remaining:** Agent 1 commit (`human_jobs.get` `decisions` join, `publication.py` `human:` parity, `db/261` reviewer idempotency, `tool_credentials` AAD fix) + clean-worktree deploy; `human:`/`cred:` TTL reroute through `fail_step`/`rollback_and_refund` moves cleanly into `S07` escrow.**

> Source: `docs/agents.md` §3 (Wave D). Deepened with Exa + Parallel research on SLA-tiered review
> queues, immutable decision logs, and what a reviewer must be shown.

## 1. Goal

A `human:...` (legacy `htn://human` still accepted) step becomes a **job for a person**: it appears in a queue, someone claims it, answers it inside an SLA, and the run continues. The answer is a decision that can never be edited, only appended.

1. **A job is a row, not a suspended HTTP request.** It survives a restart, a redeploy, and a week
   of nobody looking at it.
2. **The queue is ordered by risk, then by deadline.** A ₹10,000 Way's human step does not wait
   behind a ₹0 one.
3. **Claiming is atomic and expiring.** Two reviewers cannot claim the same job; a reviewer who walks
   away loses it.
4. **The reviewer is shown evidence, not a blank form.** The brief, the document step, the inputs it
   will receive, and the fields it must return.
5. **Every decision is appended.** No `UPDATE`, no `DELETE`, enforced by the database.

## 2. Non-Goals

- Do **not** change the parser. A human step keeps its `prompt`; the *form* is a property of the
  published Way, not of the grammar (see §3.2).
- Do **not** build reviewer reputation, ranking, or a public expert marketplace. Eligibility is a
  row and a role.
- Do **not** change the run's escrow or the buyer's price. A human step's cost is already reserved by
  `escrow::reserve_step`; the reviewer's reward comes out of that reservation.
- Do **not** merge this queue with `human_reviews` or any existing moderation queue.

## 3. Locked Boundary Contracts

### 3.1 Migration `backend/db/257_human_jobs.sql` (applied; matches actual table columns)

*(Note: shipped in `b00af080`. Uses `run_id uuid NOT NULL`, `evidence jsonb NOT NULL DEFAULT '{}'::jsonb`, `human_job_decisions (job_id, kind, decided_by, payload, note, at)` with trigger `human_job_decisions_no_mutate`, `reviewer_profiles (subject, display_name, max_tier, approved_at, revoked_at)`, and `way_run_acl (run_id, subject, role, expires_at)`.)*

```sql
CREATE TABLE IF NOT EXISTS human_jobs (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    room_id           uuid NOT NULL,
    run_id            uuid NOT NULL,
    coord             text NOT NULL,
    callback_id       text NOT NULL DEFAULT '',
    procedure_row_id  uuid,
    owner_id          text NOT NULL,                 -- who pays
    title             text NOT NULL DEFAULT '',
    brief             text NOT NULL DEFAULT '',
    form_schema       jsonb NOT NULL DEFAULT '{}'::jsonb,
    evidence          jsonb NOT NULL DEFAULT '{}'::jsonb,
    tier              text NOT NULL DEFAULT 'normal' CHECK (tier IN ('low', 'normal', 'high')),
    reward_paise      bigint NOT NULL DEFAULT 0 CHECK (reward_paise >= 0),
    status            text NOT NULL DEFAULT 'open'
                      CHECK (status IN ('open', 'claimed', 'answered', 'expired', 'cancelled')),
    claimed_by        text,
    claimed_at        timestamptz,
    claim_expires_at  timestamptz,
    due_at            timestamptz,
    expires_at        timestamptz,                   -- mirrors kernel human TTL
    answered_at       timestamptz,
    escalated_at      timestamptz,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, coord),
    CHECK ((status = 'claimed' AND claimed_by IS NOT NULL AND claim_expires_at IS NOT NULL) OR status <> 'claimed')
);

-- Append-only trigger-enforced audit log + reviewer_profiles + way_run_acl (`b00af080`).
```

`human_jobs.expires_at` mirrors the kernel's `human_ttl_ms`; the product's job cannot outlive the
run's own patience. When the kernel's fallback fires first, the job is `cancelled` and the decision
log says so.

### 3.2 The form is published, not parsed

A human step has `prompt` and `outputs` but no schema, and this slice does not add a grammar rule.
The published Way carries the form:

```sql
ALTER TABLE procedures ADD COLUMN IF NOT EXISTS human_forms jsonb NOT NULL DEFAULT '{}';
```

```json
{
  "3.2": {
    "type": "object",
    "required": ["decision", "reason"],
    "properties": {
      "decision": {"type": "string", "enum": ["approve", "reject"]},
      "reason":   {"type": "string", "minLength": 10}
    }
  }
}
```

Keyed by `StepCoord`'s display string. Publishing validates that every key is a human step in the
document and that the value is a JSON Schema object; a key with no matching human step is a 400, not
a silently ignored form. A human step with no entry renders a single free-text field, which is the
honest default rather than a guessed schema.

`WayRunPanel`'s `HumanForm` renders from `form_schema` with a small renderer (`string`, `number`,
`boolean`, `enum`, `array`), and refuses to submit when `required` is unmet. No new form library.

### 3.3 Claim is atomic; expiry returns the job

```sql
WITH next AS (
    SELECT id FROM human_jobs
     WHERE status = 'open' AND expires_at > now()
     ORDER BY tier DESC, due_at ASC
     FOR UPDATE SKIP LOCKED
     LIMIT 1
)
UPDATE human_jobs SET status = 'claimed', claimed_by = $1,
       claimed_at = now(), claim_expires_at = now() + interval '20 minutes'
 WHERE id = (SELECT id FROM next)
RETURNING *;
```

`FOR UPDATE SKIP LOCKED` is the same primitive the room worker uses for `claim_due`; two reviewers
polling at the same millisecond get two different jobs, and neither blocks.

A reaper (the existing scheduler, not a new process) does two things every minute:

- `claimed` past `claim_expires_at` -> back to `open`, `claimed_by = NULL`, decision row `release`.
- `open` past `due_at` -> `tier = 'high'`, `escalated_at = now()`, decision row `escalate`, and the
  owner is notified. A job past `expires_at` -> `expired`, decision row `expire`.

### 3.4 Claiming grants room access; releasing revokes it

`way_run_acl` already has the `reviewer` role (`backend/db/240_kernel_rooms.sql:66`), and
`htn-server` already enforces it. So a claim is also an ACL grant:

```
on claim:    INSERT INTO way_run_acl (room_key, subject, 'reviewer') ON CONFLICT DO NOTHING
on release:  DELETE FROM way_run_acl WHERE room_key = $1 AND subject = $2 AND role = 'reviewer'
on answer:   the grant stays, so the reviewer can see what their answer produced
```

A reviewer never becomes `owner`, so `canvas_fields` still refuses them a blackboard edit. They may
answer a human step; they may not rewrite the run.

### 3.5 Answering

`POST /v1/review/jobs/{id}/answer` validates the payload against `form_schema`, then in **one
transaction**:

1. `INSERT INTO way_run_callbacks (run_id, coord, payload, at_ms)` (the row S01 made durable);
2. `UPDATE human_jobs SET status='answered', answered_at=now()`;
3. `INSERT INTO human_job_decisions (..., 'answer', payload)`;
4. `INSERT INTO creator_earnings (kind='reviewer', ...)` for the reward, held like a sale.

Then it wakes the kernel. The callback row is the handoff; the job row is the product's record; the
decision row is the audit. Three rows, one transaction, no lost answer.

### 3.6 Reviewer pay

Migration 254 also relaxes the creator ledger rather than adding a second one:

```sql
ALTER TABLE creator_earnings ALTER COLUMN purchase_id DROP NOT NULL;
ALTER TABLE creator_earnings DROP CONSTRAINT IF EXISTS creator_earnings_kind_check;
ALTER TABLE creator_earnings ADD CONSTRAINT creator_earnings_kind_check
    CHECK (kind IN ('sale', 'refund_debit', 'reviewer', 'verifier'));
ALTER TABLE creator_earnings ADD COLUMN IF NOT EXISTS job_id uuid REFERENCES human_jobs (id);
```

`creator_earnings` already has `held -> payable -> paid`, a hold window, a reversal path, and a
payout loop keyed on `creator_payouts.creator_user_id`. A reviewer is a person with a payout account;
reusing the loop means a reviewer's money is held, reversed on a refunded run, and swept by the same
code. A second ledger would be a second place for money to disagree.

### 3.7 Routes

```
GET  /v1/review/jobs?status=open&tier=high     the queue (approved reviewers only)
POST /v1/review/jobs/{id}/claim                atomic claim, grants room ACL
POST /v1/review/jobs/{id}/release              gives it back
POST /v1/review/jobs/{id}/answer               validated, one transaction
GET  /v1/review/jobs/{id}                      brief, evidence, form, decision log
GET  /v1/review/mine                           claimed and answered, with earnings
GET  /v1/review/verifications                  unverified Ways queue (`/review?tab=verify`)
POST /v1/review/verifications/{id}/claim       starts verifier run (`way_verifications`, `S05 §3.9`)
POST /v1/admin/reviewers                       grants/revokes `reviewer_profiles` approval
```

`routing_kell_frontend/app/review/page.tsx` (new expert/verifier queue, keeping existing `app/moderation/page.tsx` + `ModerationQueue.tsx` strictly for internal moderation) and `app/review/[id]/page.tsx` (the console).
The console is three columns: evidence on the left, the form on the right, the decision log below.
That layout is the research's consistent answer and it is also the cheapest to build.

**Design & Motion:** Follow `app/globals.css` tokens (`--paper`, `--ink`, `--surface`, `--rule`, `--soft`, dark-mode parity) and [`docs/ios_animation.md`](../ios_animation.md): use `useSlideHighlight` on `/review` queue rows and filters, `useSmoothScroll` (`SPRINGS.scroll`) on evidence/form panes, `dg-glass-in` / `dg-rise` on `HumanForm`, `--dg-micro` on claim/release/submit actions, and full `prefers-reduced-motion` support.

### 3.8 Verification Queue Tab + Rollout, Failure Matrix & UI Wirestates

- **Verification Market Queue (`/review?tab=verify`) & Kernel Producer (`revision.md`):**
  - Surface `unverified` Ways (`GET /v1/review/verifications` + `POST /v1/review/verifications/{id}/claim`, already shipped in `review.py`) alongside open `human_jobs` (`GET /v1/review/jobs`) so verifiers claim/test untested Ways or submit `problem_bank` catches.
  - **Kernel-side producer & claim-coord lock (Agent 2 remaining):** `PgRooms::park` (`pg_rooms.rs`) upserts `human_jobs` cleanly when a step parks on `human:`/`htn://human` (so jobs appear in `/v1/review/jobs` even before anyone opens `/canvas` to trigger `sync_run`), and `routes.rs::room_callback` verifies a `reviewer` caller owns the active `human_jobs` claim (`claimed_by = subject AND status = 'claimed'`) for `(run_id, coord)`. Also fix `htn-core/src/urn.rs` so bare `"htn://human"` normalizes symmetrically to `"human:"` and `a2a://` stays clean.
  - Colocate brief, inputs, and signed read-only attachment URLs inside `GET /v1/review/jobs/{id}` (`evidence`) so `/review/[id]` opens in one request without UI waterfalls; keep internal `/moderation` ([`ModerationQueue.tsx`](../../routing_kell_frontend/components/moderation/ModerationQueue.tsx)) cleanly separated from `/review`.
  - **Lifecycle & Validation Completeness (`human_jobs.py:247-289`, `revision.md §3.9`):** `release()` must revoke `way_run_acl` rows for abandoned claims (`role='reviewer'`) and write `'release'` into `human_job_decisions`; `escalate()` must write `'escalate'` into `human_job_decisions` and expire jobs past `expires_at` (`status='expired'`, decision `'expire'`); `validate_answer()` must enforce **both** JSON Schema `{type: "object", required: [...], properties: {...}}` AND `{fields: [...]}` so required fields cannot bypass `422`.
  - **Deep Audit Remediations (`revision.md §3A` — Kernel SSE/Lease/TTL, Payout & OAuth Refresh):**
    - **Rust Kernel SSE & Canvas (`htn-server`):** Include `"room_verified" | "room_failed"` in `EventRing::record` (`lib.rs:107-117`) terminal queue cleanup; in `room_events` (`routes.rs:1749-1804`), subscribe to `state.events` *before* reading `state.ring`, terminate immediately when `terminal == true`, and emit a fresh snapshot on `BroadcastStream::Lagged(_)` instead of dropping frames silently; update `room_canvas` (`routes.rs:1726, 417-520`) for worker rooms (`/v1/rooms/{id}/fields`) and stream intermediate step / human-pause events.
    - **Rust Lease-Steal & `human:`/`cred:` Expiry (`pg_rooms.rs`, `db.rs`, `room_worker.rs`):** Add `AND lease_owner IS NULL` to `PgRooms::wake` (`pg_rooms.rs:612-625`) and `Db::wake` (`db.rs:864-877`), abort/await the `heartbeat` task on `worker_loop` teardown (`room_worker.rs:239-245, 260-261`), add a background TTL sweeper for expired `htn://human` suspended steps (`wake_at_ms` / `expires_at`), reset `consumed_at_ms`/`payload` in SQLite `Db::open_callback` (`db.rs:929-936`), and route expired `cred:%` timeouts through `engine.fail_step` + `escrow::rollback_and_refund` + `room_failed` SSE instead of bare SQL updates (`pg_rooms.rs:514-528`).
    - **Reviewer Double-Payout & OAuth Token Refresh (`human_jobs.py:345`, `tool_credentials.py:101-120`):** Give `human_jobs._pay_reviewer` a deterministic idempotency key (e.g., partial unique index on `job_id` or `COALESCE(purchase_id, job_id)` for `kind='reviewer'`) so retries cannot double-credit NULL-`purchase_id` rows; fix `put_credential` (`tool_credentials.py:101-120`) so `ON CONFLICT DO UPDATE` seals ciphertext using the persisted row's existing `id` AAD and permits `byo_only` users to store/refresh their own credentials (`L86`, `tool_oauth.start:185`); ensure `WayRunPanel` resets/keys `HumanForm` per `(roomId, coord)` and preserves a safe return link from OAuth callbacks.
  - **Backend Decision Log & Canonical `human:` Identifier (Remaining S06 Polish):**
    - **`human_jobs.get` (`human_jobs.py:188`):** Join/attach ordered `decisions` from `human_job_decisions` (`ORDER BY created_at ASC`) so `/review/[id]` displays the real immutable decision timeline instead of falling back to timestamps.
    - **Make `human:` the sole canonical identifier (never emit `htn:human`):** Keep `htn://human` / `htn://human/...` accepted on read for backwards compatibility, extend `htn-core/src/urn.rs` (`modern()` + `legacy()`) so any accidental `htn:human` / `htn:human/...` normalizes cleanly to `human:` / `human:...`, update `backend/app/services/publication.py:396` (`_LEGACY_URN` + `normalize_simple_markdown`) to convert `htn://human/`, bare `htn://human`, and `htn:human` (plus `procedure://`, `webmcp://`, `db://`, `mcp+`, `a2a+`, `a2a://`) to single-colon `human:` etc., and update code generators/templates (`repo.rs`, `problem_bank.rs`, `github_importer.py`) to emit `human:` instead of `htn://human`.
- **Expand-Contract Rollout & Rollback:** Apply `257_human_jobs.sql` (preserving existing `creator_earnings_kind_check` values `('sale', 'refund_debit', 'reviewer', 'verifier', 'tool_usage', 'ad_share')`) $\rightarrow$ deploy FastAPI (`human_jobs.py`, `review.py`, `room_canvas.py`) + Rust (`routes.rs` reviewer ACL callback) $\rightarrow$ deploy `/review` & `components/chat/WayRunPanel.tsx` `HumanForm`. Rollback disables `/review` routes cleanly while allowing already-claimed jobs to expire back to `open`.
- **Failure Modes & Timeouts:** Reviewer disappears after claim $\rightarrow$ 20-minute reaper clears `claimed_by`, revokes `way_run_acl`, logs `release`. Open job past `due_at` escalates to `high`; past `expires_at` parks parent room `FAILED` cleanly. Double claim -> `409`; schema validation failure on submit -> `422` without waking room or touching payout.
- **Observability & Retention:** Monitor claim time (`open -> claimed`), SLA escalation rate, abandonment rate (`claimed -> release`), and reviewer reversal rate (`metrics.md`). Retain immutable `human_job_decisions` audit log permanently.
- **UI Wirestates (`/review` & `/review/[id]`):** Explicitly handle `loading`, `signed-out`, `403` (non-reviewer), `empty` queue ("No pending reviews or unverified Ways"), `409` lost claim race, `422` schema form error, and post-answer confirmation.

## 4. Allowed Files

- `backend/db/257_human_jobs.sql` *(new)*
- `backend/app/services/human_jobs.py` *(new)*
- `backend/app/api/review.py` *(new)*
- `backend/app/api/room_canvas.py` (the callback ACL check only)
- `backend/app/main.py` (router registration only)
- `backend/app/services/creator_earnings.py` (`kind='reviewer'` accrual — keep `'verifier'`/`'tool_usage'`/`'ad_share'` intact)
- `htn-kernel/crates/htn-server/src/routes.rs` (callback authorisation for a `reviewer` subject)
- `backend/tests/test_human_jobs*.py` *(new)*
- `routing_kell_frontend/app/review/page.tsx` *(new — shares `moderation.css` / `globals.css` tokens without altering internal `app/moderation/page.tsx`)*,
  `routing_kell_frontend/app/review/[id]/page.tsx` *(new)*
- `routing_kell_frontend/components/chat/WayRunPanel.tsx` (schema-driven `HumanForm`)
- `routing_kell_frontend/lib/review-api.ts` *(new)*

## 5. Exit Tests and Commands

1. **Two claims, one job.** Two reviewers claim concurrently -> one `claimed`, one `409`, and the
   loser's queue read still shows the job.
2. **Claim expires.** A claim past `claim_expires_at` returns to `open` with a `release` decision row;
   the ACL grant is gone and the reviewer's next canvas call is `404`.
3. **Risk ordering.** A `high` job created after a `low` one is claimed first.
4. **SLA escalation.** An `open` job past `due_at` becomes `high` with `escalated_at` set and an
   `escalate` decision row; the owner is notified once, not once per minute.
5. **Append-only.** `UPDATE human_job_decisions SET note='x'` raises; `DELETE` raises.
6. **Form validation.** An answer missing a `required` field -> 422, no callback row, no decision
   row, job still `claimed`.
7. **Restart during a claim.** Claim, restart the API, answer -> the run completes (the callback row
   and the job row are the state).
8. **Answer exactly once.** A second answer -> `409`, one callback row, one `answer` decision, one
   earnings row.
9. **Reviewer cannot edit.** A `reviewer` `PATCH`es a blackboard field -> `403`; answering the human
   step -> `200`.
10. **Payout.** An answered job writes one `creator_earnings` row with `kind='reviewer'`,
    `status='held'`; a refunded run reverses it.

```powershell
cd backend; python -m pytest tests\test_human_jobs*.py tests\test_room_*_offline.py tests\test_creator_earnings*.py -q
cd ..\htn-kernel; cargo test -p htn-server; cargo clippy -- -D warnings
cd ..\routing_kell_frontend; npx vitest run; npx tsc --noEmit; npm run build
```

## 6. Evidence the evaluator must see

- `SELECT id, status, claimed_by, claim_expires_at FROM human_jobs ORDER BY created_at;` after
  tests 1 and 2.
- The trigger firing: the exact `ERROR: human_job_decisions is append-only (attempted UPDATE)`.
- `SELECT decided_by, kind, at FROM human_job_decisions WHERE job_id = ... ORDER BY id;` for one
  job's full life: `claim, release, escalate, answer`.
- `SELECT kind, amount_paise, status FROM creator_earnings WHERE job_id = ...;`

## 7. What this slice must not make worse

- **The kernel's human TTL.** A job that outlives `expires_at` must not resurrect a run that already
  took its fallback. Cancel the job; do not post a late callback.
- **Owner-only blackboard edits.** `canvas_fields` still requires `owner_sub`. A reviewer grant must
  not be a back door to `room_field`, which needs `Owner` in `htn-server` (`room_canvas.py` sends no
  `X-HTN-Subject` today - S01 fixes that, and this slice depends on it).
- **Escrow.** A reward is a slice of the step's existing reservation, never a new draw on the
  buyer's escrow. A reward larger than the reservation is a publish-time error, not a run-time one.
- **The one-run purchase.** Answering a job must not consume a purchase. Only `done` does.

## 8. Research notes

- Ramakrishna Bhogati, *Human-in-the-loop that doesn't burn out the humans: SLA-tiered review
  queues*: one inbox is the naive answer; tier by risk; "confidence is not correctness".
- Matheus Palma, *Human review queues for low-confidence LLM outputs*: stratify by calibrated
  confidence, route edge cases, operate the queue as a product surface with metrics and SLAs.
- Cloudflare's HITL guidance and Tenbri's *Agent Decision Record*: a decision record is signed,
  append-only, and says who acted, under which rule and inputs, who approved, and what happened.
  It is not a log and not a trace.
- TameFlare *Audit Log*: append-only by construction - no API to delete, modify, or overwrite.
- Cognaptus, *Build a Human-in-the-Loop Review Console*: queue design, confidence bands, evidence
  display, action controls, logging, MVP scope.
- m3forge *Review Panel*: document preview left, form right, metadata and timeout warnings in the
  header, actions in the footer - the layout every console converges on.
