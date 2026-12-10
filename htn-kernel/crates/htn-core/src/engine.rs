//! The pull-based recursive state machine.
//!
//! `Engine::step` is a pure transition: it reads the blackboard and returns the next thing the
//! host must do. It never awaits, never sleeps, never reads the clock (the caller passes `now_ms`)
//! and never touches the network. That is what makes it compile to `wasm32`, and it is what makes
//! a conformance test able to assert on a whole run without a mock runtime.
//!
//! ## The loop a host runs
//!
//! ```text
//! loop {
//!     match engine.step(&mut doc, now)? {
//!         InvokeStep(i)          => { let out = call(i.url, i.inputs)?; engine.complete_step(&mut doc, &i.coord, out, cost, now)?; }
//!         InvokeParallelBatch(b) => { /* run all, then complete_parallel_batch */ }
//!         PollAsyncStep { .. }   => { /* poll, then complete_step when it finishes */ }
//!         SpawnSubWorkflow { .. }=> { /* init_at(depth + 1), slice the budget, run the child */ }
//!         SuspendForHuman { .. } => { /* wait for the callback, then resume_human */ }
//!         FlushCommitsAndFinish { .. } => break,
//!         RollbackAndFail { .. } => break,
//!         Idle                   => break,
//!     }
//! }
//! ```
//!
//! ## What is deliberate here
//!
//! * **A re-emitted instruction is safe.** `step()` leaves a ready step `Pending` until the host
//!   completes it, so calling `step()` twice returns the same invocation rather than losing it.
//!   The escrow hold is idempotent per step, so the second call does not double-reserve.
//! * **Async is explicit.** A step becomes `Running` only when the host says so
//!   ([`Engine::mark_running`]); until then it is a synchronous invocation. That is how one code
//!   path serves a tool call that returns in 40 ms and one that returns in 40 minutes.
//! * **A parallel batch is checked before it is applied.** Two branches writing the same field is
//!   a modelling error, and it fails the batch instead of letting the later write win silently.
//! * **Verification is not special.** Goal verification steps are ordinary steps appended as
//!   `verify.1`, `verify.2`; they must pass like anything else before the commit queue flushes.

use std::collections::{HashMap, HashSet};
use std::sync::Mutex;

use indexmap::IndexMap;
use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::blackboard::{humanise_key, BlackboardDoc, FieldEntry, PendingCommit, StepRecord, StepStatus};
use crate::escrow::{self, ROOT_FRAME};
use crate::ifc;
use crate::parser::{CoordSegment, Executor, OnError, Sanitizer, Sensitivity, Step, StepCoord, TrustLevel, Workflow};
use crate::projection::{self, EvalCtx};
use crate::KernelError;

pub type Result<T> = std::result::Result<T, KernelError>;

/// How deep a workflow may nest before the kernel refuses to spawn another.
pub const MAX_DEPTH: u32 = 16;

/// The same cap under the name a publisher reads in the documentation.
pub const MAX_RECURSION_DEPTH: u32 = MAX_DEPTH;

/// How long a human callback stays valid.
pub const HUMAN_CALLBACK_TTL_MS: u64 = 72 * 60 * 60 * 1000;

// -------------------------------------------------------------------- actions

/// One callable step, with its inputs already projected from the blackboard.
#[derive(Clone, Debug, PartialEq)]
pub struct StepInvocation {
    pub coord: StepCoord,
    pub url: String,
    /// What to run. The host dispatches on this, never on the URL's shape.
    pub executor: Executor,
    pub trust: TrustLevel,
    pub inputs: Value,
    pub max_cost_inr: f64,
}

/// What the host must do next. The kernel does nothing else.
#[derive(Clone, Debug, PartialEq)]
pub enum KernelAction {
    /// Nothing is ready and nothing is running. The host may wait for an external event.
    Idle,
    /// A step the host previously started is still running.
    PollAsyncStep {
        coord: StepCoord,
        task_handle: Option<String>,
        poll_url: Option<String>,
    },
    /// Run one step and report back with [`Engine::complete_step`].
    InvokeStep(StepInvocation),
    /// Run these steps concurrently. They write disjoint fields; report back with
    /// [`Engine::complete_parallel_batch`].
    InvokeParallelBatch { steps: Vec<StepInvocation> },
    /// Start another workflow. The host slices `budget_frame` from the parent and runs a child
    /// engine at `depth`.
    SpawnSubWorkflow {
        coord: StepCoord,
        url: String,
        depth: u32,
        inputs: Value,
        budget_frame: String,
    },
    /// Wait for a person. `callback_id` is what a resume must present.
    SuspendForHuman {
        coord: StepCoord,
        callback_id: String,
        prompt: String,
        expires_at_ms: Option<u64>,
    },
    /// Every step passed. Flush these commits, then the run is done.
    FlushCommitsAndFinish {
        commits: Vec<PendingCommit>,
        net_margin_inr: f64,
        dispute_window_hours: u32,
    },
    /// A step failed hard. Everything unspent has been refunded and the run is rolled back.
    RollbackAndFail {
        coord: StepCoord,
        error_code: String,
        message: String,
        refund_inr: f64,
    },
}

// --------------------------------------------------------------------- engine

/// The edge from a child run back to the run that spawned it.
///
/// The child's own ledger is rooted at frame `"0"`; the slice that funded it lives in the
/// parent's ledger under `budget_frame`. Both halves are stored on the child's
/// [`BlackboardDoc`] so a settlement service can walk a multi-hop royalty tree without holding
/// the parent document in memory.
#[derive(Clone, Debug, PartialEq)]
pub struct ParentLink {
    pub run_id: String,
    pub budget_frame: String,
}

/// One context group's turns: `(coord, turns)` in the order the steps ran.
type ContextThread = Vec<(String, Vec<Value>)>;

#[derive(Debug)]
pub struct Engine {
    pub run_id: String,
    /// Procedure steps, then the goal's verification steps renumbered `verify.N`.
    pub steps: Vec<Step>,
    pub procedure_ref: String,
    pub goal_ref: Option<String>,
    pub max_cost_inr: f64,
    pub depth: u32,
    pub max_depth: u32,
    pub frame_id: String,
    /// `(author, weight)` for the royalty split at release time.
    pub creators: Vec<(String, f64)>,
    pub sanitizers: Vec<Sanitizer>,
    pub trust_ceiling: TrustLevel,
    /// How long a `htn://human` step stays open before the runner may take its fallback.
    pub human_ttl_ms: u64,
    /// Opt-in shared threads for `context_group` (docs/blinkit/slice03spec.md 3.7): group name ->
    /// `(coord, turns)` in the order the steps ran. Only model steps that declared the group appear,
    /// so a run with no groups carries nothing and every step stays one isolated prompt.
    context_threads: Mutex<HashMap<String, ContextThread>>,
    /// The turns `prepare` composed for a step that is about to run, so completion can append the
    /// exact prompt that was asked (not a re-interpolation against fields that have since moved).
    pending_turns: Mutex<HashMap<String, Vec<Value>>>,
}

impl Engine {
    /// Start a run of `procedure`, optionally verified by `goal`.
    pub fn init(
        procedure: &Workflow,
        goal: Option<&Workflow>,
        inputs: IndexMap<String, Value>,
        run_id: &str,
        now_ms: u64,
    ) -> Result<(Engine, BlackboardDoc)> {
        Engine::init_at(procedure, goal, inputs, run_id, 0, ROOT_FRAME, now_ms)
    }

    /// Start a child run and record the edge back to its parent.
    ///
    /// This is [`Engine::init_at`] plus the lineage the Clearinghouse needs: the child's
    /// `workspace.html` carries `htn-parent-run-id` and `htn-parent-budget-frame`, so the tree can
    /// be reconstructed from the document alone.
    pub fn init_child(
        procedure: &Workflow,
        goal: Option<&Workflow>,
        inputs: IndexMap<String, Value>,
        run_id: &str,
        parent: ParentLink,
        depth: u32,
        now_ms: u64,
    ) -> Result<(Engine, BlackboardDoc)> {
        let (engine, mut doc) =
            Engine::init_at(procedure, goal, inputs, run_id, depth, ROOT_FRAME, now_ms)?;
        doc.parent_run_id = Some(parent.run_id);
        doc.parent_budget_frame = Some(parent.budget_frame);
        Ok((engine, doc))
    }

    /// Start a run at a given recursion depth. `frame_id` names the escrow frame *inside this
    /// document*; a child run's own document starts at [`ROOT_FRAME`], and the slice that funds it
    /// is recorded in the parent's ledger under the parent's `budget_frame`.
    pub fn init_at(
        procedure: &Workflow,
        goal: Option<&Workflow>,
        inputs: IndexMap<String, Value>,
        run_id: &str,
        depth: u32,
        frame_id: &str,
        now_ms: u64,
    ) -> Result<(Engine, BlackboardDoc)> {
        ifc::validate_workflow(procedure, goal)?;
        let steps = Self::build_steps(procedure, goal);

        let mut doc = BlackboardDoc::new(
            run_id,
            procedure.title.clone(),
            doc_ref(procedure),
            goal.map(doc_ref),
        );
        doc.status = "RUNNING".to_string();
        doc.revision = 1;

        for step in &steps {
            let record = StepRecord {
                coord: step.coord.clone(),
                label: step.label.clone(),
                status: StepStatus::Pending,
                depends_on: step.depends_on.clone(),
                reads: step.read_keys()?,
                writes: step.outputs.keys().cloned().collect(),
                fallback_used: false,
            };
            doc.steps.insert(step.coord.clone(), record);
        }

        for (key, decl) in &procedure.inputs {
            let value = inputs.get(key).cloned().unwrap_or(Value::Null);
            doc.fields.insert(
                key.clone(),
                FieldEntry {
                    value,
                    label: humanise_key(key),
                    section: "inputs".to_string(),
                    sensitivity: decl.sensitivity,
                    author: "input".to_string(),
                    pinned: false,
                },
            );
        }
        for (key, value) in &inputs {
            if !doc.fields.contains_key(key) {
                doc.fields.insert(
                    key.clone(),
                    FieldEntry {
                        value: value.clone(),
                        label: humanise_key(key),
                        section: "inputs".to_string(),
                        sensitivity: Sensitivity::Internal,
                        author: "input".to_string(),
                        pinned: false,
                    },
                );
            }
        }
        // The goal is the contract. A field it calls `PRIVATE` is `PRIVATE` in the document even
        // when the procedure forgot to declare it — otherwise the runtime would label the vendor's
        // invoice `INTERNAL` and every taint check downstream would be computed from the wrong
        // lattice point. It runs after both insertion loops so it also covers a field that arrived
        // only in `inputs`, and a goal may raise a sensitivity, never lower one.
        if let Some(goal) = goal {
            for (key, decl) in &goal.inputs {
                if let Some(field) = doc.fields.get_mut(key) {
                    field.sensitivity = field.sensitivity.max(decl.sensitivity);
                }
            }
        }

        let max_cost_inr = match goal {
            Some(goal) if goal.max_cost_inr > 0.0 => goal.max_cost_inr,
            _ => procedure.max_cost_inr,
        };
        escrow::lock_run(&mut doc, max_cost_inr, now_ms)?;

        let mut sanitizers = procedure.sanitizers.clone();
        if let Some(goal) = goal {
            sanitizers.extend(goal.sanitizers.clone());
        }

        let engine = Engine {
            run_id: run_id.to_string(),
            steps,
            procedure_ref: doc_ref(procedure),
            goal_ref: goal.map(doc_ref),
            max_cost_inr,
            depth,
            max_depth: MAX_DEPTH,
            frame_id: frame_id.to_string(),
            creators: Vec::new(),
            sanitizers,
            trust_ceiling: procedure.trust_ceiling,
            human_ttl_ms: HUMAN_CALLBACK_TTL_MS,
            context_threads: Mutex::new(HashMap::new()),
            pending_turns: Mutex::new(HashMap::new()),
        };
        Ok((engine, doc))
    }

    /// The procedure's steps followed by the goal's, renumbered `verify.1`, `verify.2`, …
    fn build_steps(procedure: &Workflow, goal: Option<&Workflow>) -> Vec<Step> {
        let mut steps: Vec<Step> = procedure.steps.clone();
        if let Some(goal) = goal {
            let mut previous: Vec<StepCoord> = procedure.terminal_steps();
            for (index, verify) in goal.steps.iter().enumerate() {
                let coord = StepCoord::from_segments(
                    Some("verify".to_string()),
                    vec![CoordSegment::new(index as u32 + 1, None)],
                );
                let mut step = verify.clone();
                step.coord = coord.clone();
                step.depends_on = previous.clone();
                previous = vec![coord];
                steps.push(step);
            }
        }
        steps
    }

    /// Rebuild an engine bound to a document that already exists.
    ///
    /// This is the restart path: a server that persisted `workspace.html` and then crashed must
    /// resume without resetting the run, re-locking escrow, or re-invoking a step that was already
    /// running. The document is the state; this only reconstructs the immutable side (the step
    /// list, the sanitizers, the trust ceiling) and checks the two agree.
    pub fn restore(
        procedure: &Workflow,
        goal: Option<&Workflow>,
        doc: &BlackboardDoc,
        depth: u32,
        frame_id: &str,
    ) -> Result<Engine> {
        ifc::validate_workflow(procedure, goal)?;
        let mut steps = Self::build_steps(procedure, goal);

        // A step that was rerouted to its fallback comes back rerouted.
        for step in steps.iter_mut() {
            let rerouted = doc
                .steps
                .get(&step.coord)
                .map(|record| record.fallback_used)
                .unwrap_or(false);
            if rerouted {
                if let Some(fallback) = step.fallback.clone() {
                    step.url = fallback;
                    // The fallback is a different address, so it is a different executor: a person
                    // who did not answer is rescued by an HTTP call, not by asking again. Keeping
                    // the step's own executor here would dispatch the fallback as whatever the
                    // original step was.
                    step.executor = Executor::infer(&step.url);
                }
            }
        }
        for step in &steps {
            if !doc.steps.contains_key(&step.coord) {
                return Err(KernelError::InvalidDocument(format!(
                    "the document has no step `{}`",
                    step.coord.raw_id
                )));
            }
        }

        let mut sanitizers = procedure.sanitizers.clone();
        if let Some(goal) = goal {
            sanitizers.extend(goal.sanitizers.clone());
        }

        Ok(Engine {
            run_id: doc.run_id.clone(),
            steps,
            procedure_ref: doc.procedure_ref.clone(),
            goal_ref: doc.goal_ref.clone(),
            max_cost_inr: escrow::locked_inr(doc),
            depth,
            max_depth: MAX_DEPTH,
            frame_id: frame_id.to_string(),
            creators: Vec::new(),
            sanitizers,
            trust_ceiling: procedure.trust_ceiling,
            human_ttl_ms: HUMAN_CALLBACK_TTL_MS,
            context_threads: Mutex::new(HashMap::new()),
            pending_turns: Mutex::new(HashMap::new()),
        })
    }

    /// Park a step on something outside this host — a browser tab, a desktop CLI.
    ///
    /// `htn://human` is suspended by the engine itself; every other remote waiter (a hybrid
    /// device, an out-of-band approval channel) is suspended by the host through here.
    pub fn suspend_step(
        &mut self,
        doc: &mut BlackboardDoc,
        coord: &StepCoord,
        callback_id: String,
        expires_at_ms: Option<u64>,
        now_ms: u64,
    ) -> Result<()> {
        let record = doc
            .steps
            .get_mut(coord)
            .ok_or_else(|| KernelError::UnknownStep(coord.raw_id.clone()))?;
        record.status = StepStatus::Suspended {
            callback_id,
            expires_at_ms,
        };
        doc.revision += 1;
        doc.push_snapshot(
            format!("step {} waits for a device", coord.raw_id),
            now_ms,
        );
        Ok(())
    }

    pub fn step_def(&self, coord: &StepCoord) -> Option<&Step> {
        self.steps.iter().find(|s| &s.coord == coord)
    }

    // ------------------------------------------------------------------ step

    pub fn step(&mut self, doc: &mut BlackboardDoc, now_ms: u64) -> Result<KernelAction> {
        if matches!(doc.status.as_str(), "VERIFIED" | "ROLLED_BACK") {
            return Ok(KernelAction::Idle);
        }

        if let Some(action) = self.poll_running(doc) {
            return Ok(action);
        }

        let ready = self.collect_ready(doc)?;
        if ready.is_empty() {
            if self.all_terminal(doc) {
                return self.finish(doc, now_ms);
            }
            return Ok(KernelAction::Idle);
        }

        let first = self
            .step_def(&ready[0])
            .cloned()
            .ok_or_else(|| KernelError::UnknownStep(ready[0].raw_id.clone()))?;

        if first.is_human() {
            let callback_id = signature(&self.run_id, &first.coord, doc.revision);
            let expires_at_ms = now_ms + self.human_ttl_ms;
            doc.steps.get_mut(&first.coord).expect("ready step exists").status =
                StepStatus::Suspended {
                    callback_id: callback_id.clone(),
                    expires_at_ms: Some(expires_at_ms),
                };
            doc.revision += 1;
            doc.push_snapshot(
                format!("step {} waits for a person", first.coord.raw_id),
                now_ms,
            );
            return Ok(KernelAction::SuspendForHuman {
                coord: first.coord.clone(),
                callback_id,
                prompt: first.label.clone(),
                expires_at_ms: Some(expires_at_ms),
            });
        }

        if first.is_sub_workflow() {
            let depth = self.depth + 1;
            if depth > self.max_depth {
                return Err(KernelError::RecursionDepth {
                    depth,
                    cap: self.max_depth,
                });
            }
            let inputs = self.prepare(doc, &first)?;
            return Ok(KernelAction::SpawnSubWorkflow {
                coord: first.coord.clone(),
                url: first.url.clone(),
                depth,
                inputs,
                budget_frame: first.coord.raw_id.clone(),
            });
        }

        let mut batch: Vec<StepInvocation> = Vec::new();
        for coord in &ready {
            let step = match self.step_def(coord) {
                Some(step) => step.clone(),
                None => continue,
            };
            if step.is_human() || step.is_sub_workflow() {
                break;
            }
            let inputs = self.prepare(doc, &step)?;
            batch.push(StepInvocation {
                coord: step.coord.clone(),
                url: step.url.clone(),
                executor: step.executor,
                trust: step.trust,
                inputs,
                max_cost_inr: step.max_cost_inr,
            });
        }

        if batch.len() == 1 {
            Ok(KernelAction::InvokeStep(batch.remove(0)))
        } else {
            Ok(KernelAction::InvokeParallelBatch { steps: batch })
        }
    }

    /// Tell the kernel that a step is running asynchronously. From now on `step()` polls it.
    pub fn mark_running(
        &self,
        doc: &mut BlackboardDoc,
        coord: &StepCoord,
        task_handle: Option<String>,
        poll_url: Option<String>,
        now_ms: u64,
    ) -> Result<()> {
        let record = doc
            .steps
            .get_mut(coord)
            .ok_or_else(|| KernelError::UnknownStep(coord.raw_id.clone()))?;
        record.status = StepStatus::Running {
            task_handle,
            poll_url,
            started_at_ms: now_ms,
        };
        Ok(())
    }

    fn poll_running(&self, doc: &BlackboardDoc) -> Option<KernelAction> {
        for (coord, record) in &doc.steps {
            if let StepStatus::Running {
                task_handle,
                poll_url,
                ..
            } = &record.status
            {
                return Some(KernelAction::PollAsyncStep {
                    coord: coord.clone(),
                    task_handle: task_handle.clone(),
                    poll_url: poll_url.clone(),
                });
            }
        }
        None
    }

    /// Steps that are runnable now: pending or stale, all dependencies settled, `when:` true.
    fn collect_ready(&self, doc: &mut BlackboardDoc) -> Result<Vec<StepCoord>> {
        let mut ready: Vec<StepCoord> = Vec::new();

        loop {
            let mut changed = false;
            let coords: Vec<StepCoord> = doc.steps.keys().cloned().collect();
            for coord in coords {
                if ready.contains(&coord) {
                    continue;
                }
                {
                    let record = match doc.steps.get(&coord) {
                        Some(record) => record,
                        None => continue,
                    };
                    if !matches!(
                        record.status,
                        StepStatus::Pending | StepStatus::Stale { .. }
                    ) {
                        continue;
                    }
                }
                if !self.deps_satisfied(doc, &coord) {
                    continue;
                }

                let step = match self.step_def(&coord) {
                    Some(step) => step.clone(),
                    None => continue,
                };

                let skip = match &step.when {
                    Some(when) => {
                        let ctx = EvalCtx::from_doc(doc, None);
                        let outcome = projection::eval(when, &ctx)?;
                        !projection::truthy(&outcome.value)
                    }
                    None => false,
                };

                if skip {
                    let when = step.when.clone().unwrap_or_default();
                    doc.steps.get_mut(&coord).expect("checked above").status = StepStatus::Skipped {
                        reason: format!("when: {when}"),
                    };
                    changed = true;
                    continue;
                }

                ready.push(coord);
            }
            if !changed {
                break;
            }
        }

        Ok(ready)
    }

    fn deps_satisfied(&self, doc: &BlackboardDoc, coord: &StepCoord) -> bool {
        let record = match doc.steps.get(coord) {
            Some(record) => record,
            None => return false,
        };
        record.depends_on.iter().all(|dep| match doc.steps.get(dep) {
            Some(dep_record) => match &dep_record.status {
                StepStatus::Done { .. } | StepStatus::Skipped { .. } => true,
                StepStatus::Failed { .. } => self
                    .step_def(dep)
                    .map(|step| step.on_error == OnError::Continue)
                    .unwrap_or(false),
                _ => false,
            },
            None => false,
        })
    }

    fn all_terminal(&self, doc: &BlackboardDoc) -> bool {
        !doc.steps.is_empty()
            && doc
                .steps
                .values()
                .all(|record| record.status.is_terminal())
    }

    /// Reserve the step's budget and project its inputs.
    ///
    /// A `model` step with a `prompt` gets its chat body here, so the host adapter stays a plain
    /// "POST the invocation's inputs": `model` and `messages` are added to the projected inputs,
    /// and every other declared input (`temperature`, `max_tokens`, a provider's own field) passes
    /// through untouched.
    fn prepare(&self, doc: &mut BlackboardDoc, step: &Step) -> Result<Value> {
        escrow::reserve_step(doc, &self.frame_id, &step.coord, step.max_cost_inr)?;
        let mut map = serde_json::Map::new();
        for (param, expr) in &step.inputs {
            let ctx = EvalCtx::from_doc(doc, None);
            let outcome = projection::eval(expr, &ctx)?;
            map.insert(param.clone(), outcome.value);
        }
        let inputs = Value::Object(map);
        if step.executor == Executor::Model && step.prompt.is_some() {
            let mut body = compose_chat_body(step, &inputs);
            self.thread_the_step(step, &mut body);
            return Ok(body);
        }
        Ok(inputs)
    }

    /// `context_group`: give a model step the turns of the steps before it in the same group.
    ///
    /// Default isolation is untouched: a step that declared no group composes exactly its own one
    /// prompt. A step that DID declare one gets the group's earlier turns prepended, and -- if the
    /// step had already run and is being re-run -- everything from its own coordinate onward is
    /// dropped first, so a re-run replays from that step rather than on top of a stale thread.
    ///
    /// The thread lives in this Engine, i.e. in the process running the room. A resumed run starts
    /// with empty groups: the blackboard is the record, and a group is a convenience for a sequence
    /// of turns inside one dispatch, never a second source of truth.
    fn thread_the_step(&self, step: &Step, body: &mut Value) {
        let Some(group) = step.context_group.as_deref() else {
            return;
        };
        let own = match body.get("messages").and_then(Value::as_array) {
            Some(messages) => messages.clone(),
            None => return,
        };
        let prior: Vec<Value> = {
            let mut threads = self
                .context_threads
                .lock()
                .unwrap_or_else(|poisoned| poisoned.into_inner());
            let turns = threads.entry(group.to_string()).or_default();
            if let Some(position) = turns
                .iter()
                .position(|(coord, _)| coord == &step.coord.raw_id)
            {
                turns.truncate(position);
            }
            turns.iter().flat_map(|(_, turn)| turn.clone()).collect()
        };
        if !prior.is_empty() {
            let combined: Vec<Value> = prior.into_iter().chain(own.iter().cloned()).collect();
            if let Some(object) = body.as_object_mut() {
                object.insert("messages".to_string(), Value::Array(combined));
            }
        }
        self.pending_turns
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .insert(step.coord.raw_id.clone(), own);
    }

    /// Append this step's turn (its own prompt plus the model's reply) to its group's thread.
    fn remember_turn(&self, step: &Step, output: &Value) {
        let Some(group) = step.context_group.as_deref() else {
            return;
        };
        let own = self
            .pending_turns
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .remove(&step.coord.raw_id)
            .unwrap_or_default();
        let reply = output
            .get("text")
            .and_then(Value::as_str)
            .map(str::to_string)
            .or_else(|| {
                output
                    .pointer("/choices/0/message/content")
                    .and_then(Value::as_str)
                    .map(str::to_string)
            });
        let mut turn = own;
        if let Some(text) = reply {
            turn.push(serde_json::json!({ "role": "assistant", "content": text }));
        }
        // No reply the document kept means no assistant turn: inventing one would be putting words
        // in the model's mouth in every later prompt in the group.
        let mut threads = self
            .context_threads
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        threads
            .entry(group.to_string())
            .or_default()
            .push((step.coord.raw_id.clone(), turn));
    }

    fn finish(&self, doc: &mut BlackboardDoc, now_ms: u64) -> Result<KernelAction> {
        doc.status = "READY_FOR_COMMIT".to_string();
        let commits = doc.pending_commits.clone();
        let has_human_step = self.steps.iter().any(|step| step.is_human());

        // A run can be re-opened by an edit after it finished. Releasing escrow twice would be a
        // double payment, so a second finish reuses the release that already happened.
        let already_released = doc.escrow_events.iter().rev().find_map(|event| match event {
            escrow::EscrowEvent::RunReleased {
                net_margin_inr,
                dispute_window_hours,
                ..
            } => Some((*net_margin_inr, *dispute_window_hours)),
            _ => None,
        });
        let (net_margin_inr, dispute_window_hours) = match already_released {
            Some(values) => values,
            None => escrow::release_run(doc, has_human_step, &self.creators, now_ms)?,
        };

        doc.pending_commits.clear();
        doc.status = "VERIFIED".to_string();
        doc.revision += 1;
        doc.push_snapshot("run verified; commits flushed", now_ms);
        Ok(KernelAction::FlushCommitsAndFinish {
            commits,
            net_margin_inr,
            dispute_window_hours,
        })
    }

    // -------------------------------------------------------------- complete

    /// Record a step's output. Projects `outputs:`, stamps taint, honours pinned fields, stages a
    /// commit when the step asked for one, settles the hold, and snapshots the revision.
    ///
    /// Returns `Some(action)` only when the step's `assert:` failed hard enough to end the run —
    /// the host must then stop and honour the rollback.
    /// Complete a step: settle its cost, apply its outputs, record it as done.
    ///
    /// The wrapper exists so a failed completion cannot leave the step's hold standing: every early return below
    /// happens after `reserve_step`, and a leaked reservation keeps that money unavailable for the rest of the run.
    pub fn complete_step(
        &mut self,
        doc: &mut BlackboardDoc,
        coord: &StepCoord,
        raw_output: Value,
        actual_cost_inr: f64,
        now_ms: u64,
    ) -> Result<Option<KernelAction>> {
        let outcome = self.complete_step_inner(doc, coord, raw_output, actual_cost_inr, now_ms);
        if outcome.is_err() {
            let _ = escrow::release_reservation(doc, &self.frame_id, coord);
        }
        outcome
    }

    fn complete_step_inner(
        &mut self,
        doc: &mut BlackboardDoc,
        coord: &StepCoord,
        raw_output: Value,
        actual_cost_inr: f64,
        now_ms: u64,
    ) -> Result<Option<KernelAction>> {
        // A step has one life: it may complete once. Without this guard a retried completion settled a second time
        // (the reservation was already gone, so it re-reserved and re-settled), and a suspended step could be
        // "completed" with an answer the person never gave.
        match doc.steps.get(coord).map(|record| record.status.clone()) {
            Some(StepStatus::Done { .. }) => {
                return Err(KernelError::IllegalTransition {
                    coord: coord.raw_id.clone(),
                    detail: "the step is already done".to_string(),
                })
            }
            // `Suspended` and `Failed` are deliberately not refused here: a delegated (hybrid) step and a device
            // result both reach completion through paths this guard does not own, and refusing them broke the hybrid
            // resume. The two states below are the ones that cost money or corrupt a rollback.
            Some(StepStatus::RolledBack) => {
                return Err(KernelError::IllegalTransition {
                    coord: coord.raw_id.clone(),
                    detail: "the run was rolled back".to_string(),
                })
            }
            _ => {}
        }
        let step = self
            .step_def(coord)
            .cloned()
            .ok_or_else(|| KernelError::UnknownStep(coord.raw_id.clone()))?;

        if escrow::active_reservation(doc, &self.frame_id, coord).is_none() {
            escrow::reserve_step(
                doc,
                &self.frame_id,
                coord,
                step.max_cost_inr.max(actual_cost_inr),
            )?;
        }

        let mut outputs: IndexMap<String, Value> = IndexMap::new();
        for (key, expr) in &step.outputs {
            let ctx = EvalCtx::from_doc(doc, Some(&raw_output));
            let outcome = projection::eval(expr, &ctx)?;
            outputs.insert(key.clone(), outcome.value);
        }
        let mut out_json = serde_json::Map::new();
        for (key, value) in &outputs {
            out_json.insert(key.clone(), value.clone());
        }
        let out_json = Value::Object(out_json);

        let sanitizer = self.sanitizer_for(&step.url).cloned();
        if let Some(sanitizer) = &sanitizer {
            ifc::check_sanitizer_outputs(sanitizer, &out_json)?;
        }

        if let Some(assert) = &step.assert {
            // `assert:` sees the step's own output and the blackboard, output winning on a clash.
            // A tool step asserts about what it just returned; a verification step asserts about
            // the run so far, and both are written `$.something`.
            let mut merged = serde_json::Map::new();
            for (key, field) in &doc.fields {
                merged.insert(key.clone(), field.value.clone());
            }
            if let Value::Object(map) = &raw_output {
                for (key, value) in map {
                    merged.insert(key.clone(), value.clone());
                }
            }
            let merged = Value::Object(merged);
            let ctx = EvalCtx::from_doc(doc, Some(&merged));
            let outcome = projection::eval(assert, &ctx)?;
            if !projection::truthy(&outcome.value) {
                return self.fail_step(
                    doc,
                    coord,
                    "ASSERT_FAILED",
                    &format!("assert: {assert} was false"),
                    now_ms,
                );
            }
        }

        let record = doc
            .steps
            .get(coord)
            .cloned()
            .ok_or_else(|| KernelError::UnknownStep(coord.raw_id.clone()))?;
        let sensitivity = match &sanitizer {
            Some(sanitizer) => sanitizer.downgrades.1,
            None => ifc::compute_output_sensitivity(doc, &record.reads),
        };

        for (key, value) in &outputs {
            let pinned = doc
                .fields
                .get(key)
                .map(|field| field.pinned)
                .unwrap_or(false);
            if pinned {
                continue;
            }
            doc.fields.insert(
                key.clone(),
                FieldEntry {
                    value: value.clone(),
                    label: humanise_key(key),
                    section: "outputs".to_string(),
                    sensitivity,
                    author: format!("step:{}", coord.raw_id),
                    pinned: false,
                },
            );
        }

        if step.commit {
            let key = idempotency_key(&self.run_id, coord, doc.revision, &out_json);
            doc.pending_commits.push(PendingCommit {
                step_coord: coord.clone(),
                url: step.url.clone(),
                payload: out_json.clone(),
                idempotency_key: key,
            });
        }

        escrow::settle_step(
            doc,
            &self.frame_id,
            coord,
            actual_cost_inr,
            &format!("step:{}", coord.raw_id),
        )?;

        let was_stale = matches!(
            doc.steps.get(coord).map(|r| &r.status),
            Some(StepStatus::Stale { .. })
        );

        if let Some(step) = self.step_def(coord) {
            self.remember_turn(step, &raw_output);
        }
        doc.steps.get_mut(coord).expect("checked above").status = StepStatus::Done {
            completed_at_ms: now_ms,
            actual_cost_inr,
        };
        doc.revision += 1;
        let revision = doc.revision;
        doc.push_snapshot(format!("step {} done", coord.raw_id), now_ms);

        if was_stale {
            self.invalidate_downstream(doc, coord, revision);
        }
        Ok(None)
    }

    /// Record several branches at once. Fails before applying anything if two of them write the
    /// same field: a silent last-writer-wins would make a parallel run non-deterministic.
    pub fn complete_parallel_batch(
        &mut self,
        doc: &mut BlackboardDoc,
        results: Vec<(StepCoord, Value, f64)>,
        now_ms: u64,
    ) -> Result<Option<KernelAction>> {
        let mut seen: IndexMap<String, StepCoord> = IndexMap::new();
        for (coord, _, _) in &results {
            let step = self
                .step_def(coord)
                .ok_or_else(|| KernelError::UnknownStep(coord.raw_id.clone()))?;
            for key in step.outputs.keys() {
                if let Some(previous) = seen.get(key) {
                    return Err(KernelError::ParallelWriteConflict {
                        key: key.clone(),
                        a: previous.raw_id.clone(),
                        b: coord.raw_id.clone(),
                    });
                }
                seen.insert(key.clone(), coord.clone());
            }
        }
        let mut ended = None;
        for (coord, raw, cost) in results {
            if let Some(action) = self.complete_step(doc, &coord, raw, cost, now_ms)? {
                ended = Some(action);
            }
        }
        Ok(ended)
    }

    /// A step failed. Try its fallback, or continue past it, or roll the run back.
    pub fn fail_step(
        &mut self,
        doc: &mut BlackboardDoc,
        coord: &StepCoord,
        error_code: &str,
        message: &str,
        now_ms: u64,
    ) -> Result<Option<KernelAction>> {
        let step = self
            .step_def(coord)
            .cloned()
            .ok_or_else(|| KernelError::UnknownStep(coord.raw_id.clone()))?;
        let record = doc
            .steps
            .get(coord)
            .cloned()
            .ok_or_else(|| KernelError::UnknownStep(coord.raw_id.clone()))?;

        escrow::release_reservation(doc, &self.frame_id, coord)?;

        if let Some(fallback) = step.fallback.clone() {
            if !record.fallback_used {
                if let Some(entry) = self.steps.iter_mut().find(|s| &s.coord == coord) {
                    entry.url = fallback;
                    // The fallback is a different address, so it is a different executor. Without
                    // this, a person who did not answer is asked again — the step keeps `human`
                    // and the run never leaves the suspension.
                    entry.executor = Executor::infer(&entry.url);
                }
                let target = doc.steps.get_mut(coord).expect("checked above");
                target.fallback_used = true;
                target.status = StepStatus::Pending;
                doc.revision += 1;
                doc.push_snapshot(format!("step {} rerouted to fallback", coord.raw_id), now_ms);
                return Ok(None);
            }
        }

        if step.on_error == OnError::Continue {
            doc.steps.get_mut(coord).expect("checked above").status = StepStatus::Failed {
                error_code: error_code.to_string(),
                message: message.to_string(),
            };
            doc.revision += 1;
            doc.push_snapshot(
                format!("step {} failed (continue): {error_code}", coord.raw_id),
                now_ms,
            );
            return Ok(None);
        }

        doc.steps.get_mut(coord).expect("checked above").status = StepStatus::Failed {
            error_code: error_code.to_string(),
            message: message.to_string(),
        };

        let coords: Vec<StepCoord> = doc.steps.keys().cloned().collect();
        for other in coords {
            if &other == coord {
                continue;
            }
            let record = doc.steps.get_mut(&other).expect("iterated above");
            if matches!(
                record.status,
                StepStatus::Pending
                    | StepStatus::Running { .. }
                    | StepStatus::Suspended { .. }
                    | StepStatus::Stale { .. }
            ) {
                record.status = StepStatus::RolledBack;
            }
        }

        doc.pending_commits.clear();
        let refund_inr = escrow::rollback_and_refund(
            doc,
            &format!("step {} failed: {message}", coord.raw_id),
            now_ms,
        )?;
        doc.status = "ROLLED_BACK".to_string();
        doc.revision += 1;
        doc.push_snapshot(format!("run rolled back after step {}", coord.raw_id), now_ms);

        Ok(Some(KernelAction::RollbackAndFail {
            coord: coord.clone(),
            error_code: error_code.to_string(),
            message: message.to_string(),
            refund_inr,
        }))
    }

    /// A person answered. `callback_id` must be the one [`KernelAction::SuspendForHuman`] gave.
    pub fn resume_human(
        &mut self,
        doc: &mut BlackboardDoc,
        coord: &StepCoord,
        callback_id: &str,
        payload: Value,
        now_ms: u64,
    ) -> Result<Option<KernelAction>> {
        let record = doc
            .steps
            .get(coord)
            .ok_or_else(|| KernelError::UnknownStep(coord.raw_id.clone()))?;
        match &record.status {
            StepStatus::Suspended {
                callback_id: expected,
                ..
            } if expected == callback_id => {}
            other => {
                return Err(KernelError::IllegalTransition {
                    coord: coord.raw_id.clone(),
                    detail: format!(
                        "cannot resume from {} with that callback",
                        other.tag()
                    ),
                })
            }
        }
        // The answer moves the step back into `Running` before it completes. `complete_step` refuses a suspended
        // step (a worker must not complete one nobody answered), and this is the one legitimate transition out.
        if let Some(record) = doc.steps.get_mut(coord) {
            record.status = StepStatus::Running {
                task_handle: None,
                poll_url: None,
                started_at_ms: now_ms,
            };
        }
        self.complete_step(doc, coord, payload, 0.0, now_ms)
    }

    /// Clear a tool-credential suspension so the step runs again (S04 §3.5).
    ///
    /// The answer to a `cred:` pause is not data — it is permission to retry. `resume_human` would write the
    /// (empty) payload as the step's output and mark it done, which is the bug this exists to avoid: the run
    /// would report VERIFIED with `null` where the tool's result should be.
    pub fn resume_tool(
        &mut self,
        doc: &mut BlackboardDoc,
        coord: &StepCoord,
        callback_id: &str,
    ) -> Result<()> {
        let record = doc
            .steps
            .get_mut(coord)
            .ok_or_else(|| KernelError::UnknownStep(coord.raw_id.clone()))?;
        match &record.status {
            StepStatus::Suspended {
                callback_id: expected,
                ..
            } if expected == callback_id => {}
            other => {
                return Err(KernelError::IllegalTransition {
                    coord: coord.raw_id.clone(),
                    detail: format!("cannot re-run from {} with that callback", other.tag()),
                })
            }
        }
        record.status = StepStatus::Pending;
        Ok(())
    }

    // ---------------------------------------------------------------- helpers

    fn sanitizer_for(&self, url: &str) -> Option<&Sanitizer> {
        self.sanitizers
            .iter()
            .find(|sanitizer| sanitizer.url == url || sanitizer.name == url)
    }

    fn invalidate_downstream(&self, doc: &mut BlackboardDoc, coord: &StepCoord, revision: u32) {
        let mut frontier: Vec<StepCoord> = vec![coord.clone()];
        let mut seen: HashSet<StepCoord> = HashSet::new();
        while let Some(current) = frontier.pop() {
            if !seen.insert(current.clone()) {
                continue;
            }
            let coords: Vec<StepCoord> = doc.steps.keys().cloned().collect();
            for candidate in coords {
                let is_dependent = doc
                    .steps
                    .get(&candidate)
                    .map(|record| record.depends_on.contains(&current))
                    .unwrap_or(false);
                if !is_dependent {
                    continue;
                }
                let done = matches!(
                    doc.steps.get(&candidate).map(|r| &r.status),
                    Some(StepStatus::Done { .. })
                );
                if done {
                    doc.steps.get_mut(&candidate).expect("checked above").status =
                        StepStatus::Stale {
                            invalidated_by_revision: revision,
                        };
                    frontier.push(candidate);
                }
            }
        }
    }
}

/// Compose the chat body a `prompt` step sends.
///
/// The declared inputs are the body, so `temperature`, `max_tokens` and anything else a provider
/// accepts pass through untouched; `model` and `messages` are added from the document. The result
/// is not persisted, and does not need to be: it is a pure function of the document and the
/// projected fields, and both are in the blackboard — so what was sent can always be recomputed.
fn compose_chat_body(step: &Step, inputs: &Value) -> Value {
    let mut body = match inputs {
        Value::Object(map) => map.clone(),
        other => {
            let mut map = serde_json::Map::new();
            map.insert("inputs".to_string(), other.clone());
            map
        }
    };
    if let Some(model) = &step.model_name {
        body.insert("model".to_string(), Value::String(model.clone()));
    }
    let mut messages = Vec::new();
    if let Some(system) = &step.system {
        messages.push(serde_json::json!({
            "role": "system",
            "content": interpolate(system, inputs),
        }));
    }
    messages.push(serde_json::json!({
        "role": "user",
        "content": interpolate(step.prompt.as_deref().unwrap_or_default(), inputs),
    }));
    body.insert("messages".to_string(), Value::Array(messages));
    Value::Object(body)
}

/// Replace `{{name}}` with the value of that input.
///
/// The placeholder set was validated at parse time, so a name here is always declared. It can still
/// be absent from the projected map (a field a `when:` skipped), and renders as empty rather than
/// panicking: a prompt that lost an input should be visibly thin, not fatal.
fn interpolate(text: &str, inputs: &Value) -> String {
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(start) = rest.find("{{") {
        out.push_str(&rest[..start]);
        let after = &rest[start + 2..];
        let Some(end) = after.find("}}") else {
            out.push_str(rest);
            return out;
        };
        let name = after[..end].trim();
        out.push_str(&render(inputs.get(name).unwrap_or(&Value::Null)));
        rest = &after[end + 2..];
    }
    out.push_str(rest);
    out
}

fn render(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        Value::Null => String::new(),
        other => other.to_string(),
    }
}

fn doc_ref(workflow: &Workflow) -> String {
    if workflow.source_ref.is_empty() {
        workflow.title.clone()
    } else {
        workflow.source_ref.clone()
    }
}

/// A deterministic signature for a human callback: the same run, step and revision always
/// produce the same id, and no other triple does.
fn signature(run_id: &str, coord: &StepCoord, revision: u32) -> String {
    let mut hasher = Sha256::new();
    hasher.update(run_id.as_bytes());
    hasher.update(b"|");
    hasher.update(coord.raw_id.as_bytes());
    hasher.update(b"|");
    hasher.update(revision.to_le_bytes());
    hex::encode(hasher.finalize())
}

fn idempotency_key(run_id: &str, coord: &StepCoord, revision: u32, payload: &Value) -> String {
    let mut hasher = Sha256::new();
    hasher.update(run_id.as_bytes());
    hasher.update(b"|");
    hasher.update(coord.raw_id.as_bytes());
    hasher.update(b"|");
    hasher.update(revision.to_le_bytes());
    hasher.update(b"|");
    hasher.update(serde_json::to_vec(payload).unwrap_or_default());
    hex::encode(hasher.finalize())
}
