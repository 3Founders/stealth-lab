//! HTTP: the API, the canvas, and the event stream.
//!
//! The canvas is the `workspace.html` the kernel already knows how to write, with two additions: a
//! block of Approve/Reject buttons for whatever is suspended, and a small script that subscribes to
//! the run's SSE stream and lets a field be edited in place. Everything else on the page — the step
//! table, the fields, the ledger — is the document itself, unmodified.
//!
//! ## Why the handlers send commands instead of writing
//!
//! A run's document has exactly one writer: its runner. A `PATCH` that edited the document directly
//! could land between a step's `complete_step` and its persist, and the edit would be lost. The
//! handler sends a command and waits for the reply, so the response's revision is the revision the
//! edit actually produced.

use std::convert::Infallible;
use std::sync::Arc;

use axum::extract::{Path, State};
use axum::http::StatusCode;
use axum::response::sse::{Event, KeepAlive, Sse};
use axum::response::Html;
use axum::routing::{get, patch, post, put};
use axum::{Json, Router};
use htn_core::blackboard::{BlackboardDoc, StepStatus};
use htn_core::parser::{parse_goal, parse_procedure};
use htn_core::{escrow, Engine};
use indexmap::IndexMap;
use serde::Deserialize;
use serde_json::{json, Value};
use tokio::sync::oneshot;
use tokio_stream::wrappers::BroadcastStream;
use tokio_stream::StreamExt;

use crate::db::RunRow;
use crate::runner::{self, RunCommand};
use crate::settlement;
use crate::{tokens_match, AppState};

type ApiError = (StatusCode, String);
type ApiResult<T> = Result<T, ApiError>;

fn bad(error: impl std::fmt::Display) -> ApiError {
    (StatusCode::INTERNAL_SERVER_ERROR, error.to_string())
}

fn not_found(what: &str) -> ApiError {
    (StatusCode::NOT_FOUND, what.to_string())
}

pub fn router(state: Arc<AppState>) -> Router {
    Router::new()
        .route("/api/runs", post(create_run))
        .route("/api/runs/{run_id}/state", get(state_json))
        .route("/api/runs/{run_id}/fields", patch(patch_field))
        .route("/api/runs/{run_id}/workspace.html", put(put_workspace))
        .route(
            "/api/runs/{run_id}/steps/{coord}/human-callback",
            post(human_callback),
        )
        .route("/api/runs/{run_id}/hybrid-tasks", get(hybrid_tasks))
        .route(
            "/api/runs/{run_id}/steps/{coord}/hybrid-result",
            post(hybrid_result),
        )
        .route("/api/runs/{run_id}/escrow", get(escrow_json))
        .route("/api/runs/{run_id}/dispute", post(dispute))
        .route("/runs/{run_id}", get(canvas))
        .route("/runs/{run_id}/events", get(events))
        .with_state(state)
}

// ------------------------------------------------------------------- create

#[derive(Deserialize)]
struct CreateRun {
    procedure: String,
    #[serde(default)]
    goal: Option<String>,
    #[serde(default)]
    hybrid: bool,
    #[serde(default)]
    inputs: IndexMap<String, Value>,
}

async fn create_run(
    State(state): State<Arc<AppState>>,
    Json(body): Json<CreateRun>,
) -> ApiResult<Json<Value>> {
    let CreateRun {
        procedure: procedure_text,
        goal: goal_text,
        hybrid,
        inputs,
    } = body;

    let procedure = parse_procedure(&procedure_text).map_err(bad)?;
    let goal = match goal_text.as_deref().map(str::trim).filter(|t| !t.is_empty()) {
        Some(text) => Some(parse_goal(text).map_err(bad)?),
        None => None,
    };

    let run_id = format!("run-{}", uuid::Uuid::new_v4());
    let now = state.now();
    let (_, doc) = Engine::init(&procedure, goal.as_ref(), inputs, &run_id, now).map_err(bad)?;

    let row = RunRow {
        run_id: run_id.clone(),
        procedure_text,
        goal_text,
        workspace_html: doc.to_html(),
        status: doc.status.clone(),
        hybrid,
        created_at_ms: now as i64,
        updated_at_ms: now as i64,
    };
    state.db.insert(&row).await.map_err(bad)?;
    if hybrid {
        state
            .hybrid_runs
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .insert(run_id.clone());
    }
    runner::start(&state, row);

    Ok(Json(json!({
        "run_id": run_id,
        "canvas_url": format!("/runs/{run_id}"),
    })))
}

// ------------------------------------------------------------------- canvas

async fn canvas(
    State(state): State<Arc<AppState>>,
    Path(run_id): Path<String>,
) -> ApiResult<Html<String>> {
    let row = state
        .db
        .load(&run_id)
        .await
        .map_err(bad)?
        .ok_or_else(|| not_found("no such run"))?;
    Ok(Html(render_canvas(&state, &row)))
}

fn render_canvas(state: &AppState, row: &RunRow) -> String {
    let doc = BlackboardDoc::from_html(&row.workspace_html).unwrap_or_default();

    let mut actions = String::new();
    for (coord, record) in &doc.steps {
        if matches!(record.status, StepStatus::Suspended { .. }) {
            let token = state
                .issued_callback(&row.run_id, &coord.raw_id)
                .unwrap_or_default();
            actions.push_str(&format!(
                "<div class=\"htn-action\"><p>{label}</p>\
                 <button data-approve=\"{coord}\" data-token=\"{token}\" data-approved=\"true\">Approve</button>\
                 <button data-approve=\"{coord}\" data-token=\"{token}\" data-approved=\"false\">Reject</button></div>",
                label = escape(&record.label),
                coord = escape(&coord.raw_id),
                token = escape(&token),
            ));
        }
    }

    let mut html = row.workspace_html.clone();
    if !actions.is_empty() {
        let section = format!(
            "<section id=\"human-actions\"><h2>Waiting for you</h2>{actions}</section>\n"
        );
        html = html.replacen("</main>", &format!("{section}</main>"), 1);
    }
    html.replacen(
        "</body>",
        &format!("{}\n</body>", canvas_script(&row.run_id)),
        1,
    )
}

fn canvas_script(run_id: &str) -> String {
    format!(
        r#"<script>
(function () {{
  var runId = {run_id:?};
  var stream = new EventSource("/runs/" + encodeURIComponent(runId) + "/events");
  function reload() {{ setTimeout(function () {{ location.reload(); }}, 60); }}
  ["revision_updated", "step_status_changed", "human_input_required", "hybrid_device_task", "run_completed", "run_failed"]
    .forEach(function (name) {{ stream.addEventListener(name, reload); }});

  document.querySelectorAll("data[data-key]").forEach(function (cell) {{
    cell.style.cursor = "pointer";
    cell.title = "double-click to edit";
    cell.addEventListener("dblclick", function () {{
      var next = prompt("New value for " + cell.dataset.key, cell.textContent);
      if (next === null) return;
      var value;
      try {{ value = JSON.parse(next); }} catch (e) {{ value = next; }}
      fetch("/api/runs/" + encodeURIComponent(runId) + "/fields", {{
        method: "PATCH",
        headers: {{ "content-type": "application/json" }},
        body: JSON.stringify({{ key: cell.dataset.key, value: value, editor: "human:canvas" }})
      }}).then(reload);
    }});
  }});

  document.querySelectorAll("[data-approve]").forEach(function (button) {{
    button.addEventListener("click", function () {{
      fetch("/api/runs/" + encodeURIComponent(runId) + "/steps/" +
            encodeURIComponent(button.dataset.approve) + "/human-callback", {{
        method: "POST",
        headers: {{ "content-type": "application/json" }},
        body: JSON.stringify({{
          callback_id: button.dataset.token,
          payload: {{ approved: button.dataset.approved === "true" }}
        }})
      }}).then(reload);
    }});
  }});
}})();
</script>"#
    )
}

fn escape(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
}

// ------------------------------------------------------------------- events

async fn events(
    State(state): State<Arc<AppState>>,
    Path(run_id): Path<String>,
) -> Sse<impl tokio_stream::Stream<Item = Result<Event, Infallible>>> {
    let receiver = state.events.subscribe();
    let stream = BroadcastStream::new(receiver).filter_map(move |item| match item {
        Ok(event) if event.run_id == run_id => {
            let data = serde_json::to_string(&event).unwrap_or_else(|_| "{}".to_string());
            Some(Ok(Event::default().event(event.kind).data(data)))
        }
        _ => None,
    });
    Sse::new(stream).keep_alive(KeepAlive::default())
}

// -------------------------------------------------------------------- state

async fn state_json(
    State(state): State<Arc<AppState>>,
    Path(run_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let row = state
        .db
        .load(&run_id)
        .await
        .map_err(bad)?
        .ok_or_else(|| not_found("no such run"))?;
    let doc = BlackboardDoc::from_html(&row.workspace_html).map_err(bad)?;

    let suspended: Vec<Value> = doc
        .steps
        .iter()
        .filter_map(|(coord, record)| match &record.status {
            StepStatus::Suspended { .. } => Some(json!({
                "coord": coord.raw_id,
                "label": record.label,
                "callback_id": state.issued_callback(&run_id, &coord.raw_id),
            })),
            _ => None,
        })
        .collect();

    Ok(Json(json!({
        "run_id": run_id,
        "status": doc.status,
        "revision": doc.revision,
        "hybrid": state.is_hybrid(&run_id),
        "steps": doc
            .steps
            .iter()
            .map(|(coord, record)| json!({
                "coord": coord.raw_id,
                "label": record.label,
                "status": record.status.tag(),
            }))
            .collect::<Vec<_>>(),
        "suspended": suspended,
        "hybrid_tasks": state.hal.hybrid_tasks(&run_id),
    })))
}

// -------------------------------------------------------------------- edits

#[derive(Deserialize)]
struct FieldEdit {
    key: String,
    value: Value,
    #[serde(default)]
    editor: Option<String>,
}

async fn patch_field(
    State(state): State<Arc<AppState>>,
    Path(run_id): Path<String>,
    Json(body): Json<FieldEdit>,
) -> ApiResult<Json<Value>> {
    let sender = state.sender(&run_id).ok_or_else(|| not_found("no live runner"))?;
    let (tx, rx) = oneshot::channel();
    sender
        .send(RunCommand::EditField {
            key: body.key,
            value: body.value,
            editor: body.editor.unwrap_or_else(|| "human:canvas".to_string()),
            reply: tx,
        })
        .await
        .map_err(bad)?;
    let revision = rx.await.map_err(bad)?.map_err(bad)?;
    Ok(Json(json!({ "revision": revision })))
}

async fn put_workspace(
    State(state): State<Arc<AppState>>,
    Path(run_id): Path<String>,
    body: String,
) -> ApiResult<Json<Value>> {
    let row = state
        .db
        .load(&run_id)
        .await
        .map_err(bad)?
        .ok_or_else(|| not_found("no such run"))?;
    let current = BlackboardDoc::from_html(&row.workspace_html).map_err(bad)?;
    let edited = BlackboardDoc::from_html(&body).map_err(bad)?;

    let mut changed: Vec<(String, Value)> = Vec::new();
    for (key, field) in &edited.fields {
        let differs = current
            .fields
            .get(key)
            .map(|existing| &existing.value != &field.value)
            .unwrap_or(true);
        if differs {
            changed.push((key.clone(), field.value.clone()));
        }
    }

    let sender = state.sender(&run_id).ok_or_else(|| not_found("no live runner"))?;
    for (key, value) in &changed {
        let (tx, rx) = oneshot::channel();
        sender
            .send(RunCommand::EditField {
                key: key.clone(),
                value: value.clone(),
                editor: "human:html-edit".to_string(),
                reply: tx,
            })
            .await
            .map_err(bad)?;
        rx.await.map_err(bad)?.map_err(bad)?;
    }

    Ok(Json(json!({ "changed": changed.len() })))
}

// ------------------------------------------------------------------ callbacks

#[derive(Deserialize)]
struct Callback {
    callback_id: String,
    #[serde(default)]
    payload: Value,
}

async fn human_callback(
    State(state): State<Arc<AppState>>,
    Path((run_id, coord)): Path<(String, String)>,
    Json(body): Json<Callback>,
) -> ApiResult<Json<Value>> {
    let issued = state
        .issued_callback(&run_id, &coord)
        .ok_or_else(|| (StatusCode::CONFLICT, "no callback is outstanding".to_string()))?;
    if !tokens_match(&issued, &body.callback_id) {
        return Err((
            StatusCode::UNAUTHORIZED,
            "the callback token does not match".to_string(),
        ));
    }

    let sender = state.sender(&run_id).ok_or_else(|| not_found("no live runner"))?;
    let (tx, rx) = oneshot::channel();
    sender
        .send(RunCommand::HumanCallback {
            coord: coord.clone(),
            payload: body.payload,
            reply: tx,
        })
        .await
        .map_err(bad)?;
    rx.await.map_err(bad)?.map_err(bad)?;
    Ok(Json(json!({ "resumed": coord })))
}

async fn hybrid_tasks(
    State(state): State<Arc<AppState>>,
    Path(run_id): Path<String>,
) -> ApiResult<Json<Value>> {
    Ok(Json(json!(state.hal.hybrid_tasks(&run_id))))
}

async fn hybrid_result(
    State(state): State<Arc<AppState>>,
    Path((run_id, coord)): Path<(String, String)>,
    Json(body): Json<Value>,
) -> ApiResult<Json<Value>> {
    let sender = state.sender(&run_id).ok_or_else(|| not_found("no live runner"))?;
    let output = body.get("output").cloned().unwrap_or(body);
    let (tx, rx) = oneshot::channel();
    sender
        .send(RunCommand::HybridResult {
            coord: coord.clone(),
            output,
            reply: tx,
        })
        .await
        .map_err(bad)?;
    rx.await.map_err(bad)?.map_err(bad)?;
    Ok(Json(json!({ "completed": coord })))
}

// ----------------------------------------------------------------- escrow

async fn escrow_json(
    State(state): State<Arc<AppState>>,
    Path(run_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let row = state
        .db
        .load(&run_id)
        .await
        .map_err(bad)?
        .ok_or_else(|| not_found("no such run"))?;
    let doc = BlackboardDoc::from_html(&row.workspace_html).map_err(bad)?;
    let procedure = parse_procedure(&row.procedure_text).map_err(bad)?;
    let goal = match row.goal_text.as_deref() {
        Some(text) if !text.trim().is_empty() => Some(parse_goal(text).map_err(bad)?),
        _ => None,
    };

    let locked = escrow::locked_inr(&doc);
    let has_human = procedure.steps.iter().any(|step| step.is_human())
        || goal
            .as_ref()
            .map(|goal| goal.steps.iter().any(|step| step.is_human()))
            .unwrap_or(false);
    let window = settlement::dispute_window(goal.as_ref(), has_human, locked);

    let all = state.db.all().await.map_err(bad)?;
    let docs: Vec<BlackboardDoc> = all
        .iter()
        .filter_map(|row| BlackboardDoc::from_html(&row.workspace_html).ok())
        .collect();
    let tree = settlement::tree(&docs);

    Ok(Json(json!({
        "run_id": run_id,
        "locked_inr": locked,
        "settled_inr": escrow::settled_inr(&doc),
        "refunded_inr": escrow::refunded_inr(&doc),
        "available_inr": escrow::available_inr(&doc, escrow::ROOT_FRAME),
        "dispute_window_hours": window,
        "tree": tree
            .iter()
            .map(|node| json!({
                "run_id": node.run_id,
                "parent_run_id": node.parent_run_id,
                "parent_budget_frame": node.parent_budget_frame,
                "margin_inr": node.margin_inr,
                "depth": node.depth,
            }))
            .collect::<Vec<_>>(),
    })))
}

async fn dispute(
    State(state): State<Arc<AppState>>,
    Path(run_id): Path<String>,
    Json(body): Json<Value>,
) -> ApiResult<Json<Value>> {
    let sender = state.sender(&run_id).ok_or_else(|| not_found("no live runner"))?;
    let reason = body
        .get("reason")
        .and_then(Value::as_str)
        .unwrap_or("no reason given")
        .to_string();
    let (tx, rx) = oneshot::channel();
    sender
        .send(RunCommand::Note {
            key: "dispute".to_string(),
            value: json!(format!("disputed: {reason}")),
            reply: tx,
        })
        .await
        .map_err(bad)?;
    rx.await.map_err(bad)?.map_err(bad)?;
    Ok(Json(json!({ "disputed": run_id })))
}
