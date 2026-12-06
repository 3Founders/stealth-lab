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
use axum::routing::{get, patch, post};
use axum::{Json, Router};
use htn_core::blackboard::{BlackboardDoc, StepStatus};
use htn_core::parser::{parse_document, parse_for_path, parse_goal, parse_procedure};
use htn_core::{escrow, Engine};
use indexmap::IndexMap;
use serde::Deserialize;
use serde_json::{json, Value};
use tokio::sync::oneshot;
use tokio_stream::wrappers::BroadcastStream;
use tokio_stream::StreamExt;

use crate::db::RoomRow;
use crate::runner::{self, RunCommand};
use crate::settlement;
use crate::{tokens_match, AppState};

type ApiError = (StatusCode, String);
type ApiResult<T> = Result<T, ApiError>;

fn bad(error: impl std::fmt::Display) -> ApiError {
    (StatusCode::INTERNAL_SERVER_ERROR, error.to_string())
}

/// A document the caller sent is not a document, or a document whose budget or information flow is
/// not allowed. That is the caller's mistake, so it is a client error: a `500` here would put a bad
/// upload in the server's error rate and tell the caller nothing about what to fix. The message is
/// the parser's own, which names the file and the reason.
fn invalid(error: impl std::fmt::Display) -> ApiError {
    (StatusCode::UNPROCESSABLE_ENTITY, error.to_string())
}

fn not_found(what: &str) -> ApiError {
    (StatusCode::NOT_FOUND, what.to_string())
}

/// Liveness only: the event loop answered.
///
/// This is deliberately not a readiness probe. The SQLite database is opened in `Server::start`
/// *before* the router exists, so a process that is listening at all is a process whose store is
/// open — a database check here would only add a way for a transient lock to fail a health check
/// and get a healthy container restarted. Hosts that want a readiness signal should poll
/// `/api/rooms/{id}`, which is the thing that actually has to work.
async fn healthz() -> Json<Value> {
    Json(json!({ "status": "alive" }))
}

pub fn router(state: Arc<AppState>) -> Router {
    Router::new()
        .route("/healthz", get(healthz))
        .route("/api/runs", post(create_run))
        .route("/api/runs/{run_id}/state", get(state_json))
        .route("/api/runs/{run_id}/document", get(document_json))
        .route("/api/runs/{run_id}/fields", patch(patch_field))
        .route("/api/runs/{run_id}/workspace.html", get(get_workspace).put(put_workspace))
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
        .route("/api/rooms", post(create_room))
        .route("/api/rooms/{room_id}", get(room_json))
        .route("/api/rooms/{room_id}/document", get(room_document))
        .route("/api/rooms/{room_id}/fields", patch(room_field))
        .route(
            "/api/rooms/{room_id}/steps/{coord}/human-callback",
            post(room_callback),
        )
        .route(
            "/api/rooms/{room_id}/steps/{coord}/hybrid-result",
            post(room_hybrid_result),
        )
        .route("/api/rooms/{room_id}/blobs", post(room_put_blob))
        .route("/api/rooms/{room_id}/blobs/{digest}", get(room_get_blob))
        .route("/rooms/{room_id}", get(room_canvas))
        .route("/rooms/{room_id}/events", get(room_events))
        .route("/api/hybrid-tasks", get(all_hybrid_tasks))
        .route(
            "/api/registry/manifests",
            get(list_manifests).post(register_manifest),
        )
        .route("/api/registry/procedures", post(register_procedure))
        .route(
            "/api/registry/procedures/{procedure_id}/shadow-replay",
            post(shadow_replay),
        )
        .route(
            "/api/registry/procedures/{procedure_id}/outcome",
            post(record_outcome),
        )
        .route("/api/registry/settlements", post(record_settlement))
        .route(
            "/api/registry/goals/{goal_id}/procedures",
            get(ranked_procedures),
        )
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
    /// The filename the procedure came from, so `.proce` / `.goal` decide its kind.
    #[serde(default)]
    procedure_path: Option<String>,
    #[serde(default)]
    goal_path: Option<String>,
    /// The contract this purchase is for. When set, the clearinghouse may route the run to a
    /// challenger instead of the text that was posted.
    #[serde(default)]
    goal_uri: Option<String>,
    /// An operator override: `challenger:<procedure_id>` forces one registered implementation.
    #[serde(default)]
    route: Option<String>,
}

async fn create_run(
    State(state): State<Arc<AppState>>,
    Json(body): Json<CreateRun>,
) -> ApiResult<Json<Value>> {
    let CreateRun {
        procedure: posted_procedure,
        goal: goal_text,
        hybrid,
        inputs,
        procedure_path,
        goal_path,
        goal_uri,
        route,
    } = body;

    let run_id = format!("run-{}", uuid::Uuid::new_v4());
    let now = state.now();

    // --- who serves this purchase ------------------------------------------------------------
    let (procedure_text, procedure_id, routed_to) = route_procedure(
        &state,
        &run_id,
        &posted_procedure,
        goal_uri.as_deref(),
        route.as_deref(),
    )
    .await?;

    let procedure = match procedure_path.as_deref() {
        Some(path) => parse_for_path(&procedure_text, path).map_err(invalid)?,
        None => parse_document(&procedure_text).map_err(invalid)?,
    };
    let goal = match goal_text.as_deref().map(str::trim).filter(|t| !t.is_empty()) {
        Some(text) => Some(match goal_path.as_deref() {
            Some(path) => parse_for_path(text, path).map_err(invalid)?,
            None => parse_goal(text).map_err(invalid)?,
        }),
        None => None,
    };

    let (_, doc) = Engine::init(&procedure, goal.as_ref(), inputs, &run_id, now).map_err(invalid)?;

    let row = RoomRow {
        run_id: run_id.clone(),
        procedure_text,
        goal_text,
        workspace_html: doc.to_html(),
        status: doc.status.clone(),
        hybrid,
        procedure_id: procedure_id.clone(),
        goal_uri,
        created_at_ms: now as i64,
        updated_at_ms: now as i64,
        // An inline run is not a room: no `room_id`, so the worker pool never claims it and the
        // actor loop that owns it is the only writer.
        room_id: None,
        current_revision: doc.revision as i64,
        inputs_json: None,
        outputs_json: None,
        escrow_locked_inr: Some(htn_core::escrow::locked_inr(&doc)),
        escrow_spent_inr: Some(0.0),
        lease_owner: None,
        lease_expires_at_ms: None,
        next_wake_at_ms: None,
        attempt_count: 0,
        last_error: None,
        webhook_url: None,
        owner_id: None,
        tenant_id: None,
        parent_room_id: None,
        goal_id: None,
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
        "procedure_id": procedure_id,
        "route": routed_to,
    })))
}

/// Decide which implementation a run executes.
///
/// `Ok((text, Some(id), route))` when the clearinghouse routed it, `Ok((posted, None, "posted"))`
/// when the caller's own text runs. A challenger whose URL cannot be fetched is *not* silently
/// substituted by the incumbent — the run falls back, and the response says so, because a routing
/// failure that looks like a normal run is the kind of thing nobody notices for a month.
async fn route_procedure(
    state: &AppState,
    run_id: &str,
    posted: &str,
    goal_uri: Option<&str>,
    forced: Option<&str>,
) -> ApiResult<(String, Option<String>, String)> {
    let chosen = match forced {
        Some(spec) => {
            let id = spec.strip_prefix("challenger:").ok_or_else(|| {
                (
                    StatusCode::BAD_REQUEST,
                    "`route` must look like `challenger:<procedure_id>`".to_string(),
                )
            })?;
            Some(id.to_string())
        }
        None => goal_uri.and_then(|goal| state.clearinghouse.select(goal, run_id)),
    };

    let Some(procedure_id) = chosen else {
        return Ok((posted.to_string(), None, "posted".to_string()));
    };
    let Some(challenger) = state.clearinghouse.challenger(&procedure_id) else {
        return Ok((
            posted.to_string(),
            None,
            format!("posted (no registered challenger `{procedure_id}`)"),
        ));
    };

    match state.hal.client().get(&challenger.url).send().await {
        Ok(response) if response.status().is_success() => match response.text().await {
            Ok(text) => Ok((text, Some(procedure_id), "challenger".to_string())),
            Err(error) => Ok((
                posted.to_string(),
                None,
                format!("posted (reading {} failed: {error})", challenger.url),
            )),
        },
        Ok(response) => Ok((
            posted.to_string(),
            None,
            format!(
                "posted ({} answered {})",
                challenger.url,
                response.status().as_u16()
            ),
        )),
        Err(error) => Ok((
            posted.to_string(),
            None,
            format!("posted ({} is unreachable: {error})", challenger.url),
        )),
    }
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

fn render_canvas(state: &AppState, row: &RoomRow) -> String {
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
  var revision = null;
  var shape = "";
  var stream = new EventSource("/runs/" + encodeURIComponent(runId) + "/events");

  // The document is the state; this script is the connection. An event does not reload the page —
  // it re-reads the blackboard and patches the two sections in place, so a person's scroll
  // position, a half-typed prompt and an open approve button all survive a step finishing.
  function refresh() {{
    fetch("/api/runs/" + encodeURIComponent(runId) + "/document")
      .then(function (response) {{ return response.json(); }})
      .then(patch)
      .catch(function () {{ location.reload(); }});
  }}

  function patch(doc) {{
    var nextShape = doc.steps.length + ":" + Object.keys(doc.fields).length;
    if (shape && nextShape !== shape) {{ location.reload(); return; }}
    shape = nextShape;
    revision = doc.revision;

    document.querySelectorAll("tr[data-step]").forEach(function (row) {{
      var step = doc.steps.filter(function (s) {{ return s.coord === row.dataset.step; }})[0];
      if (!step) return;
      row.dataset.status = step.status;
      var cells = row.querySelectorAll("td");
      if (cells.length > 2) cells[2].textContent = step.status;
      row.classList.toggle("htn-done", step.status === "DONE");
      row.classList.toggle("htn-stale", step.status === "STALE");
    }});

    document.querySelectorAll("data[data-key]").forEach(function (cell) {{
      var field = doc.fields[cell.dataset.key];
      if (!field) return;
      cell.setAttribute("value", field.value === null ? "null" : String(
        typeof field.value === "string" ? field.value : JSON.stringify(field.value)));
      cell.dataset.pinned = field.pinned ? "true" : "false";
      cell.dataset.author = field.author;
      cell.textContent = field.display;
    }});

    var meta = document.querySelector('meta[name="htn-revision"]');
    if (meta) meta.setAttribute("content", String(doc.revision));
    document.documentElement.dataset.htnRevision = String(doc.revision);
    document.documentElement.dataset.htnStatus = doc.status;
  }}

  ["revision_updated", "step_status_changed", "human_input_required", "hybrid_device_task", "run_completed", "run_failed"]
    .forEach(function (name) {{ stream.addEventListener(name, refresh); }});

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
        body: JSON.stringify({{
          key: cell.dataset.key,
          value: value,
          editor: "human:canvas",
          base_revision: revision
        }})
      }}).then(function (response) {{
        if (response.status === 409) {{
          // The run moved on while the prompt was open. Show the person the current value.
          return response.json().then(function (body) {{
            alert("This run changed while you were editing. The current revision is " +
                  body.revision + "; the page will refresh.");
            location.reload();
          }});
        }}
        return response.json().then(function () {{ refresh(); }});
      }});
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
      }}).then(refresh);
    }});
  }});

  refresh();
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
    /// The revision the editor was looking at. Absent means "apply it anyway".
    #[serde(default)]
    base_revision: Option<u32>,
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
            base_revision: body.base_revision,
            reply: tx,
        })
        .await
        .map_err(bad)?;
    match rx.await.map_err(bad)? {
        Ok(revision) => Ok(Json(json!({ "revision": revision }))),
        Err(failure) => Err(edit_error(failure)),
    }
}

/// A `409` is the only correct answer to an edit made against a revision the run has left: the
/// body carries the current revision so the editor can reload and retry.
fn edit_error(failure: runner::EditFailure) -> ApiError {
    match failure {
        runner::EditFailure::Stale { current } => (
            StatusCode::CONFLICT,
            json!({ "error": failure.message(), "revision": current }).to_string(),
        ),
        runner::EditFailure::Rejected(detail) => (StatusCode::UNPROCESSABLE_ENTITY, detail),
    }
}

async fn get_workspace(
    State(state): State<Arc<AppState>>,
    Path(run_id): Path<String>,
) -> ApiResult<([(&'static str, &'static str); 1], String)> {
    let row = state
        .db
        .load(&run_id)
        .await
        .map_err(bad)?
        .ok_or_else(|| not_found("no such run"))?;
    Ok((
        [("content-type", "text/html; charset=utf-8")],
        row.workspace_html,
    ))
}

async fn put_workspace(
    State(state): State<Arc<AppState>>,
    Path(run_id): Path<String>,
    body: String,
) -> ApiResult<Json<Value>> {
    let sender = state.sender(&run_id).ok_or_else(|| not_found("no live runner"))?;
    let (tx, rx) = oneshot::channel();
    sender
        .send(RunCommand::SyncWorkspace { html: body, reply: tx })
        .await
        .map_err(bad)?;
    match rx.await.map_err(bad)? {
        Ok(changed) => Ok(Json(json!({ "changed": changed.len(), "fields": changed }))),
        Err(failure) => Err(edit_error(failure)),
    }
}

// ------------------------------------------------------------------ document

/// The blackboard as data. The canvas patches its DOM from this, and a client that wants the run
/// without the HTML wrapper can read it too.
async fn document_json(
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
    let mut view = doc.snapshot_json();
    if let Some(object) = view.as_object_mut() {
        object.insert("hybrid".to_string(), json!(state.is_hybrid(&run_id)));
        object.insert(
            "suspended".to_string(),
            json!(doc
                .steps
                .iter()
                .filter(|(_, record)| matches!(record.status, StepStatus::Suspended { .. }))
                .map(|(coord, record)| json!({
                    "coord": coord.raw_id,
                    "label": record.label,
                    "callback_id": state.issued_callback(&run_id, &coord.raw_id),
                }))
                .collect::<Vec<_>>()),
        );
    }
    Ok(Json(view))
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
    let output = body.get("output").cloned().unwrap_or_else(|| body.clone());
    let ok = body.get("ok").and_then(Value::as_bool).unwrap_or(true);
    let detail = body
        .get("detail")
        .or_else(|| body.pointer("/output/error"))
        .and_then(Value::as_str)
        .unwrap_or("the device could not run this step")
        .to_string();
    let (tx, rx) = oneshot::channel();
    sender
        .send(RunCommand::HybridResult {
            coord: coord.clone(),
            output,
            ok,
            detail,
            reply: tx,
        })
        .await
        .map_err(bad)?;
    rx.await.map_err(bad)?.map_err(bad)?;
    Ok(Json(json!({ "completed": coord, "ok": ok })))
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

// ================================================================= registry

/// Every pending hybrid task, across runs. A companion polls this rather than guessing run ids.
async fn all_hybrid_tasks(State(state): State<Arc<AppState>>) -> ApiResult<Json<Value>> {
    let mut tasks = Vec::new();
    for row in state.db.all().await.map_err(bad)? {
        tasks.extend(state.hal.hybrid_tasks(&row.run_id));
    }
    Ok(Json(json!(tasks)))
}

#[derive(Deserialize)]
struct RegisterManifest {
    manifest_url: String,
    /// The issuer's Ed25519 public key, base64url. The host never trusts a key it fetched.
    public_key: String,
}

async fn register_manifest(
    State(state): State<Arc<AppState>>,
    Json(body): Json<RegisterManifest>,
) -> ApiResult<Json<Value>> {
    let origin = htn_runtime_native::adapters::origin_of(&body.manifest_url)
        .ok_or_else(|| (StatusCode::BAD_REQUEST, "`manifest_url` must be absolute".to_string()))?;

    let (manifest, jws) = htn_runtime_native::manifest::fetch_verified_with_jws(
        state.hal.client(),
        &origin,
        &body.public_key,
    )
    .await
    .map_err(|error| (StatusCode::BAD_REQUEST, error.to_string()))?;

    let mut assets = Vec::new();
    for (url, digest) in &manifest.assets {
        let kind = htn_runtime_native::manifest::asset_kind(url)
            .ok_or_else(|| {
                (
                    StatusCode::BAD_REQUEST,
                    format!("`{url}` is not a procedure, a goal or a wasm module"),
                )
            })?;
        assets.push((url.clone(), digest.clone(), kind.label().to_string()));
    }

    state
        .db
        .upsert_manifest(&crate::db::ManifestRow {
            origin: origin.clone(),
            manifest_url: body.manifest_url.clone(),
            issuer: manifest.issuer.clone(),
            jws,
            fetched_at_ms: state.now() as i64,
        })
        .await
        .map_err(bad)?;
    state
        .db
        .replace_assets(&origin, &assets)
        .await
        .map_err(bad)?;

    let indexed = state
        .clearinghouse
        .register_manifest(crate::clearinghouse::RegisteredManifest {
            origin: origin.clone(),
            manifest_url: body.manifest_url,
            issuer: manifest.issuer.clone(),
            assets: assets.len(),
            fetched_at_ms: state.now(),
        });

    Ok(Json(json!({
        "origin": origin,
        "issuer": manifest.issuer,
        "assets": assets.len(),
        "indexed": indexed,
        "kinds": assets.iter().map(|(_, _, kind)| kind.clone()).collect::<Vec<_>>(),
    })))
}

async fn list_manifests(State(state): State<Arc<AppState>>) -> ApiResult<Json<Value>> {
    let rows = state.db.manifests().await.map_err(bad)?;
    let mut out = Vec::new();
    for row in rows {
        let assets = state.db.asset_count(&row.origin).await.map_err(bad)?;
        out.push(json!({
            "origin": row.origin,
            "manifest_url": row.manifest_url,
            "issuer": row.issuer,
            "assets": assets,
            "fetched_at_ms": row.fetched_at_ms,
        }));
    }
    Ok(Json(json!(out)))
}

#[derive(Deserialize)]
struct RegisterProcedure {
    procedure_id: String,
    goal_uri: String,
    url: String,
}

async fn register_procedure(
    State(state): State<Arc<AppState>>,
    Json(body): Json<RegisterProcedure>,
) -> ApiResult<Json<Value>> {
    if htn_core::parser::classify_path(&body.url).is_none() {
        return Err((
            StatusCode::BAD_REQUEST,
            "`url` must name a procedure: .procedure.md, procedure.md, .proce, .goal.md, goal.md or .goal"
                .to_string(),
        ));
    }
    let challenger =
        crate::clearinghouse::Challenger::new(&body.procedure_id, &body.goal_uri, &body.url);
    state.db
        .upsert_procedure(&crate::db::ProcedureRow {
            procedure_id: challenger.procedure_id.clone(),
            goal_uri: challenger.goal_uri.clone(),
            url: challenger.url.clone(),
            origin: challenger.origin.clone(),
            stage: challenger.stage.as_str().to_string(),
            availability: challenger.availability,
            p95_latency_ms: 0,
            human_override_rate: 0.0,
            rollback_rate: 0.0,
            updated_at_ms: state.now() as i64,
        })
        .await
        .map_err(bad)?;
    state.clearinghouse.register_challenger(challenger.clone());
    Ok(Json(json!({
        "procedure_id": challenger.procedure_id,
        "goal_uri": challenger.goal_uri,
        "stage": challenger.stage,
        "share": challenger.stage.share(),
    })))
}

#[derive(Deserialize)]
struct ShadowReplayRequest {
    /// Snapshots to replay. When absent, the server uses its own verified runs.
    #[serde(default)]
    snapshots: Vec<String>,
    /// The goal's text, when the caller has it. Otherwise the challenger's `implements:` is fetched.
    #[serde(default)]
    goal_text: Option<String>,
    #[serde(default)]
    goal_path: Option<String>,
    /// The incumbent's pass rate. Defaults to 1.0: a challenger has to be as good as perfect.
    #[serde(default)]
    incumbent_pass_rate: Option<f64>,
}

async fn shadow_replay(
    State(state): State<Arc<AppState>>,
    Path(procedure_id): Path<String>,
    Json(body): Json<ShadowReplayRequest>,
) -> ApiResult<Json<Value>> {
    let challenger = state
        .clearinghouse
        .challenger(&procedure_id)
        .ok_or_else(|| not_found("no such procedure"))?;

    let text = state
        .hal
        .client()
        .get(&challenger.url)
        .send()
        .await
        .map_err(bad)?
        .error_for_status()
        .map_err(bad)?
        .text()
        .await
        .map_err(bad)?;
    let workflow = parse_for_path(&text, &challenger.url).map_err(bad)?;

    let goal = match body.goal_text {
        Some(text) => Some(match body.goal_path.as_deref() {
            Some(path) => parse_for_path(&text, path).map_err(bad)?,
            None => parse_goal(&text).map_err(bad)?,
        }),
        None => match workflow.implements.clone() {
            Some(reference) => {
                let url = htn_runtime_native::native_hal::sibling_url(&challenger.url, &reference)
                    .map_err(bad)?;
                let goal_text = state
                    .hal
                    .client()
                    .get(&url)
                    .send()
                    .await
                    .map_err(bad)?
                    .error_for_status()
                    .map_err(bad)?
                    .text()
                    .await
                    .map_err(bad)?;
                Some(parse_for_path(&goal_text, &url).map_err(bad)?)
            }
            None => None,
        },
    };

    // The historical corpus: what the caller supplied, or the server's own verified runs.
    let snapshot_html: Vec<String> = if body.snapshots.is_empty() {
        state
            .db
            .verified_workspaces(crate::clearinghouse::SHADOW_SNAPSHOT_LIMIT)
            .await
            .map_err(bad)?
            .into_iter()
            .map(|row| row.workspace_html)
            .collect()
    } else {
        body.snapshots
    };
    let snapshots: Vec<BlackboardDoc> = snapshot_html
        .iter()
        .filter_map(|html| BlackboardDoc::from_html(html).ok())
        .collect();

    let report = crate::clearinghouse::shadow_replay(
        &workflow,
        goal.as_ref(),
        &snapshots,
        &state.hal,
    )
    .await;

    let incumbent = body.incumbent_pass_rate.unwrap_or(1.0);
    state
        .clearinghouse
        .observe_incumbent(&challenger.goal_uri, incumbent, 0, 0);
    let stage = state
        .clearinghouse
        .apply_shadow_report(&procedure_id, report.clone())
        .ok_or_else(|| not_found("no such procedure"))?;
    persist_stage(&state, &procedure_id, stage).await?;

    Ok(Json(json!({
        "procedure_id": procedure_id,
        "stage": stage,
        "share": stage.share(),
        "report": report,
        "reason": state
            .clearinghouse
            .challenger(&procedure_id)
            .and_then(|c| c.quarantined_reason),
    })))
}

#[derive(Deserialize)]
struct OutcomeRequest {
    /// `verified`, `failed`, `rolled_back` or `human_override`.
    outcome: String,
    #[serde(default)]
    cost_inr: f64,
}

async fn record_outcome(
    State(state): State<Arc<AppState>>,
    Path(procedure_id): Path<String>,
    Json(body): Json<OutcomeRequest>,
) -> ApiResult<Json<Value>> {
    let outcome = match body.outcome.as_str() {
        "verified" => crate::clearinghouse::Outcome::Verified,
        "failed" => crate::clearinghouse::Outcome::Failed,
        "rolled_back" => crate::clearinghouse::Outcome::RolledBack,
        "human_override" => crate::clearinghouse::Outcome::HumanOverride,
        other => {
            return Err((
                StatusCode::BAD_REQUEST,
                format!("unknown outcome `{other}`"),
            ))
        }
    };
    let stage = state
        .clearinghouse
        .record_outcome(&procedure_id, outcome, body.cost_inr)
        .ok_or_else(|| not_found("no such procedure"))?;
    persist_stage(&state, &procedure_id, stage).await?;
    Ok(Json(json!({
        "procedure_id": procedure_id,
        "stage": stage,
        "share": stage.share(),
    })))
}

#[derive(Deserialize)]
struct SettlementRequest {
    procedure_id: String,
    /// The payment-verified buyer account, not a run id.
    buyer_id: String,
    amount_inr: f64,
}

async fn record_settlement(
    State(state): State<Arc<AppState>>,
    Json(body): Json<SettlementRequest>,
) -> ApiResult<Json<Value>> {
    if body.amount_inr <= 0.0 {
        return Err((
            StatusCode::BAD_REQUEST,
            "`amount_inr` must be positive".to_string(),
        ));
    }
    state
        .db
        .record_settlement(
            &body.procedure_id,
            &body.buyer_id,
            body.amount_inr,
            state.now() as i64,
        )
        .await
        .map_err(bad)?;
    Ok(Json(json!({ "recorded": true })))
}

async fn ranked_procedures(
    State(state): State<Arc<AppState>>,
    Path(goal_id): Path<String>,
) -> ApiResult<Json<Value>> {
    // The path segment may be a whole URI's tail or a bare id; both name the same goal.
    let mut volumes = std::collections::HashMap::new();
    let challengers = state.clearinghouse.challengers_for(&goal_id);
    let goal_uri = challengers
        .first()
        .map(|c| c.goal_uri.clone())
        .unwrap_or_else(|| goal_id.clone());
    for challenger in &challengers {
        let volumes_for = state.db.buyer_volumes(&challenger.procedure_id).await.map_err(bad)?;
        volumes.insert(challenger.procedure_id.clone(), volumes_for);
    }
    let rows = state.clearinghouse.ranked(&goal_uri, &volumes);
    Ok(Json(json!({
        "goal_uri": goal_uri,
        "procedures": rows,
    })))
}

async fn persist_stage(
    state: &AppState,
    procedure_id: &str,
    stage: crate::clearinghouse::Stage,
) -> ApiResult<()> {
    let Some(challenger) = state.clearinghouse.challenger(procedure_id) else {
        return Ok(());
    };
    state
        .db
        .upsert_procedure(&crate::db::ProcedureRow {
            procedure_id: challenger.procedure_id.clone(),
            goal_uri: challenger.goal_uri.clone(),
            url: challenger.url.clone(),
            origin: challenger.origin.clone(),
            stage: stage.as_str().to_string(),
            availability: challenger.availability,
            p95_latency_ms: challenger.p95_latency_ms as i64,
            human_override_rate: challenger.stats.override_rate(),
            rollback_rate: if challenger.stats.runs == 0 {
                0.0
            } else {
                challenger.stats.rolled_back as f64 / challenger.stats.runs as f64
            },
            updated_at_ms: state.now() as i64,
        })
        .await
        .map_err(bad)?;
    Ok(())
}

// ============================================================ execution rooms

/// A room is created by a request that only enqueues it. The information-flow pass runs *here*,
/// before anything is queued, so a workflow that would leak a private field is refused while the
/// person is still looking at the form rather than after they have paid for a run.
#[derive(Deserialize)]
struct CreateRoom {
    procedure: String,
    #[serde(default)]
    goal: Option<String>,
    #[serde(default)]
    procedure_path: Option<String>,
    #[serde(default)]
    goal_path: Option<String>,
    #[serde(default)]
    inputs: IndexMap<String, Value>,
    #[serde(default)]
    owner_id: Option<String>,
    #[serde(default)]
    tenant_id: Option<String>,
    #[serde(default)]
    webhook_url: Option<String>,
    /// The product's own room id. Defaults to the run id.
    #[serde(default)]
    room_id: Option<String>,
    #[serde(default)]
    parent_room_id: Option<String>,
    #[serde(default)]
    goal_id: Option<String>,
}

async fn create_room(
    State(state): State<Arc<AppState>>,
    Json(body): Json<CreateRoom>,
) -> ApiResult<(StatusCode, Json<Value>)> {
    let procedure = match body.procedure_path.as_deref() {
        Some(path) => parse_for_path(&body.procedure, path).map_err(invalid)?,
        None => parse_document(&body.procedure).map_err(invalid)?,
    };
    let goal = match body.goal.as_deref().map(str::trim).filter(|t| !t.is_empty()) {
        Some(text) => Some(match body.goal_path.as_deref() {
            Some(path) => parse_for_path(text, path).map_err(invalid)?,
            None => parse_goal(text).map_err(invalid)?,
        }),
        None => None,
    };

    let run_id = format!("run-{}", uuid::Uuid::new_v4());
    let room_id = body.room_id.clone().unwrap_or_else(|| run_id.clone());
    let now = state.now();

    // `Engine::init` runs `ifc::validate_workflow`, so a privacy or budget violation is a refusal
    // here, not a failure halfway through a paid run.
    let (_, doc) = Engine::init(&procedure, goal.as_ref(), body.inputs.clone(), &run_id, now)
        .map_err(|error| (StatusCode::UNPROCESSABLE_ENTITY, error.to_string()))?;

    let inputs_json = serde_json::to_string(&body.inputs).unwrap_or_else(|_| "{}".to_string());
    let row = RoomRow {
        run_id: run_id.clone(),
        procedure_text: body.procedure.clone(),
        goal_text: body.goal.clone(),
        workspace_html: doc.to_html(),
        status: crate::db::QUEUED.to_string(),
        hybrid: false,
        procedure_id: None,
        goal_uri: None,
        created_at_ms: now as i64,
        updated_at_ms: now as i64,
        room_id: Some(room_id.clone()),
        current_revision: doc.revision as i64,
        inputs_json: Some(inputs_json),
        outputs_json: None,
        escrow_locked_inr: Some(htn_core::escrow::locked_inr(&doc)),
        escrow_spent_inr: Some(0.0),
        lease_owner: None,
        lease_expires_at_ms: None,
        next_wake_at_ms: Some(now as i64),
        attempt_count: 0,
        last_error: None,
        webhook_url: body.webhook_url.clone(),
        owner_id: body.owner_id.clone(),
        tenant_id: body.tenant_id.clone(),
        parent_room_id: body.parent_room_id.clone(),
        goal_id: body.goal_id.clone(),
    };
    state.db.insert(&row).await.map_err(bad)?;
    if let Some(owner) = &body.owner_id {
        state
            .db
            .grant(&room_id, owner, crate::db::RoomRole::Owner)
            .await
            .map_err(bad)?;
    }
    state.wake.notify_waiters();

    Ok((
        StatusCode::ACCEPTED,
        Json(json!({
            "room_id": room_id,
            "run_id": run_id,
            "status": crate::db::QUEUED,
            "room_url": format!("/rooms/{room_id}"),
        })),
    ))
}

/// Who is asking. The product's gateway authenticates; this server enforces the ACL it is told.
///
/// `None` means "the gateway did not name a subject", which is the local/development case: the
/// caller is treated as the room's owner. A deployment puts this server behind the gateway and
/// always sets the header, and the README says so rather than pretending otherwise.
fn room_caller(headers: &axum::http::HeaderMap) -> (Option<String>, Option<String>) {
    let subject = headers
        .get("x-htn-subject")
        .and_then(|value| value.to_str().ok())
        .map(|value| value.trim().to_string())
        .filter(|value| !value.is_empty());
    let tenant = headers
        .get("x-htn-tenant")
        .and_then(|value| value.to_str().ok())
        .map(|value| value.trim().to_string())
        .filter(|value| !value.is_empty());
    (subject, tenant)
}

async fn authorize(
    state: &AppState,
    row: &RoomRow,
    headers: &axum::http::HeaderMap,
    need: crate::db::RoomRole,
) -> ApiResult<crate::db::RoomRole> {
    let (subject, tenant) = room_caller(headers);

    if let (Some(tenant), Some(row_tenant)) = (&tenant, row.tenant_id.as_deref()) {
        if tenant != row_tenant {
            return Err((
                StatusCode::FORBIDDEN,
                "this room belongs to another tenant".to_string(),
            ));
        }
    }

    let role = match subject.as_deref() {
        None => crate::db::RoomRole::Owner,
        Some(subject) if row.owner_id.as_deref() == Some(subject) => crate::db::RoomRole::Owner,
        Some(subject) => state
            .db
            .role_for(row.room_id(), subject)
            .await
            .map_err(bad)?
            .unwrap_or(crate::db::RoomRole::Viewer),
    };

    if role < need {
        return Err((
            StatusCode::FORBIDDEN,
            format!(
                "a {} may not do that to this room",
                role.label()
            ),
        ));
    }
    Ok(role)
}

async fn load_room(state: &AppState, room_id: &str) -> ApiResult<RoomRow> {
    state
        .db
        .load(room_id)
        .await
        .map_err(bad)?
        .ok_or_else(|| not_found("no such room"))
}

async fn room_json(
    State(state): State<Arc<AppState>>,
    Path(room_id): Path<String>,
    headers: axum::http::HeaderMap,
) -> ApiResult<Json<Value>> {
    let row = load_room(&state, &room_id).await?;
    authorize(&state, &row, &headers, crate::db::RoomRole::Viewer).await?;
    let doc = BlackboardDoc::from_html(&row.workspace_html).map_err(bad)?;
    let mut view = doc.snapshot_json();
    if let Some(object) = view.as_object_mut() {
        object.insert("room_id".to_string(), json!(row.room_id()));
        object.insert("room_status".to_string(), json!(row.status));
        object.insert("attempt_count".to_string(), json!(row.attempt_count));
        object.insert("last_error".to_string(), json!(row.last_error));
        object.insert(
            "outputs_json".to_string(),
            row.outputs_json
                .as_deref()
                .and_then(|text| serde_json::from_str::<Value>(text).ok())
                .unwrap_or(Value::Null),
        );
        object.insert(
            "suspended".to_string(),
            json!(doc
                .steps
                .iter()
                .filter(|(_, record)| matches!(record.status, StepStatus::Suspended { .. }))
                .map(|(coord, record)| json!({
                    "coord": coord.raw_id,
                    "label": record.label,
                    "callback_id": state.issued_callback(&row.run_id, &coord.raw_id),
                }))
                .collect::<Vec<_>>()),
        );
    }
    Ok(Json(view))
}

async fn room_document(
    State(state): State<Arc<AppState>>,
    Path(room_id): Path<String>,
    headers: axum::http::HeaderMap,
) -> ApiResult<Json<Value>> {
    let row = load_room(&state, &room_id).await?;
    authorize(&state, &row, &headers, crate::db::RoomRole::Viewer).await?;
    let doc = BlackboardDoc::from_html(&row.workspace_html).map_err(bad)?;
    Ok(Json(doc.snapshot_json()))
}

async fn room_canvas(
    State(state): State<Arc<AppState>>,
    Path(room_id): Path<String>,
    headers: axum::http::HeaderMap,
) -> ApiResult<Html<String>> {
    let row = load_room(&state, &room_id).await?;
    authorize(&state, &row, &headers, crate::db::RoomRole::Viewer).await?;
    Ok(Html(render_canvas(&state, &row)))
}

async fn room_events(
    State(state): State<Arc<AppState>>,
    Path(room_id): Path<String>,
    headers: axum::http::HeaderMap,
) -> ApiResult<Sse<impl tokio_stream::Stream<Item = Result<Event, Infallible>>>> {
    let row = load_room(&state, &room_id).await?;
    authorize(&state, &row, &headers, crate::db::RoomRole::Viewer).await?;
    let run_id = row.run_id.clone();
    let receiver = state.events.subscribe();
    let stream = BroadcastStream::new(receiver).filter_map(move |item| match item {
        Ok(event) if event.run_id == run_id => {
            let data = serde_json::to_string(&event).unwrap_or_else(|_| "{}".to_string());
            Some(Ok(Event::default().event(event.kind).data(data)))
        }
        _ => None,
    });
    Ok(Sse::new(stream).keep_alive(KeepAlive::default()))
}

#[derive(Deserialize)]
struct RoomFieldEdit {
    key: String,
    value: Value,
    #[serde(default)]
    editor: Option<String>,
    #[serde(default)]
    base_revision: Option<u32>,
}

/// Edit a field, then wake the worker so the steps downstream of it re-run.
///
/// Refused while a worker holds a live lease: the worker is the room's only writer, and an edit
/// that lands under it would be overwritten by the next persisted revision. A person edits a room
/// that is waiting for them, which is the case this is for.
async fn room_field(
    State(state): State<Arc<AppState>>,
    Path(room_id): Path<String>,
    headers: axum::http::HeaderMap,
    Json(body): Json<RoomFieldEdit>,
) -> ApiResult<Json<Value>> {
    let row = load_room(&state, &room_id).await?;
    authorize(&state, &row, &headers, crate::db::RoomRole::Owner).await?;

    let now = state.now() as i64;
    if row
        .lease_expires_at_ms
        .map(|expires| expires > now)
        .unwrap_or(false)
    {
        return Err((
            StatusCode::CONFLICT,
            json!({
                "error": "the room is running; edit it when it is waiting for you",
                "revision": row.current_revision,
            })
            .to_string(),
        ));
    }

    let mut doc = BlackboardDoc::from_html(&row.workspace_html).map_err(bad)?;
    doc.apply_human_edit_checked(
        &body.key,
        body.value,
        body.editor.as_deref().unwrap_or("human:room"),
        body.base_revision,
        now as u64,
    )
    .map_err(|error| match error {
        htn_core::KernelError::StaleEdit { expected, .. } => (
            StatusCode::CONFLICT,
            json!({ "error": error.to_string(), "revision": expected }).to_string(),
        ),
        other => (StatusCode::UNPROCESSABLE_ENTITY, other.to_string()),
    })?;
    if doc.status == "VERIFIED" {
        doc.status = "RUNNING".to_string();
    }

    state
        .db
        .save_room_state(
            &row.run_id,
            &doc.to_html(),
            crate::db::QUEUED,
            doc.revision as i64,
            None,
            htn_core::escrow::locked_inr(&doc),
            htn_core::escrow::settled_inr(&doc),
            None,
            now,
        )
        .await
        .map_err(bad)?;
    state.wake_room(&row.run_id).await.map_err(bad)?;

    Ok(Json(json!({
        "revision": doc.revision,
        "status": crate::db::QUEUED,
        "document": doc.snapshot_json(),
    })))
}

/// A person answered a `htn://human` step. The answer is stored, then the room is woken; the
/// worker applies it before it asks the engine what to do next.
async fn room_callback(
    State(state): State<Arc<AppState>>,
    Path((room_id, coord)): Path<(String, String)>,
    headers: axum::http::HeaderMap,
    Json(body): Json<Callback>,
) -> ApiResult<Json<Value>> {
    let row = load_room(&state, &room_id).await?;
    authorize(&state, &row, &headers, crate::db::RoomRole::Reviewer).await?;

    let issued = state
        .issued_callback(&row.run_id, &coord)
        .ok_or_else(|| (StatusCode::CONFLICT, "no callback is outstanding".to_string()))?;
    if !tokens_match(&issued, &body.callback_id) {
        return Err((
            StatusCode::UNAUTHORIZED,
            "the callback token does not match".to_string(),
        ));
    }

    state
        .db
        .put_callback(&row.run_id, &coord, &body.payload.to_string(), state.now() as i64)
        .await
        .map_err(bad)?;
    state.wake_room(&row.run_id).await.map_err(bad)?;

    Ok(Json(json!({
        "resumed": coord,
        "status": crate::db::QUEUED,
        "room_url": format!("/rooms/{room_id}"),
    })))
}

/// A hybrid device posted a result. Same mechanism as a person's answer: a stored value the worker
/// applies, so a result that arrives while the room is parked is not lost.
async fn room_hybrid_result(
    State(state): State<Arc<AppState>>,
    Path((room_id, coord)): Path<(String, String)>,
    headers: axum::http::HeaderMap,
    Json(body): Json<Value>,
) -> ApiResult<Json<Value>> {
    let row = load_room(&state, &room_id).await?;
    authorize(&state, &row, &headers, crate::db::RoomRole::Reviewer).await?;

    let ok = body.get("ok").and_then(Value::as_bool).unwrap_or(true);
    if !ok {
        let detail = body
            .pointer("/output/error")
            .and_then(Value::as_str)
            .unwrap_or("the device could not run this step");
        return Err((
            StatusCode::UNPROCESSABLE_ENTITY,
            format!("the device reported a failure: {detail}"),
        ));
    }
    let output = body.get("output").cloned().unwrap_or_else(|| body.clone());
    state
        .db
        .put_callback(&row.run_id, &coord, &output.to_string(), state.now() as i64)
        .await
        .map_err(bad)?;
    state.wake_room(&row.run_id).await.map_err(bad)?;
    Ok(Json(json!({ "completed": coord, "status": crate::db::QUEUED })))
}

/// Store a blob. The body is the bytes; the reply's `uri` is what a field holds.
async fn room_put_blob(
    State(state): State<Arc<AppState>>,
    Path(room_id): Path<String>,
    headers: axum::http::HeaderMap,
    body: axum::body::Bytes,
) -> ApiResult<(StatusCode, Json<Value>)> {
    let row = load_room(&state, &room_id).await?;
    authorize(&state, &row, &headers, crate::db::RoomRole::Owner).await?;

    if body.is_empty() {
        return Err((StatusCode::BAD_REQUEST, "the blob is empty".to_string()));
    }
    if body.len() > 64 * 1024 * 1024 {
        return Err((
            StatusCode::PAYLOAD_TOO_LARGE,
            "a blob is at most 64 MiB".to_string(),
        ));
    }

    let digest = crate::blobs::digest_of(&body);
    let sealed = crate::blobs::encrypt(&state.blob_key, &body)
        .map_err(|error| (StatusCode::INTERNAL_SERVER_ERROR, error))?;
    let content_type = headers
        .get(axum::http::header::CONTENT_TYPE)
        .and_then(|value| value.to_str().ok())
        .unwrap_or("application/octet-stream")
        .to_string();
    state
        .db
        .put_blob(&digest, row.room_id(), &sealed, &content_type, state.now() as i64)
        .await
        .map_err(bad)?;

    Ok((
        StatusCode::CREATED,
        Json(json!({
            "uri": format!("bb://sha256/{digest}"),
            "digest": digest,
            "size": body.len(),
            "content_type": content_type,
        })),
    ))
}

async fn room_get_blob(
    State(state): State<Arc<AppState>>,
    Path((room_id, digest)): Path<(String, String)>,
    headers: axum::http::HeaderMap,
) -> ApiResult<([(&'static str, String); 1], Vec<u8>)> {
    let row = load_room(&state, &room_id).await?;
    authorize(&state, &row, &headers, crate::db::RoomRole::Viewer).await?;

    let (sealed, content_type) = state
        .db
        .get_blob(&digest, row.room_id())
        .await
        .map_err(bad)?
        .ok_or_else(|| not_found("no such blob"))?;
    let bytes = crate::blobs::decrypt(&state.blob_key, &sealed)
        .map_err(|error| (StatusCode::INTERNAL_SERVER_ERROR, error))?;

    Ok(([("content-type", content_type)], bytes))
}
