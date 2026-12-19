//! Reading the product's existing `procedures` and `goals` tables — no copy, no second schema.
//!
//! The product already stores workflows. `procedures` holds a procedure's steps as JSONB (with
//! `name`, `goal`, `visibility`, `owner_id`, `tenant_id`); `goals` holds the contract as
//! `canonical_name` + `description` + `verification_requirement`. Nothing here creates a table or
//! copies a row. It answers one question — *this caller asks for this id; may they have it?* — and
//! hands back the Markdown the kernel parses.
//!
//! ## `body_md` first, JSONB as a fallback
//!
//! The kernel's document is Markdown. The product's rows predate it, so migration 238 adds a
//! nullable `body_md` to both tables: a row that was authored as a `.procedure.md` stores it
//! verbatim, and a row that was not is rendered from its columns. The render is deliberately
//! conservative — a step with no resolvable locator is an error, not a guess, because silently
//! turning an automated step into something else would run the wrong work and charge for it.
//!
//! ## Isolation
//!
//! The predicate is in the SQL, not in Rust: `visibility = 'public'`, or the caller owns the row,
//! or the caller's tenant is the row's tenant. A row that fails it is `None` — the same answer as
//! a row that does not exist, so a workflow cannot enumerate another tenant's ids.
//!
//! ## Honest scope
//!
//! The render cannot recover what the JSONB does not carry: a step's trust level becomes
//! `PinnedDomain` (the ceiling the document declares), and a step's budget becomes 0 because the
//! product meters spend through its gateway rather than per step. Both are stated in the rendered
//! frontmatter so a reader is not misled.

use std::collections::HashMap;

use async_trait::async_trait;
use htn_runtime_native::adapters::db::{DbKind, HypertextStore, StoredHypertext};
use serde_json::Value;
use sqlx::Row;

/// The trust ceiling a rendered document declares. The product has no per-step trust column, and
/// `PinnedDomain` is what its gateway calls are; a private field still needs a sanitizer, so this
/// does not widen what a stored workflow may read.
const RENDERED_TRUST: &str = "PINNED_DOMAIN";

/// A procedure/goal store backed by the product's Postgres.
#[derive(Clone)]
pub struct PgStore {
    pool: sqlx::PgPool,
}

impl PgStore {
    pub async fn connect(url: &str) -> Result<Self, String> {
        let mut options: sqlx::postgres::PgConnectOptions = url
            .parse()
            .map_err(|e| format!("parsing product database URL: {e}"))?;
        if let Some(cap) = std::env::var("HTN_PG_STATEMENT_CACHE")
            .ok()
            .and_then(|v| v.trim().parse::<usize>().ok())
        {
            options = options.statement_cache_capacity(cap);
        }
        let options = options
            .application_name("htn-server-store")
            .options([("statement_timeout", "30000")]);
        let pool = sqlx::postgres::PgPoolOptions::new()
            .max_connections(8)
            .acquire_timeout(std::time::Duration::from_secs(5))
            .max_lifetime(std::time::Duration::from_secs(1800))
            .idle_timeout(std::time::Duration::from_secs(300))
            .connect_with(options)
            .await
            .map_err(|e| format!("connecting to the product database: {e}"))?;
        Ok(Self { pool })
    }

    pub fn from_pool(pool: sqlx::PgPool) -> Self {
        Self { pool }
    }

    pub fn pool(&self) -> &sqlx::PgPool {
        &self.pool
    }

    async fn procedure(
        &self,
        caller: &str,
        id_or_slug: &str,
    ) -> Result<Option<StoredHypertext>, String> {
        let row = sqlx::query(
            "SELECT id::text AS id,
                    COALESCE(body_md, '') AS body_md,
                    name, goal, steps, parameter_schema,
                    visibility::text AS visibility,
                    owner_id,
                    tenant_id::text AS tenant_id
               FROM procedures
              WHERE t_invalid IS NULL
                AND availability = 'active'
                AND (id::text = $1
                     OR name = $1
                     OR lower(replace(name, ' ', '-')) = lower($1)
                     -- A published Way is also addressed by the submission it was approved from (S10
                     -- §3.10): `db://procedures/<goal_submissions.id>` resolves to the Way's parent row,
                     -- and that row's own visibility still decides who may run it.
                     OR id = (SELECT parent_procedure_id
                                FROM goal_submissions
                               WHERE id::text = $1
                                 AND status IN ('approved', 'ai_approved')
                                 AND parent_procedure_id IS NOT NULL))
                AND (visibility = 'public'
                     OR owner_id = $2
                     OR tenant_id = NULLIF($3, '')::uuid)
              ORDER BY version DESC
              LIMIT 1",
        )
        .bind(id_or_slug)
        .bind(caller)
        .bind(caller)
        .fetch_optional(&self.pool)
        .await
        .map_err(|e| format!("reading procedures: {e}"))?;

        let Some(row) = row else {
            return Ok(None);
        };
        let id: String = row.get("id");
        let body: String = row.get("body_md");
        let body = if body.trim().is_empty() {
            render_procedure(&row)?
        } else {
            body
        };
        Ok(Some(StoredHypertext {
            kind: DbKind::Procedure,
            source: format!("db:procedures/{id}"),
            id,
            body,
            owner: row.get::<Option<String>, _>("owner_id"),
            visibility: row.get("visibility"),
        }))
    }

    async fn goal(
        &self,
        caller: &str,
        id_or_slug: &str,
    ) -> Result<Option<StoredHypertext>, String> {
        let row = sqlx::query(
            "SELECT id::text AS id,
                    COALESCE(body_md, '') AS body_md,
                    canonical_name, description, verification_requirement,
                    visibility::text AS visibility,
                    owner_id, scope_type, scope_entity_id
               FROM goals
              WHERE t_invalid IS NULL
                AND merged_into_id IS NULL
                AND (id::text = $1
                     OR canonical_name = $1
                     OR normalized_name = lower($1))
                AND (visibility = 'public'
                     OR owner_id = $2
                     OR (scope_type = 'org' AND scope_entity_id = $3))
              ORDER BY version DESC
              LIMIT 1",
        )
        .bind(id_or_slug)
        .bind(caller)
        .bind(caller)
        .fetch_optional(&self.pool)
        .await
        .map_err(|e| format!("reading goals: {e}"))?;

        let Some(row) = row else {
            return Ok(None);
        };
        let id: String = row.get("id");
        let body: String = row.get("body_md");
        let body = if body.trim().is_empty() {
            render_goal(&row)?
        } else {
            body
        };
        Ok(Some(StoredHypertext {
            kind: DbKind::Goal,
            source: format!("db:goals/{id}"),
            id,
            body,
            owner: row.get::<Option<String>, _>("owner_id"),
            visibility: row.get("visibility"),
        }))
    }
}

#[async_trait]
impl HypertextStore for PgStore {
    async fn load(
        &self,
        kind: DbKind,
        caller: &str,
        id_or_slug: &str,
    ) -> Result<Option<StoredHypertext>, String> {
        match kind {
            DbKind::Procedure => self.procedure(caller, id_or_slug).await,
            DbKind::Goal => self.goal(caller, id_or_slug).await,
        }
    }
}

// ------------------------------------------------------------------ rendering

/// Render a `procedures` row as a `.procedure.md` document.
fn render_procedure(row: &sqlx::postgres::PgRow) -> Result<String, String> {
    let name: String = row.get("name");
    let goal: String = row.get("goal");
    let steps: sqlx::types::Json<Value> = row
        .try_get("steps")
        .map_err(|e| format!("procedures.steps is not JSON: {e}"))?;
    let parameters: sqlx::types::Json<Value> = row
        .try_get("parameter_schema")
        .map_err(|e| format!("procedures.parameter_schema is not JSON: {e}"))?;

    let steps = steps
        .0
        .as_array()
        .ok_or_else(|| "procedures.steps is not an array".to_string())?;
    if steps.is_empty() {
        return Err(format!(
            "procedure `{name}` has no body_md and no steps; publish it as markdown first"
        ));
    }

    let mut out = String::new();
    out.push_str("---\nhtn_type: procedure\n");
    out.push_str(&format!("trust_ceiling: {RENDERED_TRUST}\n"));
    out.push_str("max_cost_inr: 0\n");
    out.push_str("---\n");
    out.push_str(&format!("# {name}\n\n{goal}\n\n"));

    if let Some(properties) = parameters.0.get("properties").and_then(Value::as_object) {
        if !properties.is_empty() {
            out.push_str("## Inputs\n\n");
            for (key, schema) in properties {
                let kind = schema
                    .get("type")
                    .and_then(Value::as_str)
                    .unwrap_or("string");
                let sensitivity = if schema
                    .get("sensitive")
                    .and_then(Value::as_bool)
                    .unwrap_or(false)
                {
                    "PRIVATE"
                } else {
                    "INTERNAL"
                };
                out.push_str(&format!(
                    "- `{key}`: {kind} (sensitivity: {sensitivity})\n"
                ));
            }
            out.push('\n');
        }
    }

    out.push_str("## Steps\n\n");
    for (index, step) in steps.iter().enumerate() {
        let n = index + 1;
        let label = step_label(step, n);
        let url = step_url(step).ok_or_else(|| {
            format!(
                "procedure `{name}` step {n} (`{label}`) has no locator, and the row has no \
                 body_md; publish it as markdown so the step says where it goes"
            )
        })?;
        out.push_str(&format!("{n}. [{label}]({url})\n"));
        out.push_str(&format!("   - trust: {RENDERED_TRUST}\n   - max_cost_inr: 0\n"));
        if let Some(description) = step
            .get("description")
            .and_then(Value::as_str)
            .filter(|text| !text.trim().is_empty() && text.trim() != label)
        {
            out.push_str(&format!("   - description: {}\n", one_line(description)));
        }
        out.push('\n');
    }
    Ok(out)
}

/// Render a `goals` row as a `.goal.md` document.
fn render_goal(row: &sqlx::postgres::PgRow) -> Result<String, String> {
    let name: String = row.get("canonical_name");
    let description: Option<String> = row.get("description");
    let requirement: sqlx::types::Json<Value> = row
        .try_get("verification_requirement")
        .map_err(|e| format!("goals.verification_requirement is not JSON: {e}"))?;

    let mut out = String::new();
    out.push_str("---\nhtn_type: goal\n");
    out.push_str(&format!("trust_ceiling: {RENDERED_TRUST}\n"));
    out.push_str("max_cost_inr: 0\n");
    out.push_str("---\n");
    out.push_str(&format!("# {name}\n\n"));
    if let Some(description) = description.as_deref().filter(|text| !text.trim().is_empty()) {
        out.push_str(&format!("{}\n\n", description.trim()));
    }
    out.push_str("## Verify\n\n");

    // `{checks: [{name, ...}]}` is what the product writes; a bare array is accepted too.
    let checks: Vec<Value> = requirement
        .0
        .get("checks")
        .and_then(Value::as_array)
        .or_else(|| requirement.0.as_array())
        .cloned()
        .unwrap_or_default();
    if checks.is_empty() {
        return Err(format!(
            "goal `{name}` has no body_md and no verification requirement; publish it as \
             markdown first"
        ));
    }
    for (index, check) in checks.iter().enumerate() {
        let n = index + 1;
        let label = step_label(check, n);
        let url = step_url(check).ok_or_else(|| {
            format!(
                "goal `{name}` check {n} (`{label}`) has no locator, and the row has no body_md; \
                 publish it as markdown so the check says how it is verified"
            )
        })?;
        let assert = check
            .get("assert")
            .and_then(Value::as_str)
            .unwrap_or("$.passed == true");
        out.push_str(&format!("{n}. [{label}]({url})\n"));
        out.push_str(&format!(
            "   - trust: {RENDERED_TRUST}\n   - max_cost_inr: 0\n   - assert: {assert}\n\n"
        ));
    }
    Ok(out)
}

fn step_label(step: &Value, n: usize) -> String {
    for key in ["title", "name", "action", "description"] {
        if let Some(text) = step.get(key).and_then(Value::as_str) {
            if !text.trim().is_empty() {
                return one_line(text);
            }
        }
    }
    format!("Step {n}")
}

fn step_url(step: &Value) -> Option<String> {
    // A published Way's steps point at the child Ways (`subprocedure_ref`), not at a URL (S10 §3.10).
    // Rendering them as `db://procedures/<id>` is what makes a parent Way runnable as a document: the
    // parser classifies it as a `[procedure]` step and the worker spawns a child room.
    if let Some(id) = step
        .pointer("/subprocedure_ref/procedure_id")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|id| !id.is_empty())
    {
        return Some(format!("db:procedures/{id}"));
    }
    if let Some(url) = step.get("url").and_then(Value::as_str) {
        if !url.trim().is_empty() {
            return Some(url.trim().to_string());
        }
    }
    if let Some(value) = step
        .pointer("/locator/value")
        .and_then(Value::as_str)
        .filter(|value| !value.trim().is_empty())
    {
        return match step.pointer("/locator/type").and_then(Value::as_str) {
            Some("tool") => Some(format!("mcp+{value}")),
            _ => Some(value.trim().to_string()),
        };
    }
    if let Some(human) = step.get("human").and_then(Value::as_bool) {
        if human {
            return Some("human:approve".to_string());
        }
    }
    if step.get("kind").and_then(Value::as_str) == Some("human") {
        return Some("human:approve".to_string());
    }
    None
}

fn one_line(text: &str) -> String {
    text.split_whitespace().collect::<Vec<_>>().join(" ")
}

// -------------------------------------------------------------------- fixture

/// A store built from rows a test already has. Not a schema — a fixture, so a test can prove the
/// worker without a Postgres instance, and the production path stays the SQL above.
#[derive(Clone, Default)]
pub struct FixtureStore {
    rows: HashMap<(DbKind, String), StoredHypertext>,
}

impl FixtureStore {
    pub fn new() -> Self {
        Self::default()
    }

    /// Add a document owned by `owner` with `visibility` (`public` or `private`).
    pub fn add(
        mut self,
        kind: DbKind,
        id: &str,
        owner: &str,
        visibility: &str,
        body: impl Into<String>,
    ) -> Self {
        self.rows.insert(
            (kind, id.to_string()),
            StoredHypertext {
                kind,
                id: id.to_string(),
                source: htn_runtime_native::adapters::db::url_for(kind, id),
                body: body.into(),
                owner: Some(owner.to_string()),
                visibility: visibility.to_string(),
            },
        );
        self
    }
}

#[async_trait]
impl HypertextStore for FixtureStore {
    async fn load(
        &self,
        kind: DbKind,
        caller: &str,
        id_or_slug: &str,
    ) -> Result<Option<StoredHypertext>, String> {
        let Some(row) = self.rows.get(&(kind, id_or_slug.to_string())) else {
            return Ok(None);
        };
        let readable =
            row.visibility == "public" || row.owner.as_deref() == Some(caller);
        Ok(if readable { Some(row.clone()) } else { None })
    }
}
