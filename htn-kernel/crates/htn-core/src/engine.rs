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
use crate::escrow::{self, EscrowEvent, ROOT_FRAME};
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
    /// Every step passed and nothing has been paid out yet. The host executes these commits, then
    /// calls [`Engine::release_after_commit`] — which is the point of the two-phase shape: a commit
    /// that cannot be delivered must fail the run *before* the creator is paid.
    FlushCommitsAndFinish { commits: Vec<PendingCommit> },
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
    /// Counterexamples produced since the host last drained them. A refutation is evidence, so it is
    /// kept until the host has written it to `step_refutations` — including for a step that failed
    /// with `on_error: continue` or took a fallback, where no rollback happens to carry it.
    pending_refutations: Vec<crate::refutation::Refutation>,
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
        Self::init_at_with_budget(procedure, goal, inputs, run_id, depth, frame_id, now_ms, None)
    }

    /// Start a child room whose root frame is exactly the slice its parent moved to it.
    ///
    /// The parent already paid: `escrow::slice_sub_budget` took the money out of the parent's frame
    /// before the child row existed. Locking the child at its own document's `max_cost_inr` instead
    /// would let it spend money nobody moved, so the slice *is* the child's budget — no more, and
    /// (because the child can only settle against what it locked) no less.
    #[allow(clippy::too_many_arguments)]
    pub fn init_child_with_slice(
        procedure: &Workflow,
        goal: Option<&Workflow>,
        inputs: IndexMap<String, Value>,
        run_id: &str,
        parent: ParentLink,
        depth: u32,
        slice_inr: f64,
        now_ms: u64,
    ) -> Result<(Engine, BlackboardDoc)> {
        let (engine, mut doc) = Self::init_at_with_budget(
            procedure,
            goal,
            inputs,
            run_id,
            depth,
            ROOT_FRAME,
            now_ms,
            Some(slice_inr),
        )?;
        doc.parent_run_id = Some(parent.run_id);
        doc.parent_budget_frame = Some(parent.budget_frame);
        Ok((engine, doc))
    }

    /// The body of both constructors: `budget_inr` overrides the document's own `max_cost_inr`, and
    /// is how a child room is funded by its parent's slice.
    #[allow(clippy::too_many_arguments)]
    pub fn init_at_with_budget(
        procedure: &Workflow,
        goal: Option<&Workflow>,
        inputs: IndexMap<String, Value>,
        run_id: &str,
        depth: u32,
        frame_id: &str,
        now_ms: u64,
        budget_inr: Option<f64>,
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
            let oh = BlackboardDoc::value_sha256(&value);
            doc.fields.insert(
                key.clone(),
                FieldEntry {
                    value,
                    label: humanise_key(key),
                    section: "inputs".to_string(),
                    sensitivity: decl.sensitivity,
                    integrity: crate::parser::Integrity::Trusted,
                    author: "input".to_string(),
                    pinned: false,
                    media_type: Some("text/plain".to_string()),
                    origin: Some("kell:input".to_string()),
                    partial: false,
                    output_hash: Some(oh),
                },
            );
        }
        for (key, value) in &inputs {
            if !doc.fields.contains_key(key) {
                let oh = BlackboardDoc::value_sha256(value);
                doc.fields.insert(
                    key.clone(),
                    FieldEntry {
                        value: value.clone(),
                        label: humanise_key(key),
                        section: "inputs".to_string(),
                        sensitivity: Sensitivity::Internal,
                        integrity: crate::parser::Integrity::Trusted,
                        author: "input".to_string(),
                        pinned: false,
                        media_type: Some("text/plain".to_string()),
                        origin: Some("kell:input".to_string()),
                        partial: false,
                        output_hash: Some(oh),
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

        let max_cost_inr = match budget_inr {
            Some(slice) => slice,
            None => match goal {
                Some(goal) if goal.max_cost_inr > 0.0 => goal.max_cost_inr,
                _ => procedure.max_cost_inr,
            },
        };
        doc.depth = depth;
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
            pending_refutations: Vec::new(),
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
            pending_refutations: Vec::new(),
        })
    }

    /// The counterexamples this engine has produced since the last drain.
    ///
    /// The host writes them to `step_refutations`. They are held on the engine rather than on the
    /// document because a refutation is evidence the *host* persists, and the document's HTML
    /// rendering has no place for it.
    pub fn pending_refutations(&self) -> &[crate::refutation::Refutation] {
        &self.pending_refutations
    }

    /// Forget the counterexamples after the host has written them.
    pub fn take_refutations(&mut self) -> Vec<crate::refutation::Refutation> {
        std::mem::take(&mut self.pending_refutations)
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
                // Do not block independent ready siblings behind a human or sub-workflow step.
                continue;
            }
            let inputs = match self.prepare(doc, &step) {
                Ok(inputs) => inputs,
                Err(err) => {
                    // Transactional batch preparation: release any reservations already taken by
                    // earlier siblings in this batch so no holds are leaked.
                    for prev in &batch {
                        let _ = escrow::release_reservation(doc, &self.frame_id, &prev.coord);
                    }
                    return Err(err);
                }
            };
            let effective_url = if step.url.trim().is_empty() {
                step.locator.clone().unwrap_or_default()
            } else {
                step.url.clone()
            };
            batch.push(StepInvocation {
                coord: step.coord.clone(),
                url: effective_url,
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
        // A step whose budget was delegated to a child room has no hold of its own: the slice is
        // the money, and re-reserving on every wake would fail against a frame the slice emptied.
        let delegated = doc.escrow_events.iter().any(|event| {
            matches!(event, EscrowEvent::SubBudgetSliced { child_frame, .. } if child_frame == &step.coord.raw_id)
        });
        if !delegated {
            escrow::reserve_step(doc, &self.frame_id, &step.coord, step.max_cost_inr)?;
        }
        let mut map = serde_json::Map::new();
        for (param, expr) in &step.inputs {
            let ctx = EvalCtx::from_doc(doc, None);
            let outcome = projection::eval(expr, &ctx)?;
            // `$.seed_doc_text?` with nothing uploaded is absent, not `null`: sending the key would
            // hand a model or a tool a null it has no instruction for, and `{{seed_doc_text}}` in a
            // prompt already renders as empty (`interpolate`).
            if projection::is_optional(expr) && absent(&outcome.value) {
                continue;
            }
            map.insert(param.clone(), outcome.value);
        }
        let inputs = Value::Object(map);
        let sweep_items = if let Some(sweep_expr) = step.sweep.as_deref() {
            let ctx = EvalCtx::from_doc(doc, None);
            let sweep_val = match projection::eval(sweep_expr, &ctx) {
                Ok(outcome) if !absent(&outcome.value) => outcome.value,
                Ok(_) | Err(KernelError::UnknownPath(_)) => {
                    resolve_sweep_from_step_outputs(doc, sweep_expr)
                        .ok_or_else(|| KernelError::UnknownPath(sweep_expr.to_string()))?
                }
                Err(err) => return Err(err),
            };
            Some(extract_sweep_items(&sweep_val))
        } else {
            None
        };
        let mut final_inputs = if step.executor == Executor::Model {
            // A model step always composes a chat body: `prompt` is the explicit instruction, and
            // without one the step's goal (its label) is the instruction.
            let mut body = compose_chat_body(step, &inputs);
            self.thread_the_step(step, &mut body);
            body
        } else {
            inputs
        };
        if let Some(items) = sweep_items {
            if let Some(obj) = final_inputs.as_object_mut() {
                obj.insert("__htn_sweep_items".to_string(), Value::Array(items));
            }
        }
        // Slice 21 §3 D: compute per-step IFC sandbox zone (`deny_all` for Private reads, `public_only` otherwise).
        let read_keys = step.read_keys().unwrap_or_default();
        let sandbox_zone = crate::ifc::step_sandbox_zone(doc, &read_keys);
        if let Some(obj) = final_inputs.as_object_mut() {
            obj.insert(
                "__htn_sandbox_zone".to_string(),
                Value::String(sandbox_zone.as_zone_str().to_string()),
            );
            obj.insert(
                "__htn_sandbox_network".to_string(),
                Value::String(sandbox_zone.as_network_str().to_string()),
            );
            // Audit RT-F4: bind human callback tokens to the live document revision instead of 0.
            obj.insert(
                "__htn_revision".to_string(),
                Value::Number(serde_json::Number::from(doc.revision)),
            );
            // Slice 31 #3: forward declarative fallback chain (`[model][A | B]` / `[tool][A | B]`)
            // so NativeHal can fail over immediately across circuit-broken endpoints.
            if !step.fallback_urls.is_empty() {
                obj.insert(
                    "__htn_fallback_urls".to_string(),
                    Value::Array(
                        step.fallback_urls
                            .iter()
                            .cloned()
                            .map(Value::String)
                            .collect(),
                    ),
                );
            }
            // Slice 21 §3 A: first-class `- locator:` forwarding across all executors.
            // Also forward a dynamic intake `locator` field from the blackboard (or a `bb:sha256/<64hex>`
            // URI embedded in `step_1` human/agent intake) when the step has no static `- locator:`.
            let extract_bb_uri = |s: &str| -> Option<String> {
                let idx = s.find("bb:sha256/")?;
                let rest = &s[idx + "bb:sha256/".len()..];
                let hex: String = rest
                    .chars()
                    .take_while(|c| c.is_ascii_hexdigit())
                    .collect();
                if hex.len() == 64 {
                    Some(format!("bb:sha256/{hex}"))
                } else {
                    None
                }
            };
            let resolved_locator: Option<String> = step
                .locator
                .as_deref()
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(str::to_string)
                .or_else(|| {
                    doc.fields
                        .get("locator")
                        .and_then(|f| f.value.as_str())
                        .map(str::trim)
                        .filter(|s| !s.is_empty())
                        .map(str::to_string)
                })
                .or_else(|| {
                    doc.fields
                        .get("step_1")
                        .and_then(|f| f.value.as_str())
                        .and_then(extract_bb_uri)
                });
            if let Some(loc) = resolved_locator {
                obj.insert("__htn_locator".to_string(), Value::String(loc.clone()));
                if step.executor == Executor::Python {
                    obj.entry("locator".to_string())
                        .or_insert_with(|| Value::String(loc));
                }
            }
            // Slice 22 §3 E: Level-0 Progressive Disclosure — inject IFC-scoped workspace index
            // and compact recent commit log (pushed strictly at tail on Model prompts for KV-cache).
            let max_sens = match sandbox_zone {
                crate::ifc::SandboxZone::DenyAll => Sensitivity::Private,
                crate::ifc::SandboxZone::PublicOnly => Sensitivity::Internal,
            };
            if !doc.workspace_tree.is_empty() {
                let mut ws_index = serde_json::Map::new();
                for (path, entry) in &doc.workspace_tree {
                    if entry.sensitivity <= max_sens {
                        ws_index.insert(
                            path.clone(),
                            serde_json::json!({
                                "uri": entry.uri,
                                "size_bytes": entry.size_bytes,
                                "mime": entry.mime,
                            }),
                        );
                    }
                }
                if !ws_index.is_empty() {
                    obj.insert("__htn_workspace_files".to_string(), Value::Object(ws_index));
                    obj.insert(
                        "__htn_workspace_tree_hash".to_string(),
                        Value::String(doc.scoped_tree_hash(max_sens)),
                    );
                }
            }
            let commit_log = doc.recent_commit_log_scoped(5, max_sens);
            if !commit_log.is_empty() {
                obj.insert("__htn_commit_log".to_string(), Value::Array(commit_log));
            }
        }
        // Slice 21 §3 B.2: harness selection. Explicit `none` stays on direct gateway; otherwise
        // explicit harness, `- locator:` on a model step, or `HTN_MODEL_DEFAULT_SANDBOX=on` routes
        // through the run's warm `pi` sandbox.
        let explicit_harness = step
            .harness
            .as_deref()
            .map(str::trim)
            .filter(|h| !h.is_empty());
        let default_sandbox_on = std::env::var("HTN_MODEL_DEFAULT_SANDBOX")
            .ok()
            .map(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "on" | "1" | "true" | "yes"))
            .unwrap_or(false);
        let resolved_harness: Option<String> = match explicit_harness {
            Some(h) if h.eq_ignore_ascii_case("none") => None,
            Some(h) => Some(h.to_string()),
            None if step.executor == Executor::Model
                && (step.locator.is_some() || default_sandbox_on) =>
            {
                Some("auto".to_string())
            }
            None => None,
        };
        if let Some(harness) = resolved_harness {
            if let Some(obj) = final_inputs.as_object_mut() {
                obj.insert("__htn_harness".to_string(), Value::String(harness));
            }
        }
        Ok(final_inputs)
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
        let history = threads.entry(group.to_string()).or_default();
        history.push((step.coord.raw_id.clone(), turn));
        // Slice 33.1: Bound context_group history to the last 6 turns to prevent O(K^2) token growth.
        const MAX_CONTEXT_GROUP_TURNS: usize = 6;
        if history.len() > MAX_CONTEXT_GROUP_TURNS {
            let drain_n = history.len() - MAX_CONTEXT_GROUP_TURNS;
            history.drain(0..drain_n);
        }
    }

    fn finish(&self, doc: &mut BlackboardDoc, now_ms: u64) -> Result<KernelAction> {
        // Two-phase: every step passed, but the money is not released until the host has delivered
        // the queued commits. Releasing here meant a `commit: true` step whose side effect failed
        // still paid the creator.
        doc.status = "READY_FOR_COMMIT".to_string();
        let commits = doc.pending_commits.clone();
        doc.pending_commits.clear();
        doc.revision += 1;
        doc.push_snapshot("run ready for commit; commits queued", now_ms);
        Ok(KernelAction::FlushCommitsAndFinish { commits })
    }

    /// Phase two: the commits were delivered, so release the escrow and mark the run verified.
    ///
    /// Idempotent, because a run can be re-opened by an edit after it finished: a second release
    /// would be a double payment, so it reuses the release that already happened.
    pub fn release_after_commit(
        &self,
        doc: &mut BlackboardDoc,
        now_ms: u64,
    ) -> Result<(f64, u32)> {
        let has_human_step = self.steps.iter().any(|step| step.is_human());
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
        doc.status = "VERIFIED".to_string();
        doc.revision += 1;
        doc.push_snapshot("run verified; commits flushed", now_ms);
        Ok((net_margin_inr, dispute_window_hours))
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
        let outcome =
            self.complete_step_inner(doc, coord, raw_output, actual_cost_inr, now_ms, Funding::Own);
        if outcome.is_err() {
            let _ = escrow::release_reservation(doc, &self.frame_id, coord);
        }
        outcome
    }

    /// Complete a step whose budget was delegated to a child room.
    ///
    /// The money is already accounted for: the parent sliced the child's budget out of its own
    /// frame, and the child settled its own spend against that slice. Reserving and settling again
    /// here would charge the parent twice — and the reservation would fail, because the slice
    /// already reduced `available_inr`. The child's spend is still recorded on the step, so an
    /// `assert: steps.N.cost < ...` sees the real number.
    pub fn complete_delegated_step(
        &mut self,
        doc: &mut BlackboardDoc,
        coord: &StepCoord,
        raw_output: Value,
        child_spent_inr: f64,
        now_ms: u64,
    ) -> Result<Option<KernelAction>> {
        self.complete_step_inner(
            doc,
            coord,
            raw_output,
            child_spent_inr,
            now_ms,
            Funding::Delegated,
        )
    }

    fn complete_step_inner(
        &mut self,
        doc: &mut BlackboardDoc,
        coord: &StepCoord,
        raw_output: Value,
        actual_cost_inr: f64,
        now_ms: u64,
        funding: Funding,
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

        if funding == Funding::Own && escrow::active_reservation(doc, &self.frame_id, coord).is_none() {
            escrow::reserve_step(
                doc,
                &self.frame_id,
                coord,
                step.max_cost_inr.max(actual_cost_inr),
            )?;
        }

        let is_partial = raw_output
            .get("partial")
            .and_then(Value::as_bool)
            .unwrap_or(false)
            || raw_output
                .get("truncated")
                .and_then(Value::as_bool)
                .unwrap_or(false);

        let mut outputs: IndexMap<String, Value> = IndexMap::new();
        let mut output_media_types: std::collections::HashMap<String, String> =
            std::collections::HashMap::new();
        for (key, expr) in &step.outputs {
            let ctx = EvalCtx::from_doc(doc, Some(&raw_output));
            let outcome = projection::eval(expr, &ctx)?;
            // An optional output the answer did not carry is *absent*, not empty (S10 §3.9): writing
            // a `null` row would put a field on the blackboard that nobody supplied, and the
            // Workspace Inspector would show it. A strict output still writes whatever it projected,
            // null included — the document asked for it.
            if projection::is_optional(expr) && absent(&outcome.value) {
                continue;
            }
            // Slice 24B + Slice 31 #2 (Kernel Wire Normalizer): strip `<think>` blocks, unwrap
            // code fences, repair truncated JSON/HTML/LaTeX, and materialize typed outputs once.
            let target_mt: Option<&str> = if key.ends_with("_json") || key.ends_with(".json") {
                Some("application/json")
            } else if key.ends_with("_html") || key.ends_with(".html") || key.ends_with(".htm") {
                Some("text/html")
            } else if key.ends_with("_tex") || key.ends_with(".tex") || key.ends_with("_latex") {
                Some("application/x-tex")
            } else if key.ends_with("_md") || key.ends_with(".md") {
                Some("text/markdown")
            } else if key.ends_with("_csv") || key.ends_with(".csv") {
                Some("text/csv")
            } else {
                None
            };
            let mut bound_value = outcome.value;
            if let Value::String(ref raw_s) = bound_value {
                if step.executor == Executor::Model || target_mt.is_some() {
                    let norm =
                        crate::normalize::normalize_step_output(raw_s, target_mt, is_partial);
                    output_media_types.insert(key.clone(), norm.media_type.clone());
                    if key.ends_with("_json") || key.ends_with(".json") {
                        if let Ok(parsed) = serde_json::from_str::<Value>(&norm.content) {
                            if parsed.is_object() || parsed.is_array() {
                                bound_value = parsed;
                            } else {
                                bound_value = Value::String(norm.content);
                            }
                        } else {
                            bound_value = Value::String(norm.content);
                        }
                    } else {
                        bound_value = Value::String(norm.content);
                    }
                }
            } else if key.ends_with("_pdf") || key.ends_with(".pdf") {
                if let Some(pdf_desc) = raw_output
                    .get("artifacts")
                    .and_then(Value::as_array)
                    .and_then(|arr| {
                        arr.iter().find(|a| {
                            let mime = a
                                .get("content_type")
                                .or_else(|| a.get("media_type"))
                                .and_then(Value::as_str)
                                .unwrap_or("");
                            let fname = a
                                .get("filename")
                                .or_else(|| a.get("name"))
                                .and_then(Value::as_str)
                                .unwrap_or("");
                            mime.eq_ignore_ascii_case("application/pdf")
                                || fname.to_ascii_lowercase().ends_with(".pdf")
                        })
                    })
                {
                    if let Some(blob_uri) = pdf_desc.get("blob").and_then(Value::as_str) {
                        bound_value = serde_json::json!({
                            "blob": blob_uri,
                            "filename": pdf_desc.get("filename").or_else(|| pdf_desc.get("name")).and_then(Value::as_str).unwrap_or("output.pdf"),
                            "content_type": "application/pdf",
                            "size_bytes": pdf_desc.get("size_bytes").and_then(Value::as_u64).unwrap_or(0),
                            "url": pdf_desc.get("url").and_then(Value::as_str).unwrap_or(""),
                        });
                    }
                }
            }
            outputs.insert(key.clone(), bound_value);
        }
        let mut out_json = serde_json::Map::new();
        for (key, value) in &outputs {
            out_json.insert(key.clone(), value.clone());
        }
        let out_json = Value::Object(out_json);

        // Automatic structural guard for `*_json` and `*_csv` outputs: prevents plain-text model
        // refusals from earning a false-positive green checkmark and poisoning downstream steps.
        for (key, value) in &outputs {
            if key.ends_with("_json") && !projection::is_valid_json_value(value) {
                let refutation = unknown_refutation(
                    coord,
                    &format!("is_json($.{key})"),
                    &out_json,
                    &format!("output `{key}` must be valid JSON (object or array), got plain text or refusal"),
                );
                return self.fail_step_with(doc, coord, refutation, now_ms);
            }
            if key.ends_with("_csv") && !projection::is_valid_csv_value(value) {
                let refutation = unknown_refutation(
                    coord,
                    &format!("is_csv($.{key})"),
                    &out_json,
                    &format!("output `{key}` must be valid CSV with header and rows"),
                );
                return self.fail_step_with(doc, coord, refutation, now_ms);
            }
        }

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
                // When a model/Pi/script step returns a JSON object serialized inside `text` or `stdout`
                // (optionally wrapped in markdown code fences), merge its parsed top-level keys into
                // `merged` so assertions like `$.detected_stack != ''` or `$.harness_errors == 0` work natively.
                for text_key in ["text", "stdout"] {
                    if let Some(raw_text) = map.get(text_key).and_then(Value::as_str) {
                        if let Some(parsed_map) = extract_json_object(raw_text) {
                            // Promote nested summary/stats keys first (lowest precedence), then top-level keys
                            // so assertions like `$.gap_count >= 0` work whether emitted flat or under
                            // `{"contracts_summary": {"stats": {"gap_count": 60}}}`.
                            for (_pk, pv) in &parsed_map {
                                if let Value::Object(sub) = pv {
                                    for (sk, sv) in sub {
                                        if let Value::Object(sub2) = sv {
                                            for (s2k, s2v) in sub2 {
                                                merged.entry(s2k.clone()).or_insert_with(|| s2v.clone());
                                            }
                                        }
                                        merged.entry(sk.clone()).or_insert_with(|| sv.clone());
                                    }
                                }
                            }
                            for (pk, pv) in parsed_map {
                                merged.insert(pk, pv);
                            }
                        }
                    }
                }
                for (key, value) in map {
                    merged.insert(key.clone(), value.clone());
                }
            }
            let merged = Value::Object(merged);
            let ctx = EvalCtx::from_doc(doc, Some(&merged));
            // An assertion that cannot be evaluated is not evidence that the output is wrong.
            // `unknown` says kell could not tell; `failed` would accuse the output.
            let outcome = match projection::eval(assert, &ctx) {
                Ok(outcome) => outcome,
                Err(error) => {
                    let refutation = unknown_refutation(coord, assert, &merged, &error.to_string());
                    return self.fail_step_with(doc, coord, refutation, now_ms);
                }
            };
            if !projection::truthy(&outcome.value) {
                let refutation = counterexample(coord, assert, doc, &merged, &outcome.reads);
                return self.fail_step_with(doc, coord, refutation, now_ms);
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
        let integrity = ifc::compute_output_integrity(doc, &record.reads, &step, sanitizer.is_some());

        for (key, value) in &outputs {
            let pinned = doc
                .fields
                .get(key)
                .map(|field| field.pinned)
                .unwrap_or(false);
            if pinned {
                continue;
            }
            let inferred_mt = output_media_types
                .get(key)
                .cloned()
                .unwrap_or_else(|| match value {
                    Value::Object(_) | Value::Array(_) => "application/json".to_string(),
                    Value::String(s) => {
                        crate::normalize::sniff_media_type_bytes(s.as_bytes()).to_string()
                    }
                    _ => "text/plain".to_string(),
                });
            let oh = BlackboardDoc::value_sha256(value);
            doc.fields.insert(
                key.clone(),
                FieldEntry {
                    value: value.clone(),
                    label: humanise_key(key),
                    section: "outputs".to_string(),
                    sensitivity,
                    integrity,
                    author: format!("step:{}", coord.raw_id),
                    pinned: false,
                    media_type: Some(inferred_mt),
                    origin: Some(step.origin.clone()),
                    partial: is_partial,
                    output_hash: Some(oh),
                },
            );
        }

        if step.commit {
            if integrity == crate::parser::Integrity::Untrusted {
                return Err(KernelError::IntegrityViolation {
                    coord: coord.raw_id.clone(),
                    detail: "untrusted data cannot drive a `commit: true` step without a sanitizer or human gate".to_string(),
                });
            }
            let key = idempotency_key(&self.run_id, coord, doc.revision, &out_json);
            doc.pending_commits.push(PendingCommit {
                step_coord: coord.clone(),
                url: step.url.clone(),
                payload: out_json.clone(),
                idempotency_key: key,
            });
        }

        if funding == Funding::Own {
            escrow::settle_step(
                doc,
                &self.frame_id,
                coord,
                actual_cost_inr,
                &format!("step:{}", coord.raw_id),
            )?;
        }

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

    /// Compute the deterministic Action Cache key + policy for `coord` (Slice 31 #5), or `None`
    /// when caching is forbidden (`NoStore`, `strict_zdr`, any `Private`/`Untrusted` input,
    /// `[human]`, or `commit: true`).
    pub fn step_cache_key(
        &self,
        doc: &BlackboardDoc,
        coord: &StepCoord,
        inputs: &Value,
        strict_zdr: bool,
    ) -> Option<(String, crate::normalize::CachePolicy)> {
        let step = self.step_def(coord)?;
        if matches!(step.cache_policy, crate::normalize::CachePolicy::NoStore) {
            return None;
        }
        let read_keys = step.read_keys().unwrap_or_default();
        let has_private_or_untrusted = read_keys.iter().any(|k| {
            doc.fields.get(k).is_some_and(|f| {
                f.sensitivity == crate::parser::Sensitivity::Private
                    || f.integrity == crate::parser::Integrity::Untrusted
            })
        });
        let mut input_hashes = std::collections::BTreeMap::new();
        if let Value::Object(map) = inputs {
            for (k, v) in map {
                // Exclude volatile runtime metadata keys from cache key hashing.
                if k.starts_with("__htn_") {
                    continue;
                }
                input_hashes.insert(k.clone(), BlackboardDoc::value_sha256(v));
            }
        }
        let canonical_step_spec = format!(
            "{:?}|{}|{:?}|{:?}|{:?}",
            step.executor,
            step.url,
            step.outputs,
            step.assert,
            step.prompt
        );
        let env_digest = step.env.as_deref().unwrap_or("default");
        let key = crate::normalize::compute_step_cache_key(
            step.cache_policy,
            strict_zdr,
            has_private_or_untrusted,
            step.is_human(),
            step.commit,
            &canonical_step_spec,
            &input_hashes,
            &step.url,
            env_digest,
        )?;
        Some((key, step.cache_policy))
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
                    // Release all active reservations in the rejected batch before returning.
                    for (c, _, _) in &results {
                        let _ = escrow::release_reservation(doc, &self.frame_id, c);
                    }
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
        let mut iter = results.into_iter();
        while let Some((coord, raw, cost)) = iter.next() {
            if let Some(action) = self.complete_step(doc, &coord, raw, cost, now_ms)? {
                let is_rollback = matches!(action, KernelAction::RollbackAndFail { .. });
                ended = Some(action);
                if is_rollback {
                    // Short-circuit: release remaining sibling holds instead of crashing with
                    // `IllegalTransition("the run was rolled back")`.
                    for (rem_coord, _, _) in iter {
                        let _ = escrow::release_reservation(doc, &self.frame_id, &rem_coord);
                    }
                    break;
                }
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
        self.fail_step_inner(doc, coord, error_code, message, None, now_ms)
    }

    /// Fail a step with a typed counterexample.
    ///
    /// The refutation is kept on the engine until the host drains it, because a step that failed
    /// with `on_error: continue` or took a fallback produces no rollback for it to ride on — and
    /// evidence that is only written on the terminal path is evidence that goes missing.
    pub fn fail_step_with(
        &mut self,
        doc: &mut BlackboardDoc,
        coord: &StepCoord,
        refutation: crate::refutation::Refutation,
        now_ms: u64,
    ) -> Result<Option<KernelAction>> {
        let error_code = refutation.code.clone();
        let message = refutation.detail.clone();
        self.fail_step_inner(doc, coord, &error_code, &message, Some(refutation), now_ms)
    }

    fn fail_step_inner(
        &mut self,
        doc: &mut BlackboardDoc,
        coord: &StepCoord,
        error_code: &str,
        message: &str,
        refutation: Option<crate::refutation::Refutation>,
        now_ms: u64,
    ) -> Result<Option<KernelAction>> {
        // Only a step that produced a *counterexample* is recorded in `step_refutations`. An
        // adapter error is not evidence against the output, and writing it as one would fill the
        // table a creator reads with rows that say nothing.
        if let Some(refutation) = refutation {
            self.pending_refutations.push(refutation);
        }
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
    if let Some(mode) = &step.context_mode {
        body.insert("__htn_context_mode".to_string(), Value::String(mode.clone()));
    }
    if let Some(kb) = step.max_input_kb {
        body.insert("__htn_max_input_kb".to_string(), Value::from(kb as u64));
    }
    // Slice 33.1: Balanced default output ceiling (8192 vs 16384); explicit step max_tokens still wins.
    body.entry("max_tokens".to_string())
        .or_insert_with(|| Value::from(8_192u64));
    // The resource the step is about rides with the request, so the model can refer to the exact
    // thing the document named rather than to a paraphrase of it.
    if let Some(locator) = &step.locator {
        body.insert("locator".to_string(), Value::String(locator.clone()));
    }
    let defer_sweep = step.sweep.is_some();
    let mut messages = Vec::new();
    if let Some(system) = &step.system {
        messages.push(serde_json::json!({
            "role": "system",
            "content": interpolate(system, inputs, defer_sweep),
        }));
    }
    // `prompt` is the explicit instruction; without one the step's goal (its label) is the
    // instruction. Sending an empty user message instead was a model call with nothing to do.
    let instruction = step.prompt.as_deref().unwrap_or(step.label.as_str());
    messages.push(serde_json::json!({
        "role": "user",
        "content": interpolate(instruction, inputs, defer_sweep),
    }));
    body.insert("messages".to_string(), Value::Array(messages));
    Value::Object(body)
}

/// Replace `{{name}}` with the value of that input.
///
/// When `defer_sweep_item` is true (a `sweep` step), `{{item}}` and `{{item.*}}` are preserved
/// verbatim so `run_sweep` can bind each fan-out item lexically at its exact placeholder position.
fn interpolate(text: &str, inputs: &Value, defer_sweep_item: bool) -> String {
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
        if defer_sweep_item && (name == "item" || name.starts_with("item.")) {
            out.push_str("{{");
            out.push_str(&after[..end]);
            out.push_str("}}");
        } else {
            out.push_str(&render(inputs.get(name).unwrap_or(&Value::Null)));
        }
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

/// True when a projected value means "nothing was supplied": absent (`null`) or blank text.
///
/// Only optional expressions consult this. A required field that projects to `null` keeps its
/// existing behaviour — it is written, so a broken document stays visible instead of quietly
/// dropping a field the author promised.
fn absent(value: &Value) -> bool {
    match value {
        Value::Null => true,
        Value::String(text) => text.trim().is_empty(),
        _ => false,
    }
}

fn doc_ref(workflow: &Workflow) -> String {
    if workflow.source_ref.is_empty() {
        workflow.title.clone()
    } else {
        workflow.source_ref.clone()
    }
}

/// How a completed step's cost is paid for.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Funding {
    /// Reserved and settled against this document's frame.
    Own,
    /// Paid through a sub-budget the parent sliced out before the child ran.
    Delegated,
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

// ------------------------------------------------------------------ refutations

/// The values that made an assertion false: exactly the fields it read.
fn counterexample(
    coord: &StepCoord,
    assert: &str,
    doc: &BlackboardDoc,
    merged: &Value,
    reads: &HashSet<String>,
) -> crate::refutation::Refutation {
    let mut keys: Vec<String> = reads.iter().cloned().collect();
    keys.sort();
    let mut values = std::collections::BTreeMap::new();
    for key in &keys {
        if let Some(value) = merged.get(key) {
            values.insert(key.clone(), value.clone());
        }
    }
    let minimal = is_minimal(assert, doc, merged, &keys);
    crate::refutation::Refutation {
        coord: coord.raw_id.clone(),
        code: "ASSERT_FAILED".to_string(),
        outcome: crate::refutation::RefutationOutcome::Failed,
        violated: assert.to_string(),
        read_set: keys,
        values,
        minimal,
        detail: format!("assert: {assert} was false"),
        module_digest: None,
    }
}

/// An assertion that could not be evaluated. `unknown`, never `failed`: kell could not tell.
fn unknown_refutation(
    coord: &StepCoord,
    assert: &str,
    merged: &Value,
    error: &str,
) -> crate::refutation::Refutation {
    let mut keys = projection::reads_of(assert).unwrap_or_default();
    keys.sort();
    let mut values = std::collections::BTreeMap::new();
    for key in &keys {
        if let Some(value) = merged.get(key) {
            values.insert(key.clone(), value.clone());
        }
    }
    crate::refutation::Refutation {
        coord: coord.raw_id.clone(),
        code: "ASSERT_UNKNOWN".to_string(),
        outcome: crate::refutation::RefutationOutcome::Unknown,
        violated: assert.to_string(),
        read_set: keys,
        values,
        minimal: false,
        detail: format!("assert: {assert} could not be evaluated: {error}"),
        module_digest: None,
    }
}

/// Every value was needed to reproduce the false evaluation.
///
/// For each read, the assertion is re-evaluated with that value absent from the merged view. It is
/// `minimal` when no removal still evaluates to false — that is, when no value can be dropped and
/// the same counterexample reproduced. Two honest limits:
///
/// * a removal usually makes the expression *unevaluable* (the path is gone), which counts as
///   "needed" because the counterexample cannot be reproduced without it;
/// * a bare identifier resolves from the document's fields rather than from the merged view, so
///   removing it here has no effect and the answer is conservative.
///
/// This is a reproducibility claim, not a logical-necessity one. A full minimiser is out of scope,
/// and the flag says which check it is.
fn is_minimal(assert: &str, doc: &BlackboardDoc, merged: &Value, keys: &[String]) -> bool {
    if keys.is_empty() {
        return false;
    }
    if keys.len() == 1 {
        return true;
    }
    keys.iter().all(|key| {
        let mut reduced = merged.clone();
        if let Value::Object(map) = &mut reduced {
            map.remove(key);
        }
        let ctx = EvalCtx::from_doc(doc, Some(&reduced));
        match projection::eval(assert, &ctx) {
            // Dropping this value made the assertion hold, so the value was needed.
            Ok(outcome) => projection::truthy(&outcome.value),
            // Or made it unevaluable, which is also "the value mattered".
            Err(_) => true,
        }
    })
}

/// Hard cap on items fanned out by a single `- sweep:` step so one upstream list cannot trigger
/// unbounded tool/model spend.
pub const MAX_SWEEP_ITEMS: usize = 25;

/// Normalize the result of evaluating `- sweep: <expr>` into a list of items to fan out over.
///
/// Supports:
/// - JSON arrays directly (`["q1", "q2"]` or `[{"query": "a"}, ...]`)
/// - Strings containing a JSON array (optionally wrapped in a ```json fence)
/// - Newline- or bullet-separated text lists (`- query 1\n- query 2` or `1. query 1\n2. query 2`)
/// - Single non-empty scalar/object wrapped as a 1-element list
pub fn extract_sweep_items(val: &Value) -> Vec<Value> {
    let mut items: Vec<Value> = match val {
        Value::Null => Vec::new(),
        Value::Array(arr) => arr.clone(),
        Value::String(s) => {
            let unwrapped = projection::unwrap_code_fence(s);
            if unwrapped.is_empty() {
                Vec::new()
            } else if let Ok(Value::Array(arr)) = serde_json::from_str::<Value>(unwrapped) {
                arr
            } else if let Ok(Value::Object(map)) = serde_json::from_str::<Value>(unwrapped) {
                // Common LLM pattern: `{"queries": [...]}` or `{"items": [...]}`
                map.values()
                    .find_map(|v| v.as_array().cloned())
                    .unwrap_or_else(|| vec![Value::Object(map)])
            } else {
                // Split newline/bullet/numbered list into individual strings
                unwrapped
                    .lines()
                    .map(str::trim)
                    .map(|l| {
                        l.trim_start_matches(['-', '*', '•'])
                            .trim()
                    })
                    .map(|l| {
                        // Strip leading `1. ` or `2) `
                        let bytes = l.as_bytes();
                        let mut i = 0;
                        while i < bytes.len() && bytes[i].is_ascii_digit() {
                            i += 1;
                        }
                        if i > 0 && i < bytes.len() && (bytes[i] == b'.' || bytes[i] == b')') {
                            l[i + 1..].trim()
                        } else {
                            l
                        }
                    })
                    .filter(|l| !l.is_empty())
                    .map(|l| Value::String(l.to_string()))
                    .collect()
            }
        }
        other => vec![other.clone()],
    };
    items.truncate(MAX_SWEEP_ITEMS);
    items
}

/// Fallback for `- sweep: $.foo` when the upstream LLM step wrote JSON (e.g. `{"foo": [...]}`)
/// into a `step_<coord>` field rather than exposing `foo` as a top-level blackboard key.
fn resolve_sweep_from_step_outputs(doc: &BlackboardDoc, sweep_expr: &str) -> Option<Value> {
    let trimmed = sweep_expr.trim().trim_end_matches('?');
    let rest = trimmed
        .strip_prefix("$.")
        .or_else(|| trimmed.strip_prefix('$'))
        .unwrap_or(trimmed)
        .trim_start_matches('.');
    let segments: Vec<&str> = rest.split('.').filter(|s| !s.is_empty()).collect();
    if segments.is_empty() {
        return None;
    }

    fn navigate<'a>(val: &'a Value, segments: &[&str]) -> Option<&'a Value> {
        let mut cur = val;
        for seg in segments {
            cur = cur.get(*seg)?;
        }
        if cur.is_null() {
            None
        } else {
            Some(cur)
        }
    }

    fn parse_json_object(raw: &str) -> Option<Value> {
        extract_json_object(raw).map(Value::Object)
    }

    // Check most recently written fields first (reverse insertion order in IndexMap).
    // Try full path first (`segments`), then suffix without leading alias (`segments[1..]`) so
    // procedures like `- sweep: $.competitors_json.competitors` match an upstream `step_8` field
    // containing `{"competitors": [...]}`.
    let candidate_paths: Vec<&[&str]> = if segments.len() >= 2 {
        vec![&segments[..], &segments[1..]]
    } else {
        vec![&segments[..]]
    };

    for path in candidate_paths {
        for (_key, entry) in doc.fields.iter().rev() {
            match &entry.value {
                Value::Object(_) => {
                    if let Some(found) = navigate(&entry.value, path) {
                        return Some(found.clone());
                    }
                    if let Some(text) = entry.value.get("text").and_then(Value::as_str) {
                        if let Some(parsed) = parse_json_object(text) {
                            if let Some(found) = navigate(&parsed, path) {
                                return Some(found.clone());
                            }
                        }
                    }
                }
                Value::String(s) => {
                    if let Some(parsed) = parse_json_object(s) {
                        if let Some(found) = navigate(&parsed, path) {
                            return Some(found.clone());
                        }
                    }
                }
                _ => {}
            }
        }
    }
    None
}

/// Extract the final JSON object from a model/Pi/script text output.
///
/// Order of preference:
/// 1. The entire unwrapped string parses as a JSON object.
/// 2. The last fenced markdown block (```` ```json ... ``` ```` or ```` ``` ... ``` ````) parses as a JSON object.
/// 3. The last balanced `{...}` object found via a quote-aware brace scanner.
fn extract_json_object(raw: &str) -> Option<serde_json::Map<String, Value>> {
    let unwrapped = projection::unwrap_code_fence(raw).trim();
    if let Ok(Value::Object(map)) = serde_json::from_str::<Value>(unwrapped) {
        return Some(map);
    }

    // Scan fenced code blocks (prefer the last valid JSON object block).
    let mut fenced_blocks: Vec<&str> = Vec::new();
    let mut rest = raw;
    while let Some(open) = rest.find("```") {
        let after_open = &rest[open + 3..];
        let body_start = after_open.find('\n').map(|i| i + 1).unwrap_or(0);
        let after_hdr = &after_open[body_start..];
        if let Some(close) = after_hdr.find("```") {
            fenced_blocks.push(after_hdr[..close].trim());
            rest = &after_hdr[close + 3..];
        } else {
            break;
        }
    }
    for block in fenced_blocks.into_iter().rev() {
        if let Ok(Value::Object(map)) = serde_json::from_str::<Value>(block) {
            return Some(map);
        }
    }

    // Quote-aware balanced `{...}` scanner: take the last valid top-level JSON object.
    let bytes = raw.as_bytes();
    let mut depth: i32 = 0;
    let mut in_str = false;
    let mut esc = false;
    let mut obj_start: Option<usize> = None;
    let mut last_valid: Option<serde_json::Map<String, Value>> = None;
    for (i, &b) in bytes.iter().enumerate() {
        if in_str {
            if esc {
                esc = false;
            } else if b == b'\\' {
                esc = true;
            } else if b == b'"' {
                in_str = false;
            }
            continue;
        }
        match b {
            b'"' => in_str = true,
            b'{' => {
                if depth == 0 {
                    obj_start = Some(i);
                }
                depth += 1;
            }
            b'}' => {
                if depth > 0 {
                    depth -= 1;
                    if depth == 0 {
                        if let Some(start) = obj_start.take() {
                            if let Ok(Value::Object(map)) = serde_json::from_str::<Value>(&raw[start..=i]) {
                                last_valid = Some(map);
                            }
                        }
                    }
                }
            }
            _ => {}
        }
    }
    last_valid
}

#[cfg(test)]
mod extract_json_tests {
    use super::extract_json_object;

    #[test]
    fn extracts_last_fenced_json_even_when_prose_has_braces() {
        let raw = "Notes: ran {step} cleanly.\n```json\n{\"contracts_summary\": {\"fidelity_tier\": \"native_ast\", \"stats\": {\"gap_count\": 60, \"route_count\": 42}}}\n```\nDone.";
        let map = extract_json_object(raw).expect("should parse fenced JSON");
        assert!(map.contains_key("contracts_summary"));
    }

    #[test]
    fn extracts_last_balanced_json_without_fences() {
        let raw = "Ignored {not: json} prefix. Result: {\"node_count\": 894, \"detected_stack\": \"python\"}";
        let map = extract_json_object(raw).expect("should parse balanced JSON");
        assert_eq!(map.get("node_count").and_then(|v| v.as_i64()), Some(894));
    }

    #[test]
    fn slice31_complete_step_normalizes_wire_output_and_propagates_partial() {
        let md = r#"# Wire Norm Test

## Steps
1. [Draft report][model][gemini-2.5-flash | claude-sonnet-4]
   - prompt: Write JSON report
   - cache: 1h
   - outputs:
       report_json: $.text
"#;
        let wf = crate::parser::parse_procedure(md).expect("valid procedure");
        let (mut engine, mut doc) = super::Engine::init(
            &wf,
            None,
            indexmap::IndexMap::new(),
            "run-norm",
            1_000,
        )
        .expect("engine init");

        let action = engine.step(&mut doc, 1_001).expect("step");
        let inv = match action {
            super::KernelAction::InvokeStep(inv) => inv,
            other => panic!("expected InvokeStep, got {other:?}"),
        };
        // Verify declarative fallback chain forwarded to NativeHal.
        let fallbacks = inv
            .inputs
            .get("__htn_fallback_urls")
            .and_then(|v| v.as_array())
            .expect("fallback chain must be forwarded");
        assert_eq!(fallbacks.len(), 1);
        assert!(fallbacks[0].as_str().unwrap().contains("claude-sonnet-4"));

        // Verify Action Cache key is computed for public `- cache: 1h` step,
        // and forbidden under `strict_zdr = true`.
        assert!(engine
            .step_cache_key(&doc, &inv.coord, &inv.inputs, false)
            .is_some());
        assert!(engine
            .step_cache_key(&doc, &inv.coord, &inv.inputs, true)
            .is_none());

        // Complete with <think> block, fenced truncated JSON, and partial: true.
        let raw_out = serde_json::json!({
            "text": "<think>internal chain of thought</think>\n```json\n{\"status\": \"ok\", \"items\": [1, 2,\n```",
            "partial": true,
            "truncated": true
        });
        engine
            .complete_step(&mut doc, &inv.coord, raw_out, 0.0, 1_002)
            .expect("complete_step");

        let field = doc.fields.get("report_json").expect("report_json field");
        assert!(field.partial, "partial flag must propagate honestly");
        assert_eq!(field.media_type.as_deref(), Some("application/json"));
        assert_eq!(field.value["status"], serde_json::json!("ok"));
        assert_eq!(field.value["items"], serde_json::json!([1, 2]));
    }
}
