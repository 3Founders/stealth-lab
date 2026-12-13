//! The run actor: one task per run, and the only writer of its document.
//!
//! HTTP handlers do not touch a run's `Engine` or `BlackboardDoc`. They send a [`RunCommand`] and
//! wait for the reply, so an inline founder edit and a completing step cannot interleave. That is
//! the whole concurrency design: a document has one writer, and it is a loop.
//!
//! ## What the loop does
//!
//! 1. Drain commands (edits, callbacks, hybrid results).
//! 2. Ask the engine what is next.
//! 3. Do it — dispatch the step, poll an async one, or wait.
//! 4. Persist the document and broadcast the event.
//!
//! A step that goes async is marked `Running` and polled; a step that needs a person or a device is
//! suspended and the loop parks until a command arrives. Neither case re-sends the original call,
//! which is why a restart mid-flight costs nothing.

use std::sync::Arc;
use std::time::Duration;

use htn_core::blackboard::{BlackboardDoc, StepStatus};
use htn_core::parser::{parse_goal, parse_procedure};
use htn_core::{Engine, Executor, KernelAction, StepCoord, StepInvocation, TrustLevel};
use htn_runtime_native::AdapterOutcome;
use serde_json::{json, Value};
use tokio::sync::{mpsc, oneshot};
use tokio::task::JoinHandle;

use crate::db::RoomRow;
use crate::{AppState, RunEvent};

const POLL_INTERVAL: Duration = Duration::from_millis(120);

pub enum RunCommand {
    HumanCallback {
        coord: String,
        payload: Value,
        reply: oneshot::Sender<Result<(), String>>,
    },
    EditField {
        key: String,
        value: Value,
        editor: String,
        /// The revision the editor was looking at. `None` means "apply it anyway".
        base_revision: Option<u32>,
        /// `None` pins (an ordinary edit), `Some(false)` unpins without changing the value, `Some(true)` pins an
        /// unchanged value (docs/blinkit/slice02spec.md §3.6).
        pinned: Option<bool>,
        reply: oneshot::Sender<Result<u32, EditFailure>>,
    },
    /// A whole `workspace.html` came back from a person. Folded in by the actor, so the
    /// revision check and the write cannot be separated by a completing step.
    SyncWorkspace {
        html: String,
        reply: oneshot::Sender<Result<Vec<String>, EditFailure>>,
    },
    HybridResult {
        coord: String,
        output: Value,
        /// `false` when the device could not do the work. A device that fails must fail the step,
        /// not complete it with an error object the workflow would treat as a result.
        ok: bool,
        detail: String,
        reply: oneshot::Sender<Result<(), String>>,
    },
    /// A note on the document, not on a field: a dispute, an operator remark.
    Note {
        key: String,
        value: Value,
        reply: oneshot::Sender<Result<(), String>>,
    },
}

/// Why an edit did not land.
///
/// `Stale` is separated from `Rejected` because the two need different answers: a stale edit means
/// "look at the current document and try again" (HTTP 409), while a rejected one is the caller's
/// mistake (400/422).
#[derive(Clone, Debug, PartialEq)]
pub enum EditFailure {
    Stale { current: u32 },
    Rejected(String),
}

impl EditFailure {
    pub fn message(&self) -> String {
        match self {
            EditFailure::Stale { current } => format!(
                "the run is at revision {current}; reload the document and edit it again"
            ),
            EditFailure::Rejected(detail) => detail.clone(),
        }
    }
}

pub struct RunnerHandle {
    pub tx: mpsc::Sender<RunCommand>,
    pub join: JoinHandle<()>,
}

/// Spawn a run and register its handle.
pub fn start(state: &Arc<AppState>, row: RoomRow) {
    let run_id = row.run_id.clone();
    let handle = spawn(state, row);
    state
        .runners
        .lock()
        .unwrap_or_else(|p| p.into_inner())
        .insert(run_id, handle);
}

pub fn spawn(state: &Arc<AppState>, row: RoomRow) -> RunnerHandle {
    let state = Arc::clone(state);
    let (tx, mut rx) = mpsc::channel(32);
    let run_id = row.run_id.clone();
    let procedure_id = row.procedure_id.clone();
    let join = tokio::spawn(async move {
        if let Err(error) = drive(Arc::clone(&state), row, &mut rx).await {
            if let Some(procedure_id) = &procedure_id {
                state
                    .clearinghouse
                    .record_outcome(procedure_id, crate::clearinghouse::Outcome::Failed, 0.0);
            }
            state.broadcast(RunEvent {
                kind: "run_failed".to_string(),
                run_id,
                revision: 0,
                status: "FAILED".to_string(),
                detail: json!({ "error": error }),
            });
        }
    });
    RunnerHandle { tx, join }
}

async fn drive(
    state: Arc<AppState>,
    row: RoomRow,
    rx: &mut mpsc::Receiver<RunCommand>,
) -> Result<(), String> {
    let run_id = row.run_id.clone();
    let procedure = parse_procedure(&row.procedure_text).map_err(|e| e.to_string())?;
    let goal = match &row.goal_text {
        Some(text) if !text.trim().is_empty() => {
            Some(parse_goal(text).map_err(|e| e.to_string())?)
        }
        _ => None,
    };
    let mut doc = BlackboardDoc::from_html(&row.workspace_html).map_err(|e| e.to_string())?;
    let mut engine =
        Engine::restore(&procedure, goal.as_ref(), &doc, 0, "0").map_err(|e| e.to_string())?;
    engine.human_ttl_ms = state.human_ttl_ms;
    let hybrid = row.hybrid;
    let procedure_id = row.procedure_id.clone();
    // A person editing a value the procedure produced is the signal the canary breaker compares
    // against the incumbent, so it is tracked here rather than inferred from the document.
    let mut overridden = false;

    loop {
        // 1. commands first, so an edit is applied before the next step is chosen
        while let Ok(command) = rx.try_recv() {
            overridden |=
                apply_and_persist(command, &mut engine, &mut doc, &state).await?;
            state.broadcast(event(&run_id, &doc, "revision_updated", json!({})));
        }

        let now = state.now();
        let action = match engine.step(&mut doc, now) {
            Ok(action) => action,
            Err(error) => {
                doc.status = "FAILED".to_string();
                persist(&state, &run_id, &mut doc).await;
                return Err(error.to_string());
            }
        };

        match action {
            KernelAction::InvokeStep(invocation) => {
                let outcome = dispatch(&state, &invocation, &run_id, hybrid).await;
                match settle_outcome(&state, &mut engine, &mut doc, &run_id, &invocation, outcome, now)? {
                    Applied::Continue => {}
                    Applied::Parked { kind, callback_id } => {
                        persist(&state, &run_id, &mut doc).await;
                        state.broadcast(event(
                            &run_id,
                            &doc,
                            kind,
                            json!({ "coord": invocation.coord.raw_id, "callback_id": callback_id }),
                        ));
                        match rx.recv().await {
                            Some(command) => {
                        overridden |= apply_and_persist(command, &mut engine, &mut doc, &state)
                            .await?
                    }
                            None => return Ok(()),
                        }
                    }
                }
                persist(&state, &run_id, &mut doc).await;
                state.broadcast(event(
                    &run_id,
                    &doc,
                    "step_status_changed",
                    json!({ "coord": invocation.coord.raw_id }),
                ));
            }

            KernelAction::SpawnSubWorkflow {
                coord,
                url,
                depth: _,
                inputs,
                budget_frame: _,
            } => {
                let (trust, max_cost_inr, executor) = engine
                    .step_def(&coord)
                    .map(|step| (step.trust, step.max_cost_inr, step.executor))
                    .unwrap_or((TrustLevel::SessionSandbox, 0.0, Executor::Http));
                let invocation = StepInvocation {
                    coord: coord.clone(),
                    url,
                    executor,
                    trust,
                    inputs,
                    max_cost_inr,
                };
                let outcome = state.hal.dispatch(&invocation, &run_id, 0).await;
                match settle_outcome(&state, &mut engine, &mut doc, &run_id, &invocation, outcome, now)? {
                    Applied::Continue => {}
                    Applied::Parked { .. } => {
                        return Err("a child workflow needs a person; run it on the server".to_string())
                    }
                }
                persist(&state, &run_id, &mut doc).await;
                state.broadcast(event(
                    &run_id,
                    &doc,
                    "step_status_changed",
                    json!({ "coord": coord.raw_id }),
                ));
            }

            KernelAction::InvokeParallelBatch { steps } => {
                // Execute ready parallel branches concurrently in bounded batches of 8.
                const PARALLEL_BATCH_CONCURRENCY: usize = 8;
                let mut outcomes = Vec::with_capacity(steps.len());
                for chunk in steps.chunks(PARALLEL_BATCH_CONCURRENCY) {
                    let run_one = |inv: Option<StepInvocation>| async {
                        match inv {
                            Some(invocation) => {
                                let coord = invocation.coord.clone();
                                let res = dispatch(&state, &invocation, &run_id, hybrid).await;
                                Some((coord, res))
                            }
                            None => None,
                        }
                    };
                    let (r0, r1, r2, r3, r4, r5, r6, r7) = tokio::join!(
                        run_one(chunk.first().cloned()),
                        run_one(chunk.get(1).cloned()),
                        run_one(chunk.get(2).cloned()),
                        run_one(chunk.get(3).cloned()),
                        run_one(chunk.get(4).cloned()),
                        run_one(chunk.get(5).cloned()),
                        run_one(chunk.get(6).cloned()),
                        run_one(chunk.get(7).cloned()),
                    );
                    for slot in [r0, r1, r2, r3, r4, r5, r6, r7].into_iter().flatten() {
                        outcomes.push(slot);
                    }
                }
                let mut results = Vec::new();
                let mut async_coord: Option<StepCoord> = None;
                let mut failures: Vec<(StepCoord, String)> = Vec::new();
                for (coord, outcome) in outcomes {
                    match outcome {
                        Ok(AdapterOutcome::Completed { output, meter }) => {
                            results.push((coord, output, meter.cost_inr));
                        }
                        Ok(_) => {
                            async_coord = Some(coord);
                        }
                        Err(error) => {
                            failures.push((coord, error.to_string()));
                        }
                    }
                }
                if !results.is_empty() {
                    engine
                        .complete_parallel_batch(&mut doc, results, now)
                        .map_err(|e| e.to_string())?;
                }
                for (coord, message) in failures {
                    engine
                        .fail_step(&mut doc, &coord, "ADAPTER_ERROR", &message, now)
                        .map_err(|e| e.to_string())?;
                }
                if let Some(coord) = async_coord {
                    return Err(format!(
                        "a parallel step ({}) went async or suspended; run it on its own",
                        coord.raw_id
                    ));
                }
                persist(&state, &run_id, &mut doc).await;
                state.broadcast(event(&run_id, &doc, "revision_updated", json!({})));
            }

            KernelAction::PollAsyncStep {
                coord,
                task_handle,
                poll_url,
            } => {
                let max_cost_inr = engine
                    .step_def(&coord)
                    .map(|step| step.max_cost_inr)
                    .unwrap_or(0.0);
                let outcome = state
                    .hal
                    .poll(task_handle.as_deref(), poll_url.as_deref(), max_cost_inr)
                    .await;
                match outcome {
                    Ok(AdapterOutcome::Completed { output, meter }) => {
                        engine
                            .complete_step(&mut doc, &coord, output, meter.cost_inr, now)
                            .map_err(|e| e.to_string())?;
                        persist(&state, &run_id, &mut doc).await;
                        state.broadcast(event(
                            &run_id,
                            &doc,
                            "step_status_changed",
                            json!({ "coord": coord.raw_id }),
                        ));
                    }
                    Ok(_) => tokio::time::sleep(POLL_INTERVAL).await,
                    Err(error) => {
                        engine
                            .fail_step(&mut doc, &coord, "POLL_ERROR", &error.to_string(), now)
                            .map_err(|e| e.to_string())?;
                        persist(&state, &run_id, &mut doc).await;
                    }
                }
            }

            KernelAction::SuspendForHuman {
                coord,
                callback_id,
                ..
            } => {
                state.remember_callback(&run_id, &coord.raw_id, &callback_id);
                persist(&state, &run_id, &mut doc).await;
                state.broadcast(event(
                    &run_id,
                    &doc,
                    "human_input_required",
                    json!({ "coord": coord.raw_id, "callback_id": callback_id }),
                ));

                // The step is open until its deadline. A person who does not answer is not a
                // failure of the run — it is the fallback's cue.
                let deadline = doc.steps.get(&coord).and_then(|record| match &record.status {
                    StepStatus::Suspended { expires_at_ms, .. } => *expires_at_ms,
                    _ => None,
                });
                let waited = match deadline {
                    Some(at) => {
                        let remaining =
                            Duration::from_millis(at.saturating_sub(state.now()).max(1));
                        match tokio::time::timeout(remaining, rx.recv()).await {
                            Ok(command) => Ok(command),
                            Err(_) => Err(()),
                        }
                    }
                    None => Ok(rx.recv().await),
                };

                match waited {
                    Ok(Some(command)) => {
                        overridden |= apply_and_persist(command, &mut engine, &mut doc, &state)
                            .await?
                    }
                    Ok(None) => return Ok(()),
                    Err(()) => {
                        let ended = engine
                            .fail_step(
                                &mut doc,
                                &coord,
                                "HUMAN_TIMEOUT",
                                "the person did not answer before the deadline",
                                state.now(),
                            )
                            .map_err(|e| e.to_string())?;
                        state.forget_callback(&run_id, &coord.raw_id);
                        if ended.is_some() {
                            persist(&state, &run_id, &mut doc).await;
                            state.broadcast(event(
                                &run_id,
                                &doc,
                                "run_failed",
                                json!({ "error": "the human step timed out and had no fallback" }),
                            ));
                            return Ok(());
                        }
                    }
                }
                persist(&state, &run_id, &mut doc).await;
            }

            KernelAction::FlushCommitsAndFinish { commits } => {
                // Deliver the queued side effects before the run is called verified, for the same
                // reason the room worker does: a `commit: true` step whose effect fails must not be
                // paid for.
                if let Some((coord, error)) =
                    crate::room_worker::flush_commits(&state, &commits).await
                {
                    let _ = engine.fail_step(
                        &mut doc,
                        &coord,
                        "COMMIT_FAILED",
                        &error,
                        state.now(),
                    );
                    persist(&state, &run_id, &mut doc).await;
                    state.broadcast(event(
                        &run_id,
                        &doc,
                        "run_failed",
                        json!({ "error": format!("commit failed: {error}") }),
                    ));
                    continue;
                }
                let (net_margin_inr, dispute_window_hours) =
                    match engine.release_after_commit(&mut doc, state.now()) {
                        Ok(values) => values,
                        Err(error) => {
                            persist(&state, &run_id, &mut doc).await;
                            state.broadcast(event(
                                &run_id,
                                &doc,
                                "run_failed",
                                json!({ "error": error.to_string() }),
                            ));
                            continue;
                        }
                    };
                persist(&state, &run_id, &mut doc).await;
                state.hal.teardown_run_sandboxes(&run_id).await;
                if let Some(procedure_id) = &procedure_id {
                    let outcome = if overridden {
                        crate::clearinghouse::Outcome::HumanOverride
                    } else {
                        crate::clearinghouse::Outcome::Verified
                    };
                    state.clearinghouse.record_outcome(
                        procedure_id,
                        outcome,
                        htn_core::escrow::settled_inr(&doc),
                    );
                }
                state.broadcast(event(
                    &run_id,
                    &doc,
                    "run_completed",
                    json!({
                        "commits": commits.len(),
                        "net_margin_inr": net_margin_inr,
                        "dispute_window_hours": dispute_window_hours,
                    }),
                ));
                // Stay alive: an edit can re-open the run, and a runner that exited would leave
                // the canvas unable to do anything about a finished document.
                match rx.recv().await {
                    Some(command) => {
                        overridden |= apply_and_persist(command, &mut engine, &mut doc, &state)
                            .await?
                    }
                    None => return Ok(()),
                }
                persist(&state, &run_id, &mut doc).await;
            }

            KernelAction::RollbackAndFail { message, .. } => {
                persist(&state, &run_id, &mut doc).await;
                state.hal.teardown_run_sandboxes(&run_id).await;
                if let Some(procedure_id) = &procedure_id {
                    state.clearinghouse.record_outcome(
                        procedure_id,
                        crate::clearinghouse::Outcome::RolledBack,
                        htn_core::escrow::settled_inr(&doc),
                    );
                }
                state.broadcast(event(
                    &run_id,
                    &doc,
                    "run_failed",
                    json!({ "error": message }),
                ));
                return Ok(());
            }

            KernelAction::Idle => {
                persist(&state, &run_id, &mut doc).await;
                match rx.recv().await {
                    Some(command) => {
                        overridden |= apply_and_persist(command, &mut engine, &mut doc, &state)
                            .await?
                    }
                    None => return Ok(()),
                }
            }
        }
    }
}

enum Applied {
    Continue,
    Parked {
        kind: &'static str,
        callback_id: String,
    },
}

async fn dispatch(
    state: &AppState,
    invocation: &StepInvocation,
    run_id: &str,
    hybrid: bool,
) -> Result<AdapterOutcome, htn_runtime_native::HalError> {
    let url = htn_core::urn::legacy(&invocation.url);
    let delegated = hybrid
        && (url.starts_with("mcp+stdio://") || url.starts_with("webmcp://"));
    let mut outcome = if delegated {
        state.hal.delegate_hybrid(invocation, run_id)
    } else {
        state.hal.dispatch(invocation, run_id, 0).await
    };
    if let Ok(AdapterOutcome::Completed { ref mut output, .. }) = outcome {
        seal_step_artifacts(state, run_id, output).await;
    }
    outcome
}

fn artifact_slug(name: &str) -> String {
    let mut out = String::with_capacity(name.len());
    let mut prev_us = false;
    for ch in name.chars() {
        if ch.is_ascii_alphanumeric() {
            out.push(ch.to_ascii_lowercase());
            prev_us = false;
        } else if !prev_us && !out.is_empty() {
            out.push('_');
            prev_us = true;
        }
    }
    out.trim_end_matches('_').to_string()
}

/// Seal any binary `/out/` artifacts returned by a sandboxed step into `room_blobs`, replacing
/// raw base64 bytes with lightweight blob descriptors + download URLs and binding each file
/// under its slugified name (e.g. `Exam_Guide.pdf` -> `exam_guide_pdf`) for multi-output steps.
pub(crate) async fn seal_step_artifacts(state: &AppState, run_id: &str, output: &mut serde_json::Value) {
    use base64::Engine as _;

    let Some(obj) = output.as_object_mut() else {
        return;
    };
    let Some(raw_list) = obj.get("artifacts").and_then(serde_json::Value::as_array).cloned() else {
        return;
    };
    if raw_list.is_empty() {
        return;
    }
    let room_id = match state.rooms.load(run_id).await {
        Ok(Some(row)) => row.room_id().to_string(),
        _ => run_id.to_string(),
    };
    let now_ms = state.now() as i64;
    let mut descriptors = Vec::with_capacity(raw_list.len());
    let mut slug_bindings: Vec<(String, serde_json::Value)> = Vec::new();
    for item in raw_list {
        let Some(map) = item.as_object() else {
            continue;
        };
        let filename = map
            .get("filename")
            .or_else(|| map.get("name"))
            .and_then(serde_json::Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        let b64 = map
            .get("b64")
            .or_else(|| map.get("content_base64"))
            .and_then(serde_json::Value::as_str)
            .unwrap_or("")
            .trim();
        if filename.is_empty() || b64.is_empty() {
            continue;
        }
        let Ok(bytes) = base64::engine::general_purpose::STANDARD.decode(b64) else {
            continue;
        };
        let content_type = map
            .get("content_type")
            .or_else(|| map.get("media_type"))
            .and_then(serde_json::Value::as_str)
            .unwrap_or("application/octet-stream")
            .to_string();
        let digest = crate::blobs::digest_of(&bytes);
        let uri = crate::blobs::uri_for(&bytes);
        let Ok(sealed) = crate::blobs::encrypt_for_mime(&state.blob_key, &bytes, &content_type) else {
            continue;
        };
        if state
            .rooms
            .put_blob(&digest, &room_id, &sealed, &content_type, now_ms)
            .await
            .is_err()
        {
            continue;
        }
        let blob_url = format!("/api/rooms/{room_id}/blobs/{digest}");
        descriptors.push(json!({
            "name": filename,
            "filename": filename,
            "media_type": content_type,
            "content_type": content_type,
            "size_bytes": bytes.len(),
            "sha256": digest,
            "blob": uri,
            "url": blob_url,
        }));
        let slug = artifact_slug(&filename);
        if !slug.is_empty() {
            slug_bindings.push((slug, serde_json::Value::String(uri)));
        }
    }
    if !descriptors.is_empty() {
        obj.insert("artifacts".to_string(), serde_json::Value::Array(descriptors));
        for (slug, uri_val) in slug_bindings {
            obj.entry(slug).or_insert(uri_val);
        }
    }
}

/// Record any sealed `/out/*` artifacts from `output["artifacts"]` into `doc.workspace_tree`
/// so downstream steps, Level-0/1 Progressive Disclosure, and the UI workspace inspector can
/// see every `.pdf`, `.html`, `.json`, and `.md` file produced by sandboxed steps.
pub(crate) fn commit_sealed_artifacts_to_workspace(
    doc: &mut htn_core::blackboard::BlackboardDoc,
    coord: &htn_core::StepCoord,
    output: &serde_json::Value,
    now_ms: u64,
) {
    let Some(list) = output.get("artifacts").and_then(serde_json::Value::as_array) else {
        return;
    };
    for item in list {
        let Some(obj) = item.as_object() else {
            continue;
        };
        let filename = obj
            .get("filename")
            .or_else(|| obj.get("name"))
            .and_then(serde_json::Value::as_str)
            .unwrap_or("")
            .trim();
        let uri = obj
            .get("blob")
            .and_then(serde_json::Value::as_str)
            .unwrap_or("")
            .trim();
        if filename.is_empty() || uri.is_empty() {
            continue;
        }
        let mime = obj
            .get("content_type")
            .or_else(|| obj.get("media_type"))
            .and_then(serde_json::Value::as_str)
            .unwrap_or("application/octet-stream")
            .to_string();
        let size_bytes = obj
            .get("size_bytes")
            .and_then(serde_json::Value::as_u64)
            .unwrap_or(0);
        let path = if filename.starts_with('/') {
            filename.to_string()
        } else {
            format!("/out/{filename}")
        };
        doc.workspace_tree.insert(
            path,
            htn_core::blackboard::WorkspaceBlobRef {
                uri: uri.to_string(),
                size_bytes,
                mime,
                sensitivity: htn_core::parser::Sensitivity::Internal,
                author_step: format!("step:{}", coord.raw_id),
                updated_at_ms: now_ms,
            },
        );
    }
}

fn settle_outcome(
    state: &AppState,
    engine: &mut Engine,
    doc: &mut BlackboardDoc,
    run_id: &str,
    invocation: &StepInvocation,
    outcome: Result<AdapterOutcome, htn_runtime_native::HalError>,
    now: u64,
) -> Result<Applied, String> {
    match outcome {
        Ok(AdapterOutcome::Completed { output, meter }) => {
            engine
                .complete_step(doc, &invocation.coord, output, meter.cost_inr, now)
                .map_err(|e| e.to_string())?;
            Ok(Applied::Continue)
        }
        Ok(AdapterOutcome::AsyncPending {
            task_handle,
            poll_url,
            ..
        }) => {
            engine
                .mark_running(doc, &invocation.coord, task_handle, poll_url, now)
                .map_err(|e| e.to_string())?;
            Ok(Applied::Continue)
        }
        Ok(AdapterOutcome::Suspended {
            callback_id,
            expires_at_ms,
        }) => {
            engine
                .suspend_step(doc, &invocation.coord, callback_id.clone(), expires_at_ms, now)
                .map_err(|e| e.to_string())?;
            state.remember_callback(run_id, &invocation.coord.raw_id, &callback_id);
            // The executor says what was delegated, not the URL's prefix: a document may write
            // `[x][webmcp][search]` with no scheme at all.
            let kind = match invocation.executor {
                htn_core::Executor::Webmcp | htn_core::Executor::Stdio => "hybrid_device_task",
                _ => "human_input_required",
            };
            Ok(Applied::Parked { kind, callback_id })
        }
        Ok(AdapterOutcome::ToolJobPending { job_id, .. }) => {
            // An inline run has no durable callback row to resume from, so parking it would hang.
            // The room queue is the path that can hold a job across a restart; say so and fail the
            // step rather than pretend the run is still going.
            engine
                .fail_step(
                    doc,
                    &invocation.coord,
                    "TOOL_JOB_NEEDS_QUEUE",
                    &format!(
                        "tool job {job_id} is asynchronous; run this document as a room \
                         (POST /api/rooms) so the kernel can resume it"
                    ),
                    now,
                )
                .map_err(|e| e.to_string())?;
            Ok(Applied::Continue)
        }
        Err(error) => {
            engine
                .fail_step(
                    doc,
                    &invocation.coord,
                    "ADAPTER_ERROR",
                    &error.to_string(),
                    now,
                )
                .map_err(|e| e.to_string())?;
            Ok(Applied::Continue)
        }
    }
}

/// Apply one command. Returns whether it was a human edit, and the reply to send **after** the
/// document has been persisted.
///
/// The reply is deferred on purpose: a client that patches a field and immediately reads the
/// document must not be able to observe the state before the edit. Sending the reply inside `apply`
/// made exactly that race possible.
type DeferredReply = Option<Box<dyn FnOnce() + Send>>;

fn apply(
    command: RunCommand,
    engine: &mut Engine,
    doc: &mut BlackboardDoc,
    state: &AppState,
) -> Result<(bool, DeferredReply), String> {
    match command {
        RunCommand::HumanCallback {
            coord,
            payload,
            reply,
        } => {
            let result = (|| -> Result<(), String> {
                let coord = StepCoord::parse(&coord).map_err(|e| e.to_string())?;
                let engine_callback = match doc.steps.get(&coord).map(|record| &record.status) {
                    Some(StepStatus::Suspended { callback_id, .. }) => callback_id.clone(),
                    Some(other) => {
                        return Err(format!("step is {}, not suspended", other.tag()))
                    }
                    None => return Err("no such step".to_string()),
                };
                engine
                    .resume_human(doc, &coord, &engine_callback, payload, state.now())
                    .map_err(|e| e.to_string())?;
                state.forget_callback(&doc.run_id, &coord.raw_id);
                Ok(())
            })();
            Ok((
                false,
                Some(Box::new(move || {
                    let _ = reply.send(result);
                })),
            ))
        }
        RunCommand::EditField {
            key,
            value,
            editor,
            base_revision,
            pinned,
            reply,
        } => {
            let result = doc
                .apply_human_edit_pinned(&key, value, pinned, &editor, base_revision, state.now())
                .map(|_| doc.revision)
                .map_err(edit_failure);
            let accepted = result.is_ok();
            // An edit to a finished run re-opens it: the stale steps have to run again.
            if accepted && doc.status == "VERIFIED" {
                doc.status = "RUNNING".to_string();
            }
            Ok((
                accepted,
                Some(Box::new(move || {
                    let _ = reply.send(result);
                })),
            ))
        }
        RunCommand::SyncWorkspace { html, reply } => {
            let result = doc
                .sync_from_workspace_html(&html)
                .map_err(edit_failure);
            let accepted = result
                .as_ref()
                .map(|changed| !changed.is_empty())
                .unwrap_or(false);
            if accepted && doc.status == "VERIFIED" {
                doc.status = "RUNNING".to_string();
            }
            Ok((
                accepted,
                Some(Box::new(move || {
                    let _ = reply.send(result);
                })),
            ))
        }
        RunCommand::HybridResult {
            coord,
            output,
            ok,
            detail,
            reply,
        } => {
            let result = (|| -> Result<(), String> {
                let coord = StepCoord::parse(&coord).map_err(|e| e.to_string())?;
                // Retire the task whichever way it ended, or the next poll claims it again.
                state.hal.take_hybrid_result(&doc.run_id, &coord.raw_id);
                if ok {
                    engine
                        .complete_step(doc, &coord, output, 0.0, state.now())
                        .map_err(|e| e.to_string())?;
                } else {
                    engine
                        .fail_step(doc, &coord, "DEVICE_ERROR", &detail, state.now())
                        .map_err(|e| e.to_string())?;
                }
                state.forget_callback(&doc.run_id, &coord.raw_id);
                Ok(())
            })();
            Ok((
                false,
                Some(Box::new(move || {
                    let _ = reply.send(result);
                })),
            ))
        }
        RunCommand::Note { key, value, reply } => {
            let text = match value {
                Value::String(text) => text,
                other => other.to_string(),
            };
            doc.notes_html.insert(key, text);
            doc.revision += 1;
            Ok((
                false,
                Some(Box::new(move || {
                    let _ = reply.send(Ok(()));
                })),
            ))
        }
    }
}

/// Auto-spill any `BlackboardDoc.fields` value exceeding `FIELD_CLAIM_CHECK_THRESHOLD_BYTES` (16 KiB)
/// into the encrypted CAS blob store (`bb:sha256/<hex>`), replacing it inline with a `$bb_claim`
/// pointer so `room_state` stays compact (Slice 22 §3 B.1).
pub async fn spill_large_fields(state: &AppState, run_id: &str, doc: &mut BlackboardDoc) -> usize {
    let room_id = match state.rooms.load(run_id).await {
        Ok(Some(row)) => row.room_id().to_string(),
        _ => run_id.to_string(),
    };
    let now_ms = state.now() as i64;
    let mut spilled = 0usize;
    for (_key, entry) in doc.fields.iter_mut() {
        if htn_core::claim_check_uri(&entry.value).is_some() {
            continue;
        }
        let (raw_bytes, mime, preview) = match &entry.value {
            Value::String(s) if s.len() > htn_core::FIELD_CLAIM_CHECK_THRESHOLD_BYTES => {
                (s.as_bytes().to_vec(), "text/plain", s.clone())
            }
            other => {
                let Ok(encoded) = serde_json::to_vec(other) else {
                    continue;
                };
                if encoded.len() <= htn_core::FIELD_CLAIM_CHECK_THRESHOLD_BYTES {
                    continue;
                }
                let prev = String::from_utf8_lossy(&encoded[..encoded.len().min(512)]).to_string();
                (encoded, "application/json", prev)
            }
        };
        let digest = crate::blobs::digest_of(&raw_bytes);
        let uri = crate::blobs::uri_for(&raw_bytes);
        let Ok(sealed) = crate::blobs::encrypt_for_mime(&state.blob_key, &raw_bytes, mime) else {
            continue;
        };
        if state
            .rooms
            .put_blob(&digest, &room_id, &sealed, mime, now_ms)
            .await
            .is_ok()
        {
            entry.value = htn_core::make_claim_check(&uri, raw_bytes.len(), mime, &preview);
            spilled += 1;
        }
    }
    spilled
}

async fn persist(state: &AppState, run_id: &str, doc: &mut BlackboardDoc) {
    let _ = spill_large_fields(state, run_id, doc).await;
    let now_ms = state.now() as i64;
    let _ = state
        .db
        .save_cqrs_state(doc, None, None, "state_persisted", now_ms)
        .await;
    let html = doc.to_html();
    // The inline runner has no lease: it owns the run through `AppState.runners`, not through the
    // room pool. `lease_owner IS NULL` is the correct fence for it - it must not write over a room
    // the pool has claimed.
    let _ = state
        .rooms
        .save_workspace_unleased(run_id, &html, &doc.status, now_ms)
        .await;
}

/// Apply a command, persist the document, and only then answer the caller.
async fn apply_and_persist(
    command: RunCommand,
    engine: &mut Engine,
    doc: &mut BlackboardDoc,
    state: &AppState,
) -> Result<bool, String> {
    let (edited, reply) = apply(command, engine, doc, state)?;
    let run_id = doc.run_id.clone();
    if edited {
        // Slice 22 §3 D.3: force warm sandboxes to re-sync workspace delta after human edit.
        state.hal.invalidate_sandbox_lease(&run_id, None).await;
    }
    persist(state, &run_id, doc).await;
    if let Some(reply) = reply {
        reply();
    }
    Ok(edited)
}

fn event(run_id: &str, doc: &BlackboardDoc, kind: &str, detail: Value) -> RunEvent {
    RunEvent {
        kind: kind.to_string(),
        run_id: run_id.to_string(),
        revision: doc.revision,
        status: doc.status.clone(),
        detail,
    }
}

/// Map a kernel refusal onto the two answers an editor can act on.
fn edit_failure(error: htn_core::KernelError) -> EditFailure {
    match error {
        htn_core::KernelError::StaleEdit { expected, .. } => EditFailure::Stale { current: expected },
        other => EditFailure::Rejected(other.to_string()),
    }
}
