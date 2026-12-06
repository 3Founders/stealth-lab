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
use htn_core::{Engine, KernelAction, StepCoord, StepInvocation, TrustLevel};
use htn_runtime_native::AdapterOutcome;
use serde_json::{json, Value};
use tokio::sync::{mpsc, oneshot};
use tokio::task::JoinHandle;

use crate::db::RunRow;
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
        reply: oneshot::Sender<Result<u32, String>>,
    },
    HybridResult {
        coord: String,
        output: Value,
        reply: oneshot::Sender<Result<(), String>>,
    },
    /// A note on the document, not on a field: a dispute, an operator remark.
    Note {
        key: String,
        value: Value,
        reply: oneshot::Sender<Result<(), String>>,
    },
}

pub struct RunnerHandle {
    pub tx: mpsc::Sender<RunCommand>,
    pub join: JoinHandle<()>,
}

/// Spawn a run and register its handle.
pub fn start(state: &Arc<AppState>, row: RunRow) {
    let run_id = row.run_id.clone();
    let handle = spawn(state, row);
    state
        .runners
        .lock()
        .unwrap_or_else(|p| p.into_inner())
        .insert(run_id, handle);
}

pub fn spawn(state: &Arc<AppState>, row: RunRow) -> RunnerHandle {
    let state = Arc::clone(state);
    let (tx, mut rx) = mpsc::channel(32);
    let run_id = row.run_id.clone();
    let join = tokio::spawn(async move {
        if let Err(error) = drive(Arc::clone(&state), row, &mut rx).await {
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
    row: RunRow,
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

    loop {
        // 1. commands first, so an edit is applied before the next step is chosen
        while let Ok(command) = rx.try_recv() {
            apply(command, &mut engine, &mut doc, &state)?;
            persist(&state, &run_id, &doc).await;
            state.broadcast(event(&run_id, &doc, "revision_updated", json!({})));
        }

        let now = state.now();
        let action = match engine.step(&mut doc, now) {
            Ok(action) => action,
            Err(error) => {
                doc.status = "FAILED".to_string();
                persist(&state, &run_id, &doc).await;
                return Err(error.to_string());
            }
        };

        match action {
            KernelAction::InvokeStep(invocation) => {
                let outcome = dispatch(&state, &invocation, &run_id, hybrid).await;
                match settle_outcome(&state, &mut engine, &mut doc, &run_id, &invocation, outcome, now)? {
                    Applied::Continue => {}
                    Applied::Parked { kind, callback_id } => {
                        persist(&state, &run_id, &doc).await;
                        state.broadcast(event(
                            &run_id,
                            &doc,
                            kind,
                            json!({ "coord": invocation.coord.raw_id, "callback_id": callback_id }),
                        ));
                        match rx.recv().await {
                            Some(command) => apply(command, &mut engine, &mut doc, &state)?,
                            None => return Ok(()),
                        }
                    }
                }
                persist(&state, &run_id, &doc).await;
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
                let (trust, max_cost_inr) = engine
                    .step_def(&coord)
                    .map(|step| (step.trust, step.max_cost_inr))
                    .unwrap_or((TrustLevel::SessionSandbox, 0.0));
                let invocation = StepInvocation {
                    coord: coord.clone(),
                    url,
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
                persist(&state, &run_id, &doc).await;
                state.broadcast(event(
                    &run_id,
                    &doc,
                    "step_status_changed",
                    json!({ "coord": coord.raw_id }),
                ));
            }

            KernelAction::InvokeParallelBatch { steps } => {
                let mut results = Vec::new();
                for invocation in steps {
                    let outcome = dispatch(&state, &invocation, &run_id, hybrid).await;
                    match outcome {
                        Ok(AdapterOutcome::Completed { output, meter }) => {
                            results.push((invocation.coord.clone(), output, meter.cost_inr))
                        }
                        Ok(_) => {
                            return Err(format!(
                                "a parallel step ({}) went async or suspended; run it on its own",
                                invocation.coord.raw_id
                            ))
                        }
                        Err(error) => {
                            engine
                                .fail_step(
                                    &mut doc,
                                    &invocation.coord,
                                    "ADAPTER_ERROR",
                                    &error.to_string(),
                                    now,
                                )
                                .map_err(|e| e.to_string())?;
                        }
                    }
                }
                if !results.is_empty() {
                    engine
                        .complete_parallel_batch(&mut doc, results, now)
                        .map_err(|e| e.to_string())?;
                }
                persist(&state, &run_id, &doc).await;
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
                        persist(&state, &run_id, &doc).await;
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
                        persist(&state, &run_id, &doc).await;
                    }
                }
            }

            KernelAction::SuspendForHuman {
                coord,
                callback_id,
                ..
            } => {
                state.remember_callback(&run_id, &coord.raw_id, &callback_id);
                persist(&state, &run_id, &doc).await;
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
                    Ok(Some(command)) => apply(command, &mut engine, &mut doc, &state)?,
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
                            persist(&state, &run_id, &doc).await;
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
                persist(&state, &run_id, &doc).await;
            }

            KernelAction::FlushCommitsAndFinish {
                commits,
                net_margin_inr,
                dispute_window_hours,
            } => {
                persist(&state, &run_id, &doc).await;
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
                    Some(command) => apply(command, &mut engine, &mut doc, &state)?,
                    None => return Ok(()),
                }
                persist(&state, &run_id, &doc).await;
            }

            KernelAction::RollbackAndFail { message, .. } => {
                persist(&state, &run_id, &doc).await;
                state.broadcast(event(
                    &run_id,
                    &doc,
                    "run_failed",
                    json!({ "error": message }),
                ));
                return Ok(());
            }

            KernelAction::Idle => {
                persist(&state, &run_id, &doc).await;
                match rx.recv().await {
                    Some(command) => apply(command, &mut engine, &mut doc, &state)?,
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
    let delegated = hybrid
        && (invocation.url.starts_with("mcp+stdio://") || invocation.url.starts_with("webmcp://"));
    if delegated {
        state.hal.delegate_hybrid(invocation, run_id)
    } else {
        state.hal.dispatch(invocation, run_id, 0).await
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
            let kind = if invocation.url.starts_with("webmcp://")
                || invocation.url.starts_with("mcp+stdio://")
            {
                "hybrid_device_task"
            } else {
                "human_input_required"
            };
            Ok(Applied::Parked { kind, callback_id })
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

fn apply(
    command: RunCommand,
    engine: &mut Engine,
    doc: &mut BlackboardDoc,
    state: &AppState,
) -> Result<(), String> {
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
            let _ = reply.send(result);
            Ok(())
        }
        RunCommand::EditField {
            key,
            value,
            editor,
            reply,
        } => {
            let result = doc
                .apply_human_edit(&key, value, &editor)
                .map(|_| doc.revision)
                .map_err(|e| e.to_string());
            // An edit to a finished run re-opens it: the stale steps have to run again.
            if result.is_ok() && doc.status == "VERIFIED" {
                doc.status = "RUNNING".to_string();
            }
            let _ = reply.send(result);
            Ok(())
        }
        RunCommand::HybridResult {
            coord,
            output,
            reply,
        } => {
            let result = (|| -> Result<(), String> {
                let coord = StepCoord::parse(&coord).map_err(|e| e.to_string())?;
                engine
                    .complete_step(doc, &coord, output, 0.0, state.now())
                    .map_err(|e| e.to_string())?;
                state.forget_callback(&doc.run_id, &coord.raw_id);
                Ok(())
            })();
            let _ = reply.send(result);
            Ok(())
        }
        RunCommand::Note { key, value, reply } => {
            let text = match value {
                Value::String(text) => text,
                other => other.to_string(),
            };
            doc.notes_html.insert(key, text);
            doc.revision += 1;
            let _ = reply.send(Ok(()));
            Ok(())
        }
    }
}

async fn persist(state: &AppState, run_id: &str, doc: &BlackboardDoc) {
    let html = doc.to_html();
    let _ = state
        .db
        .save_workspace(run_id, &html, &doc.status, state.now() as i64)
        .await;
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
