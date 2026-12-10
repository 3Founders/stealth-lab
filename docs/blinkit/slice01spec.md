# Slice S01 — Kernel execution safety and identity foundations

**Last edited:** 2026-12-10
**Status:** ✅ **Shipped & verified (`7feab210`, `5b88978f`, `453b9428`, `85a51f50` signed `X-HTN-Subject-Token`, plus `e54a625e` mounting `internal_blobs` on `mcp_server/rest_routes.py` so deployed `/internal/blobs/*` never 404s).** Note: clean colon URNs (`bb:sha256/<hex>`, `human:...`) are introduced progressively via `htn-core/src/urn.rs` (`modern`/`legacy`, keeping bare `"htn://human"` / `"a2a://"` symmetric alongside `bb://sha256/...`).

> Source: `docs/agents.md` §4. Deepened with Exa + Parallel research on lease fencing,
> durable callbacks, and MCP-era identity forwarding.

## 1. Goal

Make `htn-server` durable across restarts and safe under concurrent workers, and make the
FastAPI → Rust boundary carry the caller's real identity.

Three outcomes, all provable:

1. A worker that lost its lease writes **0 rows** and stops at once.
2. A human step answered after a process restart still completes the run.
3. A request from FastAPI reaches `htn-server` as the authenticated subject, not as the owner
   by default.

## 2. Non-Goals

- Do **not** change Razorpay billing, model routing, the tool gateway, `human_jobs`, or any
  React component in this slice.
- Do **not** alter `htn-core` parser grammar, projection, or escrow math.
- Do **not** move `registry_*`, `knowledge_*`, or `problem_bank` out of SQLite in this slice (`HTN_DATABASE` SQLite remains strictly for standalone local CLI/desktop `--no-postgres` mode and offline tests; hosted cloud runs use `HTN_ROOMS_URL` Postgres for rooms/callbacks/lease state, `raw_objects` + `room_blobs` for `bb://` files, and migrate the remaining kernel metadata tables in `S05`/Wave 3 so production never depends on ephemeral container SQLite).

## 3. Locked Boundary Contracts

### 3.1 Migration `backend/db/250_lease_epoch_and_durable_callbacks.sql` (idempotent)

```sql
ALTER TABLE way_runs ADD COLUMN IF NOT EXISTS lease_epoch bigint NOT NULL DEFAULT 0;

ALTER TABLE way_run_callbacks ADD COLUMN IF NOT EXISTS callback_id text;
ALTER TABLE way_run_callbacks ADD COLUMN IF NOT EXISTS expires_at_ms bigint;
ALTER TABLE way_run_callbacks ADD COLUMN IF NOT EXISTS consumed_at timestamptz;

-- Canonical room-level authorization for deduplicated content-addressed blobs (`raw_objects` / S3/R2).
-- Separating bytes (`raw_objects`) from access (`room_blobs`) stops cross-room reads via shared SHA-256.
CREATE TABLE IF NOT EXISTS room_blobs (
    room_key      text NOT NULL,
    sha256        text NOT NULL,
    display_name  text NOT NULL DEFAULT '',
    content_type  text NOT NULL DEFAULT 'application/octet-stream',
    size_bytes    bigint NOT NULL CHECK (size_bytes >= 0),
    created_by    text NOT NULL DEFAULT '',
    created_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (room_key, sha256)
);
CREATE INDEX IF NOT EXISTS idx_room_blobs_sha ON room_blobs (sha256);
```

`way_run_callbacks` already exists with `(run_id, coord, payload, at_ms)`. `payload` stays: it is
what the kernel suspended with. `callback_id` and `expires_at_ms` are what a restart needs.
`consumed_at` makes "answered exactly once" a row state, not an in-memory fact.

### 3.2 The fence

Every write a worker makes carries `(lease_owner, lease_epoch)` and predicates on all three:

```sql
UPDATE way_runs
   SET ...
 WHERE id = $1::uuid AND lease_owner = $2 AND lease_epoch = $3
```

Applies to `renew_lease`, `save_room_state`, `save_workspace`, `park`, `release`, and every
`claim_due` successor. A zero-row update is `RoomStoreError::LeaseLost`, and the worker stops at
the next checkpoint — it does not retry the write.

**Rules the research is emphatic about:**

- **The fence check runs first in the transaction**, before any other write. Under
  `REPEATABLE READ`, a fence that runs after a renewal committed fails with a serialisation
  error instead of passing.
- **All time comes from the database clock** (`now()`), never the process clock. A skewed
  worker clock is how a lease expires early or never.
- **A timestamp is not a token.** The epoch is monotonic and incremented on claim; the expiry is
  only a hint about when a takeover is allowed.
- **The fence does not follow `tokio::spawn`.** `pg_fenced_lease` carries the fence in a
  `task_local` and warns that a spawned task is unfenced. `room_worker.rs` must therefore pass
  `Lease { owner, epoch }` **explicitly** through `drive`, not rely on task-local state.
- **Renewals use the caller's pool.** A pool exhausted for a whole TTL costs the job its lease;
  `renew_lease` must use a dedicated small pool or a reserved connection.
- **Release sets `lease_expires_at_ms = now()`**, so a standby takes over immediately instead of
  waiting out the TTL.

### 3.3 Durable callbacks

`POST /api/rooms/{room_id}/steps/{coord}/human-callback` validates against `way_run_callbacks`
in Postgres, not against `AppState.issued`. The completion write and the `consumed_at` update
happen in one transaction, so a replayed callback finds `consumed_at` set and answers `409`
without completing anything twice.

`SuspendForHuman` writes `(run_id, coord, callback_id, expires_at_ms)` before the room parks.
A restart rebuilds nothing: the row is the state.

### 3.4 Identity forwarding

`backend/app/api/room_canvas.py::_kernel_call` sends:

```
X-HTN-Subject: <principal.subject>
X-HTN-Tenant:  <principal.tenant_id or principal.subject>
X-HTN-Internal-Token: <shared secret, when configured>
X-HTN-Subject-Token: <HS256 JWT, when HTN_SUBJECT_SIGNING_KEY is configured>
```

`htn-server` trusts `X-HTN-Subject` only when `X-HTN-Internal-Token` matches, or when the
request arrives on the private network with no token configured (today's behaviour). A
client-supplied subject must never reach `authorize`.

**The token is the claim, the signature is the fact.** `X-HTN-Internal-Token` is one static
secret with no expiry, no audience and no subject, shared by every service in the deployment:
whoever reads it can act as the gateway for anybody. When `HTN_SUBJECT_SIGNING_KEY` is set on
both sides, the gateway mints a 60-second HS256 JWT naming `sub`, `tenant` and
`aud = "kell-kernel"`, and the kernel:

- requires the token (`401` when it is absent) and verifies the signature in constant time;
- refuses any algorithm other than HS256 (never reads `alg` from the caller's header as a choice);
- refuses a token minted for another audience, one past `exp` (60s grace), one issued in the
  future, one that claims more than 600s of life, and one with no subject;
- takes the subject and tenant from the **verified claims**, and refuses when a plain
  `X-HTN-Subject` header names somebody else.

Deployment order is two steps, because the signing is an upgrade and not a flag day: the gateway
starts sending `X-HTN-Subject-Token` first (older kernels ignore the header), then the kernel is
given the same key and starts requiring it. Nothing about this replaces `authorize`: a signature
says *who*, never *which room*, and the role check against the row still decides.

The honest limit, unchanged: a subject token is a bearer credential, so a replay inside its
sixty-second life works. `jti` is carried for a replay cache when the slice needs one; the short
window is what bounds the risk today.


### 3.5 Canonical byte store (`object_storage.py` + `raw_objects`) and room-scoped authorization (`room_blobs`)

One canonical store for `bb://sha256/<hex>`: `object_storage.py` (S3 / Cloudflare R2 / Backblaze B2 / local disk) indexed in `raw_objects (sha256 -> locator)`, paired with `room_blobs (room_key, sha256, ...)` for authorization.

Why not Postgres `way_run_blobs` or `generated_files`:
1. `room_canvas.py::put_blob` currently inserts into `generated_files` while `get_blob` queries `raw_objects`—uploads via `put_blob` 404 on read unless already in `raw_objects`. Both `trials.py` (`upload_file`), `github_importer.py`, and `room_canvas.py` (`put_blob` / `get_blob`) must write through `store_blob()` into `raw_objects` **and** record a `room_blobs` row.
2. Content addressing deduplicates across rooms (two rooms uploading the same PDF share one `raw_objects` row), so **knowledge of a SHA-256 must never grant read access**. Every read (`GET /v1/rooms/{id}/blobs/{sha}`, presigned downloads, and `htn-server` lookups) checks membership via `_room_for_caller` + `way_run_acl` **and** `EXISTS (SELECT 1 FROM room_blobs WHERE room_key = $1 AND sha256 = $2)` before returning bytes or issuing `presign_get`.
3. `htn-server` resolves `bb://sha256/<hex>` over an authenticated internal FastAPI endpoint (`GET /internal/blobs/{room_key}/{sha256}` with `X-HTN-Internal-Token`), instead of storing 50 MB+ PDFs/decks/videos as encrypted `bytea` rows in Postgres—unlocking native `Range: 206` streaming and presigned S3 reads in `S02`. (SQLite `way_run_blobs` remains only for local standalone `--no-postgres` tests.)

**The bug this fixes, precisely.** `room_canvas.py` writes the upload into `generated_files`
(`room_canvas.py:204`) but reads it back from `raw_objects` (`room_canvas.py:233`). A file uploaded
through `POST /v1/rooms/{id}/blobs` therefore cannot be downloaded through
`GET /v1/rooms/{id}/blobs/{sha}` - the two halves of the same route pair disagree about where the
bytes live. One writer, one reader, one table.

### 3.6 Contracts this slice also locks

**Two callback markers.** `way_run_callbacks` carries `answered_at` (the route accepted an answer; a
second POST for the same coord is `409`) and `consumed_at` (the worker applied it and persisted the
document). The apply path is apply -> persist -> consume, so a crash between the two re-delivers an
answer the engine already accepted, which it refuses because the step is no longer suspended:
at-least-once delivery with an idempotent effect.

**The non-worker write has its own fence.** A person editing a field and the inline runner hold no
lease, so they write through `save_room_state_unleased` / `save_workspace_unleased`, whose predicate
is `lease_owner IS NULL`. An edit lands only while no worker owns the room, enforced by the statement
rather than between two statements.

**The blob key is resolved, not assumed.** `room_blobs.room_key` is the product's `rooms.id`, because
a trial file is attached before a run exists. The kernel knows only its own key
(`rooms.way_run_id`), so `GET /internal/blobs/{key}/{digest}` resolves either to `rooms.id` before
checking the grant.

**`/internal/` is exempt from the blanket auth gate.** `backend/app/services/authn.py` adds
`/internal/` to `EXEMPT_PATH_PREFIXES`: every route under it enforces its own shared secret
(`internal_sandbox._require_token`, `internal_blobs._require_kernel`) and refuses closed when none is
configured, so the "is there a Supabase user?" gate would only `401` the kernel before its real check
ran.

**A wrong token and a replay are different answers.** `401` for a token that does not match, `409`
for a step already answered.

## 4. Allowed Files

- `backend/db/250_lease_epoch_and_durable_callbacks.sql` *(new)*
- `htn-kernel/crates/htn-server/src/pg_rooms.rs`
- `htn-kernel/crates/htn-server/src/db.rs`
- `htn-kernel/crates/htn-server/src/room_worker.rs`
- `htn-kernel/crates/htn-server/src/routes.rs`
- `htn-kernel/crates/htn-server/src/blobs.rs`
- `backend/app/api/room_canvas.py` (and `/internal/blobs/{room_key}/{sha256}` or `app/api/internal_blobs.py`)
- `backend/app/api/trials.py`
- `backend/app/services/object_storage.py` (only if `room_blobs` helper is colocated here)
- `backend/app/main.py` (router registration if adding `internal_blobs.py`)
- `backend/tests/test_room_blobs*.py` *(new)*, `backend/tests/test_room_*_offline.py`,
  `backend/tests/test_way_runs_e2e.py`
- `htn-kernel/crates/htn-server/tests/*.rs`

## 5. Exit Tests and Commands

1. **Stale worker (Rust + Postgres).** A claims (`epoch = 1`), sleeps past `lease_ms`; B claims
   (`epoch = 2`); A calls `save_room_state` and `park` → 0 rows, `LeaseLost`, and A's log names
   the lost lease. A silent stop does not pass.
2. **Fence after renewal (Rust + Postgres).** A write transaction that runs the fence *after* a
   committed renewal returns `LeaseLost`, not a serialisation error. This is the
   `REPEATABLE READ` trap.
3. **Spawned write (Rust).** A write issued from a `tokio::spawn`ed task with no explicit
   `Lease` fails to compile or is refused at runtime. The fence must not be task-local.
4. **Restart during a human pause (Rust + Postgres).** Drive to `SUSPENDED`, rebuild `AppState`,
   post the callback → `200`, run completes, `consumed_at` set.
5. **Replayed callback.** The same callback posted twice → second is `409`, no second completion.
6. **Identity (Python).** `_kernel_call` sends the authenticated subject; a non-owner gets
   `403`/`404`; a forged `X-HTN-Subject` without the internal token is refused.
7. **Blob round trip + room authorization (Python ↔ Rust).** Upload via `POST /v1/rooms/{id}/blobs` (and `POST /v1/trials/{id}/files`), read `bb://sha256/<hex>` from `GET /v1/rooms/{id}/blobs/{sha}` and from `htn-server` → exact bytes returned; upload the exact same bytes in Room A and assert Room B gets `404` when Room B has no `room_blobs` row (no cross-room oracle via shared SHA-256).
8. **Blob download after upload (Python).** The same upload read back through
   `GET /v1/rooms/{id}/blobs/{sha}` → `200` and the exact bytes. This fails today; it is the
   acceptance test for §3.5.

```powershell
cd htn-kernel; cargo test --workspace; cargo clippy -- -D warnings
# with a scratch database:
$env:HTN_TEST_DATABASE_URL = "<scratch>"; cargo test -p htn-server -- --ignored
cd ..\backend; python -m pytest tests\test_room_*_offline.py tests\test_rooms_e2e.py tests\test_way_runs_e2e.py -q
```

## 6. Evidence the evaluator must see

- The `LeaseLost` log line from test 1, with the run id and both epochs.
- `SELECT lease_owner, lease_epoch, lease_expires_at_ms FROM way_runs WHERE id = …` after test 1.
- The `schema_migrations` row for `250`.
- The pytest count and the cargo test count.

## 7. What this slice must not make worse

- **Room throughput.** A fence on every write adds a predicate, not a lock. If a worker's own
  renewals start blocking its writes, the design is wrong (see `FOR KEY SHARE` in the research).
- **The `SUSPENDED` state.** A parked room must stay unclaimable. An epoch bump on park would
  make a waiting room look claimable.
- **The 2PC ledger.** `pending_commits` are flushed only on `VERIFIED`; fencing must not change
  when they flush.

## 8. Research notes

- `pg_fenced_lease` (docs.rs): lease row `(name, holder, epoch, expires_at)`; acquire increments
  the epoch; fence first in the transaction; `tokio::spawn` escapes the fence; release sets
  expiry to now.
- *A lease with a timeout is not a lock* (backendbyte.com): every lease check is an `UPDATE`,
  never a `SELECT`.
- *Fencing tokens: why a lease can't stop a paused writer* (katabench.com): with the check in the
  write, a paused holder changed 0 rows.
- `gantry` multi-worker execution: one lease row per claim attempt, worker identity with a boot
  nonce.
- *Durable Execution for AI Agent Backends, Part 3*: `FOR UPDATE SKIP LOCKED` for claiming.
- `backbone_outbox::inbox::once` (docs.rs): claim an event for a consumer exactly once, inside the
  consumer's transaction and committed with the effect — "marked consumed" and "effect applied"
  atomic. This is the guarantee the callback path could not have without a distributed
  transaction, which is why it uses at-least-once delivery plus an idempotent effect instead.
- Azure Architecture Center, *Multitenancy and Azure Blob Storage*; storacha/smelt `ARCHITECTURE.md`
  ("the delegator manages authorization"); nostr-blossom (kind-24242 auth): content-addressed bytes
  and the permission to read them are separate concerns. A digest is an address, never a capability.
- QueryStack, *Securing Internal Endpoints with Shared Secrets* and Connectum's
  `SharedSecretTrustOptions`: a single shared secret is not per-service, and one compromise forges
  all callers. Used here as a bearer header on a private link, with that limit stated rather than
  implied away.
