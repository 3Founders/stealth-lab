//! Rooms in the product's Postgres (`way_runs`), so a room outlives the kernel container.
//!
//! ## Why `way_runs` and not a new table
//!
//! `way_runs` *is* the product's run table, and `db/238_execution_rooms.sql` already widened it for
//! exactly this: the lease columns, the revision, the document, the escrow, and the four statuses
//! the room lifecycle needs (`queued`, `suspended`, `verified`, `rolled_back`). A second table would
//! duplicate the one row a buyer already paid for, and every join from `rooms` to a run would have
//! to learn which of two tables to look in. `db/240_kernel_rooms.sql` adds the handful of columns
//! that were still missing and the room's three side tables (callbacks, blobs, ACL).
//!
//! ## The two translations, and why they are total
//!
//! The kernel speaks `QUEUED`/`RUNNING`/`SUSPENDED`/`VERIFIED`/`ROLLED_BACK`/`FAILED`; the product
//! speaks lowercase, and its CHECK constraint also allows the inline runner's vocabulary. The
//! mapping is one-to-one for the six the kernel writes, and an unrecognised value reads back as
//! `SUSPENDED` — parked, therefore not claimable. That is the safe direction: a status this store
//! did not write must never cause a room to execute.
//!
//! A kernel run id is `run-<uuid>` and `way_runs.id` is a `uuid`, so the prefix is stripped on the
//! way in and re-added on the way out. `room_key` holds the kernel's *room* id verbatim (which is
//! what `rooms.way_run_id` points at); `room_id` holds the same value when it parses as a uuid, so
//! the product's existing index and joins keep working for a trial without a second lookup.
//!
//! ## What is *not* here
//!
//! The registry, the knowledge base, the problem bank and the goal contracts stay in the server's
//! own SQLite file even when rooms move to Postgres. They are not rooms, and a standalone kernel
//! has no Postgres at all.

use std::time::Duration;

use async_trait::async_trait;
use sqlx::postgres::{PgConnectOptions, PgPool, PgPoolOptions, PgRow};
use sqlx::Row;

use crate::db::{Lease, RoomResult, RoomRole, RoomRow, RoomStore, RoomStoreError, ShredReport};

pub struct PgRooms {
    pool: PgPool,
    workspace_key: Option<[u8; 32]>,
}

impl PgRooms {
    pub async fn connect(url: &str) -> Result<Self, sqlx::Error> {
        let mut options: PgConnectOptions = url.parse()?;
        // Slice 37.6: Neon PgBouncer 1.21+ supports protocol-level prepared statements; expose an
        // env escape hatch (`HTN_PG_STATEMENT_CACHE=0`) if a pooler ever disables them.
        if let Ok(cap) = std::env::var("HTN_PG_STATEMENT_CACHE")
            .ok()
            .and_then(|v| v.trim().parse::<usize>().ok())
            .ok_or(())
        {
            options = options.statement_cache_capacity(cap);
        }
        // `statement_timeout` is per session, set on the startup packet so every pooled connection
        // carries it. Eight connections with no ceiling is how one slow scan starves every room: the
        // query keeps its slot long after the caller has given up.
        let options = options
            .application_name("htn-server")
            .options([("statement_timeout", "30000")]);
        let pool = PgPoolOptions::new()
            .max_connections(8)
            // A bounded wait: a caller that cannot get a connection should fail and retry, not queue
            // behind the eight that are stuck.
            .acquire_timeout(Duration::from_secs(5))
            // Rotate sockets before Neon compute wake/migration or PgBouncer idle drops.
            .max_lifetime(Duration::from_secs(1800))
            .idle_timeout(Duration::from_secs(300))
            .connect_with(options)
            .await?;
        // Ensure Slice 25 envelope-encryption & crypto-shred columns exist before any query reads them.
        let _ = sqlx::query(
            "ALTER TABLE way_runs
                ADD COLUMN IF NOT EXISTS wrapped_dek TEXT,
                ADD COLUMN IF NOT EXISTS retention_policy TEXT NOT NULL DEFAULT 'standard',
                ADD COLUMN IF NOT EXISTS shredded_at TIMESTAMPTZ",
        )
        .execute(&pool)
        .await;
        // Slice 27: Observability spans (scalar hot columns + 2 narrow B-Tree indexes, no GIN).
        let _ = sqlx::query(
            "CREATE TABLE IF NOT EXISTS room_spans (
                span_id         TEXT PRIMARY KEY,
                trace_id        TEXT NOT NULL,
                parent_span_id  TEXT,
                room_id         TEXT NOT NULL,
                step_coord      TEXT,
                executor        TEXT NOT NULL,
                start_ms        BIGINT NOT NULL,
                end_ms          BIGINT NOT NULL,
                cost_inr        DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                input_tokens    BIGINT NOT NULL DEFAULT 0,
                output_tokens   BIGINT NOT NULL DEFAULT 0,
                status          TEXT NOT NULL DEFAULT 'ok',
                payload_json    JSONB NOT NULL
            )",
        )
        .execute(&pool)
        .await;
        let _ = sqlx::query(
            "CREATE INDEX IF NOT EXISTS idx_room_spans_trace ON room_spans (trace_id, start_ms ASC)",
        )
        .execute(&pool)
        .await;
        let _ = sqlx::query(
            "CREATE INDEX IF NOT EXISTS idx_room_spans_room ON room_spans (room_id, start_ms ASC)",
        )
        .execute(&pool)
        .await;
        Ok(Self {
            pool,
            workspace_key: None,
        })
    }

    /// Seal per-run data at rest with XChaCha20-Poly1305 envelope encryption (`dek1:` + `ke2:`).
    /// Legacy `ke1:` and plaintext rows continue to read transparently.
    pub fn with_workspace_key(mut self, key: [u8; 32]) -> Self {
        self.workspace_key = Some(key);
        self
    }

    /// Mint a fresh random 32-byte per-run DEK and its `dek1:` wrapped form under the KEK.
    fn mint_dek(&self, run_id: &str) -> (Option<[u8; 32]>, Option<String>) {
        let Some(kek) = &self.workspace_key else {
            return (None, None);
        };
        let dek = crate::blobs::generate_dek();
        match crate::blobs::wrap_dek(kek, run_id, &dek) {
            Ok(wrapped) => (Some(dek), Some(wrapped)),
            Err(_) => (None, None),
        }
    }

    /// Fetch and unwrap the per-run DEK for `run_id`, if present and not shredded.
    async fn dek_for_run(&self, run_id: &str) -> Option<[u8; 32]> {
        let kek = self.workspace_key.as_ref()?;
        let row = sqlx::query(
            "SELECT wrapped_dek FROM way_runs
              WHERE (($1::uuid IS NOT NULL AND id = $1::uuid) OR room_key = $2)
              LIMIT 1",
        )
        .bind(uuid_text(run_id.strip_prefix("run-").unwrap_or(run_id)))
        .bind(run_id)
        .fetch_optional(&self.pool)
        .await
        .ok()??;
        let wrapped: Option<String> = row.try_get("wrapped_dek").ok()?;
        let wrapped = wrapped?;
        crate::blobs::unwrap_dek(kek, run_id, &wrapped).ok()
    }

    fn seal_text_for(&self, dek: Option<&[u8; 32]>, text: &str, mime: &str) -> String {
        if text.is_empty() {
            return String::new();
        }
        if let Some(d) = dek {
            return crate::blobs::seal_text_ke2(d, text, mime);
        }
        self.seal_workspace_legacy(text)
    }

    fn seal_json_for(&self, dek: Option<&[u8; 32]>, json_str: &str) -> String {
        if let Some(d) = dek {
            return crate::blobs::seal_json_ke2(d, json_str);
        }
        json_str.to_string()
    }

    fn seal_workspace_legacy(&self, html: &str) -> String {
        if html.is_empty() || html.starts_with("ke1:") || html.starts_with("ke2:") {
            return html.to_string();
        }
        let Some(key) = &self.workspace_key else {
            return html.to_string();
        };
        match crate::blobs::encrypt_for_mime(key, html.as_bytes(), "text/html") {
            Ok(ct) => {
                use base64::Engine as _;
                format!("ke1:{}", base64::engine::general_purpose::STANDARD.encode(ct))
            }
            Err(_) => html.to_string(),
        }
    }

    fn decode_room(&self, row: &PgRow) -> RoomRow {
        let mut r = room_from(row);
        let dek = row
            .try_get::<Option<String>, _>("wrapped_dek")
            .ok()
            .flatten()
            .and_then(|w| {
                self.workspace_key
                    .as_ref()
                    .and_then(|kek| crate::blobs::unwrap_dek(kek, &r.run_id, &w).ok())
            });
        r.workspace_html =
            crate::blobs::open_text_any(dek.as_ref(), self.workspace_key.as_ref(), r.workspace_html);
        r.inputs_json = r
            .inputs_json
            .map(|s| crate::blobs::open_json_any(dek.as_ref(), s));
        r.outputs_json = r
            .outputs_json
            .map(|s| crate::blobs::open_json_any(dek.as_ref(), s));
        r.last_error = r
            .last_error
            .map(|s| crate::blobs::open_text_any(dek.as_ref(), self.workspace_key.as_ref(), s));
        r
    }

    pub fn pool(&self) -> &PgPool {
        &self.pool
    }
}

/// The column list every read shares, so a row is decoded in one place.
///
/// Timestamps are converted to epoch milliseconds and `jsonb`/`numeric` are cast to text/float8 in
/// SQL: the kernel's `RoomRow` speaks milliseconds and strings, and sqlx without the `chrono`
/// feature cannot decode `timestamptz` into anything useful.
const ROOM_COLUMNS: &str = "
    'run-' || id::text                              AS run_id,
    COALESCE(procedure_text, '')                    AS procedure_text,
    goal_text,
    COALESCE(room_workspace_html, '')               AS workspace_html,
    status,
    COALESCE(kernel_hybrid, false)                  AS hybrid,
    procedure_id,
    goal_uri,
    (EXTRACT(EPOCH FROM started_at) * 1000)::bigint AS created_at_ms,
    (EXTRACT(EPOCH FROM updated_at) * 1000)::bigint AS updated_at_ms,
    room_key,
    COALESCE(current_revision, 0)::bigint           AS current_revision,
    inputs_json::text                               AS inputs_json,
    outputs_json::text                              AS outputs_json,
    escrow_locked_inr::float8                       AS escrow_locked_inr,
    escrow_spent_inr::float8                        AS escrow_spent_inr,
    lease_owner,
    lease_epoch,
    lease_expires_at_ms,
    next_wake_at_ms,
    COALESCE(attempt_count, 0)::bigint              AS attempt_count,
    last_error,
    webhook_url,
    owner_id,
    tenant_key,
    parent_room_key,
    parent_coord,
    goal_id,
    purchase_id::text                               AS purchase_id,
    wrapped_dek";

fn select_room(where_clause: &str) -> String {
    format!("SELECT {ROOM_COLUMNS} FROM way_runs WHERE {where_clause}")
}

/// The kernel's status in the product's vocabulary.
fn status_to_db(status: &str) -> &'static str {
    match status {
        "QUEUED" => "queued",
        "RUNNING" => "running",
        "SUSPENDED" => "suspended",
        "WAITING_CHILD" => "waiting_child",
        // `way_runs_status_check` (db/258) has no `waiting_tool_job`; `suspended` is the allowed
        // value that means "parked, not claimable", and the API derives the precise kind from the
        // open callback row.
        "WAITING_TOOL_JOB" => "suspended",
        "VERIFIED" => "verified",
        "ROLLED_BACK" => "rolled_back",
        "FAILED" => "failed",
        // Never claimable: an unrecognised state must not make a room execute.
        _ => "suspended",
    }
}

/// The product's status in the kernel's vocabulary.
fn status_from_db(status: &str) -> String {
    match status {
        "queued" => "QUEUED",
        "running" => "RUNNING",
        "suspended" | "waiting_session" | "waiting_human" => "SUSPENDED",
        "waiting_child" => "WAITING_CHILD",
        "verified" | "done" => "VERIFIED",
        "rolled_back" | "cancelled" => "ROLLED_BACK",
        "failed" => "FAILED",
        _ => "SUSPENDED",
    }
    .to_string()
}

/// `run-<uuid>` → `<uuid>`. A run id that is not that shape is a programming error, not a user
/// error, so it is refused rather than guessed at.
fn run_uuid(run_id: &str) -> Result<&str, sqlx::Error> {
    let stripped = run_id.strip_prefix("run-").unwrap_or(run_id);
    if uuid::Uuid::parse_str(stripped).is_ok() {
        Ok(stripped)
    } else {
        Err(sqlx::Error::Protocol(format!(
            "`{run_id}` is not a run id of the form run-<uuid>"
        )))
    }
}

/// `Some(text)` only when `text` is a uuid, so a `text` value can be bound to a `uuid` column
/// without the cast failing on a value the column cannot hold.
fn uuid_text(text: &str) -> Option<&str> {
    if uuid::Uuid::parse_str(text).is_ok() {
        Some(text)
    } else {
        None
    }
}

/// A zero-row fenced write means the room moved on. That is not an I/O error and must not be
/// retried: the worker stops at its next checkpoint.
fn fenced(rows: u64, run_id: &str, lease: &Lease) -> RoomResult<()> {
    if rows == 1 {
        return Ok(());
    }
    Err(RoomStoreError::LeaseLost {
        run_id: run_id.to_string(),
        owner: lease.owner.clone(),
        epoch: lease.epoch,
    })
}

fn room_from(row: &PgRow) -> RoomRow {
    let owner: String = row.get("owner_id");
    RoomRow {
        run_id: row.get("run_id"),
        procedure_text: row.get("procedure_text"),
        goal_text: row.get("goal_text"),
        workspace_html: row.get("workspace_html"),
        status: status_from_db(row.get::<String, _>("status").as_str()),
        hybrid: row.get::<bool, _>("hybrid"),
        procedure_id: row.get("procedure_id"),
        goal_uri: row.get("goal_uri"),
        created_at_ms: row.get("created_at_ms"),
        updated_at_ms: row.get("updated_at_ms"),
        room_id: row.get("room_key"),
        current_revision: row.get("current_revision"),
        inputs_json: row.get("inputs_json"),
        outputs_json: row.get("outputs_json"),
        escrow_locked_inr: row.get("escrow_locked_inr"),
        escrow_spent_inr: row.get("escrow_spent_inr"),
        lease_owner: row.get("lease_owner"),
        lease_epoch: row.get("lease_epoch"),
        lease_expires_at_ms: row.get("lease_expires_at_ms"),
        next_wake_at_ms: row.get("next_wake_at_ms"),
        attempt_count: row.get("attempt_count"),
        last_error: row.get("last_error"),
        webhook_url: row.get("webhook_url"),
        // An empty owner is "the gateway did not name a subject", which is what the SQLite store
        // also treats as no owner.
        owner_id: if owner.is_empty() { None } else { Some(owner) },
        tenant_id: row.get("tenant_key"),
        parent_room_id: row.get("parent_room_key"),
        parent_coord: row.get("parent_coord"),
        goal_id: row.get("goal_id"),
        purchase_id: row.get("purchase_id"),
    }
}

#[async_trait]
impl RoomStore for PgRooms {
    async fn insert(&self, row: &RoomRow) -> Result<bool, sqlx::Error> {
        let id = run_uuid(&row.run_id)?;
        let room_key = row.room_id();
        let (dek, wrapped_dek) = self.mint_dek(&row.run_id);
        let sealed_ws = self.seal_text_for(dek.as_ref(), &row.workspace_html, "text/html");
        let sealed_inputs = self.seal_json_for(dek.as_ref(), row.inputs_json.as_deref().unwrap_or("{}"));
        let sealed_outputs = row
            .outputs_json
            .as_deref()
            .map(|s| self.seal_json_for(dek.as_ref(), s));
        let sealed_err = row
            .last_error
            .as_deref()
            .map(|s| self.seal_text_for(dek.as_ref(), s, "text/plain"));
        let result = sqlx::query(
            "INSERT INTO way_runs (
                id, owner_id, mode, status, started_at, updated_at,
                room_key, room_id, room_workspace_html, current_revision,
                inputs_json, outputs_json, escrow_locked_inr, escrow_spent_inr,
                lease_owner, lease_expires_at_ms, next_wake_at_ms, attempt_count,
                last_error, webhook_url,
                procedure_text, goal_text, procedure_id, goal_uri, kernel_hybrid,
                tenant_key, tenant_id, parent_room_key, parent_coord, goal_id, purchase_id,
                wrapped_dek
             ) VALUES (
                $1::uuid, $2, 'headless', $3,
                to_timestamp($4::bigint / 1000.0), to_timestamp($4::bigint / 1000.0),
                $5, $6::uuid, $7, $8,
                $9::jsonb, $10::jsonb, $11, $12,
                $13, $14, $15, $16,
                $17, $18,
                $19, $20, $21, $22, $23,
                $24, $25::uuid, $26, $27, $28::uuid, $29::uuid,
                $30
             )
             ON CONFLICT (purchase_id) WHERE purchase_id IS NOT NULL DO NOTHING",
        )
        .bind(id)
        .bind(row.owner_id.clone().unwrap_or_default())
        .bind(status_to_db(&row.status))
        .bind(row.created_at_ms)
        .bind(room_key)
        .bind(uuid_text(room_key))
        .bind(sealed_ws)
        .bind(row.current_revision)
        .bind(sealed_inputs)
        .bind(sealed_outputs)
        .bind(row.escrow_locked_inr.unwrap_or(0.0))
        .bind(row.escrow_spent_inr.unwrap_or(0.0))
        .bind(&row.lease_owner)
        .bind(row.lease_expires_at_ms)
        .bind(row.next_wake_at_ms)
        .bind(row.attempt_count)
        .bind(sealed_err)
        .bind(&row.webhook_url)
        .bind(&row.procedure_text)
        .bind(&row.goal_text)
        .bind(&row.procedure_id)
        .bind(&row.goal_uri)
        .bind(row.hybrid)
        .bind(&row.tenant_id)
        .bind(row.tenant_id.as_deref().and_then(uuid_text))
        .bind(&row.parent_room_id)
        .bind(&row.parent_coord)
        .bind(&row.goal_id)
        .bind(&row.purchase_id)
        .bind(wrapped_dek)
        .execute(&self.pool)
        .await?;
        // A conflict writes nothing: the purchase already has a room, and the caller answers with it.
        Ok(result.rows_affected() > 0)
    }

    async fn load_by_purchase(&self, purchase_id: &str) -> Result<Option<RoomRow>, sqlx::Error> {
        let sql = select_room("purchase_id = $1::uuid AND room_key IS NOT NULL");
        let row = sqlx::query(&sql)
            .bind(uuid_text(purchase_id))
            .fetch_optional(&self.pool)
            .await?;
        Ok(row.as_ref().map(|r| self.decode_room(r)))
    }

    async fn open_human_job(
        &self,
        run_id: &str,
        coord: &str,
        callback_id: &str,
        title: &str,
        expires_at_ms: Option<i64>,
    ) -> Result<(), sqlx::Error> {
        // `human_jobs` belongs to the product; `run_id` there is the bare uuid, while the kernel names a run
        // `run-<uuid>`. The SELECT is the join, so the room and the owner come from the row the kernel wrote rather
        // than from anything the caller could pass.
        //
        // The update is scoped to `status = 'open'`: once a reviewer has claimed the job, a re-suspension of the
        // same step must not silently rewrite the token under them. A claimed or answered row is left alone.
        sqlx::query(
            "INSERT INTO human_jobs (room_id, run_id, coord, callback_id, owner_id, title, brief, tier, due_at, expires_at)
             SELECT COALESCE(w.room_id, w.id), w.id, $2, $3, COALESCE(NULLIF(w.owner_id, ''), 'unknown'), $4,
                    'A step is waiting for a person.', 'normal',
                    now() + interval '20 minutes',
                    CASE WHEN $5::bigint IS NULL THEN NULL ELSE to_timestamp($5::bigint / 1000.0) END
               FROM way_runs w
              WHERE w.id = $1::uuid
             ON CONFLICT (run_id, coord) DO UPDATE
                SET callback_id = EXCLUDED.callback_id,
                    expires_at = EXCLUDED.expires_at,
                    updated_at = now()
              WHERE human_jobs.status = 'open'",
        )
        .bind(uuid_text(run_id.strip_prefix("run-").unwrap_or(run_id)))
        .bind(coord)
        .bind(callback_id)
        .bind(title)
        .bind(expires_at_ms)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    async fn human_job_claim(
        &self,
        run_id: &str,
        coord: &str,
    ) -> Result<Option<(Option<String>, String)>, sqlx::Error> {
        let row = sqlx::query(
            "SELECT claimed_by, status FROM human_jobs WHERE run_id = $1::uuid AND coord = $2",
        )
        .bind(uuid_text(run_id.strip_prefix("run-").unwrap_or(run_id)))
        .bind(coord)
        .fetch_optional(&self.pool)
        .await?;
        Ok(row.map(|row| (row.get("claimed_by"), row.get("status"))))
    }

    async fn save_room_state(
        &self,
        run_id: &str,
        html: &str,
        status: &str,
        revision: i64,
        outputs_json: Option<&str>,
        locked_inr: f64,
        spent_inr: f64,
        last_error: Option<&str>,
        now_ms: i64,
        lease: &Lease,
    ) -> RoomResult<()> {
        let dek = self.dek_for_run(run_id).await;
        let sealed_ws = self.seal_text_for(dek.as_ref(), html, "text/html");
        let sealed_out = outputs_json.map(|s| self.seal_json_for(dek.as_ref(), s));
        let sealed_err = last_error.map(|s| self.seal_text_for(dek.as_ref(), s, "text/plain"));
        let result = sqlx::query(
            "UPDATE way_runs SET
                room_workspace_html = $2,
                status = $3,
                current_revision = $4,
                outputs_json = COALESCE($5::jsonb, outputs_json),
                escrow_locked_inr = $6,
                escrow_spent_inr = $7,
                last_error = $8,
                updated_at = to_timestamp($9::bigint / 1000.0),
                -- Progress resets the poison-pill counter: `attempt_count` counts claims that
                -- produced nothing, and a persisted document is the proof that this one did.
                attempt_count = 0
              WHERE id = $1::uuid AND lease_owner = $10 AND lease_epoch = $11",
        )
        .bind(run_uuid(run_id)?)
        .bind(sealed_ws)
        .bind(status_to_db(status))
        .bind(revision)
        .bind(sealed_out)
        .bind(locked_inr)
        .bind(spent_inr)
        .bind(sealed_err)
        .bind(now_ms)
        .bind(&lease.owner)
        .bind(lease.epoch)
        .execute(&self.pool)
        .await?;
        fenced(result.rows_affected(), run_id, lease)
    }

    async fn save_workspace(
        &self,
        run_id: &str,
        html: &str,
        status: &str,
        now_ms: i64,
        lease: &Lease,
    ) -> RoomResult<()> {
        let dek = self.dek_for_run(run_id).await;
        let sealed_ws = self.seal_text_for(dek.as_ref(), html, "text/html");
        let result = sqlx::query(
            "UPDATE way_runs SET
                room_workspace_html = $2,
                status = $3,
                updated_at = to_timestamp($4::bigint / 1000.0)
              WHERE id = $1::uuid AND lease_owner = $5 AND lease_epoch = $6",
        )
        .bind(run_uuid(run_id)?)
        .bind(sealed_ws)
        .bind(status_to_db(status))
        .bind(now_ms)
        .bind(&lease.owner)
        .bind(lease.epoch)
        .execute(&self.pool)
        .await?;
        fenced(result.rows_affected(), run_id, lease)
    }

    async fn save_room_state_unleased(
        &self,
        run_id: &str,
        html: &str,
        status: &str,
        revision: i64,
        outputs_json: Option<&str>,
        locked_inr: f64,
        spent_inr: f64,
        last_error: Option<&str>,
        now_ms: i64,
    ) -> Result<bool, sqlx::Error> {
        let dek = self.dek_for_run(run_id).await;
        let sealed_ws = self.seal_text_for(dek.as_ref(), html, "text/html");
        let sealed_out = outputs_json.map(|s| self.seal_json_for(dek.as_ref(), s));
        let sealed_err = last_error.map(|s| self.seal_text_for(dek.as_ref(), s, "text/plain"));
        // `lease_owner IS NULL` is the fence for a non-worker write: a person may edit a room no
        // worker owns, and may not write over a worker that took one between the route's check and
        // this statement.
        let result = sqlx::query(
            "UPDATE way_runs SET
                room_workspace_html = $2,
                status = $3,
                current_revision = $4,
                outputs_json = COALESCE($5::jsonb, outputs_json),
                escrow_locked_inr = $6,
                escrow_spent_inr = $7,
                last_error = $8,
                updated_at = to_timestamp($9::bigint / 1000.0)
              WHERE id = $1::uuid AND lease_owner IS NULL",
        )
        .bind(run_uuid(run_id)?)
        .bind(sealed_ws)
        .bind(status_to_db(status))
        .bind(revision)
        .bind(sealed_out)
        .bind(locked_inr)
        .bind(spent_inr)
        .bind(sealed_err)
        .bind(now_ms)
        .execute(&self.pool)
        .await?;
        Ok(result.rows_affected() == 1)
    }

    async fn save_workspace_unleased(
        &self,
        run_id: &str,
        html: &str,
        status: &str,
        now_ms: i64,
    ) -> Result<bool, sqlx::Error> {
        let dek = self.dek_for_run(run_id).await;
        let sealed_ws = self.seal_text_for(dek.as_ref(), html, "text/html");
        let result = sqlx::query(
            "UPDATE way_runs SET
                room_workspace_html = $2,
                status = $3,
                updated_at = to_timestamp($4::bigint / 1000.0)
              WHERE id = $1::uuid AND lease_owner IS NULL",
        )
        .bind(run_uuid(run_id)?)
        .bind(sealed_ws)
        .bind(status_to_db(status))
        .bind(now_ms)
        .execute(&self.pool)
        .await?;
        Ok(result.rows_affected() == 1)
    }

    async fn put_callback(
        &self,
        run_id: &str,
        coord: &str,
        payload: &str,
        now_ms: i64,
    ) -> Result<bool, sqlx::Error> {
        let dek = self.dek_for_run(run_id).await;
        let sealed_payload = self.seal_text_for(dek.as_ref(), payload, "application/json");
        let result = sqlx::query(
            "UPDATE way_run_callbacks
                SET payload = $3, at_ms = $4, answered_at = now()
              WHERE run_id = $1 AND coord = $2
                AND answered_at IS NULL AND consumed_at IS NULL",
        )
        .bind(run_id)
        .bind(coord)
        .bind(sealed_payload)
        .bind(now_ms)
        .execute(&self.pool)
        .await?;
        Ok(result.rows_affected() == 1)
    }

    async fn load(&self, run_id: &str) -> Result<Option<RoomRow>, sqlx::Error> {
        // A person's URL carries the room id; the pool carries the run id. Both resolve here, and
        // `uuid_text` keeps a non-uuid room id (`my-room`) from failing the `::uuid` cast.
        let sql = select_room("($1::uuid IS NOT NULL AND id = $1::uuid) OR room_key = $2");
        let row = sqlx::query(&sql)
            .bind(uuid_text(run_id.strip_prefix("run-").unwrap_or(run_id)))
            .bind(run_id)
            .fetch_optional(&self.pool)
            .await?;
        Ok(row.as_ref().map(|r| self.decode_room(r)))
    }

    async fn create_child(&self, row: &RoomRow) -> Result<RoomRow, sqlx::Error> {
        let parent = row.parent_room_id.as_deref().unwrap_or_default();
        let coord = row.parent_coord.as_deref().unwrap_or_default();
        let (dek, wrapped_dek) = self.mint_dek(&row.run_id);
        let sealed_ws = self.seal_text_for(dek.as_ref(), &row.workspace_html, "text/html");
        let sealed_inputs = self.seal_json_for(dek.as_ref(), row.inputs_json.as_deref().unwrap_or("{}"));
        let sealed_outputs = row
            .outputs_json
            .as_deref()
            .map(|s| self.seal_json_for(dek.as_ref(), s));
        let sealed_err = row
            .last_error
            .as_deref()
            .map(|s| self.seal_text_for(dek.as_ref(), s, "text/plain"));
        // `ON CONFLICT` on the *child* index, not on the purchase one: a child has no purchase, and
        // a retried spawn must land on the row the first attempt created.
        let sql = format!(
            "INSERT INTO way_runs (
                id, owner_id, mode, status, started_at, updated_at,
                room_key, room_id, room_workspace_html, current_revision,
                inputs_json, outputs_json, escrow_locked_inr, escrow_spent_inr,
                lease_owner, lease_expires_at_ms, next_wake_at_ms, attempt_count,
                last_error, webhook_url,
                procedure_text, goal_text, procedure_id, goal_uri, kernel_hybrid,
                tenant_key, tenant_id, parent_room_key, parent_coord, goal_id, purchase_id,
                wrapped_dek
             ) VALUES (
                $1::uuid, $2, 'headless', $3,
                to_timestamp($4::bigint / 1000.0), to_timestamp($4::bigint / 1000.0),
                $5, $6::uuid, $7, $8,
                $9::jsonb, $10::jsonb, $11, $12,
                $13, $14, $15, $16,
                $17, $18,
                $19, $20, $21, $22, $23,
                $24, $25::uuid, $26, $27, $28::uuid, $29::uuid,
                $30
             )
             ON CONFLICT (parent_room_key, parent_coord) WHERE parent_room_key IS NOT NULL AND parent_coord IS NOT NULL
             DO NOTHING
             RETURNING {ROOM_COLUMNS}"
        );
        let inserted = sqlx::query(&sql)
            .bind(run_uuid(&row.run_id)?)
            .bind(row.owner_id.clone().unwrap_or_default())
            .bind(status_to_db(&row.status))
            .bind(row.created_at_ms)
            .bind(row.room_id())
            .bind(uuid_text(row.room_id()))
            .bind(sealed_ws)
            .bind(row.current_revision)
            .bind(sealed_inputs)
            .bind(sealed_outputs)
            .bind(row.escrow_locked_inr.unwrap_or(0.0))
            .bind(row.escrow_spent_inr.unwrap_or(0.0))
            .bind(&row.lease_owner)
            .bind(row.lease_expires_at_ms)
            .bind(row.next_wake_at_ms)
            .bind(row.attempt_count)
            .bind(sealed_err)
            .bind(&row.webhook_url)
            .bind(&row.procedure_text)
            .bind(&row.goal_text)
            .bind(&row.procedure_id)
            .bind(&row.goal_uri)
            .bind(row.hybrid)
            .bind(&row.tenant_id)
            .bind(row.tenant_id.as_deref().and_then(uuid_text))
            .bind(&row.parent_room_id)
            .bind(&row.parent_coord)
            .bind(&row.goal_id)
            .bind(&row.purchase_id)
            .bind(wrapped_dek)
            .fetch_optional(&self.pool)
            .await?;
        if let Some(row) = inserted {
            return Ok(self.decode_room(&row));
        }
        // The child already exists: answer with it, so the caller can see whether it has finished.
        let sql = select_room("parent_room_key = $1 AND parent_coord = $2");
        let existing = sqlx::query(&sql)
            .bind(parent)
            .bind(coord)
            .fetch_optional(&self.pool)
            .await?
            .ok_or_else(|| {
                sqlx::Error::RowNotFound
            })?;
        Ok(self.decode_room(&existing))
    }

    async fn children(&self, room_id: &str) -> Result<Vec<RoomRow>, sqlx::Error> {
        let sql = select_room("parent_room_key = $1").to_string() + " ORDER BY started_at ASC";
        let rows = sqlx::query(&sql)
            .bind(room_id)
            .fetch_all(&self.pool)
            .await?;
        Ok(rows.iter().map(|r| self.decode_room(r)).collect())
    }

    async fn all(&self) -> Result<Vec<RoomRow>, sqlx::Error> {
        // Only the kernel's rooms: an inline `way_runs` row has no `room_key` and is the product's
        // own executor's business, not this store's.
        let sql = select_room("room_key IS NOT NULL").to_string() + " ORDER BY started_at ASC";
        let rows = sqlx::query(&sql).fetch_all(&self.pool).await?;
        Ok(rows.iter().map(|r| self.decode_room(r)).collect())
    }

    async fn unfinished(&self) -> Result<Vec<RoomRow>, sqlx::Error> {
        let sql =
            select_room("room_key IS NOT NULL AND status IN ('queued', 'running', 'suspended', 'waiting_child')")
                + " ORDER BY started_at ASC";
        let rows = sqlx::query(&sql).fetch_all(&self.pool).await?;
        Ok(rows.iter().map(|r| self.decode_room(r)).collect())
    }

    async fn verified_workspaces(&self, limit: usize) -> Result<Vec<RoomRow>, sqlx::Error> {
        let sql = select_room("room_key IS NOT NULL AND status = 'verified'").to_string()
            + " ORDER BY updated_at DESC LIMIT $1";
        let rows = sqlx::query(&sql)
            .bind(limit as i64)
            .fetch_all(&self.pool)
            .await?;
        Ok(rows.iter().map(|r| self.decode_room(r)).collect())
    }

    async fn claim_due(
        &self,
        worker: &str,
        now_ms: i64,
        lease_ms: i64,
    ) -> Result<Option<RoomRow>, sqlx::Error> {
        // A room parked on a callback that carries a TTL and was never answered would sit forever: the claim below
        // only picks `queued`/`running`, so nothing would ever move it. The sweep queues it instead of failing it
        // here, because failing a step is the *engine's* job: only the engine can mark the step failed, release its
        // reservation, refund the run and let `on_error`/`fallback` decide. `last_error` carries the marker so the
        // worker knows why the room woke; the callback row carries the coord.
        //
        // Both `cred:` and `human:` pauses are swept. A `human:` pause has a TTL (`human_ttl_ms`) and, before this,
        // an unanswered one held the room suspended with no lease and no wake — the "waiting for you" that never
        // ends.
        // Slice 33 P1-5: Throttle TTL-expiry sweep to once every 10s across all workers instead of
        // running on every `claim_due` poll (cuts idle DB write queries by ~99%).
        static LAST_TTL_SWEEP_MS: std::sync::atomic::AtomicI64 = std::sync::atomic::AtomicI64::new(0);
        let prev = LAST_TTL_SWEEP_MS.load(std::sync::atomic::Ordering::Relaxed);
        if now_ms - prev >= 10_000
            && LAST_TTL_SWEEP_MS
                .compare_exchange(
                    prev,
                    now_ms,
                    std::sync::atomic::Ordering::AcqRel,
                    std::sync::atomic::Ordering::Relaxed,
                )
                .is_ok()
        {
            sqlx::query(
                "UPDATE way_runs w
                    SET status = 'queued', next_wake_at_ms = $1, last_error = 'TTL_EXPIRED'
                  WHERE w.status = 'suspended' AND w.room_key IS NOT NULL
                    AND (w.lease_owner IS NULL
                         OR w.lease_expires_at_ms IS NULL
                         OR w.lease_expires_at_ms <= $1)
                    AND EXISTS (
                        SELECT 1 FROM way_run_callbacks c
                         WHERE c.run_id = 'run-' || w.id::text
                           AND c.consumed_at IS NULL AND c.answered_at IS NULL
                           AND c.expires_at_ms IS NOT NULL AND c.expires_at_ms <= $1)",
            )
            .bind(now_ms)
            .execute(&self.pool)
            .await?;
        }

        // `FOR UPDATE SKIP LOCKED` inside the subquery is what makes two workers racing safe: the
        // loser's subquery skips the row the winner has locked and finds nothing else. `RETURNING`
        // is the updated row, which is why the columns are listed rather than read back in a
        // second statement — a data-modifying CTE's changes are not visible to the outer query.
        let sql = format!(
            "UPDATE way_runs SET
                lease_owner = $1,
                lease_epoch = lease_epoch + 1,
                lease_expires_at_ms = (EXTRACT(EPOCH FROM now()) * 1000)::bigint + $2,
                attempt_count = attempt_count + 1,
                status = 'running'
              WHERE id = (
                SELECT id FROM way_runs
                 WHERE room_key IS NOT NULL
                   AND status IN ('queued', 'running', 'waiting_child')
                   AND (lease_expires_at_ms IS NULL
                        OR lease_expires_at_ms <= (EXTRACT(EPOCH FROM now()) * 1000)::bigint)
                   AND (next_wake_at_ms IS NULL
                        OR next_wake_at_ms <= (EXTRACT(EPOCH FROM now()) * 1000)::bigint)
                 ORDER BY COALESCE(next_wake_at_ms, 0) ASC, started_at ASC
                 LIMIT 1
                 FOR UPDATE SKIP LOCKED
              )
              RETURNING {ROOM_COLUMNS}"
        );
        let row = sqlx::query(&sql)
            .bind(worker)
            .bind(lease_ms)
            .fetch_optional(&self.pool)
            .await?;
        Ok(row.as_ref().map(|r| self.decode_room(r)))
    }

    async fn renew_lease(
        &self,
        run_id: &str,
        lease: &Lease,
        _now_ms: i64,
        lease_ms: i64,
    ) -> RoomResult<()> {
        let result = sqlx::query(
            "UPDATE way_runs
                SET lease_expires_at_ms = (EXTRACT(EPOCH FROM now()) * 1000)::bigint + $3
              WHERE id = $1::uuid AND lease_owner = $2 AND lease_epoch = $4",
        )
        .bind(run_uuid(run_id)?)
        .bind(&lease.owner)
        .bind(lease_ms)
        .bind(lease.epoch)
        .execute(&self.pool)
        .await?;
        fenced(result.rows_affected(), run_id, lease)
    }

    async fn park(
        &self,
        run_id: &str,
        status: &str,
        next_wake_at_ms: Option<i64>,
        now_ms: i64,
        lease: &Lease,
    ) -> RoomResult<()> {
        let result = sqlx::query(
            "UPDATE way_runs SET
                status = $2,
                next_wake_at_ms = $3,
                lease_owner = NULL,
                lease_expires_at_ms = NULL,
                updated_at = to_timestamp($4::bigint / 1000.0)
              WHERE id = $1::uuid AND lease_owner = $5 AND lease_epoch = $6",
        )
        .bind(run_uuid(run_id)?)
        .bind(status_to_db(status))
        .bind(next_wake_at_ms)
        .bind(now_ms)
        .bind(&lease.owner)
        .bind(lease.epoch)
        .execute(&self.pool)
        .await?;
        fenced(result.rows_affected(), run_id, lease)
    }

    async fn wake(&self, run_id: &str, now_ms: i64) -> Result<(), sqlx::Error> {
        // `AND lease_owner IS NULL` is the fence that makes this safe to call from a route: a room a worker is
        // actually running must not be made due underneath it, or `claim_due` would hand the same room to a second
        // worker while the first still believes it owns it. A live worker will see the edit on its next step.
        let sql = "UPDATE way_runs SET
                next_wake_at_ms = $2,
                lease_expires_at_ms = NULL,
                status = CASE WHEN status IN ('suspended', 'queued') THEN 'queued' ELSE status END
              WHERE (($1::uuid IS NOT NULL AND id = $1::uuid) OR room_key = $3)
                AND lease_owner IS NULL";
        sqlx::query(sql)
            .bind(uuid_text(run_id.strip_prefix("run-").unwrap_or(run_id)))
            .bind(now_ms)
            .bind(run_id)
            .execute(&self.pool)
            .await?;
        Ok(())
    }

    async fn release(&self, run_id: &str, lease: &Lease, now_ms: i64) -> RoomResult<()> {
        // Fenced but tolerant: this runs after `park` has already cleared the lease in the normal
        // terminal path, so no row means "already released", not "somebody took it". There is no
        // state left for a stale worker to corrupt here.
        let sql = "UPDATE way_runs SET
                lease_owner = NULL,
                lease_expires_at_ms = NULL,
                updated_at = to_timestamp($2::bigint / 1000.0)
              WHERE (($1::uuid IS NOT NULL AND id = $1::uuid) OR room_key = $3)
                AND lease_owner = $4 AND lease_epoch = $5";
        sqlx::query(sql)
            .bind(uuid_text(run_id.strip_prefix("run-").unwrap_or(run_id)))
            .bind(now_ms)
            .bind(run_id)
            .bind(&lease.owner)
            .bind(lease.epoch)
            .execute(&self.pool)
            .await?;
        Ok(())
    }

    async fn grant(&self, room_id: &str, subject: &str, role: RoomRole) -> Result<(), sqlx::Error> {
        sqlx::query(
            "INSERT INTO way_run_acl (room_key, subject, role) VALUES ($1, $2, $3)
             ON CONFLICT (room_key, subject) DO UPDATE SET role = excluded.role",
        )
        .bind(room_id)
        .bind(subject)
        .bind(role.label())
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    async fn role_for(
        &self,
        room_id: &str,
        subject: &str,
    ) -> Result<Option<RoomRole>, sqlx::Error> {
        let row = sqlx::query("SELECT role FROM way_run_acl WHERE room_key = $1 AND subject = $2")
            .bind(room_id)
            .bind(subject)
            .fetch_optional(&self.pool)
            .await?;
        Ok(row.and_then(|row| RoomRole::parse(row.get::<String, _>("role").as_str())))
    }

    async fn open_callback(
        &self,
        run_id: &str,
        coord: &str,
        callback_id: &str,
        expires_at_ms: Option<i64>,
        now_ms: i64,
    ) -> Result<(), sqlx::Error> {
        // `payload` stays empty until somebody answers: that is what separates "waiting" from
        // "answered", and it is why a restart needs nothing but this row.
        //
        // This is a SUSPENSION, not a re-ask: the step is being asked afresh, so the row is reset
        // to "waiting" whatever it held before. A step can be suspended more than once in its life
        // — a person pins a field, the step re-runs, and it pauses again — and the old guard
        // (`... WHERE consumed_at IS NULL`) silently skipped that second suspension, so the worker
        // parked the room with the PREVIOUS callback id and token while the person was handed a new
        // one. Clearing `answered_at`/`consumed_at` is what makes the new token the live one; a
        // stale answer cannot be replayed because `answer_callback` also matches `callback_id`.
        sqlx::query(
            "INSERT INTO way_run_callbacks (run_id, coord, payload, at_ms, callback_id, expires_at_ms)
             VALUES ($1, $2, '', $3, $4, $5)
             ON CONFLICT (run_id, coord) DO UPDATE
                SET callback_id = excluded.callback_id,
                    expires_at_ms = excluded.expires_at_ms,
                    payload = '',
                    at_ms = excluded.at_ms,
                    answered_at = NULL,
                    consumed_at = NULL",
        )
        .bind(run_id)
        .bind(coord)
        .bind(now_ms)
        .bind(callback_id)
        .bind(expires_at_ms)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    async fn answer_callback(
        &self,
        run_id: &str,
        coord: &str,
        callback_id: &str,
        payload: &str,
        now_ms: i64,
    ) -> Result<bool, sqlx::Error> {
        let dek = self.dek_for_run(run_id).await;
        let sealed_payload = self.seal_text_for(dek.as_ref(), payload, "application/json");
        // One answer per step, ever. The guard is `answered_at IS NULL`, so a double submit (or two
        // browser tabs) leaves the first answer intact and the route answers 409 to the second.
        let result = sqlx::query(
            "UPDATE way_run_callbacks
                SET payload = $4, at_ms = $5, answered_at = now()
              WHERE run_id = $1 AND coord = $2 AND callback_id = $3
                AND answered_at IS NULL AND consumed_at IS NULL",
        )
        .bind(run_id)
        .bind(coord)
        .bind(callback_id)
        .bind(sealed_payload)
        .bind(now_ms)
        .execute(&self.pool)
        .await?;
        Ok(result.rows_affected() == 1)
    }

    async fn answered_callbacks(
        &self,
        run_id: &str,
    ) -> Result<Vec<(String, String, String)>, sqlx::Error> {
        let dek = self.dek_for_run(run_id).await;
        let rows = sqlx::query(
            "SELECT coord, COALESCE(callback_id, '') AS callback_id, payload
               FROM way_run_callbacks
              WHERE run_id = $1 AND consumed_at IS NULL AND payload <> ''
              ORDER BY at_ms ASC",
        )
        .bind(run_id)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows
            .iter()
            .map(|row| {
                let raw_payload: String = row.get("payload");
                let payload = crate::blobs::open_text_any(
                    dek.as_ref(),
                    self.workspace_key.as_ref(),
                    raw_payload,
                );
                (row.get("coord"), row.get("callback_id"), payload)
            })
            .collect())
    }

    async fn expired_callbacks(
        &self,
        run_id: &str,
        now_ms: i64,
    ) -> Result<Vec<(String, String)>, sqlx::Error> {
        // Unanswered *and* past its TTL. `answered_at IS NULL` matters: a person who answered one
        // second before the deadline has answered, and their answer must win.
        let rows = sqlx::query(
            "SELECT coord, COALESCE(callback_id, '') AS callback_id
               FROM way_run_callbacks
              WHERE run_id = $1 AND consumed_at IS NULL AND answered_at IS NULL
                AND expires_at_ms IS NOT NULL AND expires_at_ms <= $2
              ORDER BY at_ms ASC",
        )
        .bind(run_id)
        .bind(now_ms)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows
            .iter()
            .map(|row| (row.get("coord"), row.get("callback_id")))
            .collect())
    }

    async fn consume_callback(
        &self,
        run_id: &str,
        coord: &str,
        _now_ms: i64,
    ) -> Result<(), sqlx::Error> {
        sqlx::query(
            "UPDATE way_run_callbacks SET consumed_at = now()
              WHERE run_id = $1 AND coord = $2 AND consumed_at IS NULL",
        )
        .bind(run_id)
        .bind(coord)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    async fn put_refutations(
        &self,
        run_id: &str,
        room_id: &str,
        refutations: &[htn_core::Refutation],
        _now_ms: i64,
    ) -> Result<(), sqlx::Error> {
        let dek = self.dek_for_run(run_id).await;
        // `room_id` is a uuid in `258`; a standalone room id like `my-room` is stored as NULL rather
        // than failing the insert, because the run id is the key a refutation is read by.
        let room_uuid = uuid_text(room_id);
        for refutation in refutations {
            let read_set = serde_json::to_value(&refutation.read_set)
                .unwrap_or_else(|_| serde_json::Value::Array(Vec::new()));
            let raw_values_str =
                serde_json::to_string(&refutation.values).unwrap_or_else(|_| "{}".to_string());
            let sealed_values_str = self.seal_json_for(dek.as_ref(), &raw_values_str);
            let values: serde_json::Value = serde_json::from_str(&sealed_values_str)
                .unwrap_or_else(|_| serde_json::Value::Object(Default::default()));
            let sealed_detail =
                self.seal_text_for(dek.as_ref(), &refutation.detail, "text/plain");
            sqlx::query(
                "INSERT INTO step_refutations
                    (run_id, room_id, coord, code, outcome, violated, read_set, \"values\", minimal,
                     module_digest, detail)
                 VALUES ($1, $2::uuid, $3, $4, $5, $6, $7::jsonb, $8::jsonb, $9, $10, $11)",
            )
            .bind(run_id)
            .bind(room_uuid)
            .bind(&refutation.coord)
            .bind(&refutation.code)
            .bind(refutation.outcome.as_str())
            .bind(&refutation.violated)
            .bind(read_set)
            .bind(values)
            .bind(refutation.minimal)
            .bind(refutation.module_digest.as_deref())
            .bind(&sealed_detail)
            .execute(&self.pool)
            .await?;
        }
        Ok(())
    }

    async fn refutations(&self, run_id: &str) -> Result<Vec<htn_core::Refutation>, sqlx::Error> {
        let dek = self.dek_for_run(run_id).await;
        let rows = sqlx::query(
            "SELECT coord, code, outcome, violated, read_set, \"values\", minimal, module_digest, detail
               FROM step_refutations WHERE run_id = $1 ORDER BY id ASC",
        )
        .bind(run_id)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows
            .iter()
            .map(|r| refutation_from_pg(r, dek.as_ref(), self.workspace_key.as_ref()))
            .collect())
    }

    async fn clear_callback(&self, run_id: &str, coord: &str) -> Result<(), sqlx::Error> {
        sqlx::query("DELETE FROM way_run_callbacks WHERE run_id = $1 AND coord = $2")
            .bind(run_id)
            .bind(coord)
            .execute(&self.pool)
            .await?;
        Ok(())
    }

    async fn put_blob(
        &self,
        digest: &str,
        room_id: &str,
        ciphertext: &[u8],
        content_type: &str,
        now_ms: i64,
    ) -> Result<(), sqlx::Error> {
        // The primary key is `(room_key, digest)` (`264_way_run_blobs_tenant_pk.sql`), so the
        // conflict target must be both columns: naming `digest` alone is a "no unique or exclusion
        // constraint matching" error on every upload. Two rooms that hold the same bytes now get
        // their own rows — each readable only by its own room — instead of the second upload being
        // silently dropped. `DO NOTHING` keeps a re-upload of the *same* blob idempotent: the first
        // ciphertext stays, so a retried upload never rewrites what the room already reads.
        sqlx::query(
            "INSERT INTO way_run_blobs (digest, room_key, ciphertext, content_type, created_at_ms)
             VALUES ($1, $2, $3, $4, $5)
             ON CONFLICT (room_key, digest) DO NOTHING",
        )
        .bind(digest)
        .bind(room_id)
        .bind(ciphertext)
        .bind(content_type)
        .bind(now_ms)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    async fn get_blob(
        &self,
        digest: &str,
        room_id: &str,
    ) -> Result<Option<(Vec<u8>, String)>, sqlx::Error> {
        // Scoped by room: a digest that another room owns is not readable here, so a collision is a
        // miss rather than a leak.
        let row = sqlx::query(
            "SELECT ciphertext, content_type FROM way_run_blobs WHERE digest = $1 AND room_key = $2",
        )
        .bind(digest)
        .bind(room_id)
        .fetch_optional(&self.pool)
        .await?;
        Ok(row.map(|row| (row.get("ciphertext"), row.get("content_type"))))
    }

    async fn get_blob_for_tenant(
        &self,
        digest: &str,
        tenant: &str,
    ) -> Result<Option<(Vec<u8>, String)>, sqlx::Error> {
        // A shared knowledge blob is stored under `knowledge:<tenant>`, never under the bare
        // `knowledge`. The bare key was readable by every tenant that knew a digest, which is a
        // cross-tenant read path with no owner to authorize against.
        let row = sqlx::query(
            "SELECT b.ciphertext, b.content_type
               FROM way_run_blobs b
               LEFT JOIN way_runs r ON r.room_key = b.room_key
              WHERE b.digest = $1
                AND (r.tenant_key = $2 OR b.room_key = 'knowledge:' || $2)",
        )
        .bind(digest)
        .bind(tenant)
        .fetch_optional(&self.pool)
        .await?;
        Ok(row.map(|row| (row.get("ciphertext"), row.get("content_type"))))
    }

    async fn shred_run(&self, run_id: &str, now_ms: i64) -> Result<ShredReport, sqlx::Error> {
        let mut run_ids: Vec<String> = Vec::new();
        let mut room_keys: Vec<String> = Vec::new();
        let mut queue: std::collections::VecDeque<String> = std::collections::VecDeque::new();
        let mut seen: std::collections::HashSet<String> = std::collections::HashSet::new();

        if let Some(root) = self.load(run_id).await? {
            let rk = root.room_id().to_string();
            seen.insert(root.run_id.clone());
            run_ids.push(root.run_id.clone());
            room_keys.push(rk.clone());
            queue.push_back(rk);
        } else {
            run_ids.push(run_id.to_string());
            room_keys.push(run_id.to_string());
        }

        while let Some(parent_rk) = queue.pop_front() {
            let children = self.children(&parent_rk).await?;
            for child in children {
                if seen.insert(child.run_id.clone()) {
                    let child_rk = child.room_id().to_string();
                    run_ids.push(child.run_id.clone());
                    room_keys.push(child_rk.clone());
                    queue.push_back(child_rk);
                }
            }
        }

        let mut tx = self.pool.begin().await?;
        for (rid, rk) in run_ids.iter().zip(room_keys.iter()) {
            if let Ok(uid) = run_uuid(rid) {
                sqlx::query(
                    "UPDATE way_runs SET
                        wrapped_dek = NULL,
                        shredded_at = now(),
                        room_workspace_html = '',
                        inputs_json = '{}'::jsonb,
                        outputs_json = NULL,
                        last_error = NULL,
                        input = NULL,
                        outputs = NULL,
                        step_inputs = NULL,
                        step_records = NULL,
                        additions = NULL,
                        waiting = NULL,
                        lease_owner = NULL,
                        lease_expires_at_ms = NULL,
                        next_wake_at_ms = NULL,
                        updated_at = to_timestamp($2::bigint / 1000.0)
                      WHERE id = $1::uuid",
                )
                .bind(uid)
                .bind(now_ms)
                .execute(&mut *tx)
                .await?;
            }

            sqlx::query("DELETE FROM way_run_callbacks WHERE run_id = $1")
                .bind(rid)
                .execute(&mut *tx)
                .await?;
            sqlx::query("DELETE FROM step_refutations WHERE run_id = $1")
                .bind(rid)
                .execute(&mut *tx)
                .await?;
            sqlx::query("DELETE FROM way_run_blobs WHERE room_key = $1 OR room_key = $2")
                .bind(rid)
                .bind(rk)
                .execute(&mut *tx)
                .await?;

            // Slice 22 CQRS tables (best-effort if table exists in this deployment).
            for tbl in [
                "room_state",
                "room_revisions",
                "room_kernel_events",
                "room_step_journal",
            ] {
                let _ = sqlx::query(&format!("DELETE FROM {tbl} WHERE run_id = $1"))
                    .bind(rid)
                    .execute(&mut *tx)
                    .await;
            }
        }
        tx.commit().await?;

        Ok(ShredReport {
            run_ids,
            room_keys,
            shredded_at_ms: now_ms,
        })
    }

    async fn is_shredded(&self, run_id: &str) -> Result<bool, sqlx::Error> {
        let row = sqlx::query(
            "SELECT shredded_at IS NOT NULL AS shredded FROM way_runs
              WHERE (($1::uuid IS NOT NULL AND id = $1::uuid) OR room_key = $2)
              LIMIT 1",
        )
        .bind(uuid_text(run_id.strip_prefix("run-").unwrap_or(run_id)))
        .bind(run_id)
        .fetch_optional(&self.pool)
        .await?;
        Ok(row.map(|r| r.get::<bool, _>("shredded")).unwrap_or(false))
    }

    async fn set_retention_policy(&self, run_id: &str, policy: &str) -> Result<(), sqlx::Error> {
        sqlx::query(
            "UPDATE way_runs SET retention_policy = $3
              WHERE (($1::uuid IS NOT NULL AND id = $1::uuid) OR room_key = $2)",
        )
        .bind(uuid_text(run_id.strip_prefix("run-").unwrap_or(run_id)))
        .bind(run_id)
        .bind(policy)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    async fn put_span(&self, span: &htn_core::telemetry::RunSpan) -> Result<(), sqlx::Error> {
        let status_str = match &span.status {
            htn_core::telemetry::SpanStatus::Ok => "ok",
            htn_core::telemetry::SpanStatus::Parked => "parked",
            htn_core::telemetry::SpanStatus::Error { .. } => "error",
        };
        let payload = serde_json::to_value(span).unwrap_or_else(|_| serde_json::json!({}));
        sqlx::query(
            "INSERT INTO room_spans
             (span_id, trace_id, parent_span_id, room_id, step_coord, executor,
              start_ms, end_ms, cost_inr, input_tokens, output_tokens, status, payload_json)
             VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
             ON CONFLICT (span_id) DO UPDATE SET
               end_ms = EXCLUDED.end_ms,
               cost_inr = EXCLUDED.cost_inr,
               input_tokens = EXCLUDED.input_tokens,
               output_tokens = EXCLUDED.output_tokens,
               status = EXCLUDED.status,
               payload_json = EXCLUDED.payload_json",
        )
        .bind(&span.span_id)
        .bind(&span.trace_id)
        .bind(&span.parent_span_id)
        .bind(&span.room_id)
        .bind(&span.step_coord)
        .bind(&span.executor)
        .bind(span.start_ms)
        .bind(span.end_ms)
        .bind(span.usage.cost_inr)
        .bind(span.usage.input_tokens as i64)
        .bind(span.usage.output_tokens as i64)
        .bind(status_str)
        .bind(payload)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    async fn list_spans_by_room(
        &self,
        room_id: &str,
    ) -> Result<Vec<htn_core::telemetry::RunSpan>, sqlx::Error> {
        let rows = sqlx::query(
            "SELECT payload_json FROM room_spans WHERE room_id = $1 ORDER BY start_ms ASC",
        )
        .bind(room_id)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows
            .into_iter()
            .filter_map(|r| {
                let val: serde_json::Value = r.get("payload_json");
                serde_json::from_value(val).ok()
            })
            .collect())
    }

    async fn list_spans_by_trace(
        &self,
        trace_id: &str,
    ) -> Result<Vec<htn_core::telemetry::RunSpan>, sqlx::Error> {
        let rows = sqlx::query(
            "SELECT payload_json FROM room_spans WHERE trace_id = $1 ORDER BY start_ms ASC",
        )
        .bind(trace_id)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows
            .into_iter()
            .filter_map(|r| {
                let val: serde_json::Value = r.get("payload_json");
                serde_json::from_value(val).ok()
            })
            .collect())
    }
}

/// Decode one `step_refutations` row.
fn refutation_from_pg(
    row: &PgRow,
    dek: Option<&[u8; 32]>,
    kek: Option<&[u8; 32]>,
) -> htn_core::Refutation {
    let outcome = match row.get::<String, _>("outcome").as_str() {
        "unknown" => htn_core::RefutationOutcome::Unknown,
        _ => htn_core::RefutationOutcome::Failed,
    };
    let read_set = row
        .try_get::<serde_json::Value, _>("read_set")
        .ok()
        .and_then(|value| serde_json::from_value(value).ok())
        .unwrap_or_default();
    let values = row
        .try_get::<serde_json::Value, _>("\"values\"")
        .ok()
        .and_then(|value| {
            let opened = crate::blobs::open_json_any(dek, value.to_string());
            serde_json::from_str(&opened).ok()
        })
        .unwrap_or_default();
    let raw_detail: String = row.get("detail");
    let detail = crate::blobs::open_text_any(dek, kek, raw_detail);
    htn_core::Refutation {
        coord: row.get("coord"),
        code: row.get("code"),
        outcome,
        violated: row.get("violated"),
        read_set,
        values,
        minimal: row.get("minimal"),
        detail,
        module_digest: row.get("module_digest"),
    }
}