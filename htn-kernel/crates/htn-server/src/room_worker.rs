//! The background execution-room worker pool.
//!
//! A room is not executed by the HTTP request that created it. The request validates, inserts a
//! `QUEUED` row and returns `202`; this pool is what actually runs it. The two properties that
//! matter:
//!
//! * **A lease, not an in-memory queue.** A worker claims a room by writing `lease_owner` and
//!   `lease_expires_at_ms`, renews it while it works, and clears it when it stops. A worker that
//!   dies leaves a lease that expires, and the next worker claims the room and resumes from the
//!   last persisted `workspace.html`. Nothing is re-billed, because a step that reached `Done` is
//!   already in that document.
//! * **No head-of-line blocking.** A room waiting on a `202` poll or on a person is *parked*: the
//!   document is persisted, `next_wake_at_ms` is set, and the lease is released. The worker is free
//!   for the next room immediately, and the parked one comes back when it is due or when a person
//!   answers.
//!
//! ## What is written back
//!
//! Every transition updates the room row: `status`, `current_revision`, `escrow_locked_inr`,
//! `escrow_spent_inr`, and — at a terminal state — `outputs_json` with every non-`PRIVATE` field.
//! A configured `webhook_url` is called once, at the end, with the same body a poller would read.
//!
//! ## Honest scope
//!
//! A room's budget is the kernel's escrow ledger, not a payment. The worker records what the host
//! measured; it does not move money. And a lease makes a double-execution *unlikely*, not
//! impossible: a worker that is paused longer than its lease can wake up believing it still owns a
//! room. That is why every write is guarded by `lease_owner = me` on the renew path, and why a
//! worker that loses its lease stops at the next checkpoint instead of finishing the run.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use htn_core::blackboard::BlackboardDoc;
use htn_core::escrow::{self, EscrowEvent};
use htn_core::parser::{parse_document, parse_for_path, HtnType};
use htn_core::{Engine, Executor, KernelAction, ParentLink, StepCoord, StepInvocation, TrustLevel};
use htn_runtime_native::adapters::db::DbKind;
use htn_runtime_native::AdapterOutcome;
use serde_json::{json, Value};
use tokio::task::JoinHandle;

use crate::db::{self, RoomRow};
use crate::AppState;

/// How the pool behaves.
#[derive(Clone, Debug)]
pub struct WorkerConfig {
    /// How many rooms run at once.
    pub workers: usize,
    /// How long a claim stays valid without a heartbeat.
    pub lease_ms: i64,
    /// How long an idle worker waits before looking for work again.
    pub poll_ms: u64,
    /// How far ahead a room is woken when it is waiting on an asynchronous far side.
    pub poll_backoff_ms: i64,
    /// The most transitions one claim will run before parking. A room that needs more is woken
    /// again rather than holding a worker forever.
    pub max_transitions: usize,
    /// How many claims may fail to persist any progress before the room is quarantined.
    ///
    /// `claim_due` increments `attempt_count` and `save_room_state` resets it, so this counts
    /// *consecutive claims that produced nothing* — a room that panics, or whose worker dies before
    /// the first checkpoint. A room that parks and resumes resets the counter every time, so a long
    /// run is not a poison pill. Past the cap the room is `FAILED` with a reason, instead of being
    /// claimed and crashed forever.
    pub max_claim_attempts: i64,
}

impl Default for WorkerConfig {
    fn default() -> Self {
        Self {
            workers: 4,
            lease_ms: 15_000,
            // Slice 33 P1-5: 500ms fallback poll (local enqueues/callbacks wake instantly via `state.wake`).
            poll_ms: 500,
            poll_backoff_ms: 500,
            max_transitions: 256,
            max_claim_attempts: 8,
        }
    }
}

/// What one claim did.
#[derive(Clone, Debug, PartialEq)]
pub enum RoomOutcome {
    /// Every step passed and the commits were flushed.
    Verified,
    /// A step failed hard; everything unspent was refunded.
    RolledBack(String),
    /// The room stopped on purpose and will be woken again.
    Parked {
        status: String,
        wake_at_ms: Option<i64>,
    },
    /// The room could not be run at all.
    Failed(String),
    /// The lease was lost to another worker; this one wrote nothing more.
    LeaseLost,
    /// Nothing was due.
    Idle,
}

/// Start the pool. Every handle is aborted by [`crate::Server::stop`].
pub fn spawn_pool(state: Arc<AppState>, config: WorkerConfig) -> Vec<JoinHandle<()>> {
    // Zero is a valid pool: an operator can run the server without background execution, and a
    // test can drive one claim at a time with `drain_once`.
    (0..config.workers)
        .map(|index| {
            let state = Arc::clone(&state);
            let config = config.clone();
            let worker = format!("worker-{index}");
            tokio::spawn(async move { worker_loop(state, worker, config).await })
        })
        .collect()
}

async fn worker_loop(state: Arc<AppState>, worker: String, config: WorkerConfig) {
    loop {
        // A shutdown stops the pool *claiming*. The room in flight is allowed to reach its next
        // stop (`run_room` returns at every park), so a redeploy does not abandon a half-run room
        // with a live lease that only expires.
        if state.draining.load(Ordering::SeqCst) {
            return;
        }
        let now = state.now() as i64;
        match state.rooms.claim_due(&worker, now, config.lease_ms).await {
            Ok(Some(row)) => {
                // The room runs in its own task so a panic inside it does not take the worker with
                // it. Without this, one poisoned room kills a worker permanently and the pool
                // shrinks until nobody is left to enforce the cap below.
                let state_for_run = Arc::clone(&state);
                let worker_for_run = worker.clone();
                let config_for_run = config.clone();
                let outcome = tokio::spawn(async move {
                    run_room(&state_for_run, row, &worker_for_run, &config_for_run).await
                })
                .await;
                match outcome {
                    Ok(RoomOutcome::Failed(_) | RoomOutcome::LeaseLost) => {
                        // The room row already carries the reason; a short pause stops a broken
                        // room from being claimed and failed in a tight loop.
                        tokio::time::sleep(Duration::from_millis(config.poll_ms * 4)).await;
                    }
                    Ok(_) => {}
                    Err(join) => {
                        // A panic is not a room outcome: the lease is left to expire and the next
                        // claim counts against the poison-pill cap.
                        eprintln!("worker {worker}: the room panicked: {join}");
                        tokio::time::sleep(Duration::from_millis(config.poll_ms * 4)).await;
                    }
                }
            }
            Ok(None) => {
                // Sleep, but wake the instant a room is queued or a person answers.
                tokio::select! {
                    _ = tokio::time::sleep(Duration::from_millis(config.poll_ms)) => {}
                    _ = state.wake.notified() => {}
                }
            }
            Err(error) => {
                eprintln!("worker {worker}: claim failed: {error}");
                tokio::time::sleep(Duration::from_millis(config.poll_ms * 4)).await;
            }
        }
    }
}

/// Claim one due room and run it. Exposed so a test can drive a single claim deterministically.
pub async fn drain_once(
    state: &AppState,
    worker: &str,
    config: &WorkerConfig,
) -> Option<RoomOutcome> {
    let now = state.now() as i64;
    let row = state
        .rooms
        .claim_due(worker, now, config.lease_ms)
        .await
        .ok()??;
    Some(run_room(state, row, worker, config).await)
}

/// Run one claimed room to its next stop.
pub async fn run_room(
    state: &AppState,
    row: RoomRow,
    worker: &str,
    config: &WorkerConfig,
) -> RoomOutcome {
    let run_id = row.run_id.clone();
    let room_id = row.room_id().to_string();
    let caller = row.owner_id.clone().unwrap_or_default();

    // The trace the request that opened the room carried: the worker's logs join it, and every
    // outbound kernel call re-emits it so one trace spans the purchase and the step.
    if let Some(trace) = state.traces.get(&run_id) {
        let traceparent = format!("00-{}-{}-01", trace.trace_id, trace.parent_span_id);
        state
            .hal
            .set_trace(&run_id, &traceparent, trace.request_id.as_deref());
    }
    let claimed_at = state.now();

    // The fence. `claim_due` wrote both halves, so the row that came back is the proof of this
    // claim; every write below presents it. It is an argument, not a task-local, so a write that
    // forgot it does not compile - a `tokio::spawn`ed task cannot silently escape the fence.
    let lease = db::Lease::new(worker.to_string(), row.lease_epoch);

    // The poison pill. `claim_due` increments `attempt_count`; a persisted checkpoint resets it. So
    // a count over the cap means this room has been claimed that many times in a row without ever
    // reaching a checkpoint — it panics, or it kills its worker before the first write. Claiming it
    // again would crash another worker, so it is quarantined here, before any parsing or I/O.
    if row.attempt_count > config.max_claim_attempts {
        return fail(
            state,
            &run_id,
            &format!(
                "POISON_PILL: the room was claimed {} times without reaching a checkpoint \
                 (cap {}); it is quarantined rather than allowed to keep killing workers",
                row.attempt_count, config.max_claim_attempts
            ),
            &lease,
        )
        .await;
    }

    let procedure = match parse_for_path(&row.procedure_text, "room.procedure.md") {
        Ok(procedure) => procedure,
        // A child whose document is a goal declares `htn_type: goal`; the path hint above is the
        // room's, not the document's. Fall back to what the document says it is.
        Err(_) => match parse_document(&row.procedure_text) {
            Ok(procedure) => procedure,
            Err(error) => {
                return fail(state, &run_id, &error.to_string(), &lease).await;
            }
        },
    };
    let goal = match row
        .goal_text
        .as_deref()
        .map(str::trim)
        .filter(|t| !t.is_empty())
    {
        Some(text) => match parse_document(text) {
            Ok(goal) => Some(goal),
            Err(error) => return fail(state, &run_id, &error.to_string(), &lease).await,
        },
        None => None,
    };
    let mut doc = match BlackboardDoc::from_html(&row.workspace_html) {
        Ok(doc) => doc,
        Err(error) => {
            return fail(state, &run_id, &format!("workspace.html: {error}"), &lease).await
        }
    };
    let mut engine = match Engine::restore(&procedure, goal.as_ref(), &doc, doc.depth, "0") {
        Ok(engine) => engine,
        Err(error) => return fail(state, &run_id, &error.to_string(), &lease).await,
    };
    engine.human_ttl_ms = state.human_ttl_ms;

    // Answers that arrived while no worker was running are rows, so they are applied here — before
    // the engine is asked what to do — and consumed exactly once.
    //
    // Order matters and is the whole point of the two markers: apply, **persist**, then mark
    // consumed. A crash between persisting and marking re-delivers an answer the engine already
    // accepted, which it refuses because the step is no longer suspended. That is at-least-once
    // delivery with an idempotent effect - the only guarantee that survives a crash without a
    // distributed transaction between the document and the callback row.
    if let Ok(answered) = state.rooms.answered_callbacks(&run_id).await {
        let mut applied: Vec<String> = Vec::new();
        for (coord, callback_id, payload) in answered {
            let Ok(coord) = StepCoord::parse(&coord) else {
                continue;
            };
            let value: Value = serde_json::from_str(&payload).unwrap_or(Value::Null);
            // Consumed either way. A callback that cannot be applied — a token that does not match
            // the step that is suspended — will never become applicable, and leaving it in the
            // table would re-wake the room on every claim.
            //
            // A `cred:` answer is permission to re-run, not an output (S04 §3.5). Treating it as one
            // marked the step done with the empty payload, so the run verified with `null` where the
            // tool's result belonged.
            if callback_id.starts_with("cred:") {
                let _ = engine.resume_tool(&mut doc, &coord, &callback_id);
            } else if callback_id.starts_with("tool:") {
                // A tool job's callback carries the render (S10 §3.2). A `failed` one fails the step
                // through the engine — release the hold, roll back, refund, broadcast `room_failed`
                // — so the buyer is never charged for a render that did not happen.
                let failed = value.get("status").and_then(Value::as_str) == Some("failed");
                if failed {
                    let error = value
                        .get("error")
                        .and_then(Value::as_str)
                        .unwrap_or("the tool job failed")
                        .to_string();
                    let outcome = failed_step(
                        state,
                        &mut engine,
                        &mut doc,
                        &room_id,
                        &coord,
                        "TOOL_JOB_FAILED",
                        &error,
                        state.now(),
                        &lease,
                    )
                    .await;
                    let _ = state
                        .rooms
                        .consume_callback(&run_id, &coord.raw_id, state.now() as i64)
                        .await;
                    match outcome {
                        Ok(Some(outcome)) => return outcome,
                        Ok(None) => {}
                        Err(message) => return fail(state, &run_id, &message, &lease).await,
                    }
                    continue;
                }
                let output = tool_output(&value);
                if let Ok(Some(KernelAction::RollbackAndFail { .. })) =
                    engine.resume_human(&mut doc, &coord, &callback_id, output, state.now())
                {
                    flush_refutations(state, &mut engine, &run_id, &room_id, &lease).await;
                    let _ = state.rooms.consume_callback(&run_id, &coord.raw_id, state.now() as i64).await;
                    return rollback(state, &doc, &room_id, &lease).await;
                }
            } else if let Ok(Some(KernelAction::RollbackAndFail { .. })) =
                engine.resume_human(&mut doc, &coord, &callback_id, value, state.now())
            {
                flush_refutations(state, &mut engine, &run_id, &room_id, &lease).await;
                let _ = state.rooms.consume_callback(&run_id, &coord.raw_id, state.now() as i64).await;
                return rollback(state, &doc, &room_id, &lease).await;
            }
            state.forget_callback(&run_id, &coord.raw_id);
            applied.push(coord.raw_id.clone());
        }
        if !applied.is_empty() {
            if !persist(state, &mut doc, db::RUNNING, None, &lease).await {
                return RoomOutcome::LeaseLost;
            }
            for coord in applied {
                let _ = state
                    .rooms
                    .consume_callback(&run_id, &coord, state.now() as i64)
                    .await;
            }
        }
    }

    // A pause whose TTL passed and that nobody answered. `claim_due` queued the room for this
    // reason; the step is still `Suspended` in the document, so it is failed here — through the
    // engine, which is the only place that can release the hold, refund the run, and still honour
    // `fallback` / `on_error: continue`. Failing the row directly (the old `cred:` sweep) left the
    // document suspended with a hold on money and no step failure to explain it.
    let now = state.now();
    let expired = state
        .rooms
        .expired_callbacks(&run_id, now as i64)
        .await
        .unwrap_or_default();
    for (raw_coord, callback_id) in expired {
        let Ok(coord) = StepCoord::parse(&raw_coord) else {
            // A coord this engine cannot name is not a step it can fail; consume it so the room is
            // not woken for it on every claim.
            let _ = state
                .rooms
                .consume_callback(&run_id, &raw_coord, now as i64)
                .await;
            continue;
        };
        let (code, message) = if callback_id.starts_with("cred:") {
            (
                "TOOL_CREDENTIAL_MISSING",
                format!("step {raw_coord} waited for a tool credential past its deadline"),
            )
        } else if callback_id.starts_with("tool:") {
            (
                "TOOL_JOB_TIMEOUT",
                format!("step {raw_coord} waited for an async tool job past its deadline"),
            )
        } else {
            (
                "HUMAN_TIMEOUT",
                format!("step {raw_coord} waited for a person past its deadline"),
            )
        };
        let outcome = failed_step(
            state,
            &mut engine,
            &mut doc,
            &room_id,
            &coord,
            code,
            &message,
            now,
            &lease,
        )
        .await;
        // Consumed only after the effect is persisted, the same at-least-once rule as an answer.
        let _ = state
            .rooms
            .consume_callback(&run_id, &coord.raw_id, now as i64)
            .await;
        match outcome {
            Ok(Some(outcome)) => return outcome,
            Ok(None) => {}
            Err(message) => return fail(state, &run_id, &message, &lease).await,
        }
    }

    let stop = Arc::new(AtomicBool::new(false));
    // A guard, not a bare handle: if this future is cancelled mid-`drive` (a shutdown, a dropped worker), the
    // heartbeat must stop too. `abort()` on the line below only runs on the normal path, and a leaked heartbeat
    // renews a lease nobody owns.
    let heartbeat = AbortOnDrop(tokio::spawn(heartbeat(
        state.rooms.clone(),
        run_id.clone(),
        lease.clone(),
        config.lease_ms,
        Arc::clone(&stop),
    )));

    let outcome = drive(
        state,
        &mut engine,
        &mut doc,
        &row,
        &room_id,
        &caller,
        &lease,
        &stop,
        config,
    )
    .await;

    stop.store(true, Ordering::SeqCst);
    heartbeat.0.abort();

    match &outcome {
        RoomOutcome::Verified | RoomOutcome::RolledBack(_) => {
            notify(state, &row, &doc).await;

            // A verified room that carries a human correction is an edge case worth keeping:
            // mining it here is what makes the next challenger pay for the same mistake.
            if matches!(outcome, RoomOutcome::Verified) {
                if let Err(error) = crate::problem_bank::mine_regression(state, &row, &doc).await {
                    eprintln!("room {}: regression mining failed: {error}", row.room_id());
                }
            }

            // An attempt is graded by the contract that launched it. The worker knows the outcome,
            // so the scoreboard is settled here rather than by a poll that might never come.
            crate::problem_bank::settle_attempt(
                state,
                &row,
                matches!(outcome, RoomOutcome::Verified),
            )
            .await;
        }
        RoomOutcome::Parked { status, wake_at_ms } => {
            let now = state.now() as i64;
            // The document was already persisted by `drive` with this exact html — every `RoomOutcome::Parked` is
            // returned immediately after its `persist(..., RUNNING | SUSPENDED, ...)`. Writing it again here was a
            // second full `workspace.html` UPDATE per stop (a 158-step deck is not small), and the second write could
            // also land a revision older than one a concurrent answer had already caused.
            let parked = state
                .rooms
                .park(&run_id, status, *wake_at_ms, now, &lease)
                .await;
            if matches!(parked, Err(ref error) if error.is_lease_lost()) {
                return RoomOutcome::LeaseLost;
            }

            // An answer that arrived while this claim was parking has already stored its row and
            // asked for a wake — and `park` just wrote over that. The row is the record, so look
            // once more after parking: if there is an unconsumed answer, wake the room again. The
            // window this closes is small and it is the difference between "answered" and "stuck
            // until someone notices".
            let pending = state
                .rooms
                .answered_callbacks(&run_id)
                .await
                .unwrap_or_default();
            if !pending.is_empty() {
                let _ = state.rooms.wake(&run_id, now).await;
                state.wake.notify_waiters();
            }

            // A child that finished *while this worker still held the lease* had its wake dropped:
            // `wake` refuses to make a room due underneath a live worker. The lease is gone now, so
            // look once and wake again — otherwise the parent waits out its whole re-check window.
            if status == db::WAITING_CHILD {
                let children = state.rooms.children(&room_id).await.unwrap_or_default();
                let finished = children.iter().any(|child| {
                    matches!(
                        child.status.as_str(),
                        db::VERIFIED | db::FAILED | db::ROLLED_BACK
                    )
                });
                if finished {
                    let _ = state.rooms.wake(&run_id, now).await;
                    state.wake.notify_waiters();
                } else {
                    // Slice 33 P0-4: Tear down idle parent VMs while parked waiting on a child sub-Way.
                    state.hal.teardown_run_sandboxes(&run_id).await;
                }
            } else if status == db::SUSPENDED && pending.is_empty() {
                // Slice 33 P0-4: Tear down warm sandboxes immediately on 72h HITL/tool `SUSPENDED` pauses
                // so VMs never burn idle RAM waiting for a human response.
                state.hal.teardown_run_sandboxes(&run_id).await;
            }
        }
        RoomOutcome::Failed(_) | RoomOutcome::LeaseLost | RoomOutcome::Idle => {}
    }

    // The canary cascade advances on this run's outcome, and its stage is written where a restart
    // reads it (`procedure_rollouts`, db/258). Before this the registry only learned from the
    // explicit `/outcome` route, so a room that verified on its own never moved the weight.
    if let Some(procedure_id) = row.procedure_id.as_deref() {
        let event = match &outcome {
            RoomOutcome::Verified => Some(crate::clearinghouse::Outcome::Verified),
            RoomOutcome::RolledBack(_) => Some(crate::clearinghouse::Outcome::RolledBack),
            RoomOutcome::Failed(_) => Some(crate::clearinghouse::Outcome::Failed),
            _ => None,
        };
        if let Some(event) = event {
            let spent = htn_core::escrow::spent_inr(&doc);
            if let Some(stage) = state.clearinghouse.record_outcome(procedure_id, event, spent) {
                if let Some(bank) = state.bank.as_ref() {
                    let pct = (stage.share() * 100.0).round() as i32;
                    if let Err(error) = bank
                        .put_rollout(
                            procedure_id,
                            row.goal_id.as_deref(),
                            stage.as_str(),
                            pct,
                            None,
                        )
                        .await
                    {
                        eprintln!(
                            "rollout {procedure_id}: could not persist the stage: {error}"
                        );
                    }
                }
            }
        }
    }

    // A child's finish is what wakes its parent: the parent parks in `WAITING_CHILD` and must not
    // poll. A lost wake is covered by the parent's slow re-check, not by this notification being
    // reliable — the row is the record.
    if let Some(parent) = row.parent_room_id.clone() {
        if matches!(
            outcome,
            RoomOutcome::Verified | RoomOutcome::RolledBack(_) | RoomOutcome::Failed(_)
        ) {
            let _ = state.rooms.wake(&parent, state.now() as i64).await;
            state.wake.notify_waiters();
        }
    }

    // A terminal room has no worker, so it must not keep one's lease: the edit endpoint refuses
    // while a lease is live, and a person correcting a finished run is exactly the case it is for.
    // `LeaseLost` is deliberately excluded — another worker owns that lease now.
    if matches!(
        outcome,
        RoomOutcome::Verified | RoomOutcome::RolledBack(_) | RoomOutcome::Failed(_)
    ) {
        // Tear down warm sandbox leases for this run so containers do not leak until TTL expiry.
        state.hal.teardown_run_sandboxes(&run_id).await;
        let _ = state
            .rooms
            .release(&run_id, &lease, state.now() as i64)
            .await;
        // A finished room's trace is not needed again; dropping it keeps the table bounded.
        state.hal.forget_trace(&run_id);
        state.traces.forget(&run_id);
    }
    emit_span(
        state,
        &run_id,
        "room.claim",
        vec![("status", outcome_label(&outcome).to_string())],
        claimed_at,
        state.now(),
    );
    outcome
}

/// The span attribute for an outcome: the vocabulary a dashboard filters on.
fn outcome_label(outcome: &RoomOutcome) -> &'static str {
    match outcome {
        RoomOutcome::Verified => "verified",
        RoomOutcome::RolledBack(_) => "rolled_back",
        RoomOutcome::Parked { .. } => "parked",
        RoomOutcome::Failed(_) => "failed",
        RoomOutcome::LeaseLost => "lease_lost",
        RoomOutcome::Idle => "idle",
    }
}

#[allow(clippy::too_many_arguments)]
async fn drive(
    state: &AppState,
    engine: &mut Engine,
    doc: &mut BlackboardDoc,
    row: &RoomRow,
    room_id: &str,
    caller: &str,
    lease: &db::Lease,
    stop: &AtomicBool,
    config: &WorkerConfig,
) -> RoomOutcome {
    let run_id = row.run_id.clone();

    for _ in 0..config.max_transitions {
        if stop.load(Ordering::SeqCst) {
            // The lease was lost. Writing now would race the worker that owns the room.
            return RoomOutcome::LeaseLost;
        }
        let now = state.now();
        let action = match engine.step(doc, now) {
            Ok(action) => action,
            Err(error) => return fail(state, &run_id, &error.to_string(), lease).await,
        };

        match action {
            KernelAction::InvokeStep(invocation) => {
                let step_started = state.now();
                let strict_zdr = doc
                    .fields
                    .get("data_class")
                    .and_then(|f| f.value.as_str())
                    .is_some_and(|v| v.eq_ignore_ascii_case("strict_zdr"))
                    || std::env::var("HTN_STRICT_ZDR")
                        .ok()
                        .as_deref()
                        .is_some_and(|v| v == "1" || v.eq_ignore_ascii_case("true"));
                let cache_meta =
                    engine.step_cache_key(doc, &invocation.coord, &invocation.inputs, strict_zdr);
                if let Some((ref cache_key, _)) = cache_meta {
                    if let Some(cached_output) = state.action_cache.get(cache_key, now) {
                        match engine.complete_step(
                            doc,
                            &invocation.coord,
                            cached_output,
                            0.0,
                            now,
                        ) {
                            Ok(None) => {
                                emit_span(
                                    state,
                                    &run_id,
                                    "step.execute",
                                    vec![
                                        ("coord", invocation.coord.raw_id.clone()),
                                        ("executor", invocation.executor.label().to_string()),
                                        ("cache", "hit".to_string()),
                                        ("cost_inr", "0.0000".to_string()),
                                    ],
                                    step_started,
                                    state.now(),
                                );
                                if !persist(state, doc, db::RUNNING, None, lease).await {
                                    return RoomOutcome::LeaseLost;
                                }
                                continue;
                            }
                            Ok(Some(KernelAction::RollbackAndFail { .. })) => {
                                flush_refutations(state, engine, &run_id, room_id, lease).await;
                                return rollback(state, doc, room_id, lease).await;
                            }
                            Ok(Some(_)) => {}
                            Err(error) => {
                                return fail(state, &run_id, &error.to_string(), lease).await;
                            }
                        }
                    }
                }
                let outcome = state
                    .hal
                    .dispatch_as(&invocation, &run_id, 0, Some(caller))
                    .await;
                match outcome {
                    Ok(AdapterOutcome::Completed { mut output, meter }) => {
                        crate::runner::seal_step_artifacts(state, &run_id, &mut output).await;
                        crate::runner::commit_sealed_artifacts_to_workspace(
                            doc,
                            &invocation.coord,
                            &output,
                            now,
                        );
                        let cacheable_output = cache_meta.as_ref().and_then(|_| {
                            let is_partial = output
                                .get("partial")
                                .and_then(Value::as_bool)
                                .unwrap_or(false)
                                || output
                                    .get("truncated")
                                    .and_then(Value::as_bool)
                                    .unwrap_or(false);
                            if is_partial {
                                None
                            } else {
                                Some(output.clone())
                            }
                        });
                        match engine.complete_step(
                            doc,
                            &invocation.coord,
                            output,
                            meter.cost_inr,
                            now,
                        ) {
                            Ok(None) => {
                                // Only populate the Action Cache AFTER `- check:` / `- assert:` succeeded.
                                if let (Some((cache_key, policy)), Some(verified_out)) =
                                    (cache_meta, cacheable_output)
                                {
                                    state
                                        .action_cache
                                        .put(cache_key, verified_out, policy, now);
                                }
                            }
                            // An assertion inside the completion failed. The engine has already
                            // rolled the document back; the host must record the counterexample and
                            // stop, not persist RUNNING over a rolled-back document.
                            Ok(Some(KernelAction::RollbackAndFail { .. })) => {
                                flush_refutations(state, engine, &run_id, room_id, lease).await;
                                emit_span(
                                    state,
                                    &run_id,
                                    "verify.gate",
                                    vec![
                                        ("coord", invocation.coord.raw_id.clone()),
                                        ("result", "refuted".to_string()),
                                    ],
                                    step_started,
                                    state.now(),
                                );
                                return rollback(state, doc, room_id, lease).await;
                            }
                            Ok(Some(_)) => {}
                            Err(error) => {
                                return fail(state, &run_id, &error.to_string(), lease).await
                            }
                        }
                        emit_span(
                            state,
                            &run_id,
                            "step.execute",
                            vec![
                                ("coord", invocation.coord.raw_id.clone()),
                                ("executor", invocation.executor.label().to_string()),
                                ("cost_inr", format!("{:.4}", meter.cost_inr)),
                                ("fuel_consumed", meter.fuel.to_string()),
                                (
                                    "label",
                                    engine
                                        .step_def(&invocation.coord)
                                        .map(|s| s.label.clone())
                                        .unwrap_or_else(|| format!("Step {}", invocation.coord.raw_id)),
                                ),
                            ],
                            step_started,
                            state.now(),
                        );
                        if !persist(state, doc, db::RUNNING, None, lease).await {
                            return RoomOutcome::LeaseLost;
                        }
                    }
                    Ok(AdapterOutcome::AsyncPending {
                        task_handle,
                        poll_url,
                        ..
                    }) => {
                        if let Err(error) =
                            engine.mark_running(doc, &invocation.coord, task_handle, poll_url, now)
                        {
                            return fail(state, &run_id, &error.to_string(), lease).await;
                        }
                        let wake = now as i64 + config.poll_backoff_ms;
                        if !persist(state, doc, db::RUNNING, None, lease).await {
                            return RoomOutcome::LeaseLost;
                        }
                        return RoomOutcome::Parked {
                            status: db::RUNNING.to_string(),
                            wake_at_ms: Some(wake),
                        };
                    }
                    Ok(AdapterOutcome::Suspended {
                        callback_id,
                        expires_at_ms,
                    }) => {
                        if let Err(error) = engine.suspend_step(
                            doc,
                            &invocation.coord,
                            callback_id.clone(),
                            expires_at_ms,
                            now,
                        ) {
                            return fail(state, &run_id, &error.to_string(), lease).await;
                        }
                        state.remember_callback(&run_id, &invocation.coord.raw_id, &callback_id);
                        // The row is what a restart and the gateway both read. If it cannot be written the room must NOT
                        // park: it would show "waiting on you" with a token that no row backs, and the answer would be a
                        // 409 forever. `persist` has not run yet here, so failing the room is the honest outcome.
                        if let Err(error) = state
                            .rooms
                            .open_callback(
                                &run_id,
                                &invocation.coord.raw_id,
                                &callback_id,
                                expires_at_ms.map(|ms| ms as i64),
                                now as i64,
                            )
                            .await
                        {
                            let message = format!("could not record the question for this step: {error}");
                            let _ = state
                                .rooms
                                .park(&run_id, db::FAILED, None, now as i64, lease)
                                .await;
                            return RoomOutcome::Failed(message);
                        }
                        if !persist(state, doc, db::SUSPENDED, None, lease).await {
                            return RoomOutcome::LeaseLost;
                        }
                        return RoomOutcome::Parked {
                            status: db::SUSPENDED.to_string(),
                            wake_at_ms: None,
                        };
                    }
                    Ok(AdapterOutcome::ToolJobPending {
                        job_id,
                        poll_after_sec,
                        expires_at_ms,
                    }) => {
                        // A long render (S10 §3.2). The step is suspended — which keeps its escrow
                        // reservation — and the room parks; the product's bridge posts the result to
                        // `POST /api/rooms/{id}/tool-callback`. Nothing polls, so no worker is held.
                        let callback_id = format!("tool:{job_id}");
                        if let Err(error) = engine.suspend_step(
                            doc,
                            &invocation.coord,
                            callback_id.clone(),
                            Some(expires_at_ms),
                            now,
                        ) {
                            return fail(state, &run_id, &error.to_string(), lease).await;
                        }
                        state.remember_callback(&run_id, &invocation.coord.raw_id, &callback_id);
                        // The row is what a restart reads: without it the job is lost and the room
                        // would show "waiting" with a callback nothing can answer.
                        if let Err(error) = state
                            .rooms
                            .open_callback(
                                &run_id,
                                &invocation.coord.raw_id,
                                &callback_id,
                                Some(expires_at_ms as i64),
                                now as i64,
                            )
                            .await
                        {
                            let message =
                                format!("could not record the tool job for this step: {error}");
                            let _ = state
                                .rooms
                                .park(&run_id, db::FAILED, None, now as i64, lease)
                                .await;
                            return RoomOutcome::Failed(message);
                        }
                        if !persist(state, doc, db::SUSPENDED, None, lease).await {
                            return RoomOutcome::LeaseLost;
                        }
                        emit_span(
                            state,
                            &run_id,
                            "tool_job.park",
                            vec![
                                ("coord", invocation.coord.raw_id.clone()),
                                ("job_id", job_id),
                                ("expires_at_ms", expires_at_ms.to_string()),
                            ],
                            now,
                            state.now(),
                        );
                        // The wake is a safety net, not the mechanism: the callback wakes the room,
                        // and the expired-callback sweep fails the step if no callback ever comes.
                        return RoomOutcome::Parked {
                            status: db::SUSPENDED.to_string(),
                            wake_at_ms: Some(now as i64 + (poll_after_sec as i64 * 1_000).max(1_000)),
                        };
                    }
                    Err(error) => {
                        match failed_step(
                            state,
                            engine,
                            doc,
                            room_id,
                            &invocation.coord,
                            "ADAPTER_ERROR",
                            &error.to_string(),
                            now,
                            lease,
                        )
                        .await
                        {
                            Ok(Some(outcome)) => return outcome,
                            Ok(None) => {}
                            Err(message) => return fail(state, &run_id, &message, lease).await,
                        }
                    }
                }
            }

            KernelAction::InvokeParallelBatch { steps } => {
                // Execute ready parallel branches concurrently in bounded batches of 8 so sibling
                // steps (`2a`/`2b`, `5a`/`5b`) run in parallel instead of sequentially.
                const PARALLEL_BATCH_CONCURRENCY: usize = 8;
                let mut outcomes = Vec::with_capacity(steps.len());
                for chunk in steps.chunks(PARALLEL_BATCH_CONCURRENCY) {
                    let run_one = |inv: Option<StepInvocation>| async {
                        match inv {
                            Some(invocation) => {
                                let coord = invocation.coord.clone();
                                let res = state
                                    .hal
                                    .dispatch_as(&invocation, &run_id, 0, Some(caller))
                                    .await;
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
                let mut parked = false;
                let mut failures: Vec<(StepCoord, String)> = Vec::new();
                for (coord, outcome) in outcomes {
                    match outcome {
                        Ok(AdapterOutcome::Completed { mut output, meter }) => {
                            crate::runner::seal_step_artifacts(state, &run_id, &mut output).await;
                            crate::runner::commit_sealed_artifacts_to_workspace(
                                doc,
                                &coord,
                                &output,
                                now,
                            );
                            results.push((coord, output, meter.cost_inr));
                        }
                        Ok(AdapterOutcome::AsyncPending {
                            task_handle,
                            poll_url,
                            ..
                        }) => {
                            let _ = engine.mark_running(doc, &coord, task_handle, poll_url, now);
                            parked = true;
                        }
                        Ok(AdapterOutcome::ToolJobPending {
                            job_id,
                            expires_at_ms,
                            ..
                        }) => {
                            let callback_id = format!("tool:{job_id}");
                            let _ = engine.suspend_step(
                                doc,
                                &coord,
                                callback_id.clone(),
                                Some(expires_at_ms),
                                now,
                            );
                            let _ = state
                                .rooms
                                .open_callback(
                                    &run_id,
                                    &coord.raw_id,
                                    &callback_id,
                                    Some(expires_at_ms as i64),
                                    now as i64,
                                )
                                .await;
                            parked = true;
                        }
                        Ok(AdapterOutcome::Suspended {
                            callback_id,
                            expires_at_ms,
                            ..
                        }) => {
                            let _ = engine.suspend_step(doc, &coord, callback_id.clone(), expires_at_ms, now);
                            let _ = state
                                .rooms
                                .open_callback(
                                    &run_id,
                                    &coord.raw_id,
                                    &callback_id,
                                    expires_at_ms.map(|t| t as i64),
                                    now as i64,
                                )
                                .await;
                            parked = true;
                        }
                        Err(error) => {
                            failures.push((coord, error.to_string()));
                        }
                    }
                }
                // Apply every branch that completed first so outputs & spend are never lost on a
                // park or partial failure.
                if let Err(outcome) =
                    apply_parallel_results(state, engine, doc, room_id, results, now, lease).await
                {
                    return outcome;
                }
                if !failures.is_empty() {
                    for (coord, message) in failures {
                        match failed_step(
                            state,
                            engine,
                            doc,
                            room_id,
                            &coord,
                            "ADAPTER_ERROR",
                            &message,
                            now,
                            lease,
                        )
                        .await
                        {
                            Ok(Some(outcome)) => return outcome,
                            Ok(None) => {}
                            Err(message) => return fail(state, &run_id, &message, lease).await,
                        }
                    }
                } else if parked {
                    if !persist(state, doc, db::RUNNING, None, lease).await {
                        return RoomOutcome::LeaseLost;
                    }
                    return RoomOutcome::Parked {
                        status: db::RUNNING.to_string(),
                        wake_at_ms: Some(now as i64 + config.poll_backoff_ms),
                    };
                }
            }

            KernelAction::SpawnSubWorkflow {
                coord,
                url,
                depth,
                inputs,
                budget_frame,
            } => {
                if state.child_rooms {
                    match spawn_child_room(
                        state,
                        engine,
                        doc,
                        row,
                        room_id,
                        caller,
                        &coord,
                        &url,
                        depth,
                        inputs,
                        &budget_frame,
                        now,
                        lease,
                    )
                    .await
                    {
                        Ok(Some(outcome)) => return outcome,
                        Ok(None) => {}
                        Err((code, message)) => {
                            // A spawn the kernel refuses (a cycle, a depth cap, a document it
                            // cannot read) is a *step* failure, not a room failure: the step is
                            // marked failed, its hold released, and the run rolls back and refunds.
                            match failed_step(
                                state, engine, doc, room_id, &coord, &code, &message, now, lease,
                            )
                            .await
                            {
                                Ok(Some(outcome)) => return outcome,
                                Ok(None) => {}
                                Err(message) => {
                                    return fail(state, &run_id, &message, lease).await
                                }
                            }
                        }
                    }
                    continue;
                }
                // The kill switch: run the child inline, as the kernel did before child rooms.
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
                match state
                    .hal
                    .dispatch_as(&invocation, &run_id, 0, Some(caller))
                    .await
                {
                    Ok(AdapterOutcome::Completed { mut output, meter }) => {
                        crate::runner::seal_step_artifacts(state, &run_id, &mut output).await;
                        crate::runner::commit_sealed_artifacts_to_workspace(
                            doc,
                            &coord,
                            &output,
                            now,
                        );
                        match engine.complete_step(doc, &coord, output, meter.cost_inr, now) {
                            Ok(Some(KernelAction::RollbackAndFail { .. })) => {
                                flush_refutations(state, engine, &run_id, room_id, lease).await;
                                return rollback(state, doc, room_id, lease).await;
                            }
                            Ok(_) => {}
                            Err(error) => {
                                return fail(state, &run_id, &error.to_string(), lease).await;
                            }
                        }
                        if !persist(state, doc, db::RUNNING, None, lease).await {
                            return RoomOutcome::LeaseLost;
                        }
                    }
                    Ok(_) => {
                        return RoomOutcome::Parked {
                            status: db::RUNNING.to_string(),
                            wake_at_ms: Some(now as i64 + config.poll_backoff_ms),
                        }
                    }
                    Err(error) => {
                        match failed_step(
                            state,
                            engine,
                            doc,
                            room_id,
                            &coord,
                            "ADAPTER_ERROR",
                            &error.to_string(),
                            now,
                            lease,
                        )
                        .await
                        {
                            Ok(Some(outcome)) => return outcome,
                            Ok(None) => {}
                            Err(message) => return fail(state, &run_id, &message, lease).await,
                        }
                    }
                }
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
                match state
                    .hal
                    .poll(task_handle.as_deref(), poll_url.as_deref(), max_cost_inr)
                    .await
                {
                    Ok(AdapterOutcome::Completed { mut output, meter }) => {
                        crate::runner::seal_step_artifacts(state, &run_id, &mut output).await;
                        crate::runner::commit_sealed_artifacts_to_workspace(
                            doc,
                            &coord,
                            &output,
                            now,
                        );
                        match engine.complete_step(doc, &coord, output, meter.cost_inr, now) {
                            Ok(Some(KernelAction::RollbackAndFail { .. })) => {
                                flush_refutations(state, engine, &run_id, room_id, lease).await;
                                return rollback(state, doc, room_id, lease).await;
                            }
                            Ok(_) => {}
                            Err(error) => {
                                return fail(state, &run_id, &error.to_string(), lease).await;
                            }
                        }
                        if !persist(state, doc, db::RUNNING, None, lease).await {
                            return RoomOutcome::LeaseLost;
                        }
                    }
                    Ok(_) => {
                        if !persist(state, doc, db::RUNNING, None, lease).await {
                            return RoomOutcome::LeaseLost;
                        }
                        return RoomOutcome::Parked {
                            status: db::RUNNING.to_string(),
                            wake_at_ms: Some(now as i64 + config.poll_backoff_ms),
                        };
                    }
                    Err(error) => {
                        match failed_step(
                            state,
                            engine,
                            doc,
                            room_id,
                            &coord,
                            "POLL_ERROR",
                            &error.to_string(),
                            now,
                            lease,
                        )
                        .await
                        {
                            Ok(Some(outcome)) => return outcome,
                            Ok(None) => {}
                            Err(message) => return fail(state, &run_id, &message, lease).await,
                        }
                    }
                }
            }

            KernelAction::SuspendForHuman {
                coord,
                callback_id,
                expires_at_ms,
                ..
            } => {
                state.remember_callback(&run_id, &coord.raw_id, &callback_id);
                // The row is the state a restart needs: the token, the expiry, and an empty
                // payload meaning "nobody has answered". `AppState.issued` is a cache; this is the
                // record. A room that parked without it would offer a token no row backs.
                if let Err(error) = state
                    .rooms
                    .open_callback(
                        &run_id,
                        &coord.raw_id,
                        &callback_id,
                        expires_at_ms.map(|ms| ms as i64),
                        state.now() as i64,
                    )
                    .await
                {
                    let message = format!("could not record the question for this step: {error}");
                    let _ = state
                        .rooms
                        .park(&run_id, db::FAILED, None, state.now() as i64, lease)
                        .await;
                    return RoomOutcome::Failed(message);
                }
                if !persist(state, doc, db::SUSPENDED, None, lease).await {
                    return RoomOutcome::LeaseLost;
                }
                // The product's review queue (S06 §3.8). This is best effort on purpose: the pause is already
                // recorded in `way_run_callbacks` and durable, and a database that has no `human_jobs` table (or a
                // product that will call `sync_run` later) must not fail the run over a queue row.
                //
                // A step the buyer answers is *not* a review job (S09 §3.6): it parks in the canvas for the person
                // who paid, and enqueuing a paid external reviewer for it would both pay a stranger and put the
                // buyer's own question in someone else's queue.
                let title = doc
                    .steps
                    .get(&coord)
                    .map(|record| record.label.clone())
                    .unwrap_or_default();
                if buyer_answered(engine, &coord) {
                    // Nothing to enqueue: the buyer answers it in the canvas.
                } else if let Err(error) = state
                    .rooms
                    .open_human_job(
                        &run_id,
                        &coord.raw_id,
                        &callback_id,
                        &title,
                        expires_at_ms.map(|ms| ms as i64),
                    )
                    .await
                {
                    eprintln!("room {run_id}: could not open a review job for step {}: {error}", coord.raw_id);
                }
                return RoomOutcome::Parked {
                    status: db::SUSPENDED.to_string(),
                    wake_at_ms: None,
                };
            }

            KernelAction::FlushCommitsAndFinish { commits } => {
                // Phase one: deliver every queued `commit: true` side effect. A commit that cannot
                // be delivered fails its step, which rolls the run back and refunds it — the money
                // is not released until this has succeeded.
                if let Some((coord, error)) = flush_commits(state, &commits).await {
                    match failed_step(
                        state,
                        engine,
                        doc,
                        room_id,
                        &coord,
                        "COMMIT_FAILED",
                        &error,
                        now,
                        lease,
                    )
                    .await
                    {
                        Ok(Some(outcome)) => return outcome,
                        Ok(None) => {}
                        Err(message) => return fail(state, &run_id, &message, lease).await,
                    }
                }
                // Phase two: the effects are out, so the run can be paid.
                let (net_margin_inr, dispute_window_hours) =
                    match engine.release_after_commit(doc, now) {
                        Ok(values) => values,
                        Err(error) => return fail(state, &run_id, &error.to_string(), lease).await,
                    };
                emit_span(
                    state,
                    &run_id,
                    "verify.gate",
                    vec![
                        ("result", "verified".to_string()),
                        ("commits", commits.len().to_string()),
                        ("net_margin_inr", format!("{net_margin_inr:.2}")),
                    ],
                    now,
                    state.now(),
                );
                let now = state.now() as i64;
                let outputs = public_outputs(doc);
                match state
                    .rooms
                    .save_room_state(
                        &run_id,
                        &doc.to_html(),
                        db::VERIFIED,
                        doc.revision as i64,
                        Some(&outputs.to_string()),
                        htn_core::escrow::locked_inr(doc),
                        htn_core::escrow::spent_inr(doc),
                        None,
                        now,
                        lease,
                    )
                    .await
                {
                    Ok(()) => {}
                    Err(error) if error.is_lease_lost() => return RoomOutcome::LeaseLost,
                    Err(error) => eprintln!("room {run_id}: could not record VERIFIED: {error}"),
                }
                if let Err(error) = state
                    .rooms
                    .park(&run_id, db::VERIFIED, None, now, lease)
                    .await
                {
                    if error.is_lease_lost() {
                        return RoomOutcome::LeaseLost;
                    }
                    eprintln!("room {run_id}: could not park after VERIFIED: {error}");
                }
                state.broadcast(crate::RunEvent {
                    kind: "room_verified".to_string(),
                    run_id: run_id.clone(),
                    revision: doc.revision,
                    status: db::VERIFIED.to_string(),
                    detail: json!({
                        "room_id": room_id,
                        "commits": commits.len(),
                        "net_margin_inr": net_margin_inr,
                        "dispute_window_hours": dispute_window_hours,
                    }),
                });
                return RoomOutcome::Verified;
            }

            KernelAction::RollbackAndFail {
                coord,
                message,
                refund_inr,
                ..
            } => {
                let now = state.now() as i64;
                match state
                    .rooms
                    .save_room_state(
                        &run_id,
                        &doc.to_html(),
                        db::ROLLED_BACK,
                        doc.revision as i64,
                        None,
                        htn_core::escrow::locked_inr(doc),
                        htn_core::escrow::spent_inr(doc),
                        Some(&message),
                        now,
                        lease,
                    )
                    .await
                {
                    Ok(()) => {}
                    Err(error) if error.is_lease_lost() => return RoomOutcome::LeaseLost,
                    Err(error) => eprintln!("room {run_id}: could not record ROLLED_BACK: {error}"),
                }
                if let Err(error) = state
                    .rooms
                    .park(&run_id, db::ROLLED_BACK, None, now, lease)
                    .await
                {
                    if error.is_lease_lost() {
                        return RoomOutcome::LeaseLost;
                    }
                    eprintln!("room {run_id}: could not park after ROLLED_BACK: {error}");
                }
                state.broadcast(crate::RunEvent {
                    kind: "room_failed".to_string(),
                    run_id: run_id.clone(),
                    revision: doc.revision,
                    status: db::ROLLED_BACK.to_string(),
                    detail: json!({ "room_id": room_id, "coord": coord.raw_id, "error": message, "refund_inr": refund_inr }),
                });
                return RoomOutcome::RolledBack(message);
            }

            KernelAction::Idle => {
                // The engine is idle for one of three reasons: the run verified, it rolled back,
                // or every remaining step is waiting on something outside this claim. Only the
                // last of those is a park — parking a rolled-back room is what made a failed room
                // claim itself forever.
                if doc.status == "VERIFIED" {
                    return RoomOutcome::Verified;
                }
                if doc.status == "ROLLED_BACK" {
                    return rollback(state, doc, room_id, lease).await;
                }
                if !persist(state, doc, db::RUNNING, None, lease).await {
                    return RoomOutcome::LeaseLost;
                }
                return RoomOutcome::Parked {
                    status: db::RUNNING.to_string(),
                    wake_at_ms: Some(now as i64 + config.poll_backoff_ms),
                };
            }
        }
    }

    // The claim ran out of transitions. Park it; the next claim continues from the document.
    let now = state.now() as i64;
    if !persist(state, doc, db::RUNNING, None, lease).await {
        return RoomOutcome::LeaseLost;
    }
    RoomOutcome::Parked {
        status: db::RUNNING.to_string(),
        wake_at_ms: Some(now + config.poll_backoff_ms),
    }
}

/// Persist the document. `false` means the fence no longer matches: the room belongs to another
/// worker, so the caller must stop writing and return `LeaseLost` rather than finish the run.
async fn persist(
    state: &AppState,
    doc: &mut BlackboardDoc,
    status: &str,
    error: Option<&str>,
    lease: &db::Lease,
) -> bool {
    let run_id = doc.run_id.clone();
    let _ = crate::runner::spill_large_fields(state, &run_id, doc).await;
    let now = state.now() as i64;
    let _ = state
        .db
        .save_cqrs_state(doc, None, None, "state_persisted", now)
        .await;
    let outputs = public_outputs(doc);
    match state
        .rooms
        .save_room_state(
            &doc.run_id,
            &doc.to_html(),
            status,
            doc.revision as i64,
            Some(&outputs.to_string()),
            htn_core::escrow::locked_inr(doc),
            htn_core::escrow::spent_inr(doc),
            error,
            now,
            lease,
        )
        .await
    {
        Ok(()) => true,
        Err(error) if error.is_lease_lost() => false,
        Err(error) => {
            // A database error is not a lost lease: the room is still ours, but the state did not
            // land. Say so loudly and keep going; the next checkpoint tries again.
            eprintln!("room {}: persist failed: {error}", doc.run_id);
            true
        }
    }
}

async fn fail(state: &AppState, run_id: &str, message: &str, lease: &db::Lease) -> RoomOutcome {
    let now = state.now() as i64;
    if let Ok(Some(row)) = state.rooms.load(run_id).await {
        let updated_html = match BlackboardDoc::from_html(&row.workspace_html) {
            Ok(mut doc) => {
                doc.status = "ROLLED_BACK".to_string();
                doc.to_html()
            }
            Err(_) => row.workspace_html.clone(),
        };
        match state
            .rooms
            .save_room_state(
                run_id,
                &updated_html,
                db::FAILED,
                row.current_revision,
                None,
                row.escrow_locked_inr.unwrap_or(0.0),
                row.escrow_spent_inr.unwrap_or(0.0),
                Some(message),
                now,
                lease,
            )
            .await
        {
            Ok(()) => {}
            Err(error) if error.is_lease_lost() => return RoomOutcome::LeaseLost,
            Err(error) => eprintln!("room {run_id}: could not record the failure: {error}"),
        }
    }
    if let Err(error) = state.rooms.park(run_id, db::FAILED, None, now, lease).await {
        if error.is_lease_lost() {
            return RoomOutcome::LeaseLost;
        }
        eprintln!("room {run_id}: could not park after a failure: {error}");
    }
    state.broadcast(crate::RunEvent {
        kind: "room_failed".to_string(),
        run_id: run_id.to_string(),
        revision: 0,
        status: db::FAILED.to_string(),
        detail: json!({ "error": message }),
    });
    // A child that failed before its first checkpoint still has a parent waiting for it. The
    // terminal path in `run_room` notifies, but this early exit does not go through it.
    if let Some(parent) = state
        .rooms
        .load(run_id)
        .await
        .ok()
        .flatten()
        .and_then(|row| row.parent_room_id)
    {
        let _ = state.rooms.wake(&parent, now).await;
        state.wake.notify_waiters();
    }
    RoomOutcome::Failed(message.to_string())
}

/// A step failed. `Ok(Some(RoomOutcome))` means the run rolled back and the caller must stop;
/// `Ok(None)` means the engine handled it (a fallback was taken, or `on_error: continue`).
#[allow(clippy::too_many_arguments)]
async fn failed_step(
    state: &AppState,
    engine: &mut Engine,
    doc: &mut BlackboardDoc,
    room_id: &str,
    coord: &StepCoord,
    code: &str,
    message: &str,
    now: u64,
    lease: &db::Lease,
) -> Result<Option<RoomOutcome>, String> {
    let outcome = engine.fail_step(doc, coord, code, message, now);
    flush_refutations(state, engine, &doc.run_id, room_id, lease).await;
    match outcome {
        Ok(Some(KernelAction::RollbackAndFail { .. })) => {
            Ok(Some(rollback(state, doc, room_id, lease).await))
        }
        Ok(_) => {
            if !persist(state, doc, db::RUNNING, Some(message), lease).await {
                return Ok(Some(RoomOutcome::LeaseLost));
            }
            Ok(None)
        }
        Err(error) => Err(error.to_string()),
    }
}

/// Apply the branches of a parallel batch that completed, then persist.
///
/// `complete_parallel_batch` is what keeps the write-conflict check (two branches writing one field
/// is a refused batch, not last-writer-wins) and what settles each branch's money. Calling it over
/// the subset that arrived is the point: a batch is not all-or-nothing for the document.
async fn apply_parallel_results(
    state: &AppState,
    engine: &mut Engine,
    doc: &mut BlackboardDoc,
    room_id: &str,
    results: Vec<(StepCoord, Value, f64)>,
    now: u64,
    lease: &db::Lease,
) -> Result<(), RoomOutcome> {
    if results.is_empty() {
        return Ok(());
    }
    let run_id = doc.run_id.clone();
    match engine.complete_parallel_batch(doc, results, now) {
        Ok(Some(KernelAction::RollbackAndFail { .. })) => {
            flush_refutations(state, engine, &run_id, room_id, lease).await;
            return Err(rollback(state, doc, room_id, lease).await);
        }
        Ok(_) => {}
        Err(error) => {
            return Err(fail(state, &run_id, &error.to_string(), lease).await);
        }
    }
    if !persist(state, doc, db::RUNNING, None, lease).await {
        return Err(RoomOutcome::LeaseLost);
    }
    Ok(())
}

/// Deliver every queued commit. `Some((coord, message))` is the first one that failed.
///
/// Sequential on purpose: a run's commits are few, and the first failure is the one a person needs
/// to see — reporting three failures for one cause is noise.
pub(crate) async fn flush_commits(
    state: &AppState,
    commits: &[htn_core::PendingCommit],
) -> Option<(StepCoord, String)> {
    for commit in commits {
        if let Err(error) = state
            .hal
            .commit(&commit.url, &commit.payload, &commit.idempotency_key)
            .await
        {
            return Some((commit.step_coord.clone(), error.to_string()));
        }
    }
    None
}

/// Emit one span (Slice 27): always persists a scrubbed `RunSpan` into `room_spans`
/// (fire-and-forget) so the Workspace waterfall works out of the box, and also forwards
/// to the configured OTLP collector when `OTEL_EXPORTER_OTLP_ENDPOINT` is set.
fn emit_span(
    state: &AppState,
    run_id: &str,
    name: &str,
    attributes: Vec<(&str, String)>,
    start_ms: u64,
    end_ms: u64,
) -> String {
    let trace = state.traces.get(run_id).unwrap_or_else(|| {
        let tid = htn_core::telemetry::deterministic_trace_id(run_id);
        let root_sid = htn_core::telemetry::deterministic_span_id(run_id, "root", 1, "room");
        crate::telemetry::TraceContext {
            trace_id: tid,
            parent_span_id: root_sid,
            request_id: None,
        }
    });

    let mut coord: Option<String> = None;
    let mut executor = "kernel".to_string();
    let mut harness: Option<String> = None;
    let mut label: Option<String> = None;
    let mut cost_inr = 0.0f64;
    let mut fuel_consumed = 0u64;
    let mut input_tokens = 0u64;
    let mut output_tokens = 0u64;
    let mut status = htn_core::telemetry::SpanStatus::Ok;
    let mut attrs = serde_json::Map::new();

    for (key, value) in &attributes {
        match *key {
            "coord" => coord = Some(value.clone()),
            "executor" => executor = value.clone(),
            "harness" if !value.is_empty() => harness = Some(value.clone()),
            "label" if !value.is_empty() => label = Some(value.clone()),
            "cost_inr" | "slice_inr" => cost_inr = value.parse::<f64>().unwrap_or(0.0),
            "fuel_consumed" => fuel_consumed = value.parse::<u64>().unwrap_or(0),
            "input_tokens" => input_tokens = value.parse::<u64>().unwrap_or(0),
            "output_tokens" => output_tokens = value.parse::<u64>().unwrap_or(0),
            "status" if value == "parked" || value == "suspended" || value == "waiting_human" => {
                status = htn_core::telemetry::SpanStatus::Parked;
            }
            "status" if value == "failed" || value == "error" || value == "rolled_back" => {
                status = htn_core::telemetry::SpanStatus::Error {
                    code: Some(value.to_ascii_uppercase()),
                    message: format!("{name}: {value}"),
                };
            }
            _ => {
                attrs.insert((*key).to_string(), serde_json::Value::String(value.clone()));
            }
        }
    }

    let span_id = htn_core::telemetry::deterministic_span_id(
        run_id,
        coord.as_deref().unwrap_or(name),
        1,
        &format!("{name}:{start_ms}:{end_ms}"),
    );

    let operation = if name == "room.claim" {
        "way.run".to_string()
    } else if name == "child_room.spawn" {
        "way.sub_procedure".to_string()
    } else if name == "verify.gate" {
        "way.verify".to_string()
    } else {
        htn_core::telemetry::RunSpan::default_operation_for(&executor, harness.as_deref()).to_string()
    };

    let mut run_span = htn_core::telemetry::RunSpan {
        trace_id: trace.trace_id.clone(),
        span_id: span_id.clone(),
        parent_span_id: Some(trace.parent_span_id.clone()),
        links: Vec::new(),
        room_id: run_id.to_string(),
        step_coord: coord,
        attempt: 1,
        executor,
        harness,
        operation,
        name: label.unwrap_or_else(|| name.to_string()),
        start_ms: start_ms as i64,
        end_ms: end_ms.max(start_ms) as i64,
        status,
        usage: htn_core::telemetry::SpanUsage {
            input_tokens,
            output_tokens,
            fuel_consumed,
            cost_inr,
            ..htn_core::telemetry::SpanUsage::default()
        },
        security: htn_core::telemetry::SpanSecurity::default(),
        attrs,
    };
    htn_core::telemetry::scrub_span(&mut run_span);

    if let Some(telemetry) = state.telemetry.as_ref() {
        telemetry.record_run_span(&run_span);
    }

    let rooms = state.rooms.clone();
    if tokio::runtime::Handle::try_current().is_ok() {
        tokio::spawn(async move {
            let _ = rooms.put_span(&run_span).await;
        });
    }

    span_id
}

/// What a finished tool job produced: its `output`, with the render's `artifacts` folded in so they
/// land on the blackboard (and therefore in the workspace and the canvas).
fn tool_output(value: &Value) -> Value {
    let output = value.get("output").cloned().unwrap_or(Value::Null);
    let Some(artifacts) = value.get("artifacts").filter(|artifacts| !artifacts.is_null()) else {
        return output;
    };
    match output {
        Value::Object(mut map) => {
            map.insert("artifacts".to_string(), artifacts.clone());
            Value::Object(map)
        }
        Value::Null => json!({ "artifacts": artifacts.clone() }),
        other => json!({ "result": other, "artifacts": artifacts.clone() }),
    }
}

/// Write the counterexamples the engine produced, then let it forget them.
///
/// A `.wasm` step's counterexample names the module that produced the value; without that, a proof
/// viewer has a number and no source. The digest comes from the module the host holds, so a remote
/// module the host never registered simply has no digest rather than a guessed one.
async fn flush_refutations(
    state: &AppState,
    engine: &mut Engine,
    run_id: &str,
    room_id: &str,
    _lease: &db::Lease,
) {
    let mut pending: Vec<htn_core::Refutation> = engine.pending_refutations().to_vec();
    if pending.is_empty() {
        return;
    }
    for refutation in &mut pending {
        if refutation.module_digest.is_some() {
            continue;
        }
        if let Ok(coord) = StepCoord::parse(&refutation.coord) {
            if let Some(step) = engine.step_def(&coord) {
                refutation.module_digest = state.hal.module_digest(&step.url);
            }
        }
    }
    match state
        .rooms
        .put_refutations(run_id, room_id, &pending, state.now() as i64)
        .await
    {
        Ok(()) => {
            engine.take_refutations();
        }
        // Not fatal: the run's outcome is already decided, and the evidence is kept on the engine
        // until a later flush succeeds rather than dropped on a transient database error.
        Err(error) => eprintln!(
            "room {run_id}: could not record {} refutation(s): {error}",
            pending.len()
        ),
    }
}

/// Record a rolled-back run: the document says `ROLLED_BACK`, the row says the same, and the room
/// holds no lease. This is the only place a rollback is written, so a room cannot be left claiming
/// to run after its document has already failed.
async fn rollback(
    state: &AppState,
    doc: &BlackboardDoc,
    room_id: &str,
    lease: &db::Lease,
) -> RoomOutcome {
    let now = state.now() as i64;
    let message = failure_message(doc);
    let refund_inr = htn_core::escrow::refunded_inr(doc);
    match state
        .rooms
        .save_room_state(
            &doc.run_id,
            &doc.to_html(),
            db::ROLLED_BACK,
            doc.revision as i64,
            None,
            htn_core::escrow::locked_inr(doc),
            htn_core::escrow::spent_inr(doc),
            Some(&message),
            now,
            lease,
        )
        .await
    {
        Ok(()) => {}
        Err(error) if error.is_lease_lost() => return RoomOutcome::LeaseLost,
        Err(error) => eprintln!(
            "room {}: could not record the rollback: {error}",
            doc.run_id
        ),
    }
    if let Err(error) = state
        .rooms
        .park(&doc.run_id, db::ROLLED_BACK, None, now, lease)
        .await
    {
        if error.is_lease_lost() {
            return RoomOutcome::LeaseLost;
        }
        eprintln!(
            "room {}: could not park after a rollback: {error}",
            doc.run_id
        );
    }
    state.broadcast(crate::RunEvent {
        kind: "room_failed".to_string(),
        run_id: doc.run_id.clone(),
        revision: doc.revision,
        status: db::ROLLED_BACK.to_string(),
        detail: json!({ "room_id": room_id, "error": message, "refund_inr": refund_inr }),
    });
    RoomOutcome::RolledBack(message)
}

/// The first failed step's message, which is what a person needs to see.
fn failure_message(doc: &BlackboardDoc) -> String {
    doc.steps
        .values()
        .find_map(|record| match &record.status {
            htn_core::StepStatus::Failed { message, .. } => Some(message.clone()),
            _ => None,
        })
        .unwrap_or_else(|| "the run rolled back".to_string())
}

/// Every field a reader outside the run may see. `PRIVATE` never leaves the room.
fn public_outputs(doc: &BlackboardDoc) -> Value {
    let mut out = serde_json::Map::new();
    for (key, field) in &doc.fields {
        if field.sensitivity == htn_core::Sensitivity::Private {
            continue;
        }
        out.insert(key.clone(), field.value.clone());
    }
    Value::Object(out)
}

/// Aborts a task when dropped, so a cancelled worker cannot leave a heartbeat renewing its lease.
struct AbortOnDrop(tokio::task::JoinHandle<()>);

impl Drop for AbortOnDrop {
    fn drop(&mut self) {
        self.0.abort();
    }
}

async fn heartbeat(
    rooms: Arc<dyn db::RoomStore>,
    run_id: String,
    lease: db::Lease,
    lease_ms: i64,
    stop: Arc<AtomicBool>,
) {
    let every = Duration::from_millis((lease_ms / 3).max(50) as u64);
    loop {
        tokio::time::sleep(every).await;
        if stop.load(Ordering::SeqCst) {
            return;
        }
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|elapsed| elapsed.as_millis() as i64)
            .unwrap_or(0);
        match rooms.renew_lease(&run_id, &lease, now, lease_ms).await {
            Ok(()) => {}
            Err(error) if error.is_lease_lost() => {
                // Name the loss. A worker that stops silently is the failure nobody can debug at
                // 3am: the log has to say which run, which worker, and which epoch it held.
                eprintln!("lease lost: {error}; stopping run {run_id}");
                stop.store(true, Ordering::SeqCst);
                return;
            }
            Err(error) => {
                // The database is unhappy, not the lease. Keep trying: giving up here would throw
                // away a room this worker still owns.
                eprintln!("room {run_id}: lease renewal failed: {error}");
            }
        }
    }
}

/// Call the room's webhook once, at a terminal state. Fire-and-forget: a webhook that is down must
/// not hold a worker or fail a run that already verified.
async fn notify(state: &AppState, row: &RoomRow, doc: &BlackboardDoc) {
    let Some(url) = row
        .webhook_url
        .as_deref()
        .filter(|url| !url.trim().is_empty())
    else {
        return;
    };
    let body = json!({
        "room_id": row.room_id(),
        "run_id": row.run_id,
        "status": doc.status,
        "revision": doc.revision,
        "outputs": public_outputs(doc),
        "escrow": {
            "locked_inr": htn_core::escrow::locked_inr(doc),
            "settled_inr": htn_core::escrow::settled_inr(doc),
        },
    });
    let client = state.hal.client().clone();
    let url = url.to_string();
    tokio::spawn(async move {
        let _ = client.post(&url).json(&body).send().await;
    });
}

/// The coordinate a suspended room is waiting on, if any. Used by the routes to name the step in a
/// `409`/`202` reply.
pub fn suspended_coord(doc: &BlackboardDoc) -> Option<StepCoord> {
    doc.steps
        .iter()
        .find(|(_, record)| matches!(record.status, htn_core::StepStatus::Suspended { .. }))
        .map(|(coord, _)| coord.clone())
}

// ==================================================================== child rooms

/// How long a parent waits before it re-checks a child that has not reported back.
///
/// The child's completion is what normally wakes the parent; this is the safety net for a wake that
/// was lost to a crash, and it is minutes rather than seconds because a parent that polls is a
/// parent burning a worker slot per second per child.
pub const CHILD_RECHECK_MS: i64 = 5 * 60 * 1000;

/// Spawn `coord`'s `[procedure]` step as a child room, or finish it if the child already has.
///
/// The order is the contract (S07 §3.2): slice the parent's budget first, persist the parent as
/// `WAITING_CHILD`, and only then create the child. A crash between the slice and the child leaves
/// the parent short with no child — recoverable, because the slice is an event and the retry is
/// idempotent per coord. Creating the child first would leave it running with money nobody moved.
#[allow(clippy::too_many_arguments)]
async fn spawn_child_room(
    state: &AppState,
    engine: &mut Engine,
    doc: &mut BlackboardDoc,
    row: &RoomRow,
    room_id: &str,
    caller: &str,
    coord: &StepCoord,
    url: &str,
    depth: u32,
    inputs: Value,
    budget_frame: &str,
    now: u64,
    lease: &db::Lease,
) -> Result<Option<RoomOutcome>, (String, String)> {
    // A child that already exists for this step decides the outcome. This is also the recovery
    // path: a restart, or a wake that arrived after the child finished.
    if let Ok(children) = state.rooms.children(room_id).await {
        if let Some(child) = children
            .into_iter()
            .find(|child| child.parent_coord.as_deref() == Some(coord.raw_id.as_str()))
        {
            return resume_from_child(state, engine, doc, room_id, &child, coord, now, lease).await;
        }
    }

    if depth > htn_core::engine::MAX_RECURSION_DEPTH {
        return Err(spawn_err(
            "RECURSION_DEPTH_EXCEEDED",
            format!(
                "depth {depth} is over the cap of {}",
                htn_core::engine::MAX_RECURSION_DEPTH
            ),
        ));
    }

    let (text, source) = resolve_child_document(state, caller, url)
        .await
        .map_err(|message| spawn_err("CHILD_DOCUMENT", message))?;
    // A cycle is a document that is already an ancestor of this room. Comparing the text is exact
    // and needs no registry: two procedures with the same body are the same procedure here.
    for ancestor in ancestor_chain(state, room_id).await {
        if ancestor.procedure_text.trim() == text.trim() {
            return Err(spawn_err(
                "RECURSION_CYCLE",
                format!(
                    "`{url}` is the document `{}` is already running",
                    ancestor.room_id()
                ),
            ));
        }
    }

    let child_wf = parse_for_path(&text, &source)
        .map_err(|e| spawn_err("CHILD_DOCUMENT", e.to_string()))?;
    let (child_procedure, child_goal, goal_text) = if child_wf.htn_type == HtnType::Goal {
        (child_wf, None, None)
    } else {
        match child_wf.implements.clone() {
            Some(reference) => {
                let (goal_text, goal_source) = resolve_implements(state, caller, &source, &reference)
                    .await
                    .map_err(|message| spawn_err("CHILD_GOAL", message))?;
                let goal = parse_for_path(&goal_text, &goal_source)
                    .map_err(|e| spawn_err("CHILD_GOAL", e.to_string()))?;
                if goal.htn_type != HtnType::Goal {
                    return Err(spawn_err(
                        "CHILD_GOAL",
                        format!("`{reference}` is a procedure, not a goal"),
                    ));
                }
                (child_wf, Some(goal), Some(goal_text))
            }
            None => (child_wf, None, None),
        }
    };

    // The sub-budget is the step's own cap, and the slice is idempotent per coord: a retried spawn
    // must not move the money twice.
    let amount = engine
        .step_def(coord)
        .map(|step| step.max_cost_inr)
        .unwrap_or(0.0);
    let already_sliced = doc.escrow_events.iter().any(|event| {
        matches!(event, EscrowEvent::SubBudgetSliced { child_frame, .. } if child_frame == &coord.raw_id)
    });
    if !already_sliced {
        // `prepare` held the step's own budget before the spawn. The slice *is* that hold: leaving
        // both would charge the parent twice, and the hold would never be settled because a
        // delegated step settles nothing.
        escrow::release_reservation(doc, &engine.frame_id, coord)
            .map_err(|e| spawn_err("CHILD_BUDGET", e.to_string()))?;
        escrow::slice_sub_budget(doc, &engine.frame_id, budget_frame, amount)
            .map_err(|e| spawn_err("CHILD_BUDGET", e.to_string()))?;
    }

    // The parent is short of `amount` before the child can spend it.
    if !persist(state, doc, db::WAITING_CHILD, None, lease).await {
        return Ok(Some(RoomOutcome::LeaseLost));
    }

    let id = uuid::Uuid::new_v4().to_string();
    let child_run_id = format!("run-{id}");
    let inputs_map: indexmap::IndexMap<String, Value> = match &inputs {
        Value::Object(map) => map.iter().map(|(k, v)| (k.clone(), v.clone())).collect(),
        _ => indexmap::IndexMap::new(),
    };
    let (mut child_engine, mut child_doc) = Engine::init_child_with_slice(
        &child_procedure,
        child_goal.as_ref(),
        inputs_map,
        &child_run_id,
        ParentLink {
            run_id: row.run_id.clone(),
            budget_frame: coord.raw_id.clone(),
        },
        depth,
        amount,
        now,
    )
    .map_err(|e| spawn_err("CHILD_DOCUMENT", e.to_string()))?;
    // A nested Way whose first step is the buyer's own intake runs without pausing when the parent
    // forwarded every required input (S10 §3.10): the child would otherwise wait for a form the
    // person already filled in the parent room. A checkpoint that declares nothing still pauses.
    crate::routes::auto_complete_intake(&mut child_engine, &mut child_doc, &child_procedure, now);
    // IFC across the spawn: a child's document is fresh, so its inputs would be `INTERNAL` by
    // default — and a `PRIVATE` value handed to a child would be laundered into a level that may
    // leave the machine. The child inherits the highest sensitivity the spawning step read, so the
    // taint follows the data instead of stopping at the room boundary.
    let inherited = inherited_sensitivity(doc, coord);
    let inherited_int = inherited_integrity(doc, coord);
    for field in child_doc.fields.values_mut() {
        if field.author == "input" {
            field.sensitivity = field.sensitivity.max(inherited);
            field.integrity = field.integrity.max(inherited_int);
        }
    }

    let child = RoomRow {
        run_id: child_run_id,
        procedure_text: text,
        goal_text,
        workspace_html: child_doc.to_html(),
        status: db::QUEUED.to_string(),
        hybrid: false,
        procedure_id: None,
        goal_uri: None,
        created_at_ms: now as i64,
        updated_at_ms: now as i64,
        room_id: Some(id),
        current_revision: child_doc.revision as i64,
        inputs_json: Some(serde_json::to_string(&inputs).unwrap_or_else(|_| "{}".to_string())),
        outputs_json: None,
        escrow_locked_inr: Some(amount),
        escrow_spent_inr: Some(0.0),
        lease_owner: None,
        lease_epoch: 0,
        lease_expires_at_ms: None,
        next_wake_at_ms: Some(now as i64),
        attempt_count: 0,
        last_error: None,
        webhook_url: None,
        owner_id: row.owner_id.clone(),
        tenant_id: row.tenant_id.clone(),
        parent_room_id: Some(room_id.to_string()),
        parent_coord: Some(coord.raw_id.clone()),
        goal_id: None,
        purchase_id: None,
    };
    // `create_child` is idempotent on `(parent, coord)`, so a retried spawn gets the row the first
    // attempt created rather than a second child funded by a second slice.
    let child = state
        .rooms
        .create_child(&child)
        .await
        .map_err(|e| spawn_err("CHILD_CREATE", e.to_string()))?;

    // A queued child is work for the pool right now.
    if child.status == db::QUEUED {
        state.wake.notify_waiters();
    }
    let spawn_span_id = emit_span(
        state,
        &row.run_id,
        "child_room.spawn",
        vec![
            ("coord", coord.raw_id.clone()),
            ("executor", "procedure".to_string()),
            ("depth", depth.to_string()),
            ("child_room_id", child.room_id().to_string()),
            ("slice_inr", format!("{amount:.2}")),
        ],
        now,
        state.now(),
    );
    // Slice 27: propagate parent's `trace_id` and `spawn_span_id` into the child room so
    // `L1 -> L2 -> L3` recursive runs stitch into one unified distributed trace.
    let parent_trace_id = state
        .traces
        .get(&row.run_id)
        .map(|t| t.trace_id)
        .unwrap_or_else(|| htn_core::telemetry::deterministic_trace_id(&row.run_id));
    state.traces.insert(
        &child.run_id,
        crate::telemetry::TraceContext {
            trace_id: parent_trace_id,
            parent_span_id: spawn_span_id,
            request_id: state.traces.get(&row.run_id).and_then(|t| t.request_id),
        },
    );

    Ok(Some(RoomOutcome::Parked {
        status: db::WAITING_CHILD.to_string(),
        wake_at_ms: Some(now as i64 + CHILD_RECHECK_MS),
    }))
}

/// Finish — or re-park — the parent's step from the child room's own row.
#[allow(clippy::too_many_arguments)]
async fn resume_from_child(
    state: &AppState,
    engine: &mut Engine,
    doc: &mut BlackboardDoc,
    room_id: &str,
    child: &RoomRow,
    coord: &StepCoord,
    now: u64,
    lease: &db::Lease,
) -> Result<Option<RoomOutcome>, (String, String)> {
    match child.status.as_str() {
        db::VERIFIED => {
            let output = child_output(child);
            let spent = child.escrow_spent_inr.unwrap_or(0.0);
            // `prepare` held the step's own budget before the spawn. The slice paid for the child,
            // so the hold goes back and the delegated completion settles nothing.
            escrow::release_reservation(doc, &engine.frame_id, coord)
                .map_err(|e| spawn_err("CHILD_OUTPUT", e.to_string()))?;
            match engine.complete_delegated_step(doc, coord, output, spent, now) {
                Ok(None) => {}
                Ok(Some(KernelAction::RollbackAndFail { .. })) => {
                    flush_refutations(state, engine, &doc.run_id, room_id, lease).await;
                    return Ok(Some(rollback(state, doc, room_id, lease).await));
                }
                Ok(Some(_)) => {}
                Err(error) => return Err(spawn_err("CHILD_OUTPUT", error.to_string())),
            }
            if !persist(state, doc, db::RUNNING, None, lease).await {
                return Ok(Some(RoomOutcome::LeaseLost));
            }
            Ok(None)
        }
        db::FAILED | db::ROLLED_BACK => {
            let message = child
                .last_error
                .clone()
                .unwrap_or_else(|| format!("the child room {} failed", child.room_id()));
            failed_step(
                state,
                engine,
                doc,
                room_id,
                coord,
                "CHILD_FAILED",
                &message,
                now,
                lease,
            )
            .await
            .map_err(|message| spawn_err("CHILD_FAILED", message))
        }
        // Still running, queued, or waiting on a person: the parent keeps waiting.
        _ => Ok(Some(RoomOutcome::Parked {
            status: db::WAITING_CHILD.to_string(),
            wake_at_ms: Some(now as i64 + CHILD_RECHECK_MS),
        })),
    }
}

/// The sensitivity a spawned child inherits: the highest the spawning step read.
///
/// A child's document is fresh, so its inputs are `INTERNAL` unless something says otherwise. This
/// is what says otherwise: the taint follows the data across the room boundary, so a `PRIVATE`
/// value cannot be laundered by handing it to a child that may send it out.
pub fn inherited_sensitivity(
    doc: &BlackboardDoc,
    coord: &StepCoord,
) -> htn_core::Sensitivity {
    doc.steps
        .get(coord)
        .map(|record| {
            record
                .reads
                .iter()
                .filter_map(|key| doc.fields.get(key).map(|field| field.sensitivity))
                .max()
                .unwrap_or(htn_core::Sensitivity::Public)
        })
        .unwrap_or(htn_core::Sensitivity::Public)
}

/// FIDES/CaMeL integrity inherited across a child Way spawn so untrusted taint cannot be
/// laundered by delegating to a nested Way.
pub fn inherited_integrity(
    doc: &BlackboardDoc,
    coord: &StepCoord,
) -> htn_core::Integrity {
    doc.steps
        .get(coord)
        .map(|record| {
            record
                .reads
                .iter()
                .filter_map(|key| doc.fields.get(key).map(|field| field.integrity))
                .max()
                .unwrap_or(htn_core::Integrity::Trusted)
        })
        .unwrap_or(htn_core::Integrity::Trusted)
}

/// True when the buyer answers this step, so it parks in the canvas instead of the review queue.
///
/// `- assignee: buyer` says it outright; the `human:self` / `human:quiz` / `human:practice` URL
/// spellings are the older way a document says the same thing (S09 §3.6).
pub fn buyer_answered(engine: &Engine, coord: &StepCoord) -> bool {
    let Some(step) = engine.step_def(coord) else {
        return false;
    };
    buyer_step(step)
}

/// The same rule against a parsed step, for a caller that has no engine yet (room creation).
pub fn buyer_step(step: &htn_core::parser::Step) -> bool {
    let assigned = step
        .assignee
        .as_deref()
        .map(|who| who.trim().eq_ignore_ascii_case("buyer"))
        .unwrap_or(false);
    let url = step.url.trim();
    assigned
        || url.starts_with("human:self")
        || url.starts_with("human:quiz")
        || url.starts_with("human:practice")
        || url.starts_with("htn://human/self")
        || url.starts_with("htn://human/quiz")
        || url.starts_with("htn://human/practice")
}

/// A refused spawn: the error code a step failure carries, and the sentence a person reads.
fn spawn_err(code: &str, message: impl Into<String>) -> (String, String) {
    (code.to_string(), message.into())
}

/// What a finished child produced: its persisted outputs, or its document's fields.
fn child_output(child: &RoomRow) -> Value {
    if let Some(text) = child.outputs_json.as_deref() {
        if let Ok(value) = serde_json::from_str::<Value>(text) {
            if value.is_object() {
                return value;
            }
        }
    }
    match BlackboardDoc::from_html(&child.workspace_html) {
        Ok(doc) => Value::Object(
            doc.fields
                .iter()
                .map(|(key, field)| (key.clone(), field.value.clone()))
                .collect(),
        ),
        Err(_) => Value::Object(serde_json::Map::new()),
    }
}

/// Extract `<id>` from a Kell procedure/Way URL (`https://kell.org.in/proc/<id>` or `/way/<id>`).
fn kell_way_id_of(url: &str) -> Option<&str> {
    let trimmed = url.trim().split(['?', '#']).next()?;
    let lower = trimmed.to_ascii_lowercase();
    let prefixes = [
        "https://kell.org.in/proc/",
        "https://www.kell.org.in/proc/",
        "http://kell.org.in/proc/",
        "http://www.kell.org.in/proc/",
        "https://kell.org.in/way/",
        "https://www.kell.org.in/way/",
        "http://kell.org.in/way/",
        "http://www.kell.org.in/way/",
    ];
    let prefix_len = prefixes
        .iter()
        .find(|p| lower.starts_with(**p))
        .map(|p| p.len())?;
    let id = trimmed[prefix_len..].trim_end_matches('/');
    if id.is_empty() || id.contains('/') || id.contains('\\') || id.contains("..") {
        None
    } else {
        Some(id)
    }
}

/// The document a child step names: a stored procedure or goal, a Kell Way URL, or a URL.
async fn resolve_child_document(
    state: &AppState,
    caller: &str,
    url: &str,
) -> Result<(String, String), String> {
    if let Some(id) = goal_id_of(url) {
        return state
            .hal
            .load_document(DbKind::Goal, caller, id)
            .await
            .map_err(|e| e.to_string())?
            .ok_or_else(|| format!("`{url}` is not available to this run"));
    }
    // `https://kell.org.in/way/<id>` resolves through the product's authenticated internal bridge so
    // paid/private creator prompts are never exposed on a public URL.
    if let Some(way_id) = kell_way_id_of(url) {
        let text = state
            .hal
            .fetch_way_document(way_id, caller)
            .await
            .map_err(|e| e.to_string())?;
        return Ok((text, url.to_string()));
    }
    // `db://procedures/<id>` is a stored document: use the direct DB store when present, otherwise
    // fall back to the authenticated Way bridge so legacy documents keep running on a DB-less kernel.
    if htn_runtime_native::adapters::db::is_db_url(url) {
        let (kind, id) = htn_runtime_native::adapters::db::parse_step(url)
            .map_err(|e| e.to_string())?;
        if state.hal.has_store() {
            return state
                .hal
                .load_document(kind, caller, &id)
                .await
                .map_err(|e| e.to_string())?
                .ok_or_else(|| format!("`{url}` is not available to this run"));
        }
        if kind == DbKind::Procedure {
            let text = state
                .hal
                .fetch_way_document(&id, caller)
                .await
                .map_err(|e| e.to_string())?;
            return Ok((text, url.to_string()));
        }
        return state
            .hal
            .load_document(kind, caller, &id)
            .await
            .map_err(|e| e.to_string())?
            .ok_or_else(|| format!("`{url}` is not available to this run"));
    }
    let text = state
        .hal
        .fetch_document(url)
        .await
        .map_err(|e| e.to_string())?;
    Ok((text, url.to_string()))
}

/// Resolve a procedure's `implements:` to the goal's text.
async fn resolve_implements(
    state: &AppState,
    caller: &str,
    source: &str,
    reference: &str,
) -> Result<(String, String), String> {
    if let Some(id) = goal_id_of(reference) {
        return state
            .hal
            .load_document(DbKind::Goal, caller, id)
            .await
            .map_err(|e| e.to_string())?
            .ok_or_else(|| format!("CHILD_GOAL: `{reference}` is not available to this run"));
    }
    let url = if reference.starts_with("http://") || reference.starts_with("https://") {
        reference.to_string()
    } else {
        // A sibling of the document that named it, which is how a file-backed procedure points at
        // the goal next to it.
        match source.rsplit_once('/') {
            Some((dir, _)) => format!("{dir}/{reference}"),
            None => {
                return Err(format!(
                    "CHILD_GOAL: `{reference}` cannot be resolved from `{source}`"
                ))
            }
        }
    };
    let text = state.hal.fetch_document(&url).await.map_err(|e| e.to_string())?;
    Ok((text, url))
}

/// `goal:<id>` or the legacy `goal://<id>`.
fn goal_id_of(url: &str) -> Option<&str> {
    let rest = url
        .strip_prefix("goal://")
        .or_else(|| url.strip_prefix("goal:"))?;
    let id = rest.trim_start_matches('/').trim();
    if id.is_empty() {
        None
    } else {
        Some(id)
    }
}

/// This room and its ancestors, nearest first. The bound is the recursion cap, so a corrupted
/// parent pointer cannot make the walk run forever.
async fn ancestor_chain(state: &AppState, room_id: &str) -> Vec<RoomRow> {
    let mut chain = Vec::new();
    let mut cursor = Some(room_id.to_string());
    while let Some(id) = cursor {
        if chain.len() > htn_core::engine::MAX_RECURSION_DEPTH as usize + 1 {
            break;
        }
        let Some(row) = state.rooms.load(&id).await.ok().flatten() else {
            break;
        };
        cursor = row.parent_room_id.clone();
        chain.push(row);
    }
    chain
}
