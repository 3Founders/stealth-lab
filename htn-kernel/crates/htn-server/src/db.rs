//! SQLite persistence: the runs, their `workspace.html`, and the clearinghouse's registry.
//!
//! The document is the state. A run row holds the workflow text it was started from and the latest
//! `workspace.html`; everything else — step statuses, field values, the escrow ledger, the revision
//! history — is inside that document. A restart therefore needs no schema migration and no
//! reconstruction logic: parse the text, read the document, and continue.
//!
//! The registry tables are separate on purpose. A run is one purchase; a registry row is a claim
//! about who may serve a goal, and it outlives every run. Keeping them apart means a buyer's
//! documents can be pruned without losing the fee history `TaskRank` is computed from.

use std::path::Path;

use sqlx::sqlite::{SqliteConnectOptions, SqlitePool, SqlitePoolOptions};
use sqlx::Row;

const SCHEMA: &str = r#"
CREATE TABLE IF NOT EXISTS runs (
    run_id          TEXT PRIMARY KEY,
    procedure_text  TEXT NOT NULL,
    goal_text       TEXT,
    workspace_html  TEXT NOT NULL,
    status          TEXT NOT NULL,
    hybrid          INTEGER NOT NULL DEFAULT 0,
    procedure_id    TEXT,
    goal_uri        TEXT,
    created_at_ms   INTEGER NOT NULL,
    updated_at_ms   INTEGER NOT NULL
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

#[derive(Clone)]
pub struct Db {
    pool: SqlitePool,
}

#[derive(Clone, Debug)]
pub struct RunRow {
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
        ensure_run_columns(&pool).await?;
        Ok(Self { pool })
    }

    pub async fn insert(&self, row: &RunRow) -> Result<(), sqlx::Error> {
        sqlx::query(
            "INSERT INTO runs (run_id, procedure_text, goal_text, workspace_html, status, hybrid, procedure_id, goal_uri, created_at_ms, updated_at_ms)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10)",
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

    pub async fn load(&self, run_id: &str) -> Result<Option<RunRow>, sqlx::Error> {
        let row = sqlx::query("SELECT * FROM runs WHERE run_id = ?1")
            .bind(run_id)
            .fetch_optional(&self.pool)
            .await?;
        Ok(row.map(row_from))
    }

    pub async fn all(&self) -> Result<Vec<RunRow>, sqlx::Error> {
        let rows = sqlx::query("SELECT * FROM runs ORDER BY created_at_ms ASC")
            .fetch_all(&self.pool)
            .await?;
        Ok(rows.into_iter().map(row_from).collect())
    }

    /// Runs a restarted server should pick up again.
    pub async fn unfinished(&self) -> Result<Vec<RunRow>, sqlx::Error> {
        let rows = sqlx::query("SELECT * FROM runs WHERE status IN ('RUNNING', 'READY_FOR_COMMIT') ORDER BY created_at_ms ASC")
            .fetch_all(&self.pool)
            .await?;
        Ok(rows.into_iter().map(row_from).collect())
    }

    /// The most recent verified documents, newest first. Stage 0 replays these.
    pub async fn verified_workspaces(&self, limit: usize) -> Result<Vec<RunRow>, sqlx::Error> {
        let rows = sqlx::query(
            "SELECT * FROM runs WHERE status = 'VERIFIED' ORDER BY updated_at_ms DESC LIMIT ?1",
        )
        .bind(limit as i64)
        .fetch_all(&self.pool)
        .await?;
        Ok(rows.into_iter().map(row_from).collect())
    }

    // ------------------------------------------------------------- registry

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

/// Add the two routing columns to a `runs` table created before they existed.
///
/// `CREATE TABLE IF NOT EXISTS` does not alter an existing table, and this store keeps production
/// documents. Adding a nullable column is the only migration that is safe to run unattended, so it
/// is the only one here.
async fn ensure_run_columns(pool: &SqlitePool) -> Result<(), sqlx::Error> {
    let rows = sqlx::query("PRAGMA table_info(runs)").fetch_all(pool).await?;
    let mut columns: Vec<String> = rows
        .iter()
        .map(|row| row.get::<String, _>("name"))
        .collect();

    for (name, statement) in [
        ("procedure_id", "ALTER TABLE runs ADD COLUMN procedure_id TEXT"),
        ("goal_uri", "ALTER TABLE runs ADD COLUMN goal_uri TEXT"),
    ] {
        if !columns.iter().any(|column| column == name) {
            sqlx::query(statement).execute(pool).await?;
            columns.push(name.to_string());
        }
    }
    Ok(())
}

fn row_from(row: sqlx::sqlite::SqliteRow) -> RunRow {
    RunRow {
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
    }
}
