//! The product's `problem_bank` and `procedure_rollouts` (`db/258`), when Postgres is configured.
//!
//! The kernel's own SQLite file holds both tables too, and a standalone kernel keeps using it. A
//! hosted deployment puts them in Postgres beside `procedures` and `goals`, so Creator Studio, the
//! cross-Way Goal scoreboards and a container redeploy all see the same rows: a regression fixture
//! that lives only in a container's filesystem is a fixture that disappears with the container.
//!
//! ## Honest scope
//!
//! `procedure_rollouts.procedure_row_id` is a `uuid` with a foreign key to `procedures`, and the
//! registry's procedure id is not always one. A row whose id is not a uuid is skipped and logged
//! rather than invented — a rollout pinned to the wrong procedure is worse than one not pinned.
//! Writes are best-effort: a Postgres hiccup must not fail a room that already verified.

use sqlx::postgres::{PgPool, PgPoolOptions};
use sqlx::Row;

use crate::db::ProblemRow;

pub struct PgBank {
    pool: PgPool,
}

impl PgBank {
    pub async fn connect(url: &str) -> Result<Self, sqlx::Error> {
        let mut options: sqlx::postgres::PgConnectOptions = url.parse()?;
        if let Some(cap) = std::env::var("HTN_PG_STATEMENT_CACHE")
            .ok()
            .and_then(|v| v.trim().parse::<usize>().ok())
        {
            options = options.statement_cache_capacity(cap);
        }
        let options = options
            .application_name("htn-server-bank")
            .options([("statement_timeout", "15000")]);
        let pool = PgPoolOptions::new()
            .max_connections(4)
            .acquire_timeout(std::time::Duration::from_secs(5))
            .max_lifetime(std::time::Duration::from_secs(1800))
            .idle_timeout(std::time::Duration::from_secs(300))
            .connect_with(options)
            .await?;
        Ok(Self { pool })
    }

    pub fn pool(&self) -> &PgPool {
        &self.pool
    }

    /// Insert or refresh a problem. `created_at` is left alone on conflict: when a fixture was
    /// first mined is a fact.
    pub async fn upsert_problem(&self, problem: &ProblemRow) -> Result<(), sqlx::Error> {
        let pinned: Option<serde_json::Value> = problem
            .pinned_json
            .as_deref()
            .and_then(|text| serde_json::from_str(text).ok());
        sqlx::query(
            "INSERT INTO problem_bank (
                problem_id, tenant_id, goal_id, title, summary, difficulty_tier,
                source_bb_uri, fixture_workspace_bb_uri, created_from_run_id, reference_proce_id,
                pinned_json, attempt_count, pass_count
             ) VALUES (
                $1, $2, $3::uuid, $4, $5, $6, $7, $8, $9, $10, $11::jsonb, $12, $13
             )
             ON CONFLICT (problem_id) DO UPDATE SET
                title = EXCLUDED.title,
                summary = EXCLUDED.summary,
                difficulty_tier = EXCLUDED.difficulty_tier,
                source_bb_uri = EXCLUDED.source_bb_uri,
                fixture_workspace_bb_uri = EXCLUDED.fixture_workspace_bb_uri,
                reference_proce_id = EXCLUDED.reference_proce_id,
                pinned_json = EXCLUDED.pinned_json",
        )
        .bind(&problem.problem_id)
        .bind(&problem.tenant_id)
        .bind(uuid_of(&problem.goal_id))
        .bind(&problem.title)
        .bind(&problem.summary)
        .bind(&problem.difficulty_tier)
        .bind(&problem.source_bb_uri)
        .bind(&problem.fixture_workspace_bb_uri)
        .bind(&problem.created_from_room_id)
        .bind(&problem.reference_proce_id)
        .bind(pinned)
        .bind(problem.attempt_count as i32)
        .bind(problem.pass_count as i32)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    /// One attempt at a problem, counted where the scoreboard reads it.
    pub async fn record_attempt(
        &self,
        problem_id: &str,
        passed: bool,
    ) -> Result<(), sqlx::Error> {
        sqlx::query(
            "UPDATE problem_bank
                SET attempt_count = attempt_count + 1,
                    pass_count = pass_count + $2
              WHERE problem_id = $1",
        )
        .bind(problem_id)
        .bind(if passed { 1i32 } else { 0 })
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    /// The cascade's durable weight for one procedure (`db/258`).
    pub async fn put_rollout(
        &self,
        procedure_id: &str,
        goal_id: Option<&str>,
        stage: &str,
        canary_pct: i32,
        shadow_report: Option<&serde_json::Value>,
    ) -> Result<bool, sqlx::Error> {
        let Some(procedure_row_id) = uuid_of(procedure_id) else {
            // Not a uuid: the foreign key would refuse it, and pinning a rollout to a guess is worse
            // than not pinning it. The caller logs.
            return Ok(false);
        };
        sqlx::query(
            "INSERT INTO procedure_rollouts (procedure_row_id, goal_id, stage, canary_pct, shadow_report)
             VALUES ($1::uuid, $2::uuid, $3, $4, $5::jsonb)
             ON CONFLICT (procedure_row_id) DO UPDATE SET
                goal_id = COALESCE(EXCLUDED.goal_id, procedure_rollouts.goal_id),
                stage = EXCLUDED.stage,
                canary_pct = EXCLUDED.canary_pct,
                shadow_report = COALESCE(EXCLUDED.shadow_report, procedure_rollouts.shadow_report),
                updated_at = now()",
        )
        .bind(procedure_row_id)
        .bind(goal_id.and_then(uuid_of))
        .bind(stage)
        .bind(canary_pct)
        .bind(shadow_report)
        .execute(&self.pool)
        .await?;
        Ok(true)
    }

    /// `(stage, canary_pct)` for one procedure, if a rollout row exists.
    pub async fn rollout(&self, procedure_id: &str) -> Result<Option<(String, i32)>, sqlx::Error> {
        let Some(procedure_row_id) = uuid_of(procedure_id) else {
            return Ok(None);
        };
        let row = sqlx::query(
            "SELECT stage, canary_pct FROM procedure_rollouts WHERE procedure_row_id = $1::uuid",
        )
        .bind(procedure_row_id)
        .fetch_optional(&self.pool)
        .await?;
        Ok(row.map(|row| (row.get("stage"), row.get("canary_pct"))))
    }

    /// One problem by id, decoded the way the kernel's own row is.
    pub async fn problem(&self, problem_id: &str) -> Result<Option<ProblemRow>, sqlx::Error> {
        let row = sqlx::query(
            "SELECT problem_id, tenant_id, goal_id::text AS goal_id, title, summary,
                    difficulty_tier, source_bb_uri, fixture_workspace_bb_uri,
                    created_from_run_id, reference_proce_id, pinned_json::text AS pinned_json,
                    attempt_count, pass_count,
                    (EXTRACT(EPOCH FROM created_at) * 1000)::bigint AS created_at_ms
               FROM problem_bank WHERE problem_id = $1",
        )
        .bind(problem_id)
        .fetch_optional(&self.pool)
        .await?;
        Ok(row.map(|row| ProblemRow {
            problem_id: row.get("problem_id"),
            tenant_id: row.get("tenant_id"),
            goal_id: row.get::<Option<String>, _>("goal_id").unwrap_or_default(),
            title: row.get("title"),
            summary: row.get("summary"),
            difficulty_tier: row.get("difficulty_tier"),
            source_bb_uri: row.get("source_bb_uri"),
            fixture_workspace_bb_uri: row.get("fixture_workspace_bb_uri"),
            created_from_room_id: row.get("created_from_run_id"),
            reference_proce_id: row.get("reference_proce_id"),
            // `problem_bank` (258) has no bounty column; the kernel's own table does.
            bounty_inr: 0.0,
            attempt_count: row.get::<i32, _>("attempt_count") as i64,
            pass_count: row.get::<i32, _>("pass_count") as i64,
            pinned_json: row.get("pinned_json"),
            created_at_ms: row.get("created_at_ms"),
        }))
    }
}

/// A uuid as text, or `None` when the id is not one.
fn uuid_of(id: &str) -> Option<&str> {
    if uuid::Uuid::parse_str(id).is_ok() {
        Some(id)
    } else {
        None
    }
}
