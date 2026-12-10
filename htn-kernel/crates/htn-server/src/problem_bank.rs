//! The problem bank: knowledge becomes a `.goal` contract, a corrected room becomes a regression
//! case, and an attempt is just a room that is graded by the contract.
//!
//! ## Nothing here is a second workflow format
//!
//! A problem *is* a `goals` row plus a fixture blob plus a scoreboard. Grading is the engine
//! running the goal's `## Verify` steps — the same `.wasm` linters, inline `assert:` expressions and
//! `htn://human` reviews any other run uses. There is no separate problem schema to drift.
//!
//! ## Why the pinned values are a column
//!
//! A regression case is "the specialist said this field should be X". The `.goal` is public, so the
//! answer cannot live in it; `problem_bank.pinned_json` holds it, and the generated goal's Verify
//! step compares the attempt's output against the value the arena passes in. That keeps the
//! contract runnable by anyone while the ground truth stays with the server.
//!
//! ## Honest scope
//!
//! Mining is deliberately conservative. It only fires on a room that *verified* and has at least
//! one pinned field, it redacts through `redacted_for_repro` before anything is stored, and it
//! writes one regression problem per room — not one per field. A room where a person corrected
//! five fields is one edge case, and five near-identical problems would be five ways to inflate a
//! pass rate.

use std::collections::BTreeMap;

use htn_core::blackboard::BlackboardDoc;
use htn_core::parser::{parse_for_path, HtnType, Sensitivity, Step, Workflow};
use indexmap::IndexMap;
use serde_json::{json, Map, Value};

use crate::db::{GoalRow, ProblemRow};
use crate::knowledge::EmbeddingProvider;

/// Where the equality verifier lives. The same well-known CDN shape the day-1 pack uses; a host
/// registers it locally in a test (`register_wasm`) and serves it in production.
pub const FIELD_EQUALITY_URL: &str = "https://verifiers.kell.example/field-equality.wasm";

/// The tiers a problem may be minted into.
pub const TIERS: [&str; 4] = ["FOUNDATIONAL", "INTERMEDIATE", "EXPERT", "REGRESSION"];

#[derive(Clone, Debug, Default)]
pub struct MintRequest {
    pub source_id: Option<String>,
    pub goal_md: String,
    pub fixture_inputs: IndexMap<String, Value>,
    pub difficulty_tier: Option<String>,
    pub bounty_inr: f64,
    pub reference_proce_id: Option<String>,
    pub title: Option<String>,
    pub summary: Option<String>,
}

/// Why a mint was refused. Every variant is the caller's mistake, so the route answers 4xx.
#[derive(Clone, Debug)]
pub struct Refused(pub String);

impl std::fmt::Display for Refused {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}", self.0)
    }
}

/// A `.goal` document is a contract, so it must parse, must be a goal, and must have at least one
/// verification step. A goal with an empty `## Verify` is a problem nobody can be graded on.
pub fn validate_goal(goal_md: &str) -> Result<Workflow, Refused> {
    let goal = parse_for_path(goal_md, "problem.goal.md")
        .map_err(|e| Refused(format!("the goal does not parse: {e}")))?;
    if goal.htn_type != HtnType::Goal {
        return Err(Refused(
            "the contract must be a `.goal` document (htn_type: goal)".to_string(),
        ));
    }
    if goal.steps.is_empty() {
        return Err(Refused(
            "the goal has no `## Verify` steps, so nothing could grade an attempt".to_string(),
        ));
    }
    if goal.steps.iter().all(Step::is_human) {
        return Err(Refused(
            "every verification step is `htn://human`; an attempt could never be graded \
             automatically"
                .to_string(),
        ));
    }
    htn_core::ifc::validate(&goal).map_err(|e| Refused(format!("the goal is not allowed: {e}")))?;
    Ok(goal)
}

/// Every blackboard field the goal's verification reads, in a stable order.
pub fn fields_referenced(goal: &Workflow) -> Vec<String> {
    let mut names: BTreeMap<String, ()> = BTreeMap::new();
    let mut collect = |text: &str| {
        let bytes = text.as_bytes();
        let mut i = 0usize;
        while i + 1 < bytes.len() {
            if bytes[i] == b'$' && bytes[i + 1] == b'.' {
                let mut j = i + 2;
                while j < bytes.len()
                    && (bytes[j].is_ascii_alphanumeric() || bytes[j] == b'_')
                {
                    j += 1;
                }
                if j > i + 2 {
                    names.insert(text[i + 2..j].to_string(), ());
                }
                i = j;
            } else {
                i += 1;
            }
        }
    };
    for step in &goal.steps {
        for expression in step.inputs.values() {
            collect(expression);
        }
        if let Some(assert) = &step.assert {
            collect(assert);
        }
        if let Some(when) = &step.when {
            collect(when);
        }
    }
    names.into_keys().collect()
}

/// Store a goal and its problem row.
#[allow(clippy::too_many_arguments)]
async fn store(
    state: &crate::AppState,
    tenant: &str,
    owner: Option<&str>,
    problem_id: &str,
    goal_md: &str,
    title: &str,
    summary: &str,
    tier: &str,
    source_bb_uri: Option<&str>,
    fixture_workspace_bb_uri: Option<&str>,
    created_from_room_id: Option<&str>,
    reference_proce_id: Option<&str>,
    bounty_inr: f64,
    pinned: Option<&Value>,
) -> Result<ProblemRow, String> {
    let now = state.now() as i64;
    let goal_id = format!("goal-{problem_id}");
    let goal = GoalRow {
        id: goal_id.clone(),
        tenant_id: Some(tenant.to_string()),
        owner_id: owner.map(str::to_string),
        title: title.to_string(),
        body_md: goal_md.to_string(),
        source_bb_uri: source_bb_uri.map(str::to_string),
        created_at_ms: now,
    };
    state.db.put_goal(&goal).await.map_err(|e| e.to_string())?;

    let row = ProblemRow {
        problem_id: problem_id.to_string(),
        tenant_id: tenant.to_string(),
        goal_id,
        title: title.to_string(),
        summary: summary.to_string(),
        difficulty_tier: tier.to_string(),
        source_bb_uri: source_bb_uri.map(str::to_string),
        fixture_workspace_bb_uri: fixture_workspace_bb_uri.map(str::to_string),
        created_from_room_id: created_from_room_id.map(str::to_string),
        reference_proce_id: reference_proce_id.map(str::to_string),
        bounty_inr,
        attempt_count: 0,
        pass_count: 0,
        pinned_json: pinned.map(|value| value.to_string()),
        created_at_ms: now,
    };
    state.db.put_problem(&row).await.map_err(|e| e.to_string())?;
    // The same row in the product's Postgres when there is one, so Creator Studio and the
    // cross-Way scoreboards read it beside `procedures`/`goals` (`db/258`). Best-effort: the
    // kernel's own copy is authoritative for this server, and a Postgres hiccup must not fail a
    // mint that already happened.
    if let Some(bank) = state.bank.as_ref() {
        if let Err(error) = bank.upsert_problem(&row).await {
            eprintln!("problem {}: could not mirror to Postgres: {error}", row.problem_id);
        }
    }
    Ok(row)
}

/// Mint a problem from a knowledge source and a candidate `.goal`.
pub async fn mint_from_knowledge(
    state: &crate::AppState,
    tenant: &str,
    owner: Option<&str>,
    request: &MintRequest,
) -> Result<ProblemRow, Refused> {
    let goal = validate_goal(&request.goal_md)?;

    let source = match request.source_id.as_deref() {
        Some(source_id) => Some(
            state
                .db
                .get_knowledge_source(tenant, source_id)
                .await
                .map_err(|e| Refused(e.to_string()))?
                .ok_or_else(|| Refused(format!("no knowledge source `{source_id}`")))?,
        ),
        None => None,
    };

    let tier = request
        .difficulty_tier
        .clone()
        .unwrap_or_else(|| "INTERMEDIATE".to_string())
        .to_ascii_uppercase();
    if !TIERS.contains(&tier.as_str()) {
        return Err(Refused(format!(
            "difficulty_tier `{tier}` is not one of {}",
            TIERS.join(", ")
        )));
    }
    if request.bounty_inr < 0.0 {
        return Err(Refused("bounty_inr cannot be negative".to_string()));
    }

    // The fixture is the inputs the contract expects, stored as a JSON blob so an attempt can be
    // replayed without the caller having to remember them.
    let fixture_uri = if request.fixture_inputs.is_empty() {
        None
    } else {
        let bytes = serde_json::to_vec(&Value::Object(
            request
                .fixture_inputs
                .iter()
                .map(|(k, v)| (k.clone(), v.clone()))
                .collect(),
        ))
        .map_err(|e| Refused(e.to_string()))?;
        Some(
            state
                .store_knowledge_blob(tenant, &bytes, "application/json")
                .await
                .map_err(Refused)?,
        )
    };

    let title = request
        .title
        .clone()
        .unwrap_or_else(|| goal.title.clone())
        .trim()
        .to_string();
    let summary = request
        .summary
        .clone()
        .unwrap_or_else(|| format!("Minted from {}", source.as_ref().map(|s| s.title.as_str()).unwrap_or("a knowledge source")));

    let problem_id = format!("problem-{}", uuid::Uuid::new_v4());
    store(
        state,
        tenant,
        owner,
        &problem_id,
        &request.goal_md,
        &title,
        &summary,
        &tier,
        source.as_ref().map(|s| s.source_bb_uri.as_str()),
        fixture_uri.as_deref(),
        None,
        request.reference_proce_id.as_deref(),
        request.bounty_inr,
        None,
    )
    .await
    .map_err(Refused)
}

/// The `.goal` a mined regression case gets.
///
/// Two inputs — `pinned`, the values the specialist left behind, and `actual`, what the attempt
/// produced — and one step that compares them. The comparison is a capability-zero `.wasm`, so the
/// verdict is reproducible and no model is in the loop.
///
/// An attempt must supply both: `pinned` comes from `problem_bank.pinned_json`, and `actual` is
/// whatever the solver claims it produced. That is the whole contract — a regression case is
/// "reproduce these values", and it says so rather than implying a comparison it cannot make.
pub fn regression_goal_md(title: &str) -> String {
    format!(
        "---\n\
         htn_type: goal\n\
         version: \"1.0\"\n\
         trust_ceiling: SESSION_SANDBOX\n\
         max_cost_inr: 0\n\
         ---\n\
         # Regression: {title}\n\n\
         A person corrected this run. The values they pinned are the ground truth; an attempt has \
         to reproduce them.\n\n\
         ## Inputs\n\n\
         - `pinned`: object (sensitivity: INTERNAL) — the values the specialist pinned\n\
         - `actual`: object (sensitivity: INTERNAL) — the values an attempt produced\n\n\
         ## Verify\n\n\
         1. [The pinned values are reproduced]({FIELD_EQUALITY_URL})\n\
         \x20  - trust: SessionSandbox\n\
         \x20  - max_cost_inr: 0\n\
         \x20  - inputs: {{ expected: $pinned, actual: $actual }}\n\
         \x20  - outputs: {{ passed: $.passed, mismatches: $.mismatches }}\n\
         \x20  - assert: $.passed == true\n"
    )
}

/// A room that verified and carries a human correction becomes a regression problem.
pub async fn mine_regression(
    state: &crate::AppState,
    row: &crate::db::RoomRow,
    doc: &BlackboardDoc,
) -> Result<Option<ProblemRow>, String> {
    let pinned: Vec<(String, Value)> = doc
        .fields
        .iter()
        .filter(|(_, field)| field.pinned)
        .map(|(key, field)| (key.clone(), field.value.clone()))
        .collect();
    if pinned.is_empty() {
        return Ok(None);
    }

    let tenant = row.tenant_id.clone().unwrap_or_else(|| "public".to_string());
    let owner = row.owner_id.clone();

    // Redact before anything leaves the room: a PRIVATE field is replaced with a schema-valid
    // placeholder, and the pin flag is dropped so the fixture cannot claim the placeholder was the
    // specialist's answer.
    let redacted = doc.redacted_for_repro();
    let html = redacted.to_html();
    let fixture_uri = state
        .store_blob(row.room_id(), html.as_bytes(), "text/html")
        .await?;

    let title = if doc.title.trim().is_empty() {
        "a corrected run".to_string()
    } else {
        doc.title.clone()
    };
    let goal_md = regression_goal_md(&title);
    // The generated goal has to parse before it is stored: a synthesizer that can write an invalid
    // contract is worse than one that refuses.
    validate_goal(&goal_md).map_err(|e| e.to_string())?;

    let problem_id = format!("problem-{}", uuid::Uuid::new_v4());
    let pinned_value = Value::Object(
        pinned
            .iter()
            .map(|(key, value)| (key.clone(), value.clone()))
            .collect::<Map<String, Value>>(),
    );
    let problem = store(
        state,
        &tenant,
        owner.as_deref(),
        &problem_id,
        &goal_md,
        &format!("Regression: {title}"),
        "Mined from a room where a person pinned a value over the agent's output.",
        "REGRESSION",
        None,
        Some(&fixture_uri),
        Some(row.room_id()),
        row.procedure_id.as_deref(),
        0.0,
        Some(&pinned_value),
    )
    .await?;
    Ok(Some(problem))
}

/// One problem, with its contract, for the arena to hand out.
pub async fn problem_detail(
    state: &crate::AppState,
    tenant: &str,
    problem_id: &str,
) -> Result<Option<(ProblemRow, GoalRow)>, String> {
    let Some(problem) = state
        .db
        .get_problem(tenant, problem_id)
        .await
        .map_err(|e| e.to_string())?
    else {
        return Ok(None);
    };
    let goal = state
        .db
        .get_goal(&problem.goal_id)
        .await
        .map_err(|e| e.to_string())?
        .ok_or_else(|| format!("problem `{problem_id}` points at a missing goal"))?;
    Ok(Some((problem, goal)))
}

/// A problem's pass rate, or `None` when nobody has tried it. A rate of 0/0 is not 0%.
pub fn pass_rate(problem: &ProblemRow) -> Option<f64> {
    if problem.attempt_count <= 0 {
        return None;
    }
    Some(problem.pass_count as f64 / problem.attempt_count as f64)
}

/// The `.proce` a specialist solves in: one form step that writes every field the goal reads.
pub fn specialist_procedure(problem: &ProblemRow, goal: &Workflow) -> String {
    let fields = fields_referenced(goal);
    let outputs: Vec<String> = fields
        .iter()
        .map(|field| format!("{field}: $.{field}"))
        .collect();
    let outputs = if outputs.is_empty() {
        "ok: $.ok".to_string()
    } else {
        outputs.join(", ")
    };
    format!(
        "---\nhtn_type: procedure\nversion: \"1.0\"\ntrust_ceiling: SESSION_SANDBOX\n\
         max_cost_inr: 0\n---\n# Solve: {}\n\n{}\n\n## Steps\n\n\
         1. [Fill in the values](human:?mode=form)\n\
         \x20  - trust: SessionSandbox\n\
         \x20  - max_cost_inr: 0\n\
         \x20  - outputs: {{ {outputs} }}\n",
        problem.title, problem.summary
    )
}

/// The `.proce` an agent attempt runs is the challenger, unchanged: the fixture is the room's
/// inputs, and the goal is the contract. There is nothing for this module to add.
pub fn agent_procedure(challenger_md: &str) -> String {
    challenger_md.to_string()
}

/// Embed a source's title so a query can find the document itself, not only its chunks.
pub fn source_summary(source: &crate::db::KnowledgeSourceRow) -> Value {
    json!({
        "source_id": source.source_id,
        "source_bb_uri": source.source_bb_uri,
        "title": source.title,
        "mime_type": source.mime_type,
        "sensitivity": source.sensitivity,
        "chunk_count": source.chunk_count,
        "embedding_model": source.embedding_model,
    })
}

/// Record the outcome of an attempt.
///
/// Only a room launched against a problem carries a `goal_id` that resolves to one, so a normal
/// room is a no-op. A pass and an attempt are written in one statement, so the pass rate can never
/// be `1/0`.
pub async fn settle_attempt(state: &crate::AppState, row: &crate::db::RoomRow, passed: bool) {
    let Some(goal_id) = row.goal_id.as_deref() else {
        return;
    };
    let tenant = row.tenant_id.clone().unwrap_or_else(|| "public".to_string());
    let Ok(Some(problem)) = state.db.problem_for_goal(&tenant, goal_id).await else {
        return;
    };
    if let Err(error) = state
        .db
        .record_attempt(&problem.problem_id, passed)
        .await
    {
        eprintln!(
            "problem {}: could not record the attempt: {error}",
            problem.problem_id
        );
    }
    if let Some(bank) = state.bank.as_ref() {
        if let Err(error) = bank.record_attempt(&problem.problem_id, passed).await {
            eprintln!(
                "problem {}: could not record the attempt in Postgres: {error}",
                problem.problem_id
            );
        }
    }
}

/// A `Sensitivity` from a stored label. Anything unknown is treated as `PRIVATE`, because guessing
/// downward would widen who can read it.
pub fn sensitivity_from(label: &str) -> Sensitivity {
    Sensitivity::parse(label).unwrap_or(Sensitivity::Private)
}

/// The embedder a deployment configured.
pub fn provider() -> Box<dyn EmbeddingProvider> {
    crate::knowledge::provider_from_env()
}
