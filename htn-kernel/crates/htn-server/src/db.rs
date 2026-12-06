//! SQLite persistence: the runs, their `workspace.html`, and nothing else.
//!
//! The document is the state. A run row holds the workflow text it was started from and the latest
//! `workspace.html`; everything else — step statuses, field values, the escrow ledger, the revision
//! history — is inside that document. A restart therefore needs no schema migration and no
//! reconstruction logic: parse the text, read the document, and continue.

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
    created_at_ms   INTEGER NOT NULL,
    updated_at_ms   INTEGER NOT NULL
);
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
    pub created_at_ms: i64,
    pub updated_at_ms: i64,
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
        Ok(Self { pool })
    }

    pub async fn insert(&self, row: &RunRow) -> Result<(), sqlx::Error> {
        sqlx::query(
            "INSERT INTO runs (run_id, procedure_text, goal_text, workspace_html, status, hybrid, created_at_ms, updated_at_ms)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)",
        )
        .bind(&row.run_id)
        .bind(&row.procedure_text)
        .bind(&row.goal_text)
        .bind(&row.workspace_html)
        .bind(&row.status)
        .bind(if row.hybrid { 1_i64 } else { 0 })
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
}

fn row_from(row: sqlx::sqlite::SqliteRow) -> RunRow {
    RunRow {
        run_id: row.get("run_id"),
        procedure_text: row.get("procedure_text"),
        goal_text: row.get("goal_text"),
        workspace_html: row.get("workspace_html"),
        status: row.get("status"),
        hybrid: row.get::<i64, _>("hybrid") != 0,
        created_at_ms: row.get("created_at_ms"),
        updated_at_ms: row.get("updated_at_ms"),
    }
}
