//! SQLite persistence: execution rooms, their `workspace.html`, the registry, blobs and ACLs.
//!
//! The document is the state. A room row holds the workflow text it was started from, the latest
//! `workspace.html`, and the lease that says which worker is executing it. Everything else — step
//! statuses, field values, the escrow ledger, the revision history — is inside the document, so a
//! restart needs no reconstruction logic: claim the lease, read the document, `Engine::restore`.
//!
//! ## Why a lease and not an in-memory queue
//!
//! A worker that dies mid-step must not take the room with it. The row carries `lease_owner` and
//! `lease_expires_at_ms`; a worker renews the lease while it works, and a lease that expires is
//! simply claimable by the next worker. `attempt_count` makes a room that kills its workers
//! visible instead of immortal. Nothing is lost on a crash because the last persisted
//! `workspace.html` *is* the state: a step that was `Done` stays done, so nothing is billed twice.
//!
//! ## `next_wake_at_ms` is what keeps a worker pool from head-of-line blocking
//!
//! A room waiting on a `202` poll or on a person is not *held* — it is released with a wake time.
//! The pool is free to run every other room meanwhile, and the room comes back when it is due.

use std::path::Path;

use sqlx::sqlite::{SqliteConnectOptions, SqlitePool, SqlitePoolOptions};
use sqlx::Row;

const SCHEMA: &str = r#"
CREATE TABLE IF NOT EXISTS runs (
    run_id              TEXT PRIMARY KEY,
    procedure_text      TEXT NOT NULL,
    goal_text           TEXT,
    workspace_html      TEXT NOT NULL,
    status              TEXT NOT NULL,
    hybrid              INTEGER NOT NULL DEFAULT 0,
    procedure_id        TEXT,
    goal_uri            TEXT,
    created_at_ms       INTEGER NOT NULL,
    updated_at_ms       INTEGER NOT NULL,

    -- execution room
    room_id             TEXT,
    current_revision    INTEGER NOT NULL DEFAULT 0,
    inputs_json         TEXT,
    outputs_json        TEXT,
    escrow_locked_inr   REAL,
    escrow_spent_inr    REAL,
    lease_owner         TEXT,
    lease_expires_at_ms INTEGER,
    next_wake_at_ms     INTEGER,
    attempt_count       INTEGER NOT NULL DEFAULT 0,
    last_error          TEXT,
    webhook_url         TEXT,
    owner_id            TEXT,
    tenant_id           TEXT,
    parent_room_id      TEXT,
    goal_id             TEXT
);

CREATE INDEX IF NOT EXISTS runs_due
    ON runs (status, next_wake_at_ms);

CREATE TABLE IF NOT EXISTS room_blobs (
    digest          TEXT PRIMARY KEY,
    room_id         TEXT NOT NULL,
    ciphertext      BLOB NOT NULL,
    content_type    TEXT NOT NULL DEFAULT 'application/octet-stream',
    created_at_ms   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS room_callbacks (
    run_id      TEXT NOT NULL,
    coord       TEXT NOT NULL,
    payload     TEXT NOT NULL,
    at_ms       INTEGER NOT NULL,
    PRIMARY KEY (run_id, coord)
);

CREATE TABLE IF NOT EXISTS room_acl (
    room_id     TEXT NOT NULL,
    subject     TEXT NOT NULL,
    role        TEXT NOT NULL CHECK (role IN ('owner', 'reviewer', 'viewer')),
    PRIMARY KEY (room_id, subject)
);

CREATE TABLE IF NOT EXISTS registry_manifests (
    origin          TEXT PRIMARY KEY,
    manifest_url    TEXT NOT NULL,
    issuer          TEXT NOT NULL,
    jws             TEXT NOT NULL,
    fetched_at_ms   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS registry_assets (
    url             TEXT PRIMARY KEY,
    origin          TEXT NOT NULL,
    sha256          TEXT NOT NULL,
    kind            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS registry_procedures (
    procedure_id    TEXT PRIMARY KEY,
    goal_uri        TEXT NOT NULL,
    url             TEXT NOT NULL,
    origin          TEXT NOT NULL,
    stage           TEXT NOT NULL,
    availability    REAL NOT NULL DEFAULT 1.0,
    p95_latency_ms  INTEGER NOT NULL DEFAULT 0,
    human_override_rate REAL NOT NULL DEFAULT 0.0,
    rollback_rate   REAL NOT NULL DEFAULT 0.0,
    updated_at_ms   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS registry_settlements (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    procedure_id    TEXT NOT NULL,
    buyer_id        TEXT NOT NULL,
    amount_inr      REAL NOT NULL,
    settled_at_ms   INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS registry_settlements_procedure
    ON registry_settlements (procedure_id);
"#;

/// The room columns added after the first `runs` table shipped. Adding a nullable column is the
/// only migration that is safe to run unattended, so it is the only kind here.
const ROOM_COLUMNS: &[(&str, &str)] = &[
    ("room_id", "TEXT"),
    ("current_revision", "INTEGER NOT NULL DEFAULT 0"),
    ("inputs_json", "TEXT"),
    ("outputs_json", "TEXT"),
    ("escrow_locked_inr", "REAL"),
    ("escrow_spent_inr", "REAL"),
    ("lease_owner", "TEXT"),
    ("lease_expires_at_ms", "INTEGER"),
    ("next_wake_at_ms", "INTEGER"),
    ("attempt_count", "INTEGER NOT NULL DEFAULT 0"),
    ("last_error", "TEXT"),
    ("webhook_url", "TEXT"),
    ("owner_id", "TEXT"),
    ("tenant_id", "TEXT"),
    ("parent_room_id", "TEXT"),
    ("goal_id", "TEXT"),
];

/// A room's status. Stored as text so a SQL query can filter on it.
pub const QUEUED: &str = "QUEUED";
pub const RUNNING: &str = "RUNNING";
pub const SUSPENDED: &str = "SUSPENDED";
pub const VERIFIED: &str = "VERIFIED";
pub const ROLLED_BACK: &str = "ROLLED_BACK";
pub const FAILED: &str = "FAILED";

/// A role on a room. Ordered: a viewer may read, a reviewer may also answer a person's step, and
/// only the owner may edit a field.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub enum RoomRole {
    Viewer,
    Reviewer,
    Owner,
}

impl RoomRole {
    pub fn parse(text: &str) -> Option<Self> {
        match text {
            "owner" => Some(RoomRole::Owner),
            "reviewer" => Some(RoomRole::Reviewer),
            "viewer" => Some(RoomRole::Viewer),
            _ => None,
        }
    }

    pub fn label(self) -> &'static str {
        match self {
            RoomRole::Owner => "owner",
            RoomRole::Reviewer => "reviewer",
            RoomRole::Viewer => "viewer",
        }
    }
}

#[derive(Clone)]
pub struct Db {
    pool: SqlitePool,
}

/// One execution room, as the store sees it.
#[derive(Clone, Debug)]
pub struct RoomRow {
    pub run_id: String,
    pub procedure_text: String,
    pub goal_text: Option<String>,
    pub workspace_html: String,
    pub status: String,
    pub hybrid: bool,
    /// The registry id this run was routed to, when the clearinghouse chose it.
    pub procedure_id: Option<String>,
    /// The goal contract the run was purchased against.
    pub goal_uri: Option<String>,
    pub created_at_ms: i64,
    pub updated_at_ms: i64,

    pub room_id: Option<String>,
    pub current_revision: i64,
    pub inputs_json: Option<String>,
    pub outputs_json: Option<String>,
    pub escrow_locked_inr: Option<f64>,
    pub escrow_spent_inr: Option<f64>,
    pub lease_owner: Option<String>,
    pub lease_expires_at_ms: Option<i64>,
    pub next_wake_at_ms: Option<i64>,
    pub attempt_count: i64,
    pub last_error: Option<String>,
    pub webhook_url: Option<String>,
    pub owner_id: Option<String>,
    pub tenant_id: Option<String>,
    pub parent_room_id: Option<String>,
    pub goal_id: Option<String>,
}

impl RoomRow {
    /// The id a person sees. A room id is the run id unless the product supplied its own.
    pub fn room_id(&self) -> &str {
        self.room_id.as_deref().unwrap_or(&self.run_id)
    }
}

/// One row of `registry_procedures`.
#[derive(Clone, Debug)]
pub struct ProcedureRow {
    pub procedure_id: String,
    pub goal_uri: String,
    pub url: String,
    pub origin: String,
    pub stage: String,
    pub availability: f64,
    pub p95_latency_ms: i64,
    pub human_override_rate: f64,
    pub rollback_rate: f64,
    pub updated_at_ms: i64,
}

/// One row of `registry_manifests`.
#[derive(Clone, Debug)]
pub struct ManifestRow {
    pub origin: String,
    pub manifest_url: String,
    pub issuer: String,
    pub jws: String,
    pub fetched_at_ms: i64,
}

impl Db {
    pub async fn open(path: &Path) -> Result<Self, sqlx::Error> {
        let options = SqliteConnectOptions::new()
            .filename(path)
            .create_if_missing(true);
        let pool = SqlitePoolOptions::new()
            .max_connections(4)
            .connect_with(options)
            .await?;
        sqlx::query(SCHEMA).execute(&pool).await?;
        ensure_room_columns(&pool).await?;
        Ok(Self { pool })
    }

    pub fn pool(&self) -> &SqlitePool {
        &self.pool
    }

    pub async fn insert(&self, row: &RoomRow) -> Result<(), sqlx::Error> {
        sqlx::query(
            "INSERT INTO runs (
                run_id, procedure_text, goal_text, workspace_html, status, hybrid,
                procedure_id, goal_uri, created_at_ms, updated_at_ms,
                room_id, current_revision, inputs_json, outputs_json,
                escrow_locked_inr, escrow_spent_inr, lease_owner, lease_expires_at_ms,
                next_wake_at_ms, attempt_count, last_error, webhook_url,
                owner_id, tenant_id, parent_room_id, goal_id
             ) VALUES (
                ?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10,
                ?11, ?12, ?13, ?14, ?15, ?16, ?17, ?18, ?19, ?20, ?21, ?22, ?23, ?24, ?25, ?26
             )",
        )
        .bind(&row.run_id)
        .bind(&row.procedure_text)
        .bind(&row.goal_text)
        .bind(&row.workspace_html)
        .bind(&row.status)
        .bind(if row.hybrid { 1_i64 } else { 0 })
        .bind(&row.procedure_id)
        .bind(&row.goal_uri)
        .bind(row.created_at_ms)
        .bind(row.updated_at_ms)
        .bind(&row.room_id)
        .bind(row.current_revision)
        .bind(&row.inputs_json)
        .bind(&row.outputs_json)
        .bind(row.escrow_locked_inr)
        .bind(row.escrow_spent_inr)
        .bind(&row.lease_owner)
        .bind(row.lease_expires_at_ms)
        .bind(row.next_wake_at_ms)
        .bind(row.attempt_count)
        .bind(&row.last_error)
        .bind(&row.webhook_url)
        .bind(&row.owner_id)
        .bind(&row.tenant_id)
        .bind(&row.parent_room_id)
        .bind(&row.goal_id)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    /// Persist the document and the room's own view of it.
    pub async fn save_room_state(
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
    ) -> Result<(), sqlx::Error> {
        sqlx::query(
            "UPDATE runs SET
                workspace_html = ?2,
                status = ?3,
                current_revision = ?4,
                outputs_json = COALESCE(?5, outputs_json),
                escrow_locked_inr = ?6,
                escrow_spent_inr = ?7,
                last_error = ?8,
                updated_at_ms = ?9
              WHERE run_id = ?1",
        )
        .bind(run_id)
        .bind(html)
        .bind(status)
        .bind(revision)
        .bind(outputs_json)
        .bind(locked_inr)
        .bind(spent_inr)
        .bind(last_error)
        .bind(now_ms)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    pub async fn save_workspace(
        &self,
        run_id: &str,
        html: &str,
        status: &str,
        now_ms: i64,
    ) -> Result<(), sqlx::Error> {
        sqlx::query(
            "UPDATE runs SET workspace_html = ?2, status = ?3, updated_at_ms = ?4 WHERE run_id = ?1",
        )
        .bind(run_id)
        .bind(html)
        .bind(status)
        .bind(now_ms)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    pub async fn load(&self, run_id: &str) -> Result<Option<RoomRow>, sqlx::Error> {
        let row = sqlx::query("SELECT * FROM runs WHERE run_id = ?1 OR room_id = ?1")
            .bind(run_id)
            .fetch_optional(&self.pool)
            .await?;
        Ok(row.map(room_from))
    }

    pub async fn all(&self) -> Result<Vec<RoomRow>, sqlx::Error> {
        let rows = sqlx::query("SELECT * FROM runs ORDER BY created_at_ms ASC")
            .fetch_all(&self.pool)
            .await?;
        Ok(rows.into_iter().map(room_from).collect())
    }

    /// Rooms a restarted server should pick up again.
    pub async fn unfinished(&self) -> Result<Vec<RoomRow>, sqlx::Error> {
        let rows = sqlx::query(
            "SELECT * FROM runs WHERE status IN ('QUEUED', 'RUNNING', 'SUSPENDED')
             ORDER BY created_at_ms ASC",
        )
        .fetch_all(&self.pool)
        .await?;
        Ok(rows.into_iter().map(room_from).collect())
    }

    /// The most recent verified documents, newest first. Stage 0 replays these.
    pub async fn verified_workspaces(&self, limit: usize) -> Result<Vec<RoomRow>, sqlx::Error> {
        let rows = sqlx::query(
            "SELECT * FROM runs WHERE status = 'VERIFIED' ORDER BY updated_at_ms DESC LIMIT ?1",
        )
        .bind(limit as i64)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows.into_iter().map(room_from).collect())
    }

    // ------------------------------------------------------------------ leases

    /// Atomically claim one due room.
    ///
    /// The `UPDATE … WHERE run_id = (SELECT …)` shape is what makes two workers racing on the same
    /// row safe: SQLite serialises the write, and the loser's subquery finds nothing left to take.
    /// A room is due when it is queued or running, its wake time has passed (or is unset), and no
    /// live lease holds it — which is also the crash-recovery path, because a dead worker's lease
    /// simply expires.
    pub async fn claim_due(
        &self,
        worker: &str,
        now_ms: i64,
        lease_ms: i64,
    ) -> Result<Option<RoomRow>, sqlx::Error> {
        let row = sqlx::query(
            "UPDATE runs SET
                lease_owner = ?1,
                lease_expires_at_ms = ?2,
                attempt_count = attempt_count + 1,
                status = 'RUNNING'
              WHERE run_id = (
                SELECT run_id FROM runs
                 WHERE room_id IS NOT NULL
                   AND status IN ('QUEUED', 'RUNNING')
                   AND (lease_expires_at_ms IS NULL OR lease_expires_at_ms <= ?3)
                   AND (next_wake_at_ms IS NULL OR next_wake_at_ms <= ?3)
                 ORDER BY COALESCE(next_wake_at_ms, 0) ASC, created_at_ms ASC
                 LIMIT 1
              )
              RETURNING *",
        )
        .bind(worker)
        .bind(now_ms + lease_ms)
        .bind(now_ms)
        .fetch_optional(&self.pool)
        .await?;
        Ok(row.map(room_from))
    }

    /// Extend a lease this worker still holds. `false` means the lease was lost and the worker
    /// must stop: another worker has already taken the room.
    pub async fn renew_lease(
        &self,
        run_id: &str,
        worker: &str,
        now_ms: i64,
        lease_ms: i64,
    ) -> Result<bool, sqlx::Error> {
        let result = sqlx::query(
            "UPDATE runs SET lease_expires_at_ms = ?3
              WHERE run_id = ?1 AND lease_owner = ?2",
        )
        .bind(run_id)
        .bind(worker)
        .bind(now_ms + lease_ms)
        .execute(&self.pool)
        .await?;
        Ok(result.rows_affected() == 1)
    }

    /// Give the room back: persist the state, set the wake time, and drop the lease.
    pub async fn park(
        &self,
        run_id: &str,
        status: &str,
        next_wake_at_ms: Option<i64>,
        now_ms: i64,
    ) -> Result<(), sqlx::Error> {
        sqlx::query(
            "UPDATE runs SET
                status = ?2,
                next_wake_at_ms = ?3,
                lease_owner = NULL,
                lease_expires_at_ms = NULL,
                updated_at_ms = ?4
              WHERE run_id = ?1",
        )
        .bind(run_id)
        .bind(status)
        .bind(next_wake_at_ms)
        .bind(now_ms)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    /// Make a suspended or parked room due immediately. Called when a person answers, edits a
    /// field, or a device posts a result.
    pub async fn wake(&self, run_id: &str, now_ms: i64) -> Result<(), sqlx::Error> {
        sqlx::query(
            "UPDATE runs SET
                next_wake_at_ms = ?2,
                lease_expires_at_ms = NULL,
                status = CASE WHEN status IN ('SUSPENDED', 'QUEUED') THEN 'QUEUED' ELSE status END
              WHERE run_id = ?1",
        )
        .bind(run_id)
        .bind(now_ms)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    // -------------------------------------------------------------------- acl

    pub async fn grant(&self, room_id: &str, subject: &str, role: RoomRole) -> Result<(), sqlx::Error> {
        sqlx::query(
            "INSERT INTO room_acl (room_id, subject, role) VALUES (?1, ?2, ?3)
             ON CONFLICT(room_id, subject) DO UPDATE SET role = excluded.role",
        )
        .bind(room_id)
        .bind(subject)
        .bind(role.label())
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    /// The role a subject holds on a room, if any.
    pub async fn role_for(&self, room_id: &str, subject: &str) -> Result<Option<RoomRole>, sqlx::Error> {
        let row = sqlx::query("SELECT role FROM room_acl WHERE room_id = ?1 AND subject = ?2")
            .bind(room_id)
            .bind(subject)
            .fetch_optional(&self.pool)
            .await?;
        Ok(row.and_then(|row| RoomRole::parse(row.get::<String, _>("role").as_str())))
    }

    // -------------------------------------------------------------- callbacks

    /// Record a person's or a device's answer. It is a row, not a channel message, so an answer
    /// that arrives while no worker is running survives until one claims the room.
    pub async fn put_callback(
        &self,
        run_id: &str,
        coord: &str,
        payload: &str,
        now_ms: i64,
    ) -> Result<(), sqlx::Error> {
        sqlx::query(
            "INSERT INTO room_callbacks (run_id, coord, payload, at_ms) VALUES (?1, ?2, ?3, ?4)
             ON CONFLICT(run_id, coord) DO UPDATE SET payload = excluded.payload, at_ms = excluded.at_ms",
        )
        .bind(run_id)
        .bind(coord)
        .bind(payload)
        .bind(now_ms)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    /// Every answer waiting for this room, oldest first.
    pub async fn pending_callbacks(
        &self,
        run_id: &str,
    ) -> Result<Vec<(String, String)>, sqlx::Error> {
        let rows = sqlx::query(
            "SELECT coord, payload FROM room_callbacks WHERE run_id = ?1 ORDER BY at_ms ASC",
        )
        .bind(run_id)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows
            .into_iter()
            .map(|row| (row.get("coord"), row.get("payload")))
            .collect())
    }

    pub async fn clear_callback(&self, run_id: &str, coord: &str) -> Result<(), sqlx::Error> {
        sqlx::query("DELETE FROM room_callbacks WHERE run_id = ?1 AND coord = ?2")
            .bind(run_id)
            .bind(coord)
            .execute(&self.pool)
            .await?;
        Ok(())
    }

    // ------------------------------------------------------------------ blobs
    pub async fn put_blob(
        &self,
        digest: &str,
        room_id: &str,
        ciphertext: &[u8],
        content_type: &str,
        now_ms: i64,
    ) -> Result<(), sqlx::Error> {
        sqlx::query(
            "INSERT INTO room_blobs (digest, room_id, ciphertext, content_type, created_at_ms)
             VALUES (?1, ?2, ?3, ?4, ?5)
             ON CONFLICT(digest) DO NOTHING",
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

    pub async fn get_blob(
        &self,
        digest: &str,
        room_id: &str,
    ) -> Result<Option<(Vec<u8>, String)>, sqlx::Error> {
        let row = sqlx::query(
            "SELECT ciphertext, content_type FROM room_blobs WHERE digest = ?1 AND room_id = ?2",
        )
        .bind(digest)
        .bind(room_id)
        .fetch_optional(&self.pool)
        .await?;
        Ok(row.map(|row| {
            (
                row.get::<Vec<u8>, _>("ciphertext"),
                row.get::<String, _>("content_type"),
            )
        }))
    }

    // --------------------------------------------------------------- registry

    pub async fn upsert_manifest(&self, row: &ManifestRow) -> Result<(), sqlx::Error> {
        sqlx::query(
            "INSERT INTO registry_manifests (origin, manifest_url, issuer, jws, fetched_at_ms)
             VALUES (?1, ?2, ?3, ?4, ?5)
             ON CONFLICT(origin) DO UPDATE SET
                manifest_url = excluded.manifest_url,
                issuer = excluded.issuer,
                jws = excluded.jws,
                fetched_at_ms = excluded.fetched_at_ms",
        )
        .bind(&row.origin)
        .bind(&row.manifest_url)
        .bind(&row.issuer)
        .bind(&row.jws)
        .bind(row.fetched_at_ms)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    /// Replace the asset index for one origin.
    pub async fn replace_assets(
        &self,
        origin: &str,
        assets: &[(String, String, String)],
    ) -> Result<(), sqlx::Error> {
        sqlx::query("DELETE FROM registry_assets WHERE origin = ?1")
            .bind(origin)
            .execute(&self.pool)
            .await?;
        for (url, digest, kind) in assets {
            sqlx::query(
                "INSERT INTO registry_assets (url, origin, sha256, kind) VALUES (?1, ?2, ?3, ?4)
                 ON CONFLICT(url) DO UPDATE SET sha256 = excluded.sha256, kind = excluded.kind",
            )
            .bind(url)
            .bind(origin)
            .bind(digest)
            .bind(kind)
            .execute(&self.pool)
            .await?;
        }
        Ok(())
    }

    pub async fn manifests(&self) -> Result<Vec<ManifestRow>, sqlx::Error> {
        let rows = sqlx::query("SELECT * FROM registry_manifests ORDER BY fetched_at_ms DESC")
            .fetch_all(&self.pool)
            .await?;
        Ok(rows
            .into_iter()
            .map(|row| ManifestRow {
                origin: row.get("origin"),
                manifest_url: row.get("manifest_url"),
                issuer: row.get("issuer"),
                jws: row.get("jws"),
                fetched_at_ms: row.get("fetched_at_ms"),
            })
            .collect())
    }

    pub async fn asset_count(&self, origin: &str) -> Result<i64, sqlx::Error> {
        let row = sqlx::query("SELECT COUNT(*) AS n FROM registry_assets WHERE origin = ?1")
            .bind(origin)
            .fetch_one(&self.pool)
            .await?;
        Ok(row.get("n"))
    }

    pub async fn upsert_procedure(&self, row: &ProcedureRow) -> Result<(), sqlx::Error> {
        sqlx::query(
            "INSERT INTO registry_procedures
                (procedure_id, goal_uri, url, origin, stage, availability, p95_latency_ms,
                 human_override_rate, rollback_rate, updated_at_ms)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10)
             ON CONFLICT(procedure_id) DO UPDATE SET
                goal_uri = excluded.goal_uri,
                url = excluded.url,
                origin = excluded.origin,
                stage = excluded.stage,
                availability = excluded.availability,
                p95_latency_ms = excluded.p95_latency_ms,
                human_override_rate = excluded.human_override_rate,
                rollback_rate = excluded.rollback_rate,
                updated_at_ms = excluded.updated_at_ms",
        )
        .bind(&row.procedure_id)
        .bind(&row.goal_uri)
        .bind(&row.url)
        .bind(&row.origin)
        .bind(&row.stage)
        .bind(row.availability)
        .bind(row.p95_latency_ms)
        .bind(row.human_override_rate)
        .bind(row.rollback_rate)
        .bind(row.updated_at_ms)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    pub async fn procedures_for_goal(
        &self,
        goal_uri: &str,
    ) -> Result<Vec<ProcedureRow>, sqlx::Error> {
        let rows = sqlx::query(
            "SELECT * FROM registry_procedures WHERE goal_uri = ?1 ORDER BY procedure_id ASC",
        )
        .bind(goal_uri)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows
            .into_iter()
            .map(|row| ProcedureRow {
                procedure_id: row.get("procedure_id"),
                goal_uri: row.get("goal_uri"),
                url: row.get("url"),
                origin: row.get("origin"),
                stage: row.get("stage"),
                availability: row.get("availability"),
                p95_latency_ms: row.get("p95_latency_ms"),
                human_override_rate: row.get("human_override_rate"),
                rollback_rate: row.get("rollback_rate"),
                updated_at_ms: row.get("updated_at_ms"),
            })
            .collect())
    }

    /// Record fee volume that actually settled, for one buyer and one procedure.
    ///
    /// The buyer id must be the payment-verified account, not a run id: `TaskRank`'s anti-Sybil
    /// cap counts distinct *buyers*, so a caller that passes a fresh id per run defeats it.
    pub async fn record_settlement(
        &self,
        procedure_id: &str,
        buyer_id: &str,
        amount_inr: f64,
        now_ms: i64,
    ) -> Result<(), sqlx::Error> {
        sqlx::query(
            "INSERT INTO registry_settlements (procedure_id, buyer_id, amount_inr, settled_at_ms)
             VALUES (?1, ?2, ?3, ?4)",
        )
        .bind(procedure_id)
        .bind(buyer_id)
        .bind(amount_inr)
        .bind(now_ms)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    /// `buyer -> settled fee` for one procedure, already summed across runs.
    pub async fn buyer_volumes(
        &self,
        procedure_id: &str,
    ) -> Result<Vec<(String, f64)>, sqlx::Error> {
        let rows = sqlx::query(
            "SELECT buyer_id, SUM(amount_inr) AS volume
             FROM registry_settlements WHERE procedure_id = ?1
             GROUP BY buyer_id ORDER BY buyer_id ASC",
        )
        .bind(procedure_id)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows
            .into_iter()
            .map(|row| (row.get("buyer_id"), row.get("volume")))
            .collect())
    }
}

/// Add the room columns to a `runs` table created before they existed.
async fn ensure_room_columns(pool: &SqlitePool) -> Result<(), sqlx::Error> {
    let rows = sqlx::query("PRAGMA table_info(runs)").fetch_all(pool).await?;
    let mut columns: Vec<String> = rows
        .iter()
        .map(|row| row.get::<String, _>("name"))
        .collect();

    for (name, kind) in ROOM_COLUMNS {
        if !columns.iter().any(|column| column == name) {
            sqlx::query(&format!("ALTER TABLE runs ADD COLUMN {name} {kind}"))
                .execute(pool)
                .await?;
            columns.push(name.to_string());
        }
    }
    Ok(())
}

fn room_from(row: sqlx::sqlite::SqliteRow) -> RoomRow {
    RoomRow {
        run_id: row.get("run_id"),
        procedure_text: row.get("procedure_text"),
        goal_text: row.get("goal_text"),
        workspace_html: row.get("workspace_html"),
        status: row.get("status"),
        hybrid: row.get::<i64, _>("hybrid") != 0,
        procedure_id: row.get("procedure_id"),
        goal_uri: row.get("goal_uri"),
        created_at_ms: row.get("created_at_ms"),
        updated_at_ms: row.get("updated_at_ms"),
        room_id: row.get("room_id"),
        current_revision: row.try_get("current_revision").unwrap_or(0),
        inputs_json: row.get("inputs_json"),
        outputs_json: row.get("outputs_json"),
        escrow_locked_inr: row.get("escrow_locked_inr"),
        escrow_spent_inr: row.get("escrow_spent_inr"),
        lease_owner: row.get("lease_owner"),
        lease_expires_at_ms: row.get("lease_expires_at_ms"),
        next_wake_at_ms: row.get("next_wake_at_ms"),
        attempt_count: row.try_get("attempt_count").unwrap_or(0),
        last_error: row.get("last_error"),
        webhook_url: row.get("webhook_url"),
        owner_id: row.get("owner_id"),
        tenant_id: row.get("tenant_id"),
        parent_room_id: row.get("parent_room_id"),
        goal_id: row.get("goal_id"),
    }
}
