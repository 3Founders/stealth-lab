//! HTTP: the API, the canvas, and the event stream.
//!
//! The canvas is the `workspace.html` the kernel already knows how to write, with two additions: a
//! block of Approve/Reject buttons for whatever is suspended, and a small script that subscribes to
//! the run's SSE stream and lets a field be edited in place. Everything else on the page â€” the step
//! table, the fields, the ledger â€” is the document itself, unmodified.
//!
//! ## Why the handlers send commands instead of writing
//!
//! A run's document has exactly one writer: its runner. A `PATCH` that edited the document directly
//! could land between a step's `complete_step` and its persist, and the edit would be lost. The
//! handler sends a command and waits for the reply, so the response's revision is the revision the
//! edit actually produced.

use std::convert::Infallible;
use std::sync::Arc;

use axum::extract::{DefaultBodyLimit, Path, State};
use axum::http::StatusCode;
use axum::response::sse::{Event, KeepAlive, Sse};
use axum::response::Html;
use axum::routing::{get, patch, post};
use axum::{Json, Router};
use htn_core::blackboard::{BlackboardDoc, StepStatus};
use htn_core::parser::{parse_document, parse_for_path, parse_goal, parse_procedure};
use htn_core::{escrow, Engine, StepCoord};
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
/// open â€” a database check here would only add a way for a transient lock to fail a health check
/// and get a healthy container restarted. Hosts that want a readiness signal should poll
/// `/api/rooms/{id}`, which is the thing that actually has to work.
async fn healthz() -> Json<Value> {
    Json(json!({ "status": "alive" }))
}

pub fn router(state: Arc<AppState>) -> Router {
    const WORKSPACE_BODY_LIMIT: usize = 16 * 1024 * 1024;
    const BLOB_BODY_LIMIT: usize = 64 * 1024 * 1024;

    Router::new()
        .route("/healthz", get(healthz))
        .route(
            "/api/runs",
            post(create_run).layer(DefaultBodyLimit::max(WORKSPACE_BODY_LIMIT)),
        )
        .route("/api/runs/{run_id}/state", get(state_json))
        .route("/api/runs/{run_id}/document", get(document_json))
        .route("/api/runs/{run_id}/fields", patch(patch_field))
        .route(
            "/api/runs/{run_id}/workspace.html",
            get(get_workspace)
                .put(put_workspace)
                .layer(DefaultBodyLimit::max(WORKSPACE_BODY_LIMIT)),
        )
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
        .route(
            "/api/rooms",
            post(create_room).layer(DefaultBodyLimit::max(WORKSPACE_BODY_LIMIT)),
        )
        .route(
            "/api/rooms/preflight",
            post(preflight).layer(DefaultBodyLimit::max(WORKSPACE_BODY_LIMIT)),
        )
        .route(
            "/api/rooms/dry-run",
            post(dry_run_room).layer(DefaultBodyLimit::max(WORKSPACE_BODY_LIMIT)),
        )
        .route(
            "/api/rooms/{room_id}/surface-action",
            post(room_surface_action),
        )
        .route("/api/rooms/{room_id}", get(room_json))
        .route("/api/rooms/{room_id}/document", get(room_document))
        .route("/api/rooms/{room_id}/children", get(room_children))
        .route("/api/rooms/{room_id}/trace", get(room_trace))
        .route("/api/rooms/{room_id}/steps/{coord}/replay", post(replay_from_step))
        .route(
            "/api/otel/v1/traces",
            post(ingest_otel_traces).layer(DefaultBodyLimit::max(2 * 1024 * 1024)),
        )
        .route("/api/rooms/{room_id}/shred", post(room_shred))
        .route("/api/rooms/{room_id}/retention", post(room_set_retention))
        .route("/api/rooms/{room_id}/tool-callback", post(room_tool_callback))
        .route("/api/rooms/{room_id}/fields", patch(room_field))
        .route(
            "/api/rooms/{room_id}/steps/{coord}/human-callback",
            post(room_callback),
        )
        .route(
            "/api/rooms/{room_id}/steps/{coord}/hybrid-result",
            post(room_hybrid_result),
        )
        .route(
            "/api/rooms/{room_id}/blobs",
            post(room_put_blob).layer(DefaultBodyLimit::max(BLOB_BODY_LIMIT)),
        )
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
        // ------------------------------------------------------- Milestone 7
        .route("/api/knowledge/ingest", post(knowledge_ingest))
        .route("/api/knowledge/sources", get(knowledge_sources))
        .route("/api/knowledge/search", post(knowledge_search))
        .route("/api/mcp/knowledge", post(mcp_knowledge))
        .route("/api/problems", get(problems_list))
        .route("/api/problems/mint-from-knowledge", post(problems_mint))
        .route("/api/problems/{problem_id}", get(problem_show))
        .route("/api/problems/{problem_id}/attempt", post(problem_attempt))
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
    let goal = match goal_text
        .as_deref()
        .map(str::trim)
        .filter(|t| !t.is_empty())
    {
        Some(text) => Some(match goal_path.as_deref() {
            Some(path) => parse_for_path(text, path).map_err(invalid)?,
            None => parse_goal(text).map_err(invalid)?,
        }),
        None => None,
    };

    let (_, doc) =
        Engine::init(&procedure, goal.as_ref(), inputs, &run_id, now).map_err(invalid)?;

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
        lease_epoch: 0,
        lease_expires_at_ms: None,
        next_wake_at_ms: None,
        attempt_count: 0,
        last_error: None,
        webhook_url: None,
        owner_id: None,
        tenant_id: None,
        parent_room_id: None,
        parent_coord: None,
        goal_id: None,
        purchase_id: None,
    };
    state.rooms.insert(&row).await.map_err(bad)?;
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
/// substituted by the incumbent â€” the run falls back, and the response says so, because a routing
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
        .rooms
        .load(&run_id)
        .await
        .map_err(bad)?
        .ok_or_else(|| not_found("no such run"))?;
    Ok(Html(render_canvas(&state, &row, false)?))
}

/// The token a suspended step was issued, read from the document rather than from memory.
///
/// `AppState.issued` is a cache of "this process asked this question"; the document is persisted
/// with the room. After a restart the cache is empty and the document is not, so this is what the
/// canvas and the JSON view must use â€” otherwise a restarted server renders a button that cannot
/// answer.
fn suspended_token(doc: &BlackboardDoc, coord: &StepCoord) -> Option<String> {
    match doc.steps.get(coord).map(|record| &record.status) {
        Some(StepStatus::Suspended { callback_id, .. }) => Some(callback_id.clone()),
        _ => None,
    }
}

/// The board a stored row describes.
///
/// A room whose `workspace.html` is empty is a room from before the canvas existed, or one whose
/// first write never landed. Reading it is not a server error: the row still names the run, the
/// procedure and the goal, so it is shown as an empty board rather than failing the whole room.
/// Only an empty document gets this treatment. HTML that is present but unparseable is a broken
/// invariant and still reports as an error, because an empty board would hide the corruption.
fn board_for(row: &RoomRow) -> ApiResult<BlackboardDoc> {
    if !row.workspace_html.trim().is_empty() {
        return BlackboardDoc::from_html(&row.workspace_html).map_err(bad);
    }
    let title = parse_procedure(&row.procedure_text)
        .map(|procedure| procedure.title)
        .ok()
        .filter(|title| !title.trim().is_empty())
        .or_else(|| row.goal_text.clone().filter(|text| !text.trim().is_empty()))
        .unwrap_or_else(|| "Untitled room".to_string());
    Ok(BlackboardDoc::new(
        row.room_id(),
        title,
        row.procedure_id
            .clone()
            .unwrap_or_else(|| row.room_id().to_string()),
        row.goal_uri.clone().or_else(|| row.goal_id.clone()),
    ))
}

fn render_canvas(_state: &AppState, row: &RoomRow, is_room: bool) -> ApiResult<String> {
    let doc = board_for(row)?;

    let mut actions = String::new();
    for (coord, record) in &doc.steps {
        if matches!(record.status, StepStatus::Suspended { .. }) {
            let token = suspended_token(&doc, coord).unwrap_or_default();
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

    let mut html = if row.workspace_html.trim().is_empty() {
        doc.to_html()
    } else {
        row.workspace_html.clone()
    };
    if !actions.is_empty() {
        let section =
            format!("<section id=\"human-actions\"><h2>Waiting for you</h2>{actions}</section>\n");
        html = html.replacen("</main>", &format!("{section}</main>"), 1);
    }
    Ok(html.replacen(
        "</body>",
        &format!("{}\n</body>", canvas_script(&row.run_id, is_room)),
        1,
    ))
}


fn canvas_script(run_id: &str, is_room: bool) -> String {
    let safe_run_id = htn_core::blackboard::escape_json_for_html_script(
        &serde_json::to_string(run_id).unwrap_or_else(|_| "\"\"".to_string()),
    );
    let base_path = if is_room { "rooms" } else { "runs" };
    format!(
        r#"<script>
(function () {{
  var runId = {safe_run_id};
  var revision = null;
  var shape = "";
  var stream = new EventSource("/{base_path}/" + encodeURIComponent(runId) + "/events");

  // The document is the state; this script is the connection. An event does not reload the page â€”
  // it re-reads the blackboard and patches the two sections in place, so a person's scroll
  // position, a half-typed prompt and an open approve button all survive a step finishing.
  function refresh() {{
    fetch("/api/{base_path}/" + encodeURIComponent(runId) + "/document")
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
      fetch("/api/{base_path}/" + encodeURIComponent(runId) + "/fields", {{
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
      fetch("/api/{base_path}/" + encodeURIComponent(runId) + "/steps/" +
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
        .rooms
        .load(&run_id)
        .await
        .map_err(bad)?
        .ok_or_else(|| not_found("no such run"))?;
    let doc = board_for(&row)?;

    let suspended: Vec<Value> = doc
        .steps
        .iter()
        .filter_map(|(coord, record)| match &record.status {
            StepStatus::Suspended { callback_id, .. } => Some(json!({
                "coord": coord.raw_id,
                "label": record.label,
                // From the document, which is persisted with the room, so a restarted server still
                // hands the person the token they were issued.
                "callback_id": callback_id,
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
    #[serde(default)]
    value: Value,
    #[serde(default)]
    editor: Option<String>,
    /// The revision the editor was looking at. Absent means "apply it anyway".
    #[serde(default)]
    base_revision: Option<u32>,
    /// `None` pins, `false` unpins, `true` pins an unchanged value (docs/blinkit/slice02spec.md Â§3.6).
    #[serde(default)]
    pinned: Option<bool>,
}

async fn patch_field(
    State(state): State<Arc<AppState>>,
    Path(run_id): Path<String>,
    Json(body): Json<FieldEdit>,
) -> ApiResult<Json<Value>> {
    let sender = state
        .sender(&run_id)
        .ok_or_else(|| not_found("no live runner"))?;
    let (tx, rx) = oneshot::channel();
    sender
        .send(RunCommand::EditField {
            key: body.key,
            value: body.value,
            editor: body.editor.unwrap_or_else(|| "human:canvas".to_string()),
            base_revision: body.base_revision,
            pinned: body.pinned,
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
        .rooms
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
    let sender = state
        .sender(&run_id)
        .ok_or_else(|| not_found("no live runner"))?;
    let (tx, rx) = oneshot::channel();
    sender
        .send(RunCommand::SyncWorkspace {
            html: body,
            reply: tx,
        })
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
        .rooms
        .load(&run_id)
        .await
        .map_err(bad)?
        .ok_or_else(|| not_found("no such run"))?;
    let doc = board_for(&row)?;
    let mut view = doc.snapshot_json();
    if let Some(object) = view.as_object_mut() {
        object.insert("hybrid".to_string(), json!(state.is_hybrid(&run_id)));
        object.insert(
            "suspended".to_string(),
            json!(doc
                .steps
                .iter()
                .filter_map(|(coord, record)| match &record.status {
                    StepStatus::Suspended { callback_id, .. } => Some(json!({
                        "coord": coord.raw_id,
                        "label": record.label,
                        "callback_id": callback_id,
                    })),
                    _ => None,
                })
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
    /// Optional Slice 26 CAitL actor discriminator: `"human"` (default) or `"coding_agent"`.
    #[serde(default)]
    actor_type: Option<String>,
    /// Optional CAS revision check (returns 409 Conflict if the document moved past this revision).
    #[serde(default)]
    expected_revision: Option<u32>,
    #[serde(default)]
    #[allow(dead_code)]
    agent_client: Option<String>,
    #[serde(default)]
    #[allow(dead_code)]
    model: Option<String>,
}

async fn human_callback(
    State(state): State<Arc<AppState>>,
    Path((run_id, coord)): Path<(String, String)>,
    headers: axum::http::HeaderMap,
    Json(body): Json<Callback>,
) -> ApiResult<Json<Value>> {
    // Authorize against the room, not against an in-memory token map. A person answering a step is
    // a `reviewer` at minimum: the owner may answer their own run, a reviewer may answer a step
    // they were invited to, and a viewer may not.
    let row = load_room(&state, &run_id).await?;
    authorize(&state, &row, &headers, crate::db::RoomRole::Reviewer).await?;

    // Fast path: a live runner in this process owns the run (an inline run, or a room this process
    // is executing). It has the callback token in memory and the channel is the shortest route.
    if let Some(sender) = state.sender(&row.run_id) {
        let issued = state.issued_callback(&row.run_id, &coord).ok_or_else(|| {
            (
                StatusCode::CONFLICT,
                "no callback is outstanding".to_string(),
            )
        })?;
        if !tokens_match(&issued, &body.callback_id) {
            return Err((
                StatusCode::UNAUTHORIZED,
                "the callback token does not match".to_string(),
            ));
        }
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
        return Ok(Json(json!({ "resumed": coord })));
    }

    // Durable path: nobody in this process is running the room â€” a restart, another container, or
    // a room the pool has not claimed yet. The answer becomes a row and the pool is woken. This is
    // the case that used to answer `409 no live runner` to a person who had just been asked a
    // question, and it is the whole point of the slice.
    let payload = serde_json::to_string(&body.payload).unwrap_or_else(|_| "null".to_string());
    let answered = state
        .rooms
        .answer_callback(
            &row.run_id,
            &coord,
            &body.callback_id,
            &payload,
            state.now() as i64,
        )
        .await
        .map_err(bad)?;
    if !answered {
        // Already answered, already applied, or the token is wrong. One answer per step, ever.
        return Err((
            StatusCode::CONFLICT,
            "this step has already been answered, or the callback token does not match".to_string(),
        ));
    }
    state.wake_room(&row.run_id).await.map_err(bad)?;
    Ok(Json(
        json!({ "answered": coord, "status": crate::db::QUEUED }),
    ))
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
    let sender = state
        .sender(&run_id)
        .ok_or_else(|| not_found("no live runner"))?;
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
        .rooms
        .load(&run_id)
        .await
        .map_err(bad)?
        .ok_or_else(|| not_found("no such run"))?;
    let doc = board_for(&row)?;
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

    let all = state.rooms.all().await.map_err(bad)?;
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
    let sender = state
        .sender(&run_id)
        .ok_or_else(|| not_found("no live runner"))?;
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
    for row in state.rooms.all().await.map_err(bad)? {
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
    let origin = htn_runtime_native::adapters::origin_of(&body.manifest_url).ok_or_else(|| {
        (
            StatusCode::BAD_REQUEST,
            "`manifest_url` must be absolute".to_string(),
        )
    })?;

    let (manifest, jws) = htn_runtime_native::manifest::fetch_verified_with_jws(
        state.hal.client(),
        &origin,
        &body.public_key,
    )
    .await
    .map_err(|error| (StatusCode::BAD_REQUEST, error.to_string()))?;

    let mut assets = Vec::new();
    for (url, digest) in &manifest.assets {
        let kind = htn_runtime_native::manifest::asset_kind(url).ok_or_else(|| {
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
    state
        .db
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
            .rooms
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

    let report =
        crate::clearinghouse::shadow_replay(&workflow, goal.as_ref(), &snapshots, &state.hal).await;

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
    /// The room this settlement is derived from. Optional so an older caller still works, but when
    /// present it is the key: a retried call records nothing (docs/blinkit/slice05spec.md 3.3).
    #[serde(default)]
    room_id: Option<String>,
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
            body.room_id.as_deref(),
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
        let volumes_for = state
            .db
            .buyer_volumes(&challenger.procedure_id)
            .await
            .map_err(bad)?;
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

/// Seed buyer inputs onto a fresh blackboard before the first claim (S10 §2).
///
/// A key the document already declares keeps its declared sensitivity — a `PRIVATE` input stays
/// `PRIVATE` even though the value arrived from the product rather than from the document's own
/// default. Anything else arrives `INTERNAL`: it is the buyer's own data, and labelling it `PUBLIC`
/// would let it leave the machine.
fn seed_initial_fields(doc: &mut htn_core::BlackboardDoc, initial: &IndexMap<String, Value>) {
    for (key, value) in initial {
        match doc.fields.get_mut(key) {
            Some(field) => field.value = value.clone(),
            None => {
                doc.fields.insert(
                    key.clone(),
                    htn_core::FieldEntry {
                        value: value.clone(),
                        label: htn_core::blackboard::humanise_key(key),
                        section: "inputs".to_string(),
                        sensitivity: htn_core::Sensitivity::Internal,
                        integrity: htn_core::Integrity::Trusted,
                        author: "input".to_string(),
                        pinned: false,
                        media_type: Some("text/plain".to_string()),
                        origin: Some("kell:input".to_string()),
                        partial: false,
                        output_hash: Some(htn_core::BlackboardDoc::value_sha256(value)),
                    },
                );
            }
        }
    }
}

/// Complete a buyer's intake step from inputs the product already collected (S10 §2).
///
/// Best effort by design: if the step's `outputs:` name a field the buyer did not supply, the
/// projection fails and the room simply pauses as it normally would. Refusing the room instead
/// would turn an optional convenience into a hard requirement.
///
/// Optional inputs (`$.seed_doc?`) are not required to exist (S10 §3.9): the buyer skipping an
/// optional field must not leave Step 1 suspended, and the absent key is left out of the answer
/// rather than answered with an empty string — `complete_step` then skips it as an absent output.
pub(crate) fn auto_complete_intake(
    engine: &mut Engine,
    doc: &mut htn_core::BlackboardDoc,
    procedure: &htn_core::parser::Workflow,
    now: u64,
) {
    let Some(step) = procedure.steps.first() else {
        return;
    };
    if !step.is_human() || !crate::room_worker::buyer_step(step) {
        return;
    }
    // A human step that declares nothing to collect is normally a real checkpoint — UNLESS the buyer
    // already supplied initial intake fields at Start (`author == "input"`), in which case completing
    // Step 1 with those fields avoids re-asking "What you did or found" right after the Start form.
    // Nested Ways rendered without initial_fields still have empty `input_fields` and stay open.
    let answer = if step.inputs.is_empty() {
        let input_fields: serde_json::Map<String, Value> = doc
            .fields
            .iter()
            .filter(|(_, field)| field.author == "input")
            .map(|(k, field)| (k.clone(), field.value.clone()))
            .collect();
        if input_fields.is_empty() {
            return;
        }
        Value::Object(input_fields)
    } else {
        let all_required_present = step
            .inputs
            .iter()
            .all(|(key, expr)| htn_core::projection::is_optional(expr) || doc.fields.contains_key(key));
        if !all_required_present {
            return;
        }
        Value::Object(
            step.inputs
                .keys()
                .filter_map(|key| {
                    doc.fields
                        .get(key)
                        .map(|field| (key.clone(), field.value.clone()))
                })
                .collect(),
        )
    };
    if let Err(error) = engine.complete_step(doc, &step.coord, answer, 0.0, now) {
        eprintln!(
            "auto_complete_intake: step {} stays open: {error}",
            step.coord.raw_id
        );
    }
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
    /// The step a child room was spawned for; ignored for a top-level room.
    #[serde(default)]
    parent_coord: Option<String>,
    #[serde(default)]
    goal_id: Option<String>,
    /// The product's purchase this room is for (S05 §3.3). One room per purchase: a retried or concurrent start
    /// lands on the room that already exists instead of opening a second one.
    #[serde(default)]
    purchase_id: Option<String>,
    /// Buyer inputs to seed onto the blackboard before the first claim (S10 §2). A field that the
    /// document already declares keeps its declared sensitivity; anything else arrives `INTERNAL`.
    #[serde(default)]
    initial_fields: IndexMap<String, Value>,
    /// When Step 1 is the buyer's own `human:` step and its declared inputs are already in
    /// `initial_fields`, complete it now and advance to Step 2 with no `waiting_human` pause.
    #[serde(default)]
    auto_complete_intake: bool,
}

/// The body of `POST /api/rooms/preflight`: the documents, and the spellings the caller used for
/// them (a `.goal` and a `.procedure.md` are told apart by their path, the same way `create_room`
/// tells them apart).
#[derive(Deserialize)]
struct PreflightBody {
    #[serde(alias = "procedure_md")]
    procedure: String,
    #[serde(default, alias = "goal_md")]
    goal: Option<String>,
    #[serde(default)]
    procedure_path: Option<String>,
    #[serde(default)]
    goal_path: Option<String>,
    #[serde(default)]
    strict: bool,
    #[serde(default)]
    canonicalize: bool,
}

#[derive(Deserialize)]
struct DryRunBody {
    #[serde(alias = "procedure_md")]
    procedure: String,
    #[serde(default, alias = "goal_md")]
    goal: Option<String>,
    #[serde(default)]
    procedure_path: Option<String>,
    #[serde(default)]
    inputs: IndexMap<String, Value>,
    #[serde(default)]
    fixtures: std::collections::HashMap<String, Value>,
}

#[derive(Deserialize)]
struct SurfaceActionBody {
    coord: String,
    action: String,
    #[serde(default)]
    payload: Value,
    base_revision: u32,
}

/// What a document needs before it can run: its declared inputs, which are required, and its steps.
///
/// The UI asks this instead of parsing Markdown itself. A second parser for a format the kernel
/// owns would disagree with this one the first time the format moved. A document the engine would
/// refuse (a privacy violation, a budget overflow, a bad step) is refused here with the same
/// message, so the form can show it before anyone presses Run.
async fn preflight(Json(body): Json<PreflightBody>) -> ApiResult<Json<Value>> {
    let (proc_src, canonical_md) = if body.canonicalize {
        let res = htn_core::normalize::canonicalize_procedure_md(&body.procedure);
        (res.markdown.clone(), Some(res.markdown))
    } else {
        (body.procedure.clone(), None)
    };
    let procedure = match body.procedure_path.as_deref() {
        Some(path) => parse_for_path(&proc_src, path).map_err(invalid)?,
        None => parse_document(&proc_src).map_err(invalid)?,
    };
    let goal = match body
        .goal
        .as_deref()
        .map(str::trim)
        .filter(|t| !t.is_empty())
    {
        Some(text) => Some(match body.goal_path.as_deref() {
            Some(path) => parse_for_path(text, path).map_err(invalid)?,
            None => parse_goal(text).map_err(invalid)?,
        }),
        None => None,
    };
    if body.strict {
        if let Err(err) = htn_core::parser::check_parallel_write_conflicts(&procedure.steps) {
            return Err((
                StatusCode::UNPROCESSABLE_ENTITY,
                serde_json::to_string(&json!({
                    "ok": false,
                    "diagnostics": [htn_core::Diagnostic::from_kernel_error(&err)],
                    "error": err.to_string(),
                }))
                .unwrap_or_else(|_| err.to_string()),
            ));
        }
    }
    if let Err(err) = htn_core::ifc::validate_workflow(&procedure, goal.as_ref()) {
        return Err((
            StatusCode::UNPROCESSABLE_ENTITY,
            serde_json::to_string(&json!({
                "ok": false,
                "diagnostics": [htn_core::Diagnostic::from_kernel_error(&err)],
                "error": err.to_string(),
            }))
            .unwrap_or_else(|_| err.to_string()),
        ));
    }
    let report = htn_core::preflight::report(&procedure, goal.as_ref());
    let mut val = serde_json::to_value(report).unwrap_or_else(|_| json!({ "inputs": [], "steps": [] }));
    let surfaces: Vec<Value> = procedure
        .steps
        .iter()
        .map(|st| {
            json!({
                "coord": st.coord.raw_id,
                "surface": st.surface.resolve_effective(st),
                "actions": htn_core::effective_actions(st).iter().map(|a| a.label()).collect::<Vec<_>>(),
            })
        })
        .collect();
    let types: serde_json::Map<String, Value> = procedure
        .inputs
        .iter()
        .map(|(k, decl)| (k.clone(), json!(decl.type_spec.label())))
        .collect();
    let theme_uri = procedure.theme.as_deref().unwrap_or("design://kell-parchment");
    let theme_css = htn_core::DesignTokens::preset(theme_uri).to_css_vars();
    if let Some(obj) = val.as_object_mut() {
        obj.insert("ok".into(), json!(true));
        obj.insert("diagnostics".into(), json!([]));
        obj.insert("surfaces".into(), Value::Array(surfaces));
        obj.insert("types".into(), Value::Object(types));
        obj.insert("theme_css".into(), json!(theme_css));
        obj.insert("estimated_cost_inr".into(), json!(procedure.total_step_cost()));
        if let Some(c) = canonical_md {
            obj.insert("canonical_md".into(), json!(c));
        }
    }
    Ok(Json(val))
}

async fn dry_run_room(Json(body): Json<DryRunBody>) -> ApiResult<Json<Value>> {
    let procedure = match body.procedure_path.as_deref() {
        Some(path) => parse_for_path(&body.procedure, path).map_err(invalid)?,
        None => parse_document(&body.procedure).map_err(invalid)?,
    };
    let goal = match body
        .goal
        .as_deref()
        .map(str::trim)
        .filter(|t| !t.is_empty())
    {
        Some(text) => Some(parse_goal(text).map_err(invalid)?),
        None => None,
    };
    let report = htn_core::dry_run_workflow(&procedure, goal.as_ref(), body.inputs, &body.fixtures)
        .map_err(|err| {
            (
                StatusCode::UNPROCESSABLE_ENTITY,
                serde_json::to_string(&json!({
                    "ok": false,
                    "diagnostics": [htn_core::Diagnostic::from_kernel_error(&err)],
                    "error": err.to_string(),
                }))
                .unwrap_or_else(|_| err.to_string()),
            )
        })?;
    Ok(Json(serde_json::to_value(report).unwrap_or_else(|_| json!({"ok": false}))))
}

async fn room_surface_action(
    State(state): State<Arc<AppState>>,
    Path(room_id): Path<String>,
    headers: axum::http::HeaderMap,
    Json(body): Json<SurfaceActionBody>,
) -> ApiResult<Json<Value>> {
    let row = load_room(&state, &room_id).await?;
    authorize(&state, &row, &headers, crate::db::RoomRole::Owner).await?;
    let mut doc = board_for(&row)?;
    if doc.revision != body.base_revision {
        return Err((
            StatusCode::CONFLICT,
            serde_json::to_string(&json!({
                "error": "stale revision",
                "expected_revision": doc.revision,
                "actual_revision": body.base_revision,
            }))
            .unwrap_or_else(|_| "stale revision".into()),
        ));
    }
    let procedure = parse_document(&row.procedure_text).map_err(invalid)?;
    let coord = htn_core::StepCoord::parse(&body.coord).map_err(invalid)?;
    let step = procedure
        .step(&coord)
        .ok_or_else(|| (StatusCode::NOT_FOUND, format!("unknown step `{}`", body.coord)))?;
    let parsed_action = htn_core::UiAction::parse(&body.action).map_err(invalid)?;
    let allowed = htn_core::effective_actions(step);
    if !allowed.contains(&parsed_action) {
        let err = htn_core::KernelError::UndeclaredUiAction {
            coord: coord.raw_id.clone(),
            action: body.action.clone(),
        };
        return Err((StatusCode::FORBIDDEN, err.to_string()));
    }
    match parsed_action {
        htn_core::UiAction::RerunStep(target) => {
            let now_u64 = state.now();
            let invalidated = doc.invalidate_from_step(&target.raw_id, now_u64);
            doc.status = "RUNNING".to_string();
            let _ = state
                .rooms
                .save_room_state_unleased(
                    &row.run_id,
                    &doc.to_html(),
                    crate::db::QUEUED,
                    doc.revision as i64,
                    None,
                    htn_core::escrow::locked_inr(&doc),
                    htn_core::escrow::settled_inr(&doc),
                    None,
                    now_u64 as i64,
                )
                .await
                .map_err(bad)?;
            Ok(Json(json!({
                "ok": true,
                "action": body.action,
                "revision": doc.revision,
                "invalidated": invalidated,
            })))
        }
        htn_core::UiAction::Export(fmt) => Ok(Json(json!({
            "ok": true,
            "action": body.action,
            "format": fmt,
            "revision": doc.revision,
        }))),
        _ => Ok(Json(json!({
            "ok": true,
            "action": body.action,
            "coord": coord.raw_id,
            "revision": doc.revision,
            "accepted_payload": body.payload,
        }))),
    }
}

async fn create_room(
    State(state): State<Arc<AppState>>,
    headers: axum::http::HeaderMap,
    Json(body): Json<CreateRoom>,
) -> ApiResult<(StatusCode, Json<Value>)> {
    let procedure = match body.procedure_path.as_deref() {
        Some(path) => parse_for_path(&body.procedure, path).map_err(invalid)?,
        None => parse_document(&body.procedure).map_err(invalid)?,
    };
    let goal = match body
        .goal
        .as_deref()
        .map(str::trim)
        .filter(|t| !t.is_empty())
    {
        Some(text) => Some(match body.goal_path.as_deref() {
            Some(path) => parse_for_path(text, path).map_err(invalid)?,
            None => parse_goal(text).map_err(invalid)?,
        }),
        None => None,
    };

    let run_id = format!("run-{}", uuid::Uuid::new_v4());
    let room_id = body.room_id.clone().unwrap_or_else(|| run_id.clone());
    let now = state.now();

    // A purchase id has to be a uuid: the column is one, and a malformed one must be refused here rather than by
    // the database after a room has been built.
    let purchase_id = match body.purchase_id.as_deref().map(str::trim).filter(|id| !id.is_empty()) {
        Some(id) => Some(
            uuid::Uuid::parse_str(id)
                .map_err(|_| {
                    (
                        StatusCode::UNPROCESSABLE_ENTITY,
                        "purchase_id is not a uuid".to_string(),
                    )
                })?
                .to_string(),
        ),
        None => None,
    };

    // `Engine::init` runs `ifc::validate_workflow`, so a privacy or budget violation is a refusal
    // here, not a failure halfway through a paid run.
    let (mut engine, mut doc) = Engine::init(&procedure, goal.as_ref(), body.inputs.clone(), &run_id, now)
        .map_err(|error| (StatusCode::UNPROCESSABLE_ENTITY, error.to_string()))?;
    // Buyer inputs the product already has (S10 §2) are seeded before the first claim, so Step 1
    // can be completed from them without a pause.
    seed_initial_fields(&mut doc, &body.initial_fields);
    if body.auto_complete_intake {
        auto_complete_intake(&mut engine, &mut doc, &procedure, now);
    }

    let mut inputs_json = body.inputs.clone();
    for (key, value) in &body.initial_fields {
        inputs_json.entry(key.clone()).or_insert_with(|| value.clone());
    }
    let inputs_json = serde_json::to_string(&inputs_json).unwrap_or_else(|_| "{}".to_string());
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
        lease_epoch: 0,
        lease_expires_at_ms: None,
        next_wake_at_ms: Some(now as i64),
        attempt_count: 0,
        last_error: None,
        webhook_url: body.webhook_url.clone(),
        owner_id: body.owner_id.clone(),
        tenant_id: body.tenant_id.clone(),
        parent_room_id: body.parent_room_id.clone(),
        parent_coord: body.parent_coord.clone(),
        goal_id: body.goal_id.clone(),
        purchase_id,
    };
    // A retried or concurrent start for the same purchase finds the room that already exists and is answered with
    // it (200), not with a second room (202). The insert is the arbiter: two callers racing both reach it, and the
    // unique index lets exactly one through.
    if !state.rooms.insert(&row).await.map_err(bad)? {
        let existing = state
            .rooms
            .load_by_purchase(row.purchase_id.as_deref().unwrap_or_default())
            .await
            .map_err(bad)?;
        if let Some(existing) = existing {
            return Ok((
                StatusCode::OK,
                Json(json!({
                    "room_id": existing.room_id(),
                    "run_id": existing.run_id,
                    "status": existing.status,
                    "room_url": format!("/rooms/{}", existing.room_id()),
                    "idempotent": true,
                })),
            ));
        }
        // The conflict was real but the row is gone: say so rather than mint a duplicate.
        return Err((
            StatusCode::CONFLICT,
            "this purchase already has a room that is no longer readable".to_string(),
        ));
    }
    if let Some(owner) = &body.owner_id {
        state
            .rooms
            .grant(&room_id, owner, crate::db::RoomRole::Owner)
            .await
            .map_err(bad)?;
    }
    // The trace the gateway sent follows the room: the worker logs it and every outbound call
    // carries it (`slice08spec.md` §3.5). No header means no trace, which is not an error.
    if let Some(trace) = crate::telemetry::TraceContext::from_headers(&headers) {
        state.traces.insert(&run_id, trace);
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

/// Who is asking, read the way `authorize` reads it. Only for a route that has already authorized: it re-derives the
/// subject (a signed token when one is configured, the bare header otherwise) so a coord-scoped rule can compare it
/// against a claim.
fn caller_subject(state: &AppState, headers: &axum::http::HeaderMap) -> Option<String> {
    match state.subject_signing_key.as_deref() {
        Some(keys) => {
            let token = headers
                .get("x-htn-subject-token")
                .and_then(|value| value.to_str().ok())
                .unwrap_or("");
            let now = state.now() / 1000;
            // Slice 37.7: support comma-separated `current,previous` signing keys for zero-downtime rotation.
            keys.split(',')
                .map(str::trim)
                .filter(|k| !k.is_empty())
                .find_map(|key| crate::identity::verify(key, token, now).ok())
                .map(|claims| claims.subject)
        }
        None => room_caller(headers).0,
    }
}

async fn authorize(
    state: &AppState,
    row: &RoomRow,
    headers: &axum::http::HeaderMap,
    need: crate::db::RoomRole,
) -> ApiResult<crate::db::RoomRole> {
    // The trust gate. `X-HTN-Subject` is a claim, not a fact: the kernel has no user
    // authentication of its own, and its whole model is "the gateway authenticated, this server
    // enforces what it is told". That only holds if the thing doing the telling is the gateway.
    //
    // With a token configured, every room request must present it, so a client that reaches this
    // port directly cannot name somebody else's subject and cannot fall back to "no subject, so
    // owner". With NO token configured the same rule applies in reverse â€” the server refuses every
    // room request â€” because a kernel reachable without a token is reachable by everyone who can
    // find its port. A single process, a private network or a test opts back in explicitly with
    // HTN_TRUST_SUBJECT_HEADER=1, and that posture is stated in the README rather than implied away
    // (docs/blinkit/slice01spec.md Â§7).
    match state.internal_token.as_deref() {
        Some(expected) => {
            let presented = headers
                .get("x-htn-internal-token")
                .and_then(|value| value.to_str().ok())
                .unwrap_or("");
            if !crate::tokens_match_any(expected, presented) {
                return Err((
                    StatusCode::UNAUTHORIZED,
                    "this room endpoint requires X-HTN-Internal-Token".to_string(),
                ));
            }
        }
        None if state.trust_subject_header => {}
        None => {
            return Err((
                StatusCode::UNAUTHORIZED,
                "this kernel has no HTN_INTERNAL_TOKEN, so it cannot tell the gateway from a stranger; set it, or \
                 set HTN_TRUST_SUBJECT_HEADER=1 to trust X-HTN-Subject on a private network"
                    .to_string(),
            ));
        }
    }

    // Behind a signing key, the subject is taken from a VERIFIED token, never from the bare header
    // (see `crate::identity`). The header is still read so a gateway that names a different person in
    // the two is refused rather than quietly believed in one of them.
    let (subject, tenant) = match state.subject_signing_key.as_deref() {
        Some(key) => {
            let token = headers
                .get("x-htn-subject-token")
                .and_then(|value| value.to_str().ok())
                .unwrap_or("");
            if token.trim().is_empty() {
                return Err((
                    StatusCode::UNAUTHORIZED,
                    "this kernel verifies X-HTN-Subject-Token; the gateway sent none".to_string(),
                ));
            }
            let now_s = state.now() / 1000;
            let claims = key
                .split(',')
                .map(str::trim)
                .filter(|k| !k.is_empty())
                .find_map(|k| crate::identity::verify(k, token, now_s).ok())
                .ok_or_else(|| {
                    (
                        StatusCode::UNAUTHORIZED,
                        "the subject token was refused: invalid signature or expired".to_string(),
                    )
                })?;
            let (header_subject, header_tenant) = room_caller(headers);
            if let Some(header_subject) = header_subject {
                if header_subject != claims.subject {
                    return Err((
                        StatusCode::UNAUTHORIZED,
                        "X-HTN-Subject disagrees with the signed subject".to_string(),
                    ));
                }
            }
            (Some(claims.subject), claims.tenant.or(header_tenant))
        }
        None => room_caller(headers),
    };

    if let (Some(tenant), Some(row_tenant)) = (&tenant, row.tenant_id.as_deref()) {
        if tenant != row_tenant {
            return Err((
                StatusCode::FORBIDDEN,
                "this room belongs to another tenant".to_string(),
            ));
        }
    }

    // "No subject" is the owner only on a token-less private network, where the caller is the operator's own process.
    // Behind a token it can only mean the gateway forgot to say who is asking, which is a refusal, not an owner.
    let role = match (subject.as_deref(), state.internal_token.is_some()) {
        (None, true) => {
            return Err((
                StatusCode::UNAUTHORIZED,
                "the gateway did not say who is asking (X-HTN-Subject is missing)".to_string(),
            ))
        }
        (None, false) => crate::db::RoomRole::Owner,
        (Some(subject), _) if row.owner_id.as_deref() == Some(subject) => crate::db::RoomRole::Owner,
        (Some(subject), _) => state
            .rooms
            .role_for(row.room_id(), subject)
            .await
            .map_err(bad)?
            .unwrap_or(crate::db::RoomRole::Viewer),
    };

    if role < need {
        return Err((
            StatusCode::FORBIDDEN,
            format!("a {} may not do that to this room", role.label()),
        ));
    }
    Ok(role)
}

async fn load_room(state: &AppState, room_id: &str) -> ApiResult<RoomRow> {
    state
        .rooms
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
    let doc = board_for(&row)?;
    let parsed_steps: std::collections::HashMap<String, htn_core::parser::Step> =
        htn_core::parser::parse_procedure(&row.procedure_text)
            .map(|proc| {
                proc.steps
                    .into_iter()
                    .map(|s| (s.coord.raw_id.clone(), s))
                    .collect()
            })
            .unwrap_or_default();
    let mut view = doc.snapshot_json();
    if let Some(object) = view.as_object_mut() {
        if let Some(steps_arr) = object.get_mut("steps").and_then(|v| v.as_array_mut()) {
            for item in steps_arr.iter_mut() {
                if let Some(obj) = item.as_object_mut() {
                    let coord_id = obj
                        .get("coord")
                        .and_then(|v| v.as_str())
                        .unwrap_or_default()
                        .to_string();
                    let suspended_cb = doc
                        .steps
                        .values()
                        .find(|r| r.coord.raw_id == coord_id)
                        .and_then(|r| match &r.status {
                            StepStatus::Suspended { callback_id, .. } => Some(callback_id.clone()),
                            _ => None,
                        });
                    let suspended_is_human = suspended_cb
                        .as_deref()
                        .map(|cb| !cb.starts_with("tool:") && !cb.starts_with("cred:"))
                        .unwrap_or(false);
                    if let Some(step) = parsed_steps.get(&coord_id) {
                        let is_human = matches!(step.executor, htn_core::parser::Executor::Human)
                            || htn_core::urn::legacy(&step.url).starts_with("htn://human")
                            || suspended_is_human;
                        let kind = if is_human {
                            "human"
                        } else {
                            match step.executor {
                                htn_core::parser::Executor::Model => "model",
                                htn_core::parser::Executor::Python => "script",
                                htn_core::parser::Executor::Procedure
                                | htn_core::parser::Executor::Goal => "way",
                                htn_core::parser::Executor::Mcp
                                | htn_core::parser::Executor::Stdio
                                | htn_core::parser::Executor::Webmcp => "tool",
                                htn_core::parser::Executor::A2a => "agent",
                                _ => "http",
                            }
                        };
                        obj.insert("is_human".to_string(), json!(is_human));
                        obj.insert("kind".to_string(), json!(kind));
                        if let Some(desc) = &step.prompt {
                            obj.insert("description".to_string(), json!(desc));
                        }
                        if let Some(assignee) = &step.assignee {
                            obj.insert("assignee".to_string(), json!(assignee));
                        }
                    } else if suspended_is_human {
                        obj.insert("is_human".to_string(), json!(true));
                        obj.insert("kind".to_string(), json!("human"));
                    }
                    if let Some(cb) = suspended_cb {
                        obj.insert("callback_id".to_string(), json!(cb));
                    }
                }
            }
        }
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
                .filter_map(|(coord, record)| match &record.status {
                    StepStatus::Suspended { callback_id, .. } => Some(json!({
                        "coord": coord.raw_id,
                        "label": record.label,
                        "callback_id": callback_id,
                    })),
                    _ => None,
                })
                .collect::<Vec<_>>()),
        );
        // What the room is waiting on, in the vocabulary `room_runs.py` projects (S10 §2). The step
        // status is `Suspended` for every pause; the *kind* is what a buyer needs to see, and a tool
        // job is the one kind the row status cannot express (`way_runs_status_check` has no
        // `waiting_tool_job`), so it is derived from the open callback.
        let pause = doc.steps.iter().find_map(|(coord, record)| match &record.status {
            StepStatus::Suspended { callback_id, .. } => {
                let (kind, job_id) = if let Some(job) = callback_id.strip_prefix("tool:") {
                    ("tool_job", Some(job))
                } else if callback_id.starts_with("cred:") {
                    ("tool_credential", None)
                } else {
                    ("human", None)
                };
                Some(json!({
                    "kind": kind,
                    "coord": coord.raw_id,
                    "job_id": job_id,
                    "callback_id": callback_id,
                }))
            }
            _ => None,
        });
        if pause.as_ref().and_then(|p| p.get("kind")).and_then(Value::as_str) == Some("tool_job") {
            object.insert("room_status".to_string(), json!(crate::db::WAITING_TOOL_JOB));
        }
        object.insert("pause".to_string(), pause.unwrap_or(Value::Null));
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
    let doc = board_for(&row)?;
    Ok(Json(doc.snapshot_json()))
}

/// The child rooms a `[procedure]` step spawned (S07 §3.2).
///
/// A child is a room, so this is a list of rooms: its own status, its own budget, and the id a
/// person opens in the canvas. Ordered oldest first, which is the order the steps ran.
async fn room_children(
    State(state): State<Arc<AppState>>,
    Path(room_id): Path<String>,
    headers: axum::http::HeaderMap,
) -> ApiResult<Json<Value>> {
    let row = load_room(&state, &room_id).await?;
    authorize(&state, &row, &headers, crate::db::RoomRole::Viewer).await?;
    let children = state.rooms.children(row.room_id()).await.map_err(bad)?;
    Ok(Json(json!({
        "room_id": row.room_id(),
        "children": children
            .iter()
            .map(|child| json!({
                "room_id": child.room_id(),
                "run_id": child.run_id,
                "parent_coord": child.parent_coord,
                "status": child.status,
                "revision": child.current_revision,
                "locked_inr": child.escrow_locked_inr.unwrap_or(0.0),
                "spent_inr": child.escrow_spent_inr.unwrap_or(0.0),
                "last_error": child.last_error,
                "created_at_ms": child.created_at_ms,
            }))
            .collect::<Vec<_>>(),
    })))
}

async fn room_canvas(
    State(state): State<Arc<AppState>>,
    Path(room_id): Path<String>,
    headers: axum::http::HeaderMap,
) -> ApiResult<Html<String>> {
    let row = load_room(&state, &room_id).await?;
    authorize(&state, &row, &headers, crate::db::RoomRole::Viewer).await?;
    Ok(Html(render_canvas(&state, &row, true)?))
}

async fn room_events(
    State(state): State<Arc<AppState>>,
    Path(room_id): Path<String>,
    headers: axum::http::HeaderMap,
) -> ApiResult<Sse<impl tokio_stream::Stream<Item = Result<Event, Infallible>>>> {
    let row = load_room(&state, &room_id).await?;
    authorize(&state, &row, &headers, crate::db::RoomRole::Viewer).await?;
    let run_id = row.run_id.clone();
    let doc = board_for(&row)?;

    // Subscribe BEFORE reading the ring. The other order has a gap: an event recorded between the replay and the
    // subscription was in neither, so a client that reconnected at that instant silently lost it.
    let receiver = state.events.subscribe();

    // The resume point (docs/blinkit/slice02spec.md Â§3.2). `Last-Event-ID` is the browser's own header,
    // and the id we send is the revision (Â§3.1), so "after N" means "the events since revision N".
    let after: Option<u32> = headers
        .get("last-event-id")
        .and_then(|value| value.to_str().ok())
        .and_then(|text| text.trim().parse::<u32>().ok());
    let (replay, gap) = match after {
        // No cursor: a fresh subscriber wants the current document, not a history it has no frame for.
        None => (Vec::new(), true),
        Some(revision) => {
            let held = state
                .ring
                .lock()
                .map(|ring| ring.replay(&run_id, revision))
                .unwrap_or_default();
            // The window is complete for this cursor when it still holds the event AT the cursor (so
            // nothing between it and now was evicted), or when nothing at all has happened since.
            let mut complete = held.iter().any(|e| e.revision == revision);
            if !complete {
                // The cursor's own event may have been evicted while later ones remain: then the
                // replay starts EXACTLY one revision after the cursor and no event is missing.
                let oldest = held.iter().map(|e| e.revision).min();
                complete = oldest == Some(revision.saturating_add(1));
            }
            // "Nothing has happened since" is a fact about the document, not about the ring: an empty
            // replay for a cursor the ring has already evicted past is a gap, but an empty replay while
            // the document still sits at the cursor is simply no news. Without this check a client that
            // reconnects between two events is handed a snapshot at the revision it already has, which
            // is a duplicate for every reconnecting tab (S02 exit test 7).
            if !complete && doc.revision <= revision {
                complete = true;
            }
            if complete {
                (held, false)
            } else {
                (Vec::new(), true)
            }
        }
    };

    let terminal = matches!(row.status.as_str(), "DONE" | "VERIFIED" | "ROLLED_BACK" | "FAILED");
    let mut preface: Vec<Event> = Vec::new();
    if gap {
        preface.push(
            Event::default()
                .id(doc.revision.to_string())
                .event("snapshot")
                .data(doc.snapshot_json().to_string()),
        );
    } else {
        preface.extend(replay.iter().filter_map(|e| sse_frame(e).and_then(|frame| frame.ok())));
    }
    if terminal {
        preface.push(
            Event::default()
                .id(doc.revision.to_string())
                .event("done")
                .data(json!({ "status": row.status, "revision": doc.revision }).to_string()),
        );
    }

    // The live stream ends at the terminal event instead of hanging: a finished room's subscribers were kept
    // connected forever, and every one of them held a broadcast receiver for the life of the process.
    //
    // A relay task rather than a combinator chain, because the two rules (stop after the terminal frame, answer a
    // lag with a snapshot) are both "after yielding", which no `take_while` can express: its predicate runs before.
    let snapshot_rev = doc.revision;
    let snapshot_data = doc.snapshot_json().to_string();
    let (sender, live) = tokio::sync::mpsc::channel::<Result<Event, Infallible>>(32);
    let relay_run = run_id.clone();
    tokio::spawn(async move {
        if terminal {
            // A finished room has nothing live to say; the preface already carried its snapshot and `done`. Dropping
            // the sender here ends the receiver stream immediately.
            return;
        }
        let mut source = BroadcastStream::new(receiver);
        while let Some(item) = source.next().await {
            match item {
                Ok(event) if event.run_id == relay_run => {
                    let Some(frame) = sse_frame(&event) else { continue };
                    let ends = is_terminal_event(&event.kind);
                    if sender.send(frame).await.is_err() {
                        break; // the client went away
                    }
                    if ends {
                        break;
                    }
                }
                // This client fell behind and frames were dropped. One snapshot at the current revision is the
                // answer that is correct without them; dropping the signal silently left it on a stale document.
                Err(tokio_stream::wrappers::errors::BroadcastStreamRecvError::Lagged(_)) => {
                    let snapshot = Ok(Event::default()
                        .id(snapshot_rev.to_string())
                        .event("snapshot")
                        .data(snapshot_data.clone()));
                    if sender.send(snapshot).await.is_err() {
                        break;
                    }
                }
                _ => {}
            }
        }
    });
    let stream = tokio_stream::wrappers::ReceiverStream::new(live);
    Ok(Sse::new(tokio_stream::iter(preface.into_iter().map(Ok)).chain(stream)).keep_alive(KeepAlive::default()))
}

/// The kinds that end a room's stream. Both vocabularies: the runner's (`done`) and the room worker's
/// (`room_verified`/`room_failed`).
fn is_terminal_event(kind: &str) -> bool {
    matches!(kind, "done" | "run_completed" | "run_failed" | "room_verified" | "room_failed")
}

/// One run event as an SSE frame: the revision is the `id` (so a reconnect can resume from it) and the
/// kind is the `event` (so a client can tell `done` from a `revision_updated`).
fn sse_frame(event: &crate::RunEvent) -> Option<Result<Event, Infallible>> {
    let data = serde_json::to_string(event).ok()?;
    Some(Ok(Event::default()
        .id(crate::event_id(event))
        .event(event.kind.clone())
        .data(data)))
}

#[derive(Deserialize)]
struct RoomFieldEdit {
    key: String,
    #[serde(default)]
    value: Value,
    #[serde(default)]
    editor: Option<String>,
    #[serde(default)]
    base_revision: Option<u32>,
    /// `None` pins (an ordinary edit), `false` unpins without changing the value, `true` pins an unchanged value
    /// (docs/blinkit/slice02spec.md Â§3.6). `value` is optional so an unpin can say exactly that and nothing else.
    #[serde(default)]
    pinned: Option<bool>,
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

    let mut doc = board_for(&row)?;
    doc.apply_human_edit_pinned(
        &body.key,
        body.value,
        body.pinned,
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
    // Slice 22 §3 D.3: invalidate warm sandbox lease so the next step forces a clean delta checkout.
    state.hal.invalidate_sandbox_lease(&row.run_id, None).await;

    // A person's edit is not a worker's write: the fence is `lease_owner IS NULL`, so it lands
    // only while no worker owns the room - which is the same rule the check above applies, now
    // enforced by the statement rather than between two statements.
    let written = state
        .rooms
        .save_room_state_unleased(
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
    if !written {
        return Err((
            StatusCode::CONFLICT,
            "a worker claimed this room while the edit was being written; retry".to_string(),
        ));
    }
    state.wake_room(&row.run_id).await.map_err(bad)?;

    Ok(Json(json!({
        "revision": doc.revision,
        "status": crate::db::QUEUED,
        "document": doc.snapshot_json(),
    })))
}

/// A person answered a `htn://human` step. The answer is a row, then the room is woken; the worker
/// applies it before it asks the engine what to do next.
///
/// This is the route the product's gateway calls, and it is the one that has to survive a restart.
/// The token is validated **by the write** (`answer_callback` matches `callback_id` and requires
/// `answered_at IS NULL`), not against `AppState.issued`: after a restart that map is empty, and
/// the old code answered `409 no live runner` to the person it had just asked a question.
async fn room_callback(
    State(state): State<Arc<AppState>>,
    Path((room_id, coord)): Path<(String, String)>,
    headers: axum::http::HeaderMap,
    Json(body): Json<Callback>,
) -> ApiResult<Json<Value>> {
    let row = load_room(&state, &room_id).await?;
    let role = authorize(&state, &row, &headers, crate::db::RoomRole::Reviewer).await?;

    // A claim is coord-scoped (S06 §3.4/§3.8). `way_run_acl` grants a reviewer the *room*, so without this a
    // reviewer who claimed step A could answer step B — a different question, at a different price, whose answer
    // they never read. The buyer is not held to it: they own the run and may answer their own step.
    if role != crate::db::RoomRole::Owner {
        let subject = caller_subject(&state, &headers);
        match state.rooms.human_job_claim(&row.run_id, &coord).await.map_err(bad)? {
            Some((claimed_by, status)) if status == "claimed" && claimed_by.as_deref() != subject.as_deref() => {
                return Err((
                    StatusCode::FORBIDDEN,
                    "this step is claimed by another reviewer".to_string(),
                ));
            }
            _ => {}
        }
    }
    // The token comes from the document, not from memory: the document is persisted with the room,
    // so this works after a restart. A wrong token is 401 (an authentication failure); a token that
    // is right but already used is 409 (a replay). The two must not be the same answer.
    let doc = board_for(&row)?;
    // Slice 26 CAS check: reject stale concurrent writers (e.g. coding agent racing a human).
    if let Some(exp_rev) = body.expected_revision {
        if doc.revision != exp_rev {
            return Err((
                StatusCode::CONFLICT,
                format!(
                    "revision mismatch: expected {exp_rev}, current {}",
                    doc.revision
                ),
            ));
        }
    }
    // Slice 26 policy gate: a coding_agent actor may only answer steps whose assignee explicitly
    // permits it (`coding_agent` or `human_or_agent`); human-only steps fail closed with 403.
    if body
        .actor_type
        .as_deref()
        .map(|s| s.trim().eq_ignore_ascii_case("coding_agent"))
        .unwrap_or(false)
    {
        let allows = parse_procedure(&row.procedure_text)
            .ok()
            .and_then(|proc| {
                proc.steps
                    .into_iter()
                    .find(|s| s.coord.raw_id == coord)
                    .map(|s| s.allows_coding_agent())
            })
            .unwrap_or(false);
        if !allows {
            return Err((
                StatusCode::FORBIDDEN,
                "HUMAN_APPROVAL_REQUIRED: step assignee does not permit coding_agent".to_string(),
            ));
        }
    }
    let parsed = StepCoord::parse(&coord).map_err(bad)?;
    let expected = suspended_token(&doc, &parsed).ok_or_else(|| {
        (
            StatusCode::CONFLICT,
            "no callback is outstanding".to_string(),
        )
    })?;
    if !tokens_match(&expected, &body.callback_id) {
        return Err((
            StatusCode::UNAUTHORIZED,
            "the callback token does not match".to_string(),
        ));
    }

    let payload = serde_json::to_string(&body.payload).unwrap_or_else(|_| "null".to_string());
    let answered = state
        .rooms
        .answer_callback(
            &row.run_id,
            &coord,
            &body.callback_id,
            &payload,
            state.now() as i64,
        )
        .await
        .map_err(bad)?;
    if !answered {
        // The right token, but this step was already answered. One answer per step, ever.
        return Err((
            StatusCode::CONFLICT,
            "this step has already been answered".to_string(),
        ));
    }
    state.wake_room(&row.run_id).await.map_err(bad)?;

    Ok(Json(json!({
        "resumed": coord,
        "status": crate::db::QUEUED,
        "room_url": format!("/rooms/{room_id}"),
    })))
}

/// The body of `POST /api/rooms/{id}/tool-callback` (S10 §3.2).
#[derive(Deserialize)]
struct ToolCallback {
    coord: String,
    job_id: String,
    /// `done` | `failed`.
    status: String,
    #[serde(default)]
    output: Value,
    #[serde(default)]
    artifacts: Value,
    #[serde(default)]
    error: Option<String>,
}

/// The product's tool bridge reporting an async job (S10 §3.2).
///
/// The gateway is the caller, not a buyer, so the gate is the internal token rather than an ACL.
/// The answer is stored exactly as a person's answer is stored, and the worker applies it on its next
/// claim — which is what makes a callback that arrives while the room is parked durable, and a
/// callback that arrives twice harmless.
async fn room_tool_callback(
    State(state): State<Arc<AppState>>,
    Path(room_id): Path<String>,
    headers: axum::http::HeaderMap,
    Json(body): Json<ToolCallback>,
) -> ApiResult<Json<Value>> {
    require_internal(&state, &headers)?;
    let row = load_room(&state, &room_id).await?;
    let status = body.status.trim().to_ascii_lowercase();
    if status != "done" && status != "failed" {
        return Err((
            StatusCode::UNPROCESSABLE_ENTITY,
            "status must be `done` or `failed`".to_string(),
        ));
    }

    // The job must be the one this step is waiting on. A stale job (the step was re-parked on a
    // newer one) is a 409: its result is not an answer to the current question.
    let doc = board_for(&row)?;
    let coord = StepCoord::parse(&body.coord).map_err(bad)?;
    let expected = suspended_token(&doc, &coord).ok_or_else(|| {
        (
            StatusCode::CONFLICT,
            "no callback is outstanding".to_string(),
        )
    })?;
    let job_callback = format!("tool:{}", body.job_id);
    if !tokens_match(&expected, &job_callback) {
        return Err((
            StatusCode::CONFLICT,
            "that job is not the one this step is waiting on".to_string(),
        ));
    }

    let payload = if status == "failed" {
        json!({
            "status": "failed",
            "error": body.error.unwrap_or_else(|| "the tool job failed".to_string()),
        })
    } else {
        json!({
            "status": "done",
            "output": body.output,
            "artifacts": body.artifacts,
        })
    };
    let answered = state
        .rooms
        .answer_callback(
            &row.run_id,
            &body.coord,
            &expected,
            &payload.to_string(),
            state.now() as i64,
        )
        .await
        .map_err(bad)?;
    if !answered {
        // Already answered. A callback is at-least-once delivery, so a duplicate is a 200 that says
        // so — never a second completion and never a second settlement.
        return Ok(Json(json!({
            "room_id": row.room_id(),
            "coord": body.coord,
            "job_id": body.job_id,
            "duplicate": true,
        })));
    }
    state.wake_room(&row.run_id).await.map_err(bad)?;
    Ok(Json(json!({
        "room_id": row.room_id(),
        "coord": body.coord,
        "job_id": body.job_id,
        "status": status,
        "duplicate": false,
    })))
}

/// The internal gate for a route the product's gateway calls (S10 §3.2).
///
/// A kernel with no `HTN_INTERNAL_TOKEN` cannot tell the gateway from a stranger, and this endpoint
/// mutates a paid run, so it refuses — the same posture [`authorize`] documents. A test or a
/// single-process deployment opts in with `HTN_TRUST_SUBJECT_HEADER=1`.
fn require_internal(state: &AppState, headers: &axum::http::HeaderMap) -> ApiResult<()> {
    match state.internal_token.as_deref() {
        Some(expected) => {
            let presented = headers
                .get("x-htn-internal-token")
                .and_then(|value| value.to_str().ok())
                .unwrap_or("");
            if !crate::tokens_match_any(expected, presented) {
                return Err((
                    StatusCode::UNAUTHORIZED,
                    "this endpoint requires X-HTN-Internal-Token".to_string(),
                ));
            }
            Ok(())
        }
        None if state.trust_subject_header => Ok(()),
        None => Err((
            StatusCode::UNAUTHORIZED,
            "this kernel has no HTN_INTERNAL_TOKEN, so it cannot tell the tool bridge from a \
             stranger; set it, or set HTN_TRUST_SUBJECT_HEADER=1 to trust an internal caller"
                .to_string(),
        )),
    }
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
    // A device's result is not a person's answer: the step was delegated to the device, so the
    // device holds the handle rather than a callback token. It writes the same row, with
    // `answered_at` set, so the worker applies it through the one path it has.
    let stored = state
        .rooms
        .put_callback(&row.run_id, &coord, &output.to_string(), state.now() as i64)
        .await
        .map_err(bad)?;
    if !stored {
        return Err((
            StatusCode::CONFLICT,
            "this step has already been answered".to_string(),
        ));
    }
    state.wake_room(&row.run_id).await.map_err(bad)?;
    Ok(Json(
        json!({ "completed": coord, "status": crate::db::QUEUED }),
    ))
}

/// Store a blob. The body is the bytes; the reply's `uri` is what a field holds.
///
/// Two destinations, one per deployment shape. With `HTN_BLOB_GATEWAY` set, the bytes go to the
/// product, which owns object storage and records the room's authorization in `room_blobs`; the
/// kernel stores nothing. Without it, the bytes are sealed into `way_run_blobs` â€” the standalone
/// kernel with no Postgres and no object storage.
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

    let content_type = headers
        .get(axum::http::header::CONTENT_TYPE)
        .and_then(|value| value.to_str().ok())
        .unwrap_or("application/octet-stream")
        .to_string();

    if let Some(base) = state.blob_gateway.as_deref() {
        let url = format!(
            "{}/internal/blobs/{}",
            base.trim_end_matches('/'),
            urlencoding(row.room_id())
        );
        let mut request = state
            .hal
            .client()
            .post(&url)
            .header(axum::http::header::CONTENT_TYPE, content_type.clone())
            .body(body.to_vec());
        if let Some(token) = state.internal_token.as_deref() {
            request = request.header("x-htn-internal-token", crate::primary_token(token));
        }
        let response = request.send().await.map_err(|error| {
            (
                StatusCode::BAD_GATEWAY,
                format!("the blob gateway failed: {error}"),
            )
        })?;
        if !response.status().is_success() {
            return Err((
                StatusCode::BAD_GATEWAY,
                format!("the blob gateway answered {}", response.status()),
            ));
        }
        let stored: Value = response.json().await.map_err(|error| {
            (
                StatusCode::BAD_GATEWAY,
                format!("the blob gateway answered with something else: {error}"),
            )
        })?;
        return Ok((StatusCode::CREATED, Json(stored)));
    }

    let digest = crate::blobs::digest_of(&body);
    let sealed = crate::blobs::encrypt_for_mime(&state.blob_key, &body, &content_type)
        .map_err(|error| (StatusCode::INTERNAL_SERVER_ERROR, error))?;
    state
        .rooms
        .put_blob(
            &digest,
            row.room_id(),
            &sealed,
            &content_type,
            state.now() as i64,
        )
        .await
        .map_err(bad)?;

    Ok((
        StatusCode::CREATED,
        Json(json!({
            "uri": format!("bb:sha256/{digest}"),
            "sha256": digest,
            "digest": digest,
            "size": body.len(),
            "content_type": content_type,
        })),
    ))
}

/// Read a blob. With a gateway configured the bytes come from the product, which has already
/// checked `room_blobs`; without one they are unsealed from `room_blobs`.
///
/// The digest is an address, not a capability: the product's endpoint is what enforces that this
/// room may read these bytes, and the kernel does not second-guess it.
async fn room_get_blob(
    State(state): State<Arc<AppState>>,
    Path((room_id, digest)): Path<(String, String)>,
    headers: axum::http::HeaderMap,
) -> ApiResult<([(&'static str, String); 1], Vec<u8>)> {
    let row = load_room(&state, &room_id).await?;
    authorize(&state, &row, &headers, crate::db::RoomRole::Viewer).await?;

    if let Some(base) = state.blob_gateway.as_deref() {
        let url = format!(
            "{}/internal/blobs/{}/{}",
            base.trim_end_matches('/'),
            urlencoding(row.room_id()),
            urlencoding(&digest)
        );
        let mut request = state.hal.client().get(&url);
        if let Some(token) = state.internal_token.as_deref() {
            request = request.header("x-htn-internal-token", crate::primary_token(token));
        }
        let response = request.send().await.map_err(|error| {
            (
                StatusCode::BAD_GATEWAY,
                format!("the blob gateway failed: {error}"),
            )
        })?;
        if response.status() == StatusCode::NOT_FOUND {
            return Err(not_found("no such blob"));
        }
        if !response.status().is_success() {
            return Err((
                StatusCode::BAD_GATEWAY,
                format!("the blob gateway answered {}", response.status()),
            ));
        }
        let content_type = response
            .headers()
            .get(axum::http::header::CONTENT_TYPE)
            .and_then(|value| value.to_str().ok())
            .unwrap_or("application/octet-stream")
            .to_string();
        let bytes = response
            .bytes()
            .await
            .map_err(|error| {
                (
                    StatusCode::BAD_GATEWAY,
                    format!("the blob gateway cut the body short: {error}"),
                )
            })?
            .to_vec();
        // The digest is the name, so a gateway that returns different bytes is corrupt, not clever.
        if crate::blobs::digest_of(&bytes) != digest {
            return Err((
                StatusCode::BAD_GATEWAY,
                "the blob gateway returned bytes that do not match their digest".to_string(),
            ));
        }
        return Ok(([("content-type", content_type)], bytes));
    }

    let (sealed, content_type) = state
        .rooms
        .get_blob(&digest, row.room_id())
        .await
        .map_err(bad)?
        .ok_or_else(|| not_found("no such blob"))?;
    let bytes = crate::blobs::decrypt(&state.blob_key, &sealed)
        .map_err(|error| (StatusCode::INTERNAL_SERVER_ERROR, error))?;

    Ok(([("content-type", content_type)], bytes))
}

/// Percent-encode a path segment. Room ids and digests are `[A-Za-z0-9-]` in practice, but a room
/// id is whatever the product chose, and a `/` in it must not become a second path segment.
fn urlencoding(value: &str) -> String {
    let mut out = String::with_capacity(value.len());
    for byte in value.bytes() {
        match byte {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                out.push(byte as char)
            }
            other => out.push_str(&format!("%{other:02X}")),
        }
    }
    out
}

// ==================================================== Milestone 7: knowledge & problems

/// Who is asking, for a knowledge or problem call.
///
/// The tenant is *required*: a vector index with no tenant is a cross-tenant leak waiting for its
/// first query. `Authorization: Bearer htn_live_<tenant>_<nonce>` is accepted for MCP clients that
/// have no way to send a custom header; this server splits the token and does not verify it, which
/// is the same posture as `X-HTN-Subject` â€” the gateway authenticates, this server enforces what
/// it is told.
fn knowledge_caller(headers: &axum::http::HeaderMap) -> ApiResult<(Option<String>, String)> {
    let (subject, tenant) = room_caller(headers);
    if let Some(tenant) = tenant {
        return Ok((subject, tenant));
    }
    if let Some(token) = headers
        .get(axum::http::header::AUTHORIZATION)
        .and_then(|value| value.to_str().ok())
        .and_then(|value| value.strip_prefix("Bearer "))
        .and_then(|value| value.strip_prefix("htn_live_"))
    {
        if let Some((tenant, _)) = token.rsplit_once('_') {
            if !tenant.is_empty() {
                return Ok((subject, tenant.to_string()));
            }
        }
    }
    Err((
        StatusCode::UNAUTHORIZED,
        "a tenant is required: send `X-HTN-Tenant`, or `Authorization: Bearer htn_live_<tenant>_<nonce>`"
            .to_string(),
    ))
}

#[derive(Deserialize)]
struct IngestRequest {
    source_bb_uri: String,
    #[serde(default)]
    title: Option<String>,
    #[serde(default)]
    mime_type: Option<String>,
    #[serde(default)]
    sensitivity: Option<String>,
    #[serde(default)]
    source_id: Option<String>,
}

async fn knowledge_ingest(
    State(state): State<Arc<AppState>>,
    headers: axum::http::HeaderMap,
    Json(body): Json<IngestRequest>,
) -> ApiResult<Json<Value>> {
    let (_, tenant) = knowledge_caller(&headers)?;
    let sensitivity = body
        .sensitivity
        .as_deref()
        .map(crate::problem_bank::sensitivity_from)
        .unwrap_or(htn_core::parser::Sensitivity::Internal);

    // Refused before the blob is even read: indexing the plaintext would put the thing the
    // classification protects into a table a query can read.
    if sensitivity == htn_core::parser::Sensitivity::Private {
        return Err((
            StatusCode::FORBIDDEN,
            "PRIVACY_VIOLATION: a PRIVATE blob may not be indexed. Run `pii-tokenizer.wasm` or \
             `export-repro` first and ingest the downgraded output."
                .to_string(),
        ));
    }

    let Some((bytes, content_type)) = state
        .read_blob(&tenant, &body.source_bb_uri)
        .await
        .map_err(bad)?
    else {
        return Err(not_found("no such blob"));
    };

    let source_id = body
        .source_id
        .clone()
        .unwrap_or_else(|| format!("src-{}", uuid::Uuid::new_v4()));
    let title = body
        .title
        .clone()
        .unwrap_or_else(|| body.source_bb_uri.clone());
    let mime = body.mime_type.clone().unwrap_or(content_type);

    let ingested = crate::knowledge::ingest(
        &state.db,
        state.knowledge.as_ref(),
        &tenant,
        &source_id,
        &body.source_bb_uri,
        &title,
        &mime,
        sensitivity,
        &bytes,
        state.now() as i64,
    )
    .await
    .map_err(|error| (StatusCode::UNPROCESSABLE_ENTITY, error))?;

    Ok(Json(json!({
        "source": crate::problem_bank::source_summary(&ingested.source),
        "chunks": ingested.chunks,
    })))
}

async fn knowledge_sources(
    State(state): State<Arc<AppState>>,
    headers: axum::http::HeaderMap,
) -> ApiResult<Json<Value>> {
    let (_, tenant) = knowledge_caller(&headers)?;
    let sources = state
        .db
        .list_knowledge_sources(&tenant)
        .await
        .map_err(bad)?;
    Ok(Json(json!({
        "sources": sources.iter().map(crate::problem_bank::source_summary).collect::<Vec<_>>(),
    })))
}

#[derive(Deserialize)]
struct SearchRequest {
    query: String,
    #[serde(default)]
    top_k: Option<usize>,
    #[serde(default)]
    source_bb_uri: Option<String>,
    #[serde(default)]
    can_read_private: bool,
}

async fn knowledge_search(
    State(state): State<Arc<AppState>>,
    headers: axum::http::HeaderMap,
    Json(body): Json<SearchRequest>,
) -> ApiResult<Json<Value>> {
    let (_, tenant) = knowledge_caller(&headers)?;
    let matches = crate::knowledge::search(
        &state.db,
        state.knowledge.as_ref(),
        &tenant,
        &body.query,
        body.top_k.unwrap_or(5),
        body.source_bb_uri.as_deref(),
        body.can_read_private,
    )
    .await
    .map_err(|error| (StatusCode::INTERNAL_SERVER_ERROR, error))?;
    Ok(Json(json!({ "matches": matches_json(&matches) })))
}

fn matches_json(matches: &[crate::knowledge::KnowledgeMatch]) -> Vec<Value> {
    matches
        .iter()
        .map(|item| {
            json!({
                "chunk_id": item.chunk_id,
                "source_id": item.source_id,
                "source_bb_uri": item.source_bb_uri,
                "locator": item.locator,
                "score": item.score,
                "cosine": item.cosine,
                "lexical": item.lexical,
                "content_text": item.content_text,
            })
        })
        .collect()
}

/// The native MCP surface: JSON-RPC 2.0 over stateless Streamable HTTP.
///
/// `MCP-Protocol-Version` is checked when it is present and echoed in the result. It is not
/// *required*, because a client that omits it is still speaking the same JSON-RPC; rejecting it
/// would fail a working call for a header that changes nothing here.
async fn mcp_knowledge(
    State(state): State<Arc<AppState>>,
    headers: axum::http::HeaderMap,
    Json(body): Json<Value>,
) -> ApiResult<Json<Value>> {
    let (_, tenant) = knowledge_caller(&headers)?;
    if let Some(version) = headers.get("mcp-protocol-version") {
        let version = version.to_str().unwrap_or_default();
        if version != "2026-07-28" {
            return Ok(Json(json!({
                "jsonrpc": "2.0",
                "id": body.get("id").cloned().unwrap_or(Value::Null),
                "error": { "code": -32600, "message": format!("unsupported MCP-Protocol-Version `{version}`") },
            })));
        }
    }

    let id = body.get("id").cloned().unwrap_or(Value::Null);
    let method = body.get("method").and_then(Value::as_str).unwrap_or("");
    let params = body.get("params").cloned().unwrap_or(Value::Null);

    match method {
        "initialize" => Ok(Json(json!({
            "jsonrpc": "2.0",
            "id": id,
            "result": {
                "protocolVersion": "2026-07-28",
                "capabilities": { "tools": {} },
                "serverInfo": { "name": "kell-knowledge", "version": env!("CARGO_PKG_VERSION") },
            },
        }))),
        "tools/list" => Ok(Json(json!({
            "jsonrpc": "2.0",
            "id": id,
            "result": { "tools": [
                {
                    "name": "search_knowledge",
                    "description": "Hybrid cosine + lexical search over this tenant's embedded knowledge chunks.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "query": { "type": "string" },
                            "top_k": { "type": "integer", "minimum": 1, "default": 5 },
                            "source_bb_uri": { "type": ["string", "null"] },
                        },
                        "required": ["query"],
                    },
                },
                {
                    "name": "get_problem",
                    "description": "The `.goal` contract, its fixture and its scoreboard for one problem.",
                    "inputSchema": {
                        "type": "object",
                        "properties": { "problem_id": { "type": "string" } },
                        "required": ["problem_id"],
                    },
                },
            ]},
        }))),
        "tools/call" => {
            let name = params.get("name").and_then(Value::as_str).unwrap_or("");
            let arguments = params.get("arguments").cloned().unwrap_or(Value::Null);
            match name {
                "search_knowledge" => {
                    let query = arguments
                        .get("query")
                        .and_then(Value::as_str)
                        .unwrap_or_default();
                    if query.trim().is_empty() {
                        return Ok(Json(json!({
                            "jsonrpc": "2.0", "id": id,
                            "error": { "code": -32602, "message": "`query` is required" },
                        })));
                    }
                    let top_k =
                        arguments.get("top_k").and_then(Value::as_u64).unwrap_or(5) as usize;
                    let source = arguments
                        .get("source_bb_uri")
                        .and_then(Value::as_str)
                        .filter(|value| !value.is_empty());
                    let matches = crate::knowledge::search(
                        &state.db,
                        state.knowledge.as_ref(),
                        &tenant,
                        query,
                        top_k,
                        source,
                        false,
                    )
                    .await
                    .map_err(|error| (StatusCode::INTERNAL_SERVER_ERROR, error))?;
                    let payload = json!({ "matches": matches_json(&matches) });
                    Ok(Json(json!({
                        "jsonrpc": "2.0", "id": id,
                        "result": {
                            "content": [{ "type": "text", "text": payload.to_string() }],
                            "structuredContent": payload,
                        },
                    })))
                }
                "get_problem" => {
                    let problem_id = arguments
                        .get("problem_id")
                        .and_then(Value::as_str)
                        .unwrap_or_default();
                    match crate::problem_bank::problem_detail(&state, &tenant, problem_id).await {
                        Ok(Some((problem, goal))) => {
                            let payload = problem_json(&problem, Some(&goal));
                            Ok(Json(json!({
                                "jsonrpc": "2.0", "id": id,
                                "result": {
                                    "content": [{ "type": "text", "text": payload.to_string() }],
                                    "structuredContent": payload,
                                },
                            })))
                        }
                        Ok(None) => Ok(Json(json!({
                            "jsonrpc": "2.0", "id": id,
                            "error": { "code": -32004, "message": "no such problem" },
                        }))),
                        Err(error) => Err((StatusCode::INTERNAL_SERVER_ERROR, error)),
                    }
                }
                other => Ok(Json(json!({
                    "jsonrpc": "2.0", "id": id,
                    "error": { "code": -32601, "message": format!("no tool `{other}`") },
                }))),
            }
        }
        other => Ok(Json(json!({
            "jsonrpc": "2.0", "id": id,
            "error": { "code": -32601, "message": format!("no method `{other}`") },
        }))),
    }
}

fn problem_json(problem: &crate::db::ProblemRow, goal: Option<&crate::db::GoalRow>) -> Value {
    json!({
        "problem_id": problem.problem_id,
        "tenant_id": problem.tenant_id,
        "goal_id": problem.goal_id,
        "title": problem.title,
        "summary": problem.summary,
        "difficulty_tier": problem.difficulty_tier,
        "source_bb_uri": problem.source_bb_uri,
        "fixture_workspace_bb_uri": problem.fixture_workspace_bb_uri,
        "created_from_room_id": problem.created_from_room_id,
        "reference_proce_id": problem.reference_proce_id,
        "bounty_inr": problem.bounty_inr,
        "attempt_count": problem.attempt_count,
        "pass_count": problem.pass_count,
        "pass_rate": crate::problem_bank::pass_rate(problem),
        "goal_md": goal.map(|goal| goal.body_md.clone()),
        "created_at_ms": problem.created_at_ms,
    })
}

async fn problems_list(
    State(state): State<Arc<AppState>>,
    headers: axum::http::HeaderMap,
    axum::extract::Query(query): axum::extract::Query<std::collections::HashMap<String, String>>,
) -> ApiResult<Json<Value>> {
    let (_, tenant) = knowledge_caller(&headers)?;
    let tier = query.get("difficulty_tier").map(String::as_str);
    let source = query.get("source_bb_uri").map(String::as_str);
    let problems = state
        .db
        .list_problems(&tenant, tier, source)
        .await
        .map_err(bad)?;
    Ok(Json(json!({
        "problems": problems.iter().map(|problem| problem_json(problem, None)).collect::<Vec<_>>(),
    })))
}

async fn problem_show(
    State(state): State<Arc<AppState>>,
    headers: axum::http::HeaderMap,
    Path(problem_id): Path<String>,
) -> ApiResult<Json<Value>> {
    let (_, tenant) = knowledge_caller(&headers)?;
    match crate::problem_bank::problem_detail(&state, &tenant, &problem_id).await {
        Ok(Some((problem, goal))) => Ok(Json(problem_json(&problem, Some(&goal)))),
        Ok(None) => Err(not_found("no such problem")),
        Err(error) => Err((StatusCode::INTERNAL_SERVER_ERROR, error)),
    }
}

#[derive(Deserialize)]
struct MintFromKnowledge {
    #[serde(default)]
    source_id: Option<String>,
    goal_md: String,
    #[serde(default)]
    fixture_inputs: IndexMap<String, Value>,
    #[serde(default)]
    difficulty_tier: Option<String>,
    #[serde(default)]
    bounty_inr: Option<f64>,
    #[serde(default)]
    reference_proce_id: Option<String>,
    #[serde(default)]
    title: Option<String>,
    #[serde(default)]
    summary: Option<String>,
}

async fn problems_mint(
    State(state): State<Arc<AppState>>,
    headers: axum::http::HeaderMap,
    Json(body): Json<MintFromKnowledge>,
) -> ApiResult<(StatusCode, Json<Value>)> {
    let (subject, tenant) = knowledge_caller(&headers)?;
    let request = crate::problem_bank::MintRequest {
        source_id: body.source_id,
        goal_md: body.goal_md,
        fixture_inputs: body.fixture_inputs,
        difficulty_tier: body.difficulty_tier,
        bounty_inr: body.bounty_inr.unwrap_or(0.0),
        reference_proce_id: body.reference_proce_id,
        title: body.title,
        summary: body.summary,
    };
    match crate::problem_bank::mint_from_knowledge(&state, &tenant, subject.as_deref(), &request)
        .await
    {
        Ok(problem) => Ok((
            StatusCode::CREATED,
            Json(json!({
                "accepted": true,
                "problem": problem_json(&problem, None),
            })),
        )),
        Err(refused) => Err((StatusCode::UNPROCESSABLE_ENTITY, refused.to_string())),
    }
}

#[derive(Deserialize)]
struct AttemptRequest {
    /// `procedure` runs a challenger; `specialist` opens a form for a person.
    mode: String,
    #[serde(default)]
    procedure_md: Option<String>,
    #[serde(default)]
    inputs: IndexMap<String, Value>,
}

async fn problem_attempt(
    State(state): State<Arc<AppState>>,
    headers: axum::http::HeaderMap,
    Path(problem_id): Path<String>,
    Json(body): Json<AttemptRequest>,
) -> ApiResult<(StatusCode, Json<Value>)> {
    let (subject, tenant) = knowledge_caller(&headers)?;
    let Some((problem, goal_row)) =
        crate::problem_bank::problem_detail(&state, &tenant, &problem_id)
            .await
            .map_err(|error| (StatusCode::INTERNAL_SERVER_ERROR, error))?
    else {
        return Err(not_found("no such problem"));
    };

    let goal = parse_for_path(&goal_row.body_md, "problem.goal.md").map_err(invalid)?;

    let procedure_md = match body.mode.as_str() {
        "procedure" => body.procedure_md.clone().ok_or_else(|| {
            (
                StatusCode::BAD_REQUEST,
                "`procedure_md` is required for a procedure attempt".to_string(),
            )
        })?,
        "specialist" => crate::problem_bank::specialist_procedure(&problem, &goal),
        other => {
            return Err((
                StatusCode::BAD_REQUEST,
                format!("mode `{other}` is `procedure` or `specialist`"),
            ))
        }
    };
    let procedure = parse_for_path(&procedure_md, "attempt.procedure.md").map_err(invalid)?;

    let mut inputs = body.inputs.clone();
    // A regression case carries its ground truth in `pinned_json`; the attempt supplies `actual`.
    if let Some(pinned) = &problem.pinned_json {
        if let Ok(value) = serde_json::from_str::<Value>(pinned) {
            inputs.entry("pinned".to_string()).or_insert(value);
        }
    }

    let run_id = format!("run-{}", uuid::Uuid::new_v4());
    let now = state.now();
    let (_, doc) =
        Engine::init(&procedure, Some(&goal), inputs.clone(), &run_id, now).map_err(invalid)?;

    let row = RoomRow {
        run_id: run_id.clone(),
        procedure_text: procedure_md,
        goal_text: Some(goal_row.body_md.clone()),
        workspace_html: doc.to_html(),
        status: crate::db::QUEUED.to_string(),
        hybrid: false,
        procedure_id: problem.reference_proce_id.clone(),
        goal_uri: None,
        created_at_ms: now as i64,
        updated_at_ms: now as i64,
        room_id: Some(run_id.clone()),
        current_revision: doc.revision as i64,
        inputs_json: Some(serde_json::to_string(&inputs).unwrap_or_else(|_| "{}".to_string())),
        outputs_json: None,
        escrow_locked_inr: Some(htn_core::escrow::locked_inr(&doc)),
        escrow_spent_inr: Some(0.0),
        lease_owner: None,
        lease_epoch: 0,
        lease_expires_at_ms: None,
        next_wake_at_ms: Some(now as i64),
        attempt_count: 0,
        last_error: None,
        webhook_url: None,
        owner_id: subject.clone(),
        tenant_id: Some(tenant.clone()),
        parent_room_id: None,
        parent_coord: None,
        // The worker finds the problem from this, so a finished attempt settles its own scoreboard.
        goal_id: Some(problem.goal_id.clone()),
        purchase_id: None,
    };
    state.rooms.insert(&row).await.map_err(bad)?;
    if let Some(owner) = &subject {
        state
            .rooms
            .grant(&run_id, owner, crate::db::RoomRole::Owner)
            .await
            .map_err(bad)?;
    }
    state.wake.notify_waiters();

    Ok((
        StatusCode::ACCEPTED,
        Json(json!({
            "problem_id": problem.problem_id,
            "room_id": run_id,
            "run_id": run_id,
            "status": crate::db::QUEUED,
            "room_url": format!("/rooms/{run_id}"),
        })),
    ))
}

/// Cryptographically shred a run and all its descendant child runs (Slice 25).
/// Destroys the per-run wrapped DEK, overwrites sensitive DB columns, deletes side tables,
/// and drops any live in-memory runner handle.
async fn room_shred(
    State(state): State<Arc<AppState>>,
    Path(room_id): Path<String>,
    headers: axum::http::HeaderMap,
) -> ApiResult<Json<Value>> {
    let row = state
        .rooms
        .load(&room_id)
        .await
        .map_err(bad)?
        .ok_or_else(|| not_found(&room_id))?;
    authorize(&state, &row, &headers, crate::db::RoomRole::Owner).await?;
    let now_ms = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0);
    let report = state.rooms.shred_run(&row.run_id, now_ms).await.map_err(bad)?;
    if let Ok(mut live) = state.runners.lock() {
        for rid in &report.run_ids {
            live.remove(rid);
        }
    }
    Ok(Json(json!({
        "shredded": true,
        "run_ids": report.run_ids,
        "room_keys": report.room_keys,
        "shredded_at_ms": report.shredded_at_ms,
    })))
}

#[derive(Deserialize)]
struct RetentionBody {
    retention_policy: String,
}

async fn room_set_retention(
    State(state): State<Arc<AppState>>,
    Path(room_id): Path<String>,
    headers: axum::http::HeaderMap,
    Json(body): Json<RetentionBody>,
) -> ApiResult<Json<Value>> {
    let policy = body.retention_policy.trim();
    if !matches!(policy, "standard" | "zero_retention" | "ephemeral_24h") {
        return Err(invalid(
            "retention_policy must be one of: standard, zero_retention, ephemeral_24h",
        ));
    }
    let row = state
        .rooms
        .load(&room_id)
        .await
        .map_err(bad)?
        .ok_or_else(|| not_found(&room_id))?;
    authorize(&state, &row, &headers, crate::db::RoomRole::Owner).await?;
    state
        .rooms
        .set_retention_policy(&row.run_id, policy)
        .await
        .map_err(bad)?;
    Ok(Json(json!({
        "run_id": row.run_id,
        "retention_policy": policy,
    })))
}

#[derive(Deserialize)]
struct TraceQuery {
    #[serde(default = "default_true")]
    include_children: bool,
    #[serde(default)]
    idle_gap_ms: Option<i64>,
}

fn default_true() -> bool {
    true
}

/// Slice 27: `GET /api/rooms/{room_id}/trace?include_children=true`
/// Returns the flat `RunSpan` list plus O(N) recursive cost/token/fuel rollup,
/// critical path, and elastic idle gaps computed in Rust memory.
async fn room_trace(
    State(state): State<Arc<AppState>>,
    Path(room_id): Path<String>,
    axum::extract::Query(q): axum::extract::Query<TraceQuery>,
    headers: axum::http::HeaderMap,
) -> ApiResult<Json<htn_core::telemetry::TraceResponse>> {
    let row = state
        .rooms
        .load(&room_id)
        .await
        .map_err(bad)?
        .ok_or_else(|| not_found(&room_id))?;
    authorize(&state, &row, &headers, crate::db::RoomRole::Viewer).await?;

    let room_key = row.room_id().to_string();
    let room_spans = state.rooms.list_spans_by_room(&room_key).await.map_err(bad)?;
    let trace_id = room_spans
        .first()
        .map(|s| s.trace_id.clone())
        .or_else(|| state.traces.get(&row.run_id).map(|t| t.trace_id))
        .unwrap_or_else(|| htn_core::telemetry::deterministic_trace_id(&room_key));

    let spans = if q.include_children {
        let by_trace = state.rooms.list_spans_by_trace(&trace_id).await.map_err(bad)?;
        if by_trace.is_empty() {
            room_spans
        } else {
            by_trace
        }
    } else {
        room_spans
    };

    let threshold = q
        .idle_gap_ms
        .unwrap_or(htn_core::telemetry::DEFAULT_IDLE_GAP_THRESHOLD_MS);
    let rollup = htn_core::telemetry::summarize_trace(&spans, threshold);
    Ok(Json(htn_core::telemetry::TraceResponse {
        trace_id,
        room_id: room_key,
        spans,
        rollup,
    }))
}

#[derive(Debug, Default, serde::Deserialize)]
struct ReplayStepBody {
    #[serde(default)]
    field_overrides: std::collections::BTreeMap<String, serde_json::Value>,
}

/// Slice 31 #7: `POST /api/rooms/{room_id}/steps/{coord}/replay`
/// Step-Level Replay DevTools: optionally pins edited blackboard fields, invalidates `coord`
/// and its transitive downstream subgraph (`StepStatus::Stale`), and wakes the worker.
async fn replay_from_step(
    State(state): State<Arc<AppState>>,
    Path((room_id, coord)): Path<(String, String)>,
    headers: axum::http::HeaderMap,
    body: Option<Json<ReplayStepBody>>,
) -> ApiResult<Json<serde_json::Value>> {
    let row = state
        .rooms
        .load(&room_id)
        .await
        .map_err(bad)?
        .ok_or_else(|| not_found(&room_id))?;
    authorize(&state, &row, &headers, crate::db::RoomRole::Owner).await?;

    let mut doc = htn_core::BlackboardDoc::from_html(&row.workspace_html).map_err(bad)?;
    let now_u64 = state.now();
    let now = now_u64 as i64;
    if let Some(Json(payload)) = body {
        for (k, v) in payload.field_overrides {
            let oh = htn_core::BlackboardDoc::value_sha256(&v);
            if let Some(existing) = doc.fields.get_mut(&k) {
                existing.value = v;
                existing.pinned = true;
                existing.output_hash = Some(oh);
            } else {
                doc.fields.insert(
                    k.clone(),
                    htn_core::FieldEntry {
                        value: v,
                        label: k,
                        section: "overrides".to_string(),
                        sensitivity: htn_core::Sensitivity::Internal,
                        integrity: htn_core::Integrity::Trusted,
                        author: "human:replay".to_string(),
                        pinned: true,
                        media_type: Some("text/plain".to_string()),
                        origin: Some("kell:human".to_string()),
                        partial: false,
                        output_hash: Some(oh),
                    },
                );
            }
        }
    }

    let invalidated = doc.invalidate_from_step(&coord, now_u64);
    if invalidated.is_empty() {
        return Err((
            StatusCode::NOT_FOUND,
            format!("no step `{coord}` in room `{room_id}`"),
        ));
    }
    doc.status = "RUNNING".to_string();
    state.hal.invalidate_sandbox_lease(&row.run_id, None).await;

    let written = state
        .rooms
        .save_room_state_unleased(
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
    if !written {
        return Err((
            StatusCode::CONFLICT,
            "a worker claimed this room while replay was being queued; retry".to_string(),
        ));
    }
    state.wake_room(&row.run_id).await.map_err(bad)?;

    Ok(Json(json!({
        "revision": doc.revision,
        "status": crate::db::QUEUED,
        "replayed_from": coord,
        "invalidated_steps": invalidated,
        "document": doc.snapshot_json(),
    })))
}

/// Slice 27: `POST /api/otel/v1/traces`
/// Ingests OTLP/JSON spans forwarded by the backend `krt1.*` sandbox proxy, pinning
/// `trace_id` and root `parent_span_id` to the leased step and running ZDR redaction.
async fn ingest_otel_traces(
    State(state): State<Arc<AppState>>,
    headers: axum::http::HeaderMap,
    Json(body): Json<Value>,
) -> ApiResult<Json<Value>> {
    if let Some(expected) = state.internal_token.as_deref() {
        let provided = headers
            .get("authorization")
            .and_then(|v| v.to_str().ok())
            .and_then(|s| s.strip_prefix("Bearer "))
            .or_else(|| headers.get("x-internal-token").and_then(|v| v.to_str().ok()))
            .unwrap_or("");
        if !crate::tokens_match_any(expected, provided) {
            return Err((StatusCode::UNAUTHORIZED, "unauthorized otel ingest".to_string()));
        }
    }

    let hdr = |name: &str| -> Option<String> {
        headers
            .get(name)
            .and_then(|v| v.to_str().ok())
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
    };
    let room_id = hdr("x-kell-room-id")
        .ok_or_else(|| (StatusCode::BAD_REQUEST, "missing x-kell-room-id".to_string()))?;
    let trace_id = hdr("x-kell-trace-id")
        .unwrap_or_else(|| htn_core::telemetry::deterministic_trace_id(&room_id));
    let parent_span_id = hdr("x-kell-parent-span")
        .unwrap_or_else(|| htn_core::telemetry::deterministic_span_id(&room_id, "root", 1, "room"));
    let step_coord = hdr("x-kell-step-coord");
    let data_class = hdr("x-kell-data-class").unwrap_or_else(|| "standard".to_string());
    let harness = hdr("x-kell-harness");

    let spans = crate::telemetry::ingest_otlp_json(
        &body,
        &room_id,
        step_coord.as_deref(),
        &trace_id,
        &parent_span_id,
        &data_class,
        harness.as_deref(),
    );

    let mut stored = 0usize;
    for span in &spans {
        if state.rooms.put_span(span).await.is_ok() {
            stored += 1;
        }
        if let Some(exporter) = state.telemetry.as_ref() {
            exporter.record_run_span(span);
        }
    }

    Ok(Json(json!({
        "accepted": spans.len(),
        "stored": stored,
        "trace_id": trace_id,
    })))
}
