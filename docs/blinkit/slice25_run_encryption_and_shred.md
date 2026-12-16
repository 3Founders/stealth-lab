# Slice 25 — Per-Run Envelope Encryption (`ke2`) & Zero-Retention Crypto-Shredding

## 1. Storage Audit (Before Slice 25)

| Storage Surface | Before Slice 25 | Risk |
| :--- | :--- | :--- |
| `way_runs.room_workspace_html` | `ke1:` XChaCha20-Poly1305 under global `HTN_BLOB_KEY` | Shared key — cannot crypto-shred one run |
| `way_run_blobs.ciphertext` / SQLite `room_blobs` | XChaCha20-Poly1305 under global `HTN_BLOB_KEY` | Shared key — cannot crypto-shred one run |
| `raw_objects` (S3/R2/disk) | `KE1\x00` AES-256-GCM under global KEK | Shared key + cross-room dedup by `sha256` |
| `way_runs.inputs_json` | **Plaintext JSONB** | Raw user CSVs, repo URLs, pitch decks exposed in DB dumps |
| `way_runs.outputs_json` | **Plaintext JSONB** | Final run outputs exposed in DB dumps |
| `way_runs.last_error` | **Plaintext TEXT** | Error snippets with user data exposed |
| `way_run_callbacks.payload` / `room_callbacks.payload` | **Plaintext TEXT** | HITL human answers & async tool outputs exposed |
| `step_refutations."values"` & `detail` | **Plaintext JSONB/TEXT** | Counterexample field values exposed |
| `room_state.state_json` (Slice 22) | **Plaintext JSONB** | Full canonical blackboard exposed |
| `room_revisions.snapshot_json` / `diff_json` / `workspace_tree_json` | **Plaintext JSONB** | Every historical revision exposed |
| `room_kernel_events.payload_json` | **Plaintext JSONB** | Event payloads exposed |
| `room_step_journal.payload_json` | **Plaintext JSONB** | Sub-step outputs exposed |
| `backend` `_CANVAS_CACHE` | In-memory plaintext LRU | Must be evicted immediately on shred |

---

## 2. Envelope Encryption Architecture (`ke2`)

### Key Hierarchy
1. **KEK (Key Encryption Key):** 32-byte deployment key from `HTN_BLOB_KEY` (or KMS-backed wrapper in future). Never stored in Postgres.
2. **DEK (Per-Run Data Encryption Key):** Fresh 32-byte cryptographically random key (`OsRng`) generated when a run is created.
3. **Wrapped DEK (`way_runs.wrapped_dek`):** `dek1:<base64(nonce_24 || XChaCha20Poly1305(KEK, nonce, DEK, aad="kell:dek:v1:" + run_id))>`.

### Ciphertext Formats (100% Backward-Compatible)
- **TEXT columns** (`room_workspace_html`, `last_error`, `way_run_callbacks.payload`, `step_refutations.detail`):
  - `ke2:<base64(nonce_24 || XChaCha20Poly1305(DEK, nonce, deflate_or_raw(plaintext)))>`
  - Reader accepts: `ke2:` (open with run DEK), `ke1:` (legacy global KEK), or raw plaintext (legacy).
- **JSONB columns** (`inputs_json`, `outputs_json`, `step_refutations."values"`, `room_state.state_json`, `room_revisions.*`, `room_kernel_events.payload_json`, `room_step_journal.payload_json`):
  - `{"_ke2":"<base64(nonce_24 || XChaCha20Poly1305(DEK, nonce, deflate_or_raw(json_bytes)))>"}`
  - Valid Postgres `JSONB` with zero column-type migration!
  - Reader checks if JSON object has `"_ke2"` string key; if so, decrypts with run DEK; otherwise returns JSON as-is (legacy plaintext).

---

## 3. Zero-Retention Crypto-Shredding

### `POST /api/rooms/{run_id}/shred` (Kernel) & `POST /v1/rooms/{room_id}/shred` (Backend)
1. **Crypto-shred:** Sets `way_runs.wrapped_dek = NULL` and `way_runs.shredded_at = now()` for the root run **and all descendant child runs** (`parent_room_key`). Even if a Postgres backup or WAL archive contains historical `ke2:` rows, they are permanently unrecoverable without the wiped DEK.
2. **Physical purge:** Overwrites `room_workspace_html`, `inputs_json`, `outputs_json`, `last_error`, legacy inline columns (`input`, `outputs`, `step_inputs`, `step_records`, `additions`, `waiting`), and deletes all rows for the run in `way_run_callbacks`, `step_refutations`, `room_state`, `room_revisions`, `room_kernel_events`, `room_step_journal`, and `way_run_blobs`.
3. **Object storage ref-counted GC:** Deletes `room_blobs` rows for the room; for each unlinked `sha256`, checks if any other `room_blobs` row still references it — if count == 0, deletes the object from S3/R2/disk and removes its `raw_objects` row.
4. **Memory cache eviction:** Evicts all `_CANVAS_CACHE` entries for the shredded `run_id` and its descendants.

### Retention Policies
- `standard` (default): Envelope-encrypted at rest; user can click **Shred Run Data** at any time.
- `zero_retention`: Envelope-encrypted during execution; marked for immediate shred once outputs are downloaded or via one-click shred.
- `ephemeral_24h`: Envelope-encrypted during execution; eligible for automatic background crypto-shred 24 hours after terminal state.

---

## 4. Tier 3 Roadmap (Confidential Computing / BYOC Runner)
For enterprises requiring that even Kell's cloud servers never observe plaintext during execution:
- **BYOC Runner:** Deploy `htn-server` + sandbox inside the customer's VPC with their own `HTN_BLOB_KEY` / AWS KMS CMK; Kell control plane only routes signed procedure hashes and escrow settlements.
- **TEE / Confidential VM:** Run `htn-server` inside AWS Nitro Enclaves or AMD SEV-SNP with remote attestation binding the KMS key release policy to the enclave measurement (PCR0), so no operator can inspect memory.
