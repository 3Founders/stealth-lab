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
use std::time::Duration;

use sqlx::sqlite::{
    SqliteConnectOptions, SqliteJournalMode, SqlitePool, SqlitePoolOptions, SqliteSynchronous,
};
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
    lease_epoch         INTEGER NOT NULL DEFAULT 0,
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

-- Sealed blob bytes for a standalone kernel (no Postgres, no object storage). The hosted
-- deployment does not use this table: there the bytes live in object storage indexed by
-- `raw_objects`, and authorization lives in Postgres `room_blobs` (db/250). Same name, different
-- job — this one is the bytes, that one is the permission.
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
    callback_id TEXT,
    expires_at_ms INTEGER,
    answered_at_ms INTEGER,
    consumed_at_ms INTEGER,
    PRIMARY KEY (run_id, coord)
);

-- Counterexamples: the SQLite mirror of db/258 `step_refutations`, for a standalone kernel. Append
-- only: a refutation is a fact, so nothing here is ever updated.
CREATE TABLE IF NOT EXISTS step_refutations (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id        TEXT NOT NULL,
    room_id       TEXT,
    coord         TEXT NOT NULL,
    code          TEXT NOT NULL,
    outcome       TEXT NOT NULL CHECK (outcome IN ('failed', 'unknown')),
    violated      TEXT NOT NULL,
    read_set      TEXT NOT NULL DEFAULT '[]',
    value_json    TEXT NOT NULL DEFAULT '{}',
    minimal       INTEGER NOT NULL DEFAULT 0,
    module_digest TEXT,
    detail        TEXT NOT NULL DEFAULT '',
    at_ms         INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_step_refutations_run ON step_refutations (run_id, at_ms DESC);

-- Slice 27: Observability spans (scalar hot columns + 2 narrow B-Tree indexes, no GIN).
CREATE TABLE IF NOT EXISTS room_spans (
    span_id         TEXT PRIMARY KEY,
    trace_id        TEXT NOT NULL,
    parent_span_id  TEXT,
    room_id         TEXT NOT NULL,
    step_coord      TEXT,
    executor        TEXT NOT NULL,
    start_ms        INTEGER NOT NULL,
    end_ms          INTEGER NOT NULL,
    cost_inr        REAL NOT NULL DEFAULT 0.0,
    input_tokens    INTEGER NOT NULL DEFAULT 0,
    output_tokens   INTEGER NOT NULL DEFAULT 0,
    status          TEXT NOT NULL DEFAULT 'ok',
    payload_json    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_room_spans_trace ON room_spans (trace_id, start_ms ASC);
CREATE INDEX IF NOT EXISTS idx_room_spans_room ON room_spans (room_id, start_ms ASC);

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
    settled_at_ms   INTEGER NOT NULL,
    -- The room this settlement is derived from. The product's `room_settlements` is the row of
    -- record for money; this table stays derived, and (room_id) is what makes a retried call a
    -- no-op instead of a second row (docs/blinkit/slice05spec.md 3.3).
    room_id         TEXT
);

CREATE INDEX IF NOT EXISTS registry_settlements_procedure
    ON registry_settlements (procedure_id);

-- ---------------------------------------------------------------- Milestone 7
--
-- `goals` is the kernel's own copy of the product's `goals` table. The product's lives in
-- Postgres and is *read* through `HypertextStore` (repo.rs); a standalone kernel has no Postgres,
-- so a minted problem's contract is stored here, with the same column names, and `problem_bank`
-- points at it. Writing to the product's table instead is a deployment choice, not a schema one.
CREATE TABLE IF NOT EXISTS goals (
    id              TEXT PRIMARY KEY,
    tenant_id       TEXT,
    owner_id        TEXT,
    title           TEXT NOT NULL,
    body_md         TEXT NOT NULL,
    source_bb_uri   TEXT,
    created_at_ms   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS knowledge_sources (
    source_id       TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL,
    source_bb_uri   TEXT NOT NULL,
    title           TEXT NOT NULL,
    mime_type       TEXT NOT NULL,
    sensitivity     TEXT NOT NULL,
    chunk_count     INTEGER NOT NULL DEFAULT 0,
    embedding_model TEXT NOT NULL,
    created_at_ms   INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS knowledge_sources_tenant
    ON knowledge_sources (tenant_id, created_at_ms);

CREATE TABLE IF NOT EXISTS knowledge_chunks (
    chunk_id        TEXT PRIMARY KEY,
    source_id       TEXT NOT NULL,
    tenant_id       TEXT NOT NULL,
    source_bb_uri   TEXT NOT NULL,
    sensitivity     TEXT NOT NULL,
    chunk_index     INTEGER NOT NULL,
    locator         TEXT NOT NULL,
    content_text    TEXT NOT NULL,
    -- A JSON array of f32. Portable across SQLite and Postgres with no native extension, and a
    -- chunk set that fits in memory is what a tenant's knowledge base is at this size.
    embedding_json  TEXT NOT NULL,
    metadata_json   TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS knowledge_chunks_tenant
    ON knowledge_chunks (tenant_id, source_id);

CREATE UNIQUE INDEX IF NOT EXISTS knowledge_chunks_source_index
    ON knowledge_chunks (source_id, chunk_index);

CREATE TABLE IF NOT EXISTS problem_bank (
    problem_id               TEXT PRIMARY KEY,
    tenant_id                TEXT NOT NULL,
    goal_id                  TEXT NOT NULL,
    title                    TEXT NOT NULL,
    summary                  TEXT NOT NULL,
    difficulty_tier          TEXT NOT NULL,
    source_bb_uri            TEXT,
    fixture_workspace_bb_uri TEXT,
    created_from_room_id     TEXT,
    reference_proce_id       TEXT,
    bounty_inr               REAL NOT NULL DEFAULT 0.0,
    attempt_count            INTEGER NOT NULL DEFAULT 0,
    pass_count               INTEGER NOT NULL DEFAULT 0,
    -- The ground truth an attempt is graded against: `{"field": value, ...}`. A column the spec
    -- does not list, because a grader needs the answer somewhere and the `.goal` is public.
    pinned_json              TEXT,
    created_at_ms            INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS problem_bank_tenant
    ON problem_bank (tenant_id, difficulty_tier, created_at_ms);

-- ---------------------------------------------------------------- Slice 22: CQRS, Revisions, Events, Step Journal
CREATE TABLE IF NOT EXISTS room_state (
    run_id            TEXT PRIMARY KEY,
    schema_version    INTEGER NOT NULL DEFAULT 2,
    current_revision  INTEGER NOT NULL DEFAULT 1,
    lease_epoch       INTEGER NOT NULL DEFAULT 0,
    status            TEXT NOT NULL,
    tree_hash         TEXT NOT NULL DEFAULT '',
    state_json        TEXT NOT NULL,
    updated_at_ms     INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS room_revisions (
    run_id              TEXT NOT NULL,
    revision            INTEGER NOT NULL,
    schema_version      INTEGER NOT NULL DEFAULT 2,
    parent_revision     INTEGER,
    step_coord          TEXT,
    tree_hash           TEXT NOT NULL DEFAULT '',
    diff_json           TEXT,
    workspace_tree_json TEXT NOT NULL DEFAULT '{}',
    fields_index_json   TEXT NOT NULL DEFAULT '[]',
    snapshot_json       TEXT NOT NULL,
    created_at_ms       INTEGER NOT NULL,
    PRIMARY KEY (run_id, revision)
);

CREATE TABLE IF NOT EXISTS room_kernel_events (
    global_seq      INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          TEXT NOT NULL,
    revision        INTEGER NOT NULL,
    lease_epoch     INTEGER NOT NULL DEFAULT 0,
    event_type      TEXT NOT NULL,
    schema_version  INTEGER NOT NULL DEFAULT 2,
    payload_json    TEXT NOT NULL DEFAULT '{}',
    created_at_ms   INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_room_kernel_events_run ON room_kernel_events (run_id, global_seq);

CREATE TABLE IF NOT EXISTS room_step_journal (
    run_id          TEXT NOT NULL,
    step_coord      TEXT NOT NULL,
    attempt         INTEGER NOT NULL DEFAULT 1,
    sub_seq         INTEGER NOT NULL,
    lease_epoch     INTEGER NOT NULL DEFAULT 0,
    kind            TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    input_digest    TEXT NOT NULL DEFAULT '',
    tree_hash       TEXT NOT NULL DEFAULT '',
    payload_uri     TEXT NOT NULL DEFAULT '',
    payload_json    TEXT NOT NULL DEFAULT '{}',
    cost_inr        REAL NOT NULL DEFAULT 0.0,
    status          TEXT NOT NULL DEFAULT 'committed',
    created_at_ms   INTEGER NOT NULL,
    PRIMARY KEY (run_id, step_coord, attempt, sub_seq),
    UNIQUE (run_id, idempotency_key)
);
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
    ("lease_epoch", "INTEGER NOT NULL DEFAULT 0"),
    ("lease_expires_at_ms", "INTEGER"),
    ("next_wake_at_ms", "INTEGER"),
    ("attempt_count", "INTEGER NOT NULL DEFAULT 0"),
    ("last_error", "TEXT"),
    ("webhook_url", "TEXT"),
    ("owner_id", "TEXT"),
    ("tenant_id", "TEXT"),
    ("parent_room_id", "TEXT"),
    ("parent_coord", "TEXT"),
    ("goal_id", "TEXT"),
    ("purchase_id", "TEXT"),
    ("wrapped_dek", "TEXT"),
    ("retention_policy", "TEXT NOT NULL DEFAULT 'standard'"),
    ("shredded_at_ms", "INTEGER"),
];

/// Result of cryptographically shredding a run and its descendant child runs (Slice 25).
#[derive(Clone, Debug, serde::Serialize)]
pub struct ShredReport {
    pub run_ids: Vec<String>,
    pub room_keys: Vec<String>,
    pub shredded_at_ms: i64,
}

/// A room's status. Stored as text so a SQL query can filter on it.
pub const QUEUED: &str = "QUEUED";
pub const RUNNING: &str = "RUNNING";
pub const SUSPENDED: &str = "SUSPENDED";
/// A parent waiting on a child room. Neither running nor waiting on a person, and it holds no`r`n/// worker: the child wakes it when it finishes, with a slow re-check as the safety net.
pub const WAITING_CHILD: &str = "WAITING_CHILD";
/// A room parked on a product-side async tool job (S10 §3.2). The step holds its reservation and a
/// `tool:<job_id>` callback row; the product's bridge posts the result back to the kernel.
///
/// The product's `way_runs_status_check` has no `waiting_tool_job`, so the *row* is written as
/// `suspended` (parked, therefore not claimable) and the API derives `WAITING_TOOL_JOB` from the open
/// callback. That keeps a schema this lane does not own frozen while the wire contract is exact.
pub const WAITING_TOOL_JOB: &str = "WAITING_TOOL_JOB";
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

/// The fence a worker carries for the room it holds.
///
/// `owner` says who, `epoch` says *which claim*. The epoch is a monotonic integer that the claim
/// increments, and every write the worker makes carries both:
///
/// ```sql
/// UPDATE way_runs SET ... WHERE id = $1 AND lease_owner = $2 AND lease_epoch = $3
/// ```
///
/// A timestamp cannot serve as the token: a worker paused past its lease wakes up with a clock that
/// still looks valid, and a renewal that committed in between makes its next write a serialisation
/// error rather than a clean refusal. The epoch makes "somebody else owns this now" a fact the
/// database states, not one the worker infers.
///
/// The fence is deliberately **not** a task-local. `pg_fenced_lease` puts it in a `task_local` and
/// warns that a `tokio::spawn`ed task escapes it; here it is an ordinary argument, so a write that
/// forgot it does not compile.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Lease {
    pub owner: String,
    pub epoch: i64,
}

impl Lease {
    pub fn new(owner: impl Into<String>, epoch: i64) -> Self {
        Self {
            owner: owner.into(),
            epoch,
        }
    }
}

/// Why a store call failed.
///
/// `LeaseLost` is not an I/O error and must not be retried: the room belongs to another worker now,
/// and the correct response is to stop writing. Keeping it a distinct variant is what lets the
/// worker tell "the database is down" (retry) from "I am stale" (stop).
#[derive(Debug)]
pub enum RoomStoreError {
    /// The fence matched no row: another worker claimed the room.
    LeaseLost {
        run_id: String,
        owner: String,
        epoch: i64,
    },
    Db(sqlx::Error),
}

impl std::fmt::Display for RoomStoreError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            RoomStoreError::LeaseLost {
                run_id,
                owner,
                epoch,
            } => write!(
                f,
                "lease lost for {run_id}: {owner} at epoch {epoch} no longer owns the room"
            ),
            RoomStoreError::Db(error) => write!(f, "{error}"),
        }
    }
}

impl std::error::Error for RoomStoreError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            RoomStoreError::LeaseLost { .. } => None,
            RoomStoreError::Db(error) => Some(error),
        }
    }
}

impl From<sqlx::Error> for RoomStoreError {
    fn from(error: sqlx::Error) -> Self {
        RoomStoreError::Db(error)
    }
}

impl RoomStoreError {
    pub fn is_lease_lost(&self) -> bool {
        matches!(self, RoomStoreError::LeaseLost { .. })
    }
}

pub type RoomResult<T> = Result<T, RoomStoreError>;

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
    /// The claim's fence token. Incremented by every `claim_due`; carried by every worker write.
    pub lease_epoch: i64,
    pub lease_expires_at_ms: Option<i64>,
    pub next_wake_at_ms: Option<i64>,
    pub attempt_count: i64,
    pub last_error: Option<String>,
    pub webhook_url: Option<String>,
    pub owner_id: Option<String>,
    pub tenant_id: Option<String>,
    pub parent_room_id: Option<String>,
    /// The step that spawned this room. With `parent_room_id` it is the unique key of a child
    /// (`uq_way_run_child`), so a retried spawn finds the child instead of minting a second one.
    pub parent_coord: Option<String>,
    pub goal_id: Option<String>,
    /// The product's purchase this room was opened for. One room per purchase: a retried or concurrent start
    /// must land on the room that already exists, not mint a second one.
    pub purchase_id: Option<String>,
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

/// A `.goal` contract the problem bank minted. The product's table is in Postgres; this is the
/// kernel's own copy, used when no Postgres is configured.
#[derive(Clone, Debug)]
pub struct GoalRow {
    pub id: String,
    pub tenant_id: Option<String>,
    pub owner_id: Option<String>,
    pub title: String,
    pub body_md: String,
    pub source_bb_uri: Option<String>,
    pub created_at_ms: i64,
}

/// One ingested knowledge blob and the model that embedded it.
#[derive(Clone, Debug)]
pub struct KnowledgeSourceRow {
    pub source_id: String,
    pub tenant_id: String,
    pub source_bb_uri: String,
    pub title: String,
    pub mime_type: String,
    pub sensitivity: String,
    pub chunk_count: i64,
    pub embedding_model: String,
    pub created_at_ms: i64,
}

/// One embedded chunk. The vector is stored as JSON so the same row works in SQLite and Postgres.
#[derive(Clone, Debug)]
pub struct KnowledgeChunkRow {
    pub chunk_id: String,
    pub source_id: String,
    pub tenant_id: String,
    pub source_bb_uri: String,
    pub sensitivity: String,
    pub chunk_index: i64,
    pub locator: String,
    pub content_text: String,
    pub embedding_json: String,
    pub metadata_json: String,
}

/// One problem in the bank: a `goals` row plus the fixture and the scoreboard.
#[derive(Clone, Debug)]
pub struct ProblemRow {
    pub problem_id: String,
    pub tenant_id: String,
    pub goal_id: String,
    pub title: String,
    pub summary: String,
    pub difficulty_tier: String,
    pub source_bb_uri: Option<String>,
    pub fixture_workspace_bb_uri: Option<String>,
    pub created_from_room_id: Option<String>,
    pub reference_proce_id: Option<String>,
    pub bounty_inr: f64,
    pub attempt_count: i64,
    pub pass_count: i64,
    pub pinned_json: Option<String>,
    pub created_at_ms: i64,
}

impl Db {
    pub async fn open(path: &Path) -> Result<Self, sqlx::Error> {
        let options = SqliteConnectOptions::new()
            .filename(path)
            .create_if_missing(true)
            .journal_mode(SqliteJournalMode::Wal)
            .busy_timeout(Duration::from_secs(5))
            .synchronous(SqliteSynchronous::Normal)
            .foreign_keys(true);
        let pool = SqlitePoolOptions::new()
            .max_connections(12)
            .connect_with(options)
            .await?;
        sqlx::query(SCHEMA).execute(&pool).await?;
        ensure_room_columns(&pool).await?;
        ensure_callback_columns(&pool).await?;
        ensure_settlement_columns(&pool).await?;
        Ok(Self { pool })
    }

    pub fn pool(&self) -> &SqlitePool {
        &self.pool
    }

    /// Insert a room, unless its purchase already has one. `Ok(false)` means the purchase was already spent on a
    /// room, which the caller answers with that room instead of minting a second.
    pub async fn insert(&self, row: &RoomRow) -> Result<bool, sqlx::Error> {
        let result = sqlx::query(
            "INSERT INTO runs (
                run_id, procedure_text, goal_text, workspace_html, status, hybrid,
                procedure_id, goal_uri, created_at_ms, updated_at_ms,
                room_id, current_revision, inputs_json, outputs_json,
                escrow_locked_inr, escrow_spent_inr, lease_owner, lease_expires_at_ms,
                next_wake_at_ms, attempt_count, last_error, webhook_url,
                owner_id, tenant_id, parent_room_id, parent_coord, goal_id, purchase_id
             ) VALUES (
                ?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10,
                ?11, ?12, ?13, ?14, ?15, ?16, ?17, ?18, ?19, ?20, ?21, ?22, ?23, ?24, ?25, ?26, ?27, ?28
             )
             ON CONFLICT (purchase_id) DO NOTHING",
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
        .bind(&row.parent_coord)
        .bind(&row.goal_id)
        .bind(&row.purchase_id)
        .execute(&self.pool)
        .await?;
        Ok(result.rows_affected() > 0)
    }

    /// The room a purchase already opened, if any.
    pub async fn load_by_purchase(
        &self,
        purchase_id: &str,
    ) -> Result<Option<RoomRow>, sqlx::Error> {
        let row = sqlx::query("SELECT * FROM runs WHERE purchase_id = ?1")
            .bind(purchase_id)
            .fetch_optional(&self.pool)
            .await?;
        Ok(row.map(room_from))
    }

    /// Persist the document and the room's own view of it.
    ///
    /// Fenced: the write only lands if this worker still holds the room at this epoch. A zero-row
    /// update is `LeaseLost`, not a silent no-op, because a stale worker must stop rather than
    /// keep believing it is running the room.
    #[allow(clippy::too_many_arguments)]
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
        lease: &Lease,
    ) -> RoomResult<()> {
        let result = sqlx::query(
            "UPDATE runs SET
                workspace_html = ?2,
                status = ?3,
                current_revision = ?4,
                outputs_json = COALESCE(?5, outputs_json),
                escrow_locked_inr = ?6,
                escrow_spent_inr = ?7,
                last_error = ?8,
                updated_at_ms = ?9,
                attempt_count = 0
              WHERE run_id = ?1 AND lease_owner = ?10 AND lease_epoch = ?11",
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
        .bind(&lease.owner)
        .bind(lease.epoch)
        .execute(&self.pool)
        .await?;
        fenced(result.rows_affected(), run_id, lease)
    }

    pub async fn save_workspace(
        &self,
        run_id: &str,
        html: &str,
        status: &str,
        now_ms: i64,
        lease: &Lease,
    ) -> RoomResult<()> {
        let result = sqlx::query(
            "UPDATE runs SET workspace_html = ?2, status = ?3, updated_at_ms = ?4
              WHERE run_id = ?1 AND lease_owner = ?5 AND lease_epoch = ?6",
        )
        .bind(run_id)
        .bind(html)
        .bind(status)
        .bind(now_ms)
        .bind(&lease.owner)
        .bind(lease.epoch)
        .execute(&self.pool)
        .await?;
        fenced(result.rows_affected(), run_id, lease)
    }

    /// A write by somebody who is not the worker. Lands only while no worker owns the room.
    #[allow(clippy::too_many_arguments)]
    pub async fn save_room_state_unleased(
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
        let result = sqlx::query(
            "UPDATE runs SET
                workspace_html = ?2,
                status = ?3,
                current_revision = ?4,
                outputs_json = COALESCE(?5, outputs_json),
                escrow_locked_inr = ?6,
                escrow_spent_inr = ?7,
                last_error = ?8,
                updated_at_ms = ?9
              WHERE run_id = ?1 AND lease_owner IS NULL",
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
        Ok(result.rows_affected() == 1)
    }

    pub async fn save_workspace_unleased(
        &self,
        run_id: &str,
        html: &str,
        status: &str,
        now_ms: i64,
    ) -> Result<bool, sqlx::Error> {
        let result = sqlx::query(
            "UPDATE runs SET workspace_html = ?2, status = ?3, updated_at_ms = ?4
              WHERE run_id = ?1 AND lease_owner IS NULL",
        )
        .bind(run_id)
        .bind(html)
        .bind(status)
        .bind(now_ms)
        .execute(&self.pool)
        .await?;
        Ok(result.rows_affected() == 1)
    }

    /// A device's result: the same row a person's answer writes, without a token.
    pub async fn put_callback(
        &self,
        run_id: &str,
        coord: &str,
        payload: &str,
        now_ms: i64,
    ) -> Result<bool, sqlx::Error> {
        let result = sqlx::query(
            "UPDATE room_callbacks SET payload = ?3, at_ms = ?4, answered_at_ms = ?4
              WHERE run_id = ?1 AND coord = ?2
                AND answered_at_ms IS NULL AND consumed_at_ms IS NULL",
        )
        .bind(run_id)
        .bind(coord)
        .bind(payload)
        .bind(now_ms)
        .execute(&self.pool)
        .await?;
        Ok(result.rows_affected() == 1)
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

    /// Create a child room, idempotently: `uq_run_child` makes `(parent, coord)` unique, so a
    /// retried spawn answers with the child that already exists.
    pub async fn create_child(&self, row: &RoomRow) -> Result<RoomRow, sqlx::Error> {
        sqlx::query(
            "INSERT INTO runs (
                run_id, procedure_text, goal_text, workspace_html, status, hybrid,
                procedure_id, goal_uri, created_at_ms, updated_at_ms,
                room_id, current_revision, inputs_json, outputs_json,
                escrow_locked_inr, escrow_spent_inr, lease_owner, lease_expires_at_ms,
                next_wake_at_ms, attempt_count, last_error, webhook_url,
                owner_id, tenant_id, parent_room_id, parent_coord, goal_id, purchase_id
             ) VALUES (
                ?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10,
                ?11, ?12, ?13, ?14, ?15, ?16, ?17, ?18, ?19, ?20, ?21, ?22, ?23, ?24, ?25, ?26, ?27, ?28
             )
             ON CONFLICT DO NOTHING",
        )
        .bind(&row.run_id)
        .bind(&row.procedure_text)
        .bind(&row.goal_text)
        .bind(&row.workspace_html)
        .bind(&row.status)
        .bind(row.hybrid as i64)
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
        .bind(&row.parent_coord)
        .bind(&row.goal_id)
        .bind(&row.purchase_id)
        .execute(&self.pool)
        .await?;
        let existing = sqlx::query(
            "SELECT * FROM runs WHERE parent_room_id = ?1 AND parent_coord = ?2",
        )
        .bind(&row.parent_room_id)
        .bind(&row.parent_coord)
        .fetch_optional(&self.pool)
        .await?
        .ok_or(sqlx::Error::RowNotFound)?;
        Ok(room_from(existing))
    }

    /// The children of a room, oldest first.
    pub async fn children(&self, room_id: &str) -> Result<Vec<RoomRow>, sqlx::Error> {
        let rows = sqlx::query("SELECT * FROM runs WHERE parent_room_id = ?1 ORDER BY created_at_ms ASC")
            .bind(room_id)
            .fetch_all(&self.pool)
            .await?;
        Ok(rows.into_iter().map(room_from).collect())
    }

    /// Rooms a restarted server should pick up again.
    pub async fn unfinished(&self) -> Result<Vec<RoomRow>, sqlx::Error> {
        let rows = sqlx::query(
            "SELECT * FROM runs WHERE status IN ('QUEUED', 'RUNNING', 'SUSPENDED', 'WAITING_CHILD')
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

    // ------------------------------------------------------------- refutations

    /// Append the counterexamples the engine produced. Nothing is ever updated: a refutation is a
    /// fact, and a fact that can be rewritten is not evidence.
    pub async fn put_refutations(
        &self,
        run_id: &str,
        room_id: &str,
        refutations: &[htn_core::Refutation],
        now_ms: i64,
    ) -> Result<(), sqlx::Error> {
        for refutation in refutations {
            let read_set = serde_json::to_string(&refutation.read_set).unwrap_or_else(|_| "[]".into());
            let values = serde_json::to_string(&refutation.values).unwrap_or_else(|_| "{}".into());
            sqlx::query(
                "INSERT INTO step_refutations
                    (run_id, room_id, coord, code, outcome, violated, read_set, value_json, minimal,
                     module_digest, detail, at_ms)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)",
            )
            .bind(run_id)
            .bind(room_id)
            .bind(&refutation.coord)
            .bind(&refutation.code)
            .bind(refutation.outcome.as_str())
            .bind(&refutation.violated)
            .bind(read_set)
            .bind(values)
            .bind(if refutation.minimal { 1i64 } else { 0 })
            .bind(refutation.module_digest.as_deref())
            .bind(&refutation.detail)
            .bind(now_ms)
            .execute(&self.pool)
            .await?;
        }
        Ok(())
    }

    /// The counterexamples recorded for a run, oldest first.
    pub async fn refutations(
        &self,
        run_id: &str,
    ) -> Result<Vec<htn_core::Refutation>, sqlx::Error> {
        let rows = sqlx::query(
            "SELECT coord, code, outcome, violated, read_set, value_json, minimal, module_digest, detail
               FROM step_refutations WHERE run_id = ?1 ORDER BY id ASC",
        )
        .bind(run_id)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows.into_iter().map(refutation_from_sqlite).collect())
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
        // A pause whose callback carries a TTL and was never answered is queued, not failed here:
        // failing a step is the engine's job (it releases the hold, refunds and honours
        // `on_error`/`fallback`). The marker tells the worker why the room woke.
        sqlx::query(
            "UPDATE runs SET status = 'QUEUED', next_wake_at_ms = ?1, last_error = 'TTL_EXPIRED'
              WHERE status = 'SUSPENDED' AND room_id IS NOT NULL
                AND (lease_owner IS NULL
                     OR lease_expires_at_ms IS NULL
                     OR lease_expires_at_ms <= ?1)
                AND EXISTS (
                    SELECT 1 FROM room_callbacks c
                     WHERE c.run_id = runs.run_id
                       AND c.consumed_at_ms IS NULL AND c.answered_at_ms IS NULL
                       AND c.expires_at_ms IS NOT NULL AND c.expires_at_ms <= ?1)",
        )
        .bind(now_ms)
        .execute(&self.pool)
        .await?;

        // `lease_epoch = lease_epoch + 1` is the whole fence: the claim that wins is the only one
        // whose epoch any later write can match. The SQLite store has one process and one clock, so
        // the caller's `now_ms` is the database clock here; the Postgres store uses `now()`.
        let row = sqlx::query(
            "UPDATE runs SET
                lease_owner = ?1,
                lease_epoch = lease_epoch + 1,
                lease_expires_at_ms = ?2,
                attempt_count = attempt_count + 1,
                status = 'RUNNING'
              WHERE run_id = (
                SELECT run_id FROM runs
                 WHERE room_id IS NOT NULL
                   AND status IN ('QUEUED', 'RUNNING', 'WAITING_CHILD')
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

    /// Extend a lease this worker still holds. `Err(LeaseLost)` means another worker has already
    /// taken the room and this one must stop.
    pub async fn renew_lease(
        &self,
        run_id: &str,
        lease: &Lease,
        now_ms: i64,
        lease_ms: i64,
    ) -> RoomResult<()> {
        let result = sqlx::query(
            "UPDATE runs SET lease_expires_at_ms = ?2
              WHERE run_id = ?1 AND lease_owner = ?3 AND lease_epoch = ?4",
        )
        .bind(run_id)
        .bind(now_ms + lease_ms)
        .bind(&lease.owner)
        .bind(lease.epoch)
        .execute(&self.pool)
        .await?;
        fenced(result.rows_affected(), run_id, lease)
    }

    /// Give the room back: persist the state, set the wake time, and drop the lease.
    ///
    /// Fenced. A parked room must stay unclaimable by its own ex-owner, so the write is refused
    /// when the lease moved on — which is the case that matters, because the *other* worker is the
    /// one entitled to decide when this room sleeps.
    pub async fn park(
        &self,
        run_id: &str,
        status: &str,
        next_wake_at_ms: Option<i64>,
        now_ms: i64,
        lease: &Lease,
    ) -> RoomResult<()> {
        let result = sqlx::query(
            "UPDATE runs SET
                status = ?2,
                next_wake_at_ms = ?3,
                lease_owner = NULL,
                lease_expires_at_ms = NULL,
                updated_at_ms = ?4
              WHERE run_id = ?1 AND lease_owner = ?5 AND lease_epoch = ?6",
        )
        .bind(run_id)
        .bind(status)
        .bind(next_wake_at_ms)
        .bind(now_ms)
        .bind(&lease.owner)
        .bind(lease.epoch)
        .execute(&self.pool)
        .await?;
        fenced(result.rows_affected(), run_id, lease)
    }

    /// Make a suspended or parked room due immediately. Called when a person answers, edits a
    /// field, or a device posts a result.
    pub async fn wake(&self, run_id: &str, now_ms: i64) -> Result<(), sqlx::Error> {
        // The same fence as the Postgres store: a room a worker holds must not be made due underneath it.
        // Either id resolves, because a child room names its parent by the id a person sees.
        sqlx::query(
            "UPDATE runs SET
                next_wake_at_ms = ?2,
                lease_expires_at_ms = NULL,
                status = CASE WHEN status IN ('SUSPENDED', 'QUEUED') THEN 'QUEUED' ELSE status END
              WHERE (run_id = ?1 OR room_id = ?1) AND lease_owner IS NULL",
        )
        .bind(run_id)
        .bind(now_ms)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    // -------------------------------------------------------------------- acl

    pub async fn grant(
        &self,
        room_id: &str,
        subject: &str,
        role: RoomRole,
    ) -> Result<(), sqlx::Error> {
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
    pub async fn role_for(
        &self,
        room_id: &str,
        subject: &str,
    ) -> Result<Option<RoomRole>, sqlx::Error> {
        let row = sqlx::query("SELECT role FROM room_acl WHERE room_id = ?1 AND subject = ?2")
            .bind(room_id)
            .bind(subject)
            .fetch_optional(&self.pool)
            .await?;
        Ok(row.and_then(|row| RoomRole::parse(row.get::<String, _>("role").as_str())))
    }

    // -------------------------------------------------------------- callbacks

    /// Record that a step is suspended and what a valid answer must present.
    ///
    /// This is the row a restart reads. Before it existed, the callback token lived in
    /// `AppState.issued`, so a restarted process could not tell a valid answer from a forged one
    /// and answered `409` to the person it had just asked. `payload` stays empty until somebody
    /// answers, which is what separates "waiting" from "answered".
    pub async fn open_callback(
        &self,
        run_id: &str,
        coord: &str,
        callback_id: &str,
        expires_at_ms: Option<i64>,
        now_ms: i64,
    ) -> Result<(), sqlx::Error> {
        sqlx::query(
            // A suspension is a fresh ask, not a re-ask of the old answer: the payload is cleared and both markers
            // with it, so the step is waiting again whatever it held before. The old `WHERE consumed_at_ms IS NULL`
            // guard silently skipped a second suspension, leaving the row on the previous token.
            "INSERT INTO room_callbacks (run_id, coord, payload, at_ms, callback_id, expires_at_ms)
             VALUES (?1, ?2, '', ?3, ?4, ?5)
             ON CONFLICT(run_id, coord) DO UPDATE SET
                payload = '',
                at_ms = excluded.at_ms,
                callback_id = excluded.callback_id,
                expires_at_ms = excluded.expires_at_ms,
                answered_at_ms = NULL,
                consumed_at_ms = NULL",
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

    /// A person's answer. `false` means it was already answered (or the token is wrong), which the
    /// route turns into a `409` so a double submit cannot apply twice.
    pub async fn answer_callback(
        &self,
        run_id: &str,
        coord: &str,
        callback_id: &str,
        payload: &str,
        now_ms: i64,
    ) -> Result<bool, sqlx::Error> {
        let result = sqlx::query(
            "UPDATE room_callbacks SET payload = ?4, at_ms = ?5, answered_at_ms = ?5
              WHERE run_id = ?1 AND coord = ?2 AND callback_id = ?3
                AND answered_at_ms IS NULL AND consumed_at_ms IS NULL",
        )
        .bind(run_id)
        .bind(coord)
        .bind(callback_id)
        .bind(payload)
        .bind(now_ms)
        .execute(&self.pool)
        .await?;
        Ok(result.rows_affected() == 1)
    }

    /// Answers a worker has not applied yet, oldest first.
    pub async fn answered_callbacks(
        &self,
        run_id: &str,
    ) -> Result<Vec<(String, String, String)>, sqlx::Error> {
        let rows = sqlx::query(
            "SELECT coord, COALESCE(callback_id, '') AS callback_id, payload
               FROM room_callbacks
              WHERE run_id = ?1 AND consumed_at_ms IS NULL AND payload <> ''
              ORDER BY at_ms ASC",
        )
        .bind(run_id)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows
            .into_iter()
            .map(|row| {
                (
                    row.get::<String, _>("coord"),
                    row.get::<String, _>("callback_id"),
                    row.get::<String, _>("payload"),
                )
            })
            .collect())
    }

    /// Unanswered callbacks whose TTL has passed, oldest first.
    pub async fn expired_callbacks(
        &self,
        run_id: &str,
        now_ms: i64,
    ) -> Result<Vec<(String, String)>, sqlx::Error> {
        let rows = sqlx::query(
            "SELECT coord, COALESCE(callback_id, '') AS callback_id
               FROM room_callbacks
              WHERE run_id = ?1 AND consumed_at_ms IS NULL AND answered_at_ms IS NULL
                AND expires_at_ms IS NOT NULL AND expires_at_ms <= ?2
              ORDER BY at_ms ASC",
        )
        .bind(run_id)
        .bind(now_ms)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows
            .into_iter()
            .map(|row| {
                (
                    row.get::<String, _>("coord"),
                    row.get::<String, _>("callback_id"),
                )
            })
            .collect())
    }

    /// Mark an answer applied. Called **after** the document is persisted, so a crash in between
    /// re-delivers an answer the engine already accepted — which it refuses, because the step is no
    /// longer suspended. At-least-once delivery, idempotent effect.
    pub async fn consume_callback(
        &self,
        run_id: &str,
        coord: &str,
        now_ms: i64,
    ) -> Result<(), sqlx::Error> {
        sqlx::query(
            "UPDATE room_callbacks SET consumed_at_ms = ?3
              WHERE run_id = ?1 AND coord = ?2 AND consumed_at_ms IS NULL",
        )
        .bind(run_id)
        .bind(coord)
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

    /// Drop the lease without touching the status. A terminal room has no worker, and the edit
    /// endpoint refuses while a lease is live — so a verified room that kept its lease would look
    /// "running" to the person trying to correct it.
    ///
    /// Fenced, but tolerant: this runs *after* `park` has already cleared the lease in the normal
    /// terminal path, so finding no row means "already released", not "somebody took it". There is
    /// no state left for a stale worker to corrupt at this point.
    pub async fn release(&self, run_id: &str, lease: &Lease, now_ms: i64) -> RoomResult<()> {
        sqlx::query(
            "UPDATE runs SET lease_owner = NULL, lease_expires_at_ms = NULL, updated_at_ms = ?2
              WHERE run_id = ?1 AND lease_owner = ?3 AND lease_epoch = ?4",
        )
        .bind(run_id)
        .bind(now_ms)
        .bind(&lease.owner)
        .bind(lease.epoch)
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
        room_id: Option<&str>,
        procedure_id: &str,
        buyer_id: &str,
        amount_inr: f64,
        now_ms: i64,
    ) -> Result<(), sqlx::Error> {
        // One row per room, ever. A retried settlement is a no-op rather than a second row: the
        // product's `room_settlements` is the ledger of record, and this is derived from it.
        sqlx::query(
            "INSERT INTO registry_settlements (procedure_id, buyer_id, amount_inr, settled_at_ms, room_id)
             VALUES (?1, ?2, ?3, ?4, ?5)
             ON CONFLICT (room_id) WHERE room_id IS NOT NULL DO NOTHING",
        )
        .bind(procedure_id)
        .bind(buyer_id)
        .bind(amount_inr)
        .bind(now_ms)
        .bind(room_id)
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

    // -------------------------------------------------------------- knowledge

    pub async fn put_goal(&self, row: &GoalRow) -> Result<(), sqlx::Error> {
        sqlx::query(
            "INSERT INTO goals (id, tenant_id, owner_id, title, body_md, source_bb_uri, created_at_ms)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)
             ON CONFLICT(id) DO UPDATE SET
                 title = excluded.title, body_md = excluded.body_md",
        )
        .bind(&row.id)
        .bind(&row.tenant_id)
        .bind(&row.owner_id)
        .bind(&row.title)
        .bind(&row.body_md)
        .bind(&row.source_bb_uri)
        .bind(row.created_at_ms)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    pub async fn get_goal(&self, id: &str) -> Result<Option<GoalRow>, sqlx::Error> {
        let row = sqlx::query(
            "SELECT id, tenant_id, owner_id, title, body_md, source_bb_uri, created_at_ms
               FROM goals WHERE id = ?1",
        )
        .bind(id)
        .fetch_optional(&self.pool)
        .await?;
        Ok(row.map(|row| GoalRow {
            id: row.get("id"),
            tenant_id: row.get("tenant_id"),
            owner_id: row.get("owner_id"),
            title: row.get("title"),
            body_md: row.get("body_md"),
            source_bb_uri: row.get("source_bb_uri"),
            created_at_ms: row.get("created_at_ms"),
        }))
    }

    pub async fn put_knowledge_source(&self, row: &KnowledgeSourceRow) -> Result<(), sqlx::Error> {
        sqlx::query(
            "INSERT INTO knowledge_sources
                 (source_id, tenant_id, source_bb_uri, title, mime_type, sensitivity,
                  chunk_count, embedding_model, created_at_ms)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)
             ON CONFLICT(source_id) DO UPDATE SET
                 chunk_count = excluded.chunk_count,
                 embedding_model = excluded.embedding_model",
        )
        .bind(&row.source_id)
        .bind(&row.tenant_id)
        .bind(&row.source_bb_uri)
        .bind(&row.title)
        .bind(&row.mime_type)
        .bind(&row.sensitivity)
        .bind(row.chunk_count)
        .bind(&row.embedding_model)
        .bind(row.created_at_ms)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    pub async fn get_knowledge_source(
        &self,
        tenant: &str,
        source_id: &str,
    ) -> Result<Option<KnowledgeSourceRow>, sqlx::Error> {
        let row = sqlx::query(
            "SELECT source_id, tenant_id, source_bb_uri, title, mime_type, sensitivity,
                    chunk_count, embedding_model, created_at_ms
               FROM knowledge_sources WHERE source_id = ?1 AND tenant_id = ?2",
        )
        .bind(source_id)
        .bind(tenant)
        .fetch_optional(&self.pool)
        .await?;
        Ok(row.map(knowledge_source_from))
    }

    pub async fn list_knowledge_sources(
        &self,
        tenant: &str,
    ) -> Result<Vec<KnowledgeSourceRow>, sqlx::Error> {
        let rows = sqlx::query(
            "SELECT source_id, tenant_id, source_bb_uri, title, mime_type, sensitivity,
                    chunk_count, embedding_model, created_at_ms
               FROM knowledge_sources WHERE tenant_id = ?1 ORDER BY created_at_ms DESC",
        )
        .bind(tenant)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows.into_iter().map(knowledge_source_from).collect())
    }

    /// Replace a source's chunks. Re-ingesting a blob is the same bytes and the same ids, so the
    /// delete-then-insert is idempotent rather than duplicating.
    pub async fn put_chunks(&self, chunks: &[KnowledgeChunkRow]) -> Result<(), sqlx::Error> {
        if chunks.is_empty() {
            return Ok(());
        }
        let mut tx = self.pool.begin().await?;
        sqlx::query("DELETE FROM knowledge_chunks WHERE source_id = ?1")
            .bind(&chunks[0].source_id)
            .execute(&mut *tx)
            .await?;
        for chunk in chunks {
            sqlx::query(
                "INSERT INTO knowledge_chunks
                     (chunk_id, source_id, tenant_id, source_bb_uri, sensitivity, chunk_index,
                      locator, content_text, embedding_json, metadata_json)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10)",
            )
            .bind(&chunk.chunk_id)
            .bind(&chunk.source_id)
            .bind(&chunk.tenant_id)
            .bind(&chunk.source_bb_uri)
            .bind(&chunk.sensitivity)
            .bind(chunk.chunk_index)
            .bind(&chunk.locator)
            .bind(&chunk.content_text)
            .bind(&chunk.embedding_json)
            .bind(&chunk.metadata_json)
            .execute(&mut *tx)
            .await?;
        }
        tx.commit().await?;
        Ok(())
    }

    /// Every chunk this tenant has. The sensitivity filter is applied by the caller, because the
    /// allowed set depends on who is asking and a tenant's chunk set is small enough to hold.
    pub async fn chunks_for_tenant(
        &self,
        tenant: &str,
    ) -> Result<Vec<KnowledgeChunkRow>, sqlx::Error> {
        let rows = sqlx::query(
            "SELECT chunk_id, source_id, tenant_id, source_bb_uri, sensitivity, chunk_index,
                    locator, content_text, embedding_json, metadata_json
               FROM knowledge_chunks WHERE tenant_id = ?1",
        )
        .bind(tenant)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows.into_iter().map(knowledge_chunk_from).collect())
    }

    pub async fn chunks_for_source(
        &self,
        source_id: &str,
    ) -> Result<Vec<KnowledgeChunkRow>, sqlx::Error> {
        let rows = sqlx::query(
            "SELECT chunk_id, source_id, tenant_id, source_bb_uri, sensitivity, chunk_index,
                    locator, content_text, embedding_json, metadata_json
               FROM knowledge_chunks WHERE source_id = ?1 ORDER BY chunk_index",
        )
        .bind(source_id)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows.into_iter().map(knowledge_chunk_from).collect())
    }

    // ----------------------------------------------------------- problem bank

    pub async fn put_problem(&self, row: &ProblemRow) -> Result<(), sqlx::Error> {
        sqlx::query(
            "INSERT INTO problem_bank
                 (problem_id, tenant_id, goal_id, title, summary, difficulty_tier, source_bb_uri,
                  fixture_workspace_bb_uri, created_from_room_id, reference_proce_id, bounty_inr,
                  attempt_count, pass_count, pinned_json, created_at_ms)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15)
             ON CONFLICT(problem_id) DO UPDATE SET
                 title = excluded.title, summary = excluded.summary",
        )
        .bind(&row.problem_id)
        .bind(&row.tenant_id)
        .bind(&row.goal_id)
        .bind(&row.title)
        .bind(&row.summary)
        .bind(&row.difficulty_tier)
        .bind(&row.source_bb_uri)
        .bind(&row.fixture_workspace_bb_uri)
        .bind(&row.created_from_room_id)
        .bind(&row.reference_proce_id)
        .bind(row.bounty_inr)
        .bind(row.attempt_count)
        .bind(row.pass_count)
        .bind(&row.pinned_json)
        .bind(row.created_at_ms)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    pub async fn get_problem(
        &self,
        tenant: &str,
        problem_id: &str,
    ) -> Result<Option<ProblemRow>, sqlx::Error> {
        let row = sqlx::query(
            "SELECT problem_id, tenant_id, goal_id, title, summary, difficulty_tier,
                    source_bb_uri, fixture_workspace_bb_uri, created_from_room_id,
                    reference_proce_id, bounty_inr, attempt_count, pass_count, pinned_json,
                    created_at_ms
               FROM problem_bank WHERE problem_id = ?1 AND tenant_id = ?2",
        )
        .bind(problem_id)
        .bind(tenant)
        .fetch_optional(&self.pool)
        .await?;
        Ok(row.map(problem_from))
    }

    pub async fn list_problems(
        &self,
        tenant: &str,
        tier: Option<&str>,
        source_bb_uri: Option<&str>,
    ) -> Result<Vec<ProblemRow>, sqlx::Error> {
        let rows = sqlx::query(
            "SELECT problem_id, tenant_id, goal_id, title, summary, difficulty_tier,
                    source_bb_uri, fixture_workspace_bb_uri, created_from_room_id,
                    reference_proce_id, bounty_inr, attempt_count, pass_count, pinned_json,
                    created_at_ms
               FROM problem_bank
              WHERE tenant_id = ?1
                AND (?2 IS NULL OR difficulty_tier = ?2)
                AND (?3 IS NULL OR source_bb_uri = ?3)
              ORDER BY created_at_ms DESC",
        )
        .bind(tenant)
        .bind(tier)
        .bind(source_bb_uri)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows.into_iter().map(problem_from).collect())
    }

    /// The problem a room is grading, found by the goal it was launched against. One problem per
    /// goal, because minting mints both together.
    pub async fn problem_for_goal(
        &self,
        tenant: &str,
        goal_id: &str,
    ) -> Result<Option<ProblemRow>, sqlx::Error> {
        let row = sqlx::query(
            "SELECT problem_id, tenant_id, goal_id, title, summary, difficulty_tier,
                    source_bb_uri, fixture_workspace_bb_uri, created_from_room_id,
                    reference_proce_id, bounty_inr, attempt_count, pass_count, pinned_json,
                    created_at_ms
               FROM problem_bank WHERE goal_id = ?1 AND tenant_id = ?2",
        )
        .bind(goal_id)
        .bind(tenant)
        .fetch_optional(&self.pool)
        .await?;
        Ok(row.map(problem_from))
    }

    /// One attempt, and whether it passed. Two counters, one statement, so a pass can never be
    /// counted without the attempt that produced it.
    pub async fn record_attempt(&self, problem_id: &str, passed: bool) -> Result<(), sqlx::Error> {
        sqlx::query(
            "UPDATE problem_bank
                SET attempt_count = attempt_count + 1,
                    pass_count = pass_count + ?2
              WHERE problem_id = ?1",
        )
        .bind(problem_id)
        .bind(if passed { 1_i64 } else { 0 })
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    /// A blob, authorised by tenant rather than by room: a knowledge source is not owned by the
    /// room it arrived in, and a caller from another tenant must not be able to read it.
    pub async fn get_blob_for_tenant(
        &self,
        digest: &str,
        tenant: &str,
    ) -> Result<Option<(Vec<u8>, String)>, sqlx::Error> {
        let row = sqlx::query(
            "SELECT b.ciphertext, b.content_type
               FROM room_blobs b
               LEFT JOIN runs r ON r.room_id = b.room_id
              WHERE b.digest = ?1
                AND (r.tenant_id = ?2 OR b.room_id = 'knowledge:' || ?2)",
        )
        .bind(digest)
        .bind(tenant)
        .fetch_optional(&self.pool)
        .await?;
        Ok(row.map(|row| {
            (
                row.get::<Vec<u8>, _>("ciphertext"),
                row.get::<String, _>("content_type"),
            )
        }))
    }
}

/// What the server needs from a room store, whichever database it is.
///
/// A room is a row, a document and a lease. The pool's correctness rests on one property — that
/// [`claim_due`](RoomStore::claim_due) hands a due room to exactly one worker — so that is the
/// contract, and it is a trait rather than a struct because the deployment picks the database:
/// `Db` is this server's own SQLite file (the standalone default), and
/// [`crate::pg_rooms::PgRooms`] is the product's Postgres, where a room survives a restart of the
/// kernel container and the website can read it.
///
/// Deliberately *not* here: the registry, the knowledge base, the problem bank, the goal contracts.
/// Those are the kernel's own tables and stay in SQLite even when rooms move to Postgres — a
/// standalone kernel has no Postgres at all, and none of them is a room.
///
/// ## Two error types, on purpose
///
/// The fenced writes ([`save_room_state`](RoomStore::save_room_state),
/// [`save_workspace`](RoomStore::save_workspace), [`renew_lease`](RoomStore::renew_lease),
/// [`park`](RoomStore::park), [`release`](RoomStore::release)) return [`RoomResult`], because
/// `LeaseLost` is a different instruction from a database error: one says *stop*, the other says
/// *retry*. Everything else returns `sqlx::Error`, because "not found" is `Ok(None)` and there is
/// nothing else a caller needs to distinguish.
#[async_trait::async_trait]
pub trait RoomStore: Send + Sync {
    /// Insert a room. `Ok(false)` means a room for the same `purchase_id` already exists, so nothing was written;
    /// the caller answers with the existing room. A row with no purchase always inserts.
    async fn insert(&self, row: &RoomRow) -> Result<bool, sqlx::Error>;

    /// The room a purchase already opened, if any.
    async fn load_by_purchase(&self, purchase_id: &str) -> Result<Option<RoomRow>, sqlx::Error>;

    /// Open — or refresh — the product's review job for a human pause (S06 §3.8).
    ///
    /// The Rust worker records the pause in `way_run_callbacks`; `human_jobs` is the product's queue. Writing it
    /// here is what makes `/v1/review/jobs` populate the moment a run parks, instead of waiting for somebody to open
    /// the canvas and trigger `sync_run`. Postgres owns the table; the standalone SQLite kernel has no review queue,
    /// so it writes nothing and says so by succeeding.
    async fn open_human_job(
        &self,
        run_id: &str,
        coord: &str,
        callback_id: &str,
        title: &str,
        expires_at_ms: Option<i64>,
    ) -> Result<(), sqlx::Error>;

    /// `(claimed_by, status)` for the review job on this step, when one exists. `None` means the step is not a
    /// review job at all (no row, or a kernel with no queue), and the ACL alone decides who may answer.
    async fn human_job_claim(
        &self,
        run_id: &str,
        coord: &str,
    ) -> Result<Option<(Option<String>, String)>, sqlx::Error>;

    /// Persist the document and the room's own view of it. Fenced.
    #[allow(clippy::too_many_arguments)]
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
    ) -> RoomResult<()>;

    /// Fenced.
    async fn save_workspace(
        &self,
        run_id: &str,
        html: &str,
        status: &str,
        now_ms: i64,
        lease: &Lease,
    ) -> RoomResult<()>;

    /// A write by somebody who is **not** the worker: a person editing a field, or the inline
    /// runner (which has no lease at all).
    ///
    /// The fence is `lease_owner IS NULL`, which is the honest predicate: the write lands only when
    /// no worker owns the room. A route already refuses an edit while a lease is live; this makes
    /// the database agree, so a lease taken between the check and the write cannot be written over.
    #[allow(clippy::too_many_arguments)]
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
    ) -> Result<bool, sqlx::Error>;

    /// The inline runner's workspace write. `lease_owner IS NULL`, same as above.
    async fn save_workspace_unleased(
        &self,
        run_id: &str,
        html: &str,
        status: &str,
        now_ms: i64,
    ) -> Result<bool, sqlx::Error>;

    /// A room by run id *or* by the id a person sees. Both are accepted because both are what a
    /// caller has: the pool has the run id, a route has the room id from the URL.
    async fn load(&self, run_id: &str) -> Result<Option<RoomRow>, sqlx::Error>;

    /// Create a child room for `row.parent_room_id`'s step `row.parent_coord`, idempotently.
    ///
    /// `uq_way_run_child` makes the pair unique, so a retried spawn finds the child that already
    /// exists instead of minting a second one and slicing the parent's budget twice. The returned
    /// row is the child, new or existing.
    async fn create_child(&self, row: &RoomRow) -> Result<RoomRow, sqlx::Error>;

    /// The children of a room, oldest first.
    async fn children(&self, room_id: &str) -> Result<Vec<RoomRow>, sqlx::Error>;

    async fn all(&self) -> Result<Vec<RoomRow>, sqlx::Error>;

    /// Rooms a restarted server should pick up again.
    async fn unfinished(&self) -> Result<Vec<RoomRow>, sqlx::Error>;

    /// The most recent verified documents, newest first. Stage 0 replays these.
    async fn verified_workspaces(&self, limit: usize) -> Result<Vec<RoomRow>, sqlx::Error>;

    /// Atomically claim one due room, or `None` when nothing is due. Increments `lease_epoch`, so
    /// the returned row carries the fence every later write must present.
    async fn claim_due(
        &self,
        worker: &str,
        now_ms: i64,
        lease_ms: i64,
    ) -> Result<Option<RoomRow>, sqlx::Error>;

    /// Extend a lease this worker still holds. `Err(LeaseLost)` means another worker has the room.
    async fn renew_lease(
        &self,
        run_id: &str,
        lease: &Lease,
        now_ms: i64,
        lease_ms: i64,
    ) -> RoomResult<()>;

    /// Give the room back: persist the state, set the wake time, and drop the lease. Fenced.
    async fn park(
        &self,
        run_id: &str,
        status: &str,
        next_wake_at_ms: Option<i64>,
        now_ms: i64,
        lease: &Lease,
    ) -> RoomResult<()>;

    /// Make a suspended or parked room due immediately. Not fenced: a person answering must be able
    /// to wake a room whether or not a worker happens to hold it.
    async fn wake(&self, run_id: &str, now_ms: i64) -> Result<(), sqlx::Error>;

    /// Drop the lease without touching the status. Fenced, but a zero-row result is `Ok(())`: this
    /// runs after `park` in the normal terminal path, where the lease is already gone.
    async fn release(&self, run_id: &str, lease: &Lease, now_ms: i64) -> RoomResult<()>;

    async fn grant(&self, room_id: &str, subject: &str, role: RoomRole) -> Result<(), sqlx::Error>;

    async fn role_for(&self, room_id: &str, subject: &str)
        -> Result<Option<RoomRole>, sqlx::Error>;

    /// Record that a step is suspended and what a valid answer must present.
    async fn open_callback(
        &self,
        run_id: &str,
        coord: &str,
        callback_id: &str,
        expires_at_ms: Option<i64>,
        now_ms: i64,
    ) -> Result<(), sqlx::Error>;

    /// A person's answer. `false` = already answered, or the token does not match.
    async fn answer_callback(
        &self,
        run_id: &str,
        coord: &str,
        callback_id: &str,
        payload: &str,
        now_ms: i64,
    ) -> Result<bool, sqlx::Error>;

    /// A device's result: the same row, no token, because the device holds the step handle rather
    /// than a callback token. `false` = already answered.
    async fn put_callback(
        &self,
        run_id: &str,
        coord: &str,
        payload: &str,
        now_ms: i64,
    ) -> Result<bool, sqlx::Error>;

    /// Answers a worker has not applied yet, oldest first.
    async fn answered_callbacks(
        &self,
        run_id: &str,
    ) -> Result<Vec<(String, String, String)>, sqlx::Error>;

    /// Unanswered callbacks whose TTL has passed: `(coord, callback_id)`, oldest first.
    async fn expired_callbacks(
        &self,
        run_id: &str,
        now_ms: i64,
    ) -> Result<Vec<(String, String)>, sqlx::Error>;

    /// Append counterexamples. Nothing is updated: a refutation is a fact.
    async fn put_refutations(
        &self,
        run_id: &str,
        room_id: &str,
        refutations: &[htn_core::Refutation],
        now_ms: i64,
    ) -> Result<(), sqlx::Error>;

    /// The counterexamples recorded for a run, oldest first.
    async fn refutations(&self, run_id: &str) -> Result<Vec<htn_core::Refutation>, sqlx::Error>;

    /// Mark an answer applied, after the document is persisted.
    async fn consume_callback(
        &self,
        run_id: &str,
        coord: &str,
        now_ms: i64,
    ) -> Result<(), sqlx::Error>;

    async fn clear_callback(&self, run_id: &str, coord: &str) -> Result<(), sqlx::Error>;

    async fn put_blob(
        &self,
        digest: &str,
        room_id: &str,
        ciphertext: &[u8],
        content_type: &str,
        now_ms: i64,
    ) -> Result<(), sqlx::Error>;

    async fn get_blob(
        &self,
        digest: &str,
        room_id: &str,
    ) -> Result<Option<(Vec<u8>, String)>, sqlx::Error>;

    /// A blob authorised by tenant rather than by room: a knowledge source is not owned by the room
    /// it arrived in.
    async fn get_blob_for_tenant(
        &self,
        digest: &str,
        tenant: &str,
    ) -> Result<Option<(Vec<u8>, String)>, sqlx::Error>;

    /// Cryptographically shred `run_id` and all descendant child runs (Slice 25):
    /// destroys per-run `wrapped_dek`, overwrites sensitive columns, and deletes side tables.
    async fn shred_run(&self, run_id: &str, now_ms: i64) -> Result<ShredReport, sqlx::Error>;

    /// True if `run_id` has been cryptographically shredded.
    async fn is_shredded(&self, run_id: &str) -> Result<bool, sqlx::Error>;

    /// Set `retention_policy` (`standard` | `zero_retention` | `ephemeral_24h`) on a run.
    async fn set_retention_policy(&self, run_id: &str, policy: &str) -> Result<(), sqlx::Error>;

    /// Persist one scrubbed `RunSpan` (Slice 27). Idempotent on `span_id`.
    async fn put_span(&self, span: &htn_core::telemetry::RunSpan) -> Result<(), sqlx::Error>;

    /// Flat list of spans for a single room, ordered by `start_ms ASC`.
    async fn list_spans_by_room(
        &self,
        room_id: &str,
    ) -> Result<Vec<htn_core::telemetry::RunSpan>, sqlx::Error>;

    /// Flat list of spans across an entire distributed trace (`L1 -> L2 -> L3`), ordered by `start_ms ASC`.
    async fn list_spans_by_trace(
        &self,
        trace_id: &str,
    ) -> Result<Vec<htn_core::telemetry::RunSpan>, sqlx::Error>;
}

/// The SQLite store is the whole trait: its inherent methods *are* the implementation, so this is
/// only the plumbing that lets `AppState` hold a `dyn RoomStore` without the call sites caring.
#[async_trait::async_trait]
impl RoomStore for Db {
    async fn insert(&self, row: &RoomRow) -> Result<bool, sqlx::Error> {
        Db::insert(self, row).await
    }

    async fn load_by_purchase(&self, purchase_id: &str) -> Result<Option<RoomRow>, sqlx::Error> {
        Db::load_by_purchase(self, purchase_id).await
    }

    async fn open_human_job(
        &self,
        _run_id: &str,
        _coord: &str,
        _callback_id: &str,
        _title: &str,
        _expires_at_ms: Option<i64>,
    ) -> Result<(), sqlx::Error> {
        // No product database, no review queue: a standalone kernel runs its own steps and asks its own operator.
        Ok(())
    }

    async fn human_job_claim(
        &self,
        _run_id: &str,
        _coord: &str,
    ) -> Result<Option<(Option<String>, String)>, sqlx::Error> {
        Ok(None)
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
        Db::save_room_state(
            self,
            run_id,
            html,
            status,
            revision,
            outputs_json,
            locked_inr,
            spent_inr,
            last_error,
            now_ms,
            lease,
        )
        .await
    }

    async fn save_workspace(
        &self,
        run_id: &str,
        html: &str,
        status: &str,
        now_ms: i64,
        lease: &Lease,
    ) -> RoomResult<()> {
        Db::save_workspace(self, run_id, html, status, now_ms, lease).await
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
        Db::save_room_state_unleased(
            self,
            run_id,
            html,
            status,
            revision,
            outputs_json,
            locked_inr,
            spent_inr,
            last_error,
            now_ms,
        )
        .await
    }

    async fn save_workspace_unleased(
        &self,
        run_id: &str,
        html: &str,
        status: &str,
        now_ms: i64,
    ) -> Result<bool, sqlx::Error> {
        Db::save_workspace_unleased(self, run_id, html, status, now_ms).await
    }

    async fn load(&self, run_id: &str) -> Result<Option<RoomRow>, sqlx::Error> {
        Db::load(self, run_id).await
    }

    async fn create_child(&self, row: &RoomRow) -> Result<RoomRow, sqlx::Error> {
        Db::create_child(self, row).await
    }

    async fn children(&self, room_id: &str) -> Result<Vec<RoomRow>, sqlx::Error> {
        Db::children(self, room_id).await
    }

    async fn all(&self) -> Result<Vec<RoomRow>, sqlx::Error> {        Db::all(self).await
    }

    async fn unfinished(&self) -> Result<Vec<RoomRow>, sqlx::Error> {
        Db::unfinished(self).await
    }

    async fn verified_workspaces(&self, limit: usize) -> Result<Vec<RoomRow>, sqlx::Error> {
        Db::verified_workspaces(self, limit).await
    }

    async fn claim_due(
        &self,
        worker: &str,
        now_ms: i64,
        lease_ms: i64,
    ) -> Result<Option<RoomRow>, sqlx::Error> {
        Db::claim_due(self, worker, now_ms, lease_ms).await
    }

    async fn renew_lease(
        &self,
        run_id: &str,
        lease: &Lease,
        now_ms: i64,
        lease_ms: i64,
    ) -> RoomResult<()> {
        Db::renew_lease(self, run_id, lease, now_ms, lease_ms).await
    }

    async fn park(
        &self,
        run_id: &str,
        status: &str,
        next_wake_at_ms: Option<i64>,
        now_ms: i64,
        lease: &Lease,
    ) -> RoomResult<()> {
        Db::park(self, run_id, status, next_wake_at_ms, now_ms, lease).await
    }

    async fn wake(&self, run_id: &str, now_ms: i64) -> Result<(), sqlx::Error> {
        Db::wake(self, run_id, now_ms).await
    }

    async fn release(&self, run_id: &str, lease: &Lease, now_ms: i64) -> RoomResult<()> {
        Db::release(self, run_id, lease, now_ms).await
    }

    async fn grant(&self, room_id: &str, subject: &str, role: RoomRole) -> Result<(), sqlx::Error> {
        Db::grant(self, room_id, subject, role).await
    }

    async fn role_for(
        &self,
        room_id: &str,
        subject: &str,
    ) -> Result<Option<RoomRole>, sqlx::Error> {
        Db::role_for(self, room_id, subject).await
    }

    async fn open_callback(
        &self,
        run_id: &str,
        coord: &str,
        callback_id: &str,
        expires_at_ms: Option<i64>,
        now_ms: i64,
    ) -> Result<(), sqlx::Error> {
        Db::open_callback(self, run_id, coord, callback_id, expires_at_ms, now_ms).await
    }

    async fn answer_callback(
        &self,
        run_id: &str,
        coord: &str,
        callback_id: &str,
        payload: &str,
        now_ms: i64,
    ) -> Result<bool, sqlx::Error> {
        Db::answer_callback(self, run_id, coord, callback_id, payload, now_ms).await
    }

    async fn put_callback(
        &self,
        run_id: &str,
        coord: &str,
        payload: &str,
        now_ms: i64,
    ) -> Result<bool, sqlx::Error> {
        Db::put_callback(self, run_id, coord, payload, now_ms).await
    }

    async fn answered_callbacks(
        &self,
        run_id: &str,
    ) -> Result<Vec<(String, String, String)>, sqlx::Error> {
        Db::answered_callbacks(self, run_id).await
    }

    async fn expired_callbacks(
        &self,
        run_id: &str,
        now_ms: i64,
    ) -> Result<Vec<(String, String)>, sqlx::Error> {
        Db::expired_callbacks(self, run_id, now_ms).await
    }

    async fn put_refutations(
        &self,
        run_id: &str,
        room_id: &str,
        refutations: &[htn_core::Refutation],
        now_ms: i64,
    ) -> Result<(), sqlx::Error> {
        Db::put_refutations(self, run_id, room_id, refutations, now_ms).await
    }

    async fn refutations(&self, run_id: &str) -> Result<Vec<htn_core::Refutation>, sqlx::Error> {
        Db::refutations(self, run_id).await
    }

    async fn consume_callback(
        &self,
        run_id: &str,
        coord: &str,
        now_ms: i64,
    ) -> Result<(), sqlx::Error> {
        Db::consume_callback(self, run_id, coord, now_ms).await
    }

    async fn clear_callback(&self, run_id: &str, coord: &str) -> Result<(), sqlx::Error> {
        Db::clear_callback(self, run_id, coord).await
    }

    async fn put_blob(
        &self,
        digest: &str,
        room_id: &str,
        ciphertext: &[u8],
        content_type: &str,
        now_ms: i64,
    ) -> Result<(), sqlx::Error> {
        Db::put_blob(self, digest, room_id, ciphertext, content_type, now_ms).await
    }

    async fn get_blob(
        &self,
        digest: &str,
        room_id: &str,
    ) -> Result<Option<(Vec<u8>, String)>, sqlx::Error> {
        Db::get_blob(self, digest, room_id).await
    }

    async fn get_blob_for_tenant(
        &self,
        digest: &str,
        tenant: &str,
    ) -> Result<Option<(Vec<u8>, String)>, sqlx::Error> {
        Db::get_blob_for_tenant(self, digest, tenant).await
    }

    async fn shred_run(&self, run_id: &str, now_ms: i64) -> Result<ShredReport, sqlx::Error> {
        Db::shred_run(self, run_id, now_ms).await
    }

    async fn is_shredded(&self, run_id: &str) -> Result<bool, sqlx::Error> {
        Db::is_shredded(self, run_id).await
    }

    async fn set_retention_policy(&self, run_id: &str, policy: &str) -> Result<(), sqlx::Error> {
        Db::set_retention_policy(self, run_id, policy).await
    }

    async fn put_span(&self, span: &htn_core::telemetry::RunSpan) -> Result<(), sqlx::Error> {
        let status_str = match &span.status {
            htn_core::telemetry::SpanStatus::Ok => "ok",
            htn_core::telemetry::SpanStatus::Parked => "parked",
            htn_core::telemetry::SpanStatus::Error { .. } => "error",
        };
        let payload = serde_json::to_string(span).unwrap_or_else(|_| "{}".to_string());
        sqlx::query(
            "INSERT OR REPLACE INTO room_spans
             (span_id, trace_id, parent_span_id, room_id, step_coord, executor,
              start_ms, end_ms, cost_inr, input_tokens, output_tokens, status, payload_json)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13)",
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
            "SELECT payload_json FROM room_spans WHERE room_id = ?1 ORDER BY start_ms ASC",
        )
        .bind(room_id)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows
            .into_iter()
            .filter_map(|r| {
                let raw: String = r.get("payload_json");
                serde_json::from_str(&raw).ok()
            })
            .collect())
    }

    async fn list_spans_by_trace(
        &self,
        trace_id: &str,
    ) -> Result<Vec<htn_core::telemetry::RunSpan>, sqlx::Error> {
        let rows = sqlx::query(
            "SELECT payload_json FROM room_spans WHERE trace_id = ?1 ORDER BY start_ms ASC",
        )
        .bind(trace_id)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows
            .into_iter()
            .filter_map(|r| {
                let raw: String = r.get("payload_json");
                serde_json::from_str(&raw).ok()
            })
            .collect())
    }
}

fn knowledge_source_from(row: sqlx::sqlite::SqliteRow) -> KnowledgeSourceRow {
    KnowledgeSourceRow {
        source_id: row.get("source_id"),
        tenant_id: row.get("tenant_id"),
        source_bb_uri: row.get("source_bb_uri"),
        title: row.get("title"),
        mime_type: row.get("mime_type"),
        sensitivity: row.get("sensitivity"),
        chunk_count: row.get("chunk_count"),
        embedding_model: row.get("embedding_model"),
        created_at_ms: row.get("created_at_ms"),
    }
}

fn knowledge_chunk_from(row: sqlx::sqlite::SqliteRow) -> KnowledgeChunkRow {
    KnowledgeChunkRow {
        chunk_id: row.get("chunk_id"),
        source_id: row.get("source_id"),
        tenant_id: row.get("tenant_id"),
        source_bb_uri: row.get("source_bb_uri"),
        sensitivity: row.get("sensitivity"),
        chunk_index: row.get("chunk_index"),
        locator: row.get("locator"),
        content_text: row.get("content_text"),
        embedding_json: row.get("embedding_json"),
        metadata_json: row.get("metadata_json"),
    }
}

fn problem_from(row: sqlx::sqlite::SqliteRow) -> ProblemRow {
    ProblemRow {
        problem_id: row.get("problem_id"),
        tenant_id: row.get("tenant_id"),
        goal_id: row.get("goal_id"),
        title: row.get("title"),
        summary: row.get("summary"),
        difficulty_tier: row.get("difficulty_tier"),
        source_bb_uri: row.get("source_bb_uri"),
        fixture_workspace_bb_uri: row.get("fixture_workspace_bb_uri"),
        created_from_room_id: row.get("created_from_room_id"),
        reference_proce_id: row.get("reference_proce_id"),
        bounty_inr: row.get("bounty_inr"),
        attempt_count: row.get("attempt_count"),
        pass_count: row.get("pass_count"),
        pinned_json: row.get("pinned_json"),
        created_at_ms: row.get("created_at_ms"),
    }
}

/// Add the room columns to a `runs` table created before they existed.
async fn ensure_room_columns(pool: &SqlitePool) -> Result<(), sqlx::Error> {
    let rows = sqlx::query("PRAGMA table_info(runs)")
        .fetch_all(pool)
        .await?;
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
    // The index belongs here, not in `SCHEMA`: `SCHEMA` runs against whatever `runs` table the volume already
    // holds, and an index over a column that predates this version does not exist yet fails the whole script —
    // the server then panics at startup and the volume can never be upgraded. A production volume hit exactly
    // that with `registry_settlements.room_id`.
    sqlx::query("CREATE INDEX IF NOT EXISTS runs_due ON runs (status, next_wake_at_ms)")
        .execute(pool)
        .await?;
    // One room per purchase (S05 §3.3). A full unique index, not a partial one: SQLite treats NULLs as distinct,
    // so a room with no purchase is unaffected, and the conflict target below can name the column plainly.
    sqlx::query("CREATE UNIQUE INDEX IF NOT EXISTS runs_purchase ON runs (purchase_id)")
        .execute(pool)
        .await?;
    // One child per (parent room, step): a retried spawn finds the child instead of minting a second
    // one and slicing the parent's budget twice. The Postgres mirror is `uq_way_run_child` (db/258).
    // Partial, because a top-level room has neither column.
    sqlx::query(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_run_child
             ON runs (parent_room_id, parent_coord)
             WHERE parent_room_id IS NOT NULL AND parent_coord IS NOT NULL",
    )
    .execute(pool)
    .await?;
    Ok(())
}

/// Add `room_id` to a `registry_settlements` table created before settlements were tied to a room (S05 §3.3),
/// then create the index that makes a retried settlement a no-op. Same rule as above: alter first, index after.
async fn ensure_settlement_columns(pool: &SqlitePool) -> Result<(), sqlx::Error> {
    let rows = sqlx::query("PRAGMA table_info(registry_settlements)")
        .fetch_all(pool)
        .await?;
    let mut columns: Vec<String> = rows
        .iter()
        .map(|row| row.get::<String, _>("name"))
        .collect();
    if !columns.iter().any(|column| column == "room_id") {
        sqlx::query("ALTER TABLE registry_settlements ADD COLUMN room_id TEXT")
            .execute(pool)
            .await?;
        columns.push("room_id".to_string());
    }
    let _ = columns;
    sqlx::query(
        "CREATE UNIQUE INDEX IF NOT EXISTS registry_settlements_room
             ON registry_settlements (room_id) WHERE room_id IS NOT NULL",
    )
    .execute(pool)
    .await?;
    Ok(())
}

/// The callback columns a restart needs (slice S01). `callback_id` and `expires_at_ms` are what
/// make a suspended step answerable after the process that suspended it is gone; `answered_at_ms`
/// and `consumed_at_ms` are the two markers that make "answered" and "applied" separate facts.
async fn ensure_callback_columns(pool: &SqlitePool) -> Result<(), sqlx::Error> {
    const COLUMNS: &[(&str, &str)] = &[
        ("callback_id", "TEXT"),
        ("expires_at_ms", "INTEGER"),
        ("answered_at_ms", "INTEGER"),
        ("consumed_at_ms", "INTEGER"),
    ];
    let rows = sqlx::query("PRAGMA table_info(room_callbacks)")
        .fetch_all(pool)
        .await?;
    let mut columns: Vec<String> = rows
        .iter()
        .map(|row| row.get::<String, _>("name"))
        .collect();

    for (name, kind) in COLUMNS {
        if !columns.iter().any(|column| column == name) {
            sqlx::query(&format!(
                "ALTER TABLE room_callbacks ADD COLUMN {name} {kind}"
            ))
            .execute(pool)
            .await?;
            columns.push(name.to_string());
        }
    }
    Ok(())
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
        lease_epoch: row.try_get("lease_epoch").unwrap_or(0),
        lease_expires_at_ms: row.get("lease_expires_at_ms"),
        next_wake_at_ms: row.get("next_wake_at_ms"),
        attempt_count: row.try_get("attempt_count").unwrap_or(0),
        last_error: row.get("last_error"),
        webhook_url: row.get("webhook_url"),
        owner_id: row.get("owner_id"),
        tenant_id: row.get("tenant_id"),
        parent_room_id: row.get("parent_room_id"),
        parent_coord: row.get("parent_coord"),
        goal_id: row.get("goal_id"),
        purchase_id: row.try_get("purchase_id").unwrap_or(None),
    }
}

/// Decode one `step_refutations` row. The two JSON columns are the counterexample; a row whose JSON
/// cannot be read still carries its expression and outcome, so it is kept rather than dropped.
fn refutation_from_sqlite(row: sqlx::sqlite::SqliteRow) -> htn_core::Refutation {
    let outcome = match row.get::<String, _>("outcome").as_str() {
        "unknown" => htn_core::RefutationOutcome::Unknown,
        _ => htn_core::RefutationOutcome::Failed,
    };
    let read_set = row
        .get::<String, _>("read_set")
        .parse::<serde_json::Value>()
        .ok()
        .and_then(|value| serde_json::from_value(value).ok())
        .unwrap_or_default();
    let values = row
        .get::<String, _>("value_json")
        .parse::<serde_json::Value>()
        .ok()
        .and_then(|value| serde_json::from_value(value).ok())
        .unwrap_or_default();
    htn_core::Refutation {
        coord: row.get("coord"),
        code: row.get("code"),
        outcome,
        violated: row.get("violated"),
        read_set,
        values,
        minimal: row.get::<i64, _>("minimal") != 0,
        detail: row.get("detail"),
        module_digest: row.get("module_digest"),
    }
}

/// One durable sub-step journal entry for crash-resumable `agent_turn`, `tool_call`, or `sweep_item`
/// execution (Slice 22 §3 C.1).
#[derive(Clone, Debug, PartialEq, serde::Serialize, serde::Deserialize)]
pub struct StepJournalEntry {
    pub run_id: String,
    pub step_coord: String,
    pub attempt: u32,
    pub sub_seq: u32,
    pub lease_epoch: i64,
    pub kind: String,
    pub idempotency_key: String,
    pub input_digest: String,
    pub tree_hash: String,
    pub payload_uri: String,
    pub payload_json: serde_json::Value,
    pub cost_inr: f64,
    pub status: String,
    pub created_at_ms: i64,
}

impl Db {
    /// Atomically persist canonical CQRS state (`room_state`), append an immutable `room_revisions`
    /// row, and append an outbox event to `room_kernel_events` in one transaction (Slice 22 §3 A).
    ///
    /// Enforces `lease_epoch` fencing when `expected_lease_epoch` is `Some(epoch)`.
    pub async fn save_cqrs_state(
        &self,
        doc: &htn_core::BlackboardDoc,
        step_coord: Option<&str>,
        expected_lease_epoch: Option<i64>,
        event_type: &str,
        now_ms: i64,
    ) -> Result<bool, sqlx::Error> {
        let mut tx = self.pool.begin().await?;
        let tree_hash = doc.scoped_tree_hash(htn_core::Sensitivity::Private);
        let state_json = serde_json::to_string(doc).unwrap_or_else(|_| "{}".to_string());
        let epoch = expected_lease_epoch.unwrap_or(0);

        let existing: Option<(i64, i64)> = sqlx::query_as(
            "SELECT current_revision, lease_epoch FROM room_state WHERE run_id = ?",
        )
        .bind(&doc.run_id)
        .fetch_optional(&mut *tx)
        .await?;

        if let Some((_cur_rev, cur_epoch)) = existing {
            if let Some(exp) = expected_lease_epoch {
                if cur_epoch != exp {
                    tx.rollback().await?;
                    return Ok(false);
                }
            }
            sqlx::query(
                "UPDATE room_state
                    SET schema_version = ?, current_revision = ?, lease_epoch = ?,
                        status = ?, tree_hash = ?, state_json = ?, updated_at_ms = ?
                  WHERE run_id = ?",
            )
            .bind(doc.schema_version as i64)
            .bind(doc.revision as i64)
            .bind(epoch)
            .bind(&doc.status)
            .bind(&tree_hash)
            .bind(&state_json)
            .bind(now_ms)
            .bind(&doc.run_id)
            .execute(&mut *tx)
            .await?;
        } else {
            sqlx::query(
                "INSERT INTO room_state
                    (run_id, schema_version, current_revision, lease_epoch, status, tree_hash, state_json, updated_at_ms)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            )
            .bind(&doc.run_id)
            .bind(doc.schema_version as i64)
            .bind(doc.revision as i64)
            .bind(epoch)
            .bind(&doc.status)
            .bind(&tree_hash)
            .bind(&state_json)
            .bind(now_ms)
            .execute(&mut *tx)
            .await?;
        }

        // Write full out-of-line immutable revision snapshot (never capped at 12!).
        let parent_rev = if doc.revision > 1 {
            Some((doc.revision - 1) as i64)
        } else {
            None
        };
        let latest_diff = doc
            .revisions
            .last()
            .and_then(|s| s.workspace_diff.as_ref())
            .and_then(|d| serde_json::to_string(d).ok());
        let ws_tree_json = serde_json::to_string(&doc.workspace_tree).unwrap_or_else(|_| "{}".to_string());
        let fields_idx_json = serde_json::to_string(
            &doc.fields.keys().cloned().collect::<Vec<_>>(),
        )
        .unwrap_or_else(|_| "[]".to_string());
        let snap = htn_core::RevisionSnapshot {
            revision: doc.revision,
            schema_version: doc.schema_version,
            at_ms: now_ms as u64,
            reason: doc
                .revisions
                .last()
                .map(|s| s.reason.clone())
                .unwrap_or_else(|| event_type.to_string()),
            steps: doc.steps.values().cloned().collect(),
            fields: doc
                .fields
                .iter()
                .map(|(k, v)| (k.clone(), v.clone()))
                .collect(),
            workspace_tree: doc.workspace_tree.clone(),
            workspace_diff: doc.revisions.last().and_then(|s| s.workspace_diff.clone()),
        };
        let snap_json = serde_json::to_string(&snap).unwrap_or_else(|_| "{}".to_string());

        sqlx::query(
            "INSERT OR IGNORE INTO room_revisions
                (run_id, revision, schema_version, parent_revision, step_coord, tree_hash,
                 diff_json, workspace_tree_json, fields_index_json, snapshot_json, created_at_ms)
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        )
        .bind(&doc.run_id)
        .bind(doc.revision as i64)
        .bind(doc.schema_version as i64)
        .bind(parent_rev)
        .bind(step_coord)
        .bind(&tree_hash)
        .bind(latest_diff)
        .bind(&ws_tree_json)
        .bind(&fields_idx_json)
        .bind(&snap_json)
        .bind(now_ms)
        .execute(&mut *tx)
        .await?;

        let ev_payload = serde_json::json!({
            "step_coord": step_coord,
            "tree_hash": tree_hash,
            "status": doc.status,
        })
        .to_string();
        sqlx::query(
            "INSERT INTO room_kernel_events
                (run_id, revision, lease_epoch, event_type, schema_version, payload_json, created_at_ms)
             VALUES (?, ?, ?, ?, ?, ?, ?)",
        )
        .bind(&doc.run_id)
        .bind(doc.revision as i64)
        .bind(epoch)
        .bind(event_type)
        .bind(doc.schema_version as i64)
        .bind(&ev_payload)
        .bind(now_ms)
        .execute(&mut *tx)
        .await?;

        tx.commit().await?;
        Ok(true)
    }

    /// Increment `lease_epoch` on `room_state` to fence off zombie workers.
    pub async fn bump_cqrs_lease_epoch(&self, run_id: &str) -> Result<i64, sqlx::Error> {
        sqlx::query("UPDATE room_state SET lease_epoch = lease_epoch + 1 WHERE run_id = ?")
            .bind(run_id)
            .execute(&self.pool)
            .await?;
        let epoch: Option<i64> =
            sqlx::query_scalar("SELECT lease_epoch FROM room_state WHERE run_id = ?")
                .bind(run_id)
                .fetch_optional(&self.pool)
                .await?;
        Ok(epoch.unwrap_or(0))
    }

    /// Load canonical `BlackboardDoc` from `room_state` through `upcast_blackboard()` (never parses HTML).
    pub async fn load_cqrs_state(
        &self,
        run_id: &str,
    ) -> Result<Option<htn_core::BlackboardDoc>, String> {
        let raw: Option<String> =
            sqlx::query_scalar("SELECT state_json FROM room_state WHERE run_id = ?")
                .bind(run_id)
                .fetch_optional(&self.pool)
                .await
                .map_err(|e| format!("load_cqrs_state: {e}"))?;
        let Some(raw) = raw else {
            return Ok(None);
        };
        let val: serde_json::Value =
            serde_json::from_str(&raw).map_err(|e| format!("load_cqrs_state json: {e}"))?;
        let doc = htn_core::upcast_blackboard(val).map_err(|e| e.to_string())?;
        Ok(Some(doc))
    }

    /// Load any historical revision from out-of-line `room_revisions` (supports 30+ step rollbacks).
    pub async fn load_revision(
        &self,
        run_id: &str,
        revision: u32,
    ) -> Result<Option<htn_core::RevisionSnapshot>, String> {
        let raw: Option<String> = sqlx::query_scalar(
            "SELECT snapshot_json FROM room_revisions WHERE run_id = ? AND revision = ?",
        )
        .bind(run_id)
        .bind(revision as i64)
        .fetch_optional(&self.pool)
        .await
        .map_err(|e| format!("load_revision: {e}"))?;
        let Some(raw) = raw else {
            return Ok(None);
        };
        let snap: htn_core::RevisionSnapshot =
            serde_json::from_str(&raw).map_err(|e| format!("load_revision json: {e}"))?;
        Ok(Some(snap))
    }

    /// Count out-of-line revisions recorded for `run_id`.
    pub async fn count_revisions(&self, run_id: &str) -> Result<i64, sqlx::Error> {
        sqlx::query_scalar("SELECT COUNT(*) FROM room_revisions WHERE run_id = ?")
            .bind(run_id)
            .fetch_one(&self.pool)
            .await
    }

    /// Record a durable sub-step journal entry (`agent_turn`, `tool_call`, `sweep_item`), fenced by
    /// `lease_epoch` and deduplicated by `idempotency_key` (Slice 22 §3 C).
    pub async fn record_step_journal(&self, entry: &StepJournalEntry) -> Result<bool, sqlx::Error> {
        if let Some(cur_epoch) = sqlx::query_scalar::<_, i64>(
            "SELECT lease_epoch FROM room_state WHERE run_id = ?",
        )
        .bind(&entry.run_id)
        .fetch_optional(&self.pool)
        .await?
        {
            if cur_epoch != entry.lease_epoch {
                return Ok(false);
            }
        }
        let payload_str =
            serde_json::to_string(&entry.payload_json).unwrap_or_else(|_| "{}".to_string());
        let res = sqlx::query(
            "INSERT OR IGNORE INTO room_step_journal
                (run_id, step_coord, attempt, sub_seq, lease_epoch, kind, idempotency_key,
                 input_digest, tree_hash, payload_uri, payload_json, cost_inr, status, created_at_ms)
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        )
        .bind(&entry.run_id)
        .bind(&entry.step_coord)
        .bind(entry.attempt as i64)
        .bind(entry.sub_seq as i64)
        .bind(entry.lease_epoch)
        .bind(&entry.kind)
        .bind(&entry.idempotency_key)
        .bind(&entry.input_digest)
        .bind(&entry.tree_hash)
        .bind(&entry.payload_uri)
        .bind(&payload_str)
        .bind(entry.cost_inr)
        .bind(&entry.status)
        .bind(entry.created_at_ms)
        .execute(&self.pool)
        .await?;
        Ok(res.rows_affected() > 0)
    }

    /// Load committed sub-step journal entries for crash-resume of a `pi` turn loop or `- sweep:`.
    pub async fn load_step_journal(
        &self,
        run_id: &str,
        step_coord: &str,
        attempt: u32,
    ) -> Result<Vec<StepJournalEntry>, sqlx::Error> {
        let rows = sqlx::query(
            "SELECT run_id, step_coord, attempt, sub_seq, lease_epoch, kind, idempotency_key,
                    input_digest, tree_hash, payload_uri, payload_json, cost_inr, status, created_at_ms
               FROM room_step_journal
              WHERE run_id = ? AND step_coord = ? AND attempt = ? AND status = 'committed'
              ORDER BY sub_seq ASC",
        )
        .bind(run_id)
        .bind(step_coord)
        .bind(attempt as i64)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows
            .into_iter()
            .map(|r| StepJournalEntry {
                run_id: r.get("run_id"),
                step_coord: r.get("step_coord"),
                attempt: r.get::<i64, _>("attempt") as u32,
                sub_seq: r.get::<i64, _>("sub_seq") as u32,
                lease_epoch: r.get("lease_epoch"),
                kind: r.get("kind"),
                idempotency_key: r.get("idempotency_key"),
                input_digest: r.get("input_digest"),
                tree_hash: r.get("tree_hash"),
                payload_uri: r.get("payload_uri"),
                payload_json: serde_json::from_str(&r.get::<String, _>("payload_json"))
                    .unwrap_or(serde_json::Value::Null),
                cost_inr: r.get("cost_inr"),
                status: r.get("status"),
                created_at_ms: r.get("created_at_ms"),
            })
            .collect())
    }

    /// Mark-and-sweep GC of unreferenced `room_blobs` older than `cutoff_ms` (Slice 22 §3 B.2).
    pub async fn gc_unreferenced_blobs(&self, cutoff_ms: i64) -> Result<u64, sqlx::Error> {
        let all_blobs: Vec<String> = sqlx::query_scalar(
            "SELECT digest FROM room_blobs WHERE created_at_ms < ?",
        )
        .bind(cutoff_ms)
        .fetch_all(&self.pool)
        .await?;
        if all_blobs.is_empty() {
            return Ok(0);
        }
        let mut live_text = String::new();
        for s in sqlx::query_scalar::<_, String>("SELECT state_json FROM room_state")
            .fetch_all(&self.pool)
            .await?
        {
            live_text.push_str(&s);
        }
        for s in sqlx::query_scalar::<_, String>("SELECT workspace_tree_json FROM room_revisions")
            .fetch_all(&self.pool)
            .await?
        {
            live_text.push_str(&s);
        }
        for s in sqlx::query_scalar::<_, String>(
            "SELECT payload_uri FROM room_step_journal WHERE status = 'committed'",
        )
        .fetch_all(&self.pool)
        .await?
        {
            live_text.push_str(&s);
        }
        for s in sqlx::query_scalar::<_, String>(
            "SELECT workspace_html FROM runs WHERE workspace_html IS NOT NULL",
        )
        .fetch_all(&self.pool)
        .await?
        {
            live_text.push_str(&s);
        }
        for s in sqlx::query_scalar::<_, String>(
            "SELECT outputs_json FROM runs WHERE outputs_json IS NOT NULL",
        )
        .fetch_all(&self.pool)
        .await?
        {
            live_text.push_str(&s);
        }
        let mut deleted = 0u64;
        for digest in all_blobs {
            if !live_text.contains(&digest) {
                let res = sqlx::query("DELETE FROM room_blobs WHERE digest = ?")
                    .bind(&digest)
                    .execute(&self.pool)
                    .await?;
                deleted += res.rows_affected();
            }
        }
        Ok(deleted)
    }

    /// Cryptographically shred `run_id` and all descendant child runs in SQLite (Slice 25).
    pub async fn shred_run(&self, run_id: &str, now_ms: i64) -> Result<ShredReport, sqlx::Error> {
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
            sqlx::query(
                "UPDATE runs SET
                    wrapped_dek = NULL,
                    shredded_at_ms = ?2,
                    workspace_html = '',
                    inputs_json = NULL,
                    outputs_json = NULL,
                    last_error = NULL,
                    lease_owner = NULL,
                    lease_expires_at_ms = NULL,
                    next_wake_at_ms = NULL,
                    updated_at_ms = ?2
                  WHERE run_id = ?1",
            )
            .bind(rid)
            .bind(now_ms)
            .execute(&mut *tx)
            .await?;

            sqlx::query("DELETE FROM room_callbacks WHERE run_id = ?1")
                .bind(rid)
                .execute(&mut *tx)
                .await?;
            sqlx::query("DELETE FROM step_refutations WHERE run_id = ?1")
                .bind(rid)
                .execute(&mut *tx)
                .await?;
            sqlx::query("DELETE FROM room_blobs WHERE room_id = ?1 OR room_id = ?2")
                .bind(rid)
                .bind(rk)
                .execute(&mut *tx)
                .await?;
            sqlx::query("DELETE FROM room_state WHERE run_id = ?1")
                .bind(rid)
                .execute(&mut *tx)
                .await?;
            sqlx::query("DELETE FROM room_revisions WHERE run_id = ?1")
                .bind(rid)
                .execute(&mut *tx)
                .await?;
            sqlx::query("DELETE FROM room_kernel_events WHERE run_id = ?1")
                .bind(rid)
                .execute(&mut *tx)
                .await?;
            sqlx::query("DELETE FROM room_step_journal WHERE run_id = ?1")
                .bind(rid)
                .execute(&mut *tx)
                .await?;
        }
        tx.commit().await?;

        Ok(ShredReport {
            run_ids,
            room_keys,
            shredded_at_ms: now_ms,
        })
    }

    pub async fn is_shredded(&self, run_id: &str) -> Result<bool, sqlx::Error> {
        let val: Option<Option<i64>> = sqlx::query_scalar(
            "SELECT shredded_at_ms FROM runs WHERE run_id = ?1 OR room_id = ?1 LIMIT 1",
        )
        .bind(run_id)
        .fetch_optional(&self.pool)
        .await?;
        Ok(matches!(val, Some(Some(_))))
    }

    pub async fn set_retention_policy(&self, run_id: &str, policy: &str) -> Result<(), sqlx::Error> {
        sqlx::query("UPDATE runs SET retention_policy = ?2 WHERE run_id = ?1 OR room_id = ?1")
            .bind(run_id)
            .bind(policy)
            .execute(&self.pool)
            .await?;
        Ok(())
    }
}
