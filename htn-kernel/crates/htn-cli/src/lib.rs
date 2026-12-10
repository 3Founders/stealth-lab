//! The `htn` CLI's behaviour, separated from its argument parsing.
//!
//! Everything here is a library function so a test can call it directly as well as through the
//! binary. The four commands are deliberately narrow:
//!
//! * [`validate`] parses a document and runs the same information-flow pass the engine runs, then
//!   prints the fork-join DAG it compiled. A publisher's CI calls this and nothing else.
//! * [`run_local`] and [`run_cloud`] execute a workflow and write the final `workspace.html`.
//! * [`sign_manifest`] hashes every hypertext and `.wasm` file in a directory and signs the index.
//! * [`export_repro`] strips private values so a failing document can be attached to a bug report.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use ed25519_dalek::SigningKey;
use htn_core::blackboard::BlackboardDoc;
use htn_core::parser::{classify_path, parse_for_path, StepCoord, Workflow};
use htn_core::{ifc, Engine, HtnType, KernelAction, StepStatus};
use htn_runtime_native::manifest::{self, AssetKind, HtnManifest};
use htn_runtime_native::NativeHal;
use indexmap::IndexMap;
use serde_json::Value;
use sha2::{Digest, Sha256};

/// What `htn validate` prints, and what a test asserts on.
#[derive(Clone, Debug, PartialEq)]
pub struct ValidationReport {
    pub kind: String,
    pub title: String,
    pub steps: usize,
    pub total_step_cost_inr: f64,
    pub ceiling_inr: f64,
    /// `(coord, depends_on, label)`, in listing order.
    pub dag: Vec<(String, Vec<String>, String)>,
    pub verifiers: Vec<String>,
    pub commits: Vec<String>,
    /// `(coord, guard)` for every step that runs conditionally.
    pub guards: Vec<(String, String)>,
    /// Coordinates of the steps a person answers.
    pub human_steps: Vec<String>,
}

impl ValidationReport {
    /// The human-readable form. One step per line: `coord <- deps  label`.
    pub fn render(&self) -> String {
        let mut out = String::new();
        out.push_str(&format!(
            "{}  {}  ({} steps, ₹{:.2} of ₹{:.2})\n",
            self.kind, self.title, self.steps, self.total_step_cost_inr, self.ceiling_inr
        ));
        for (coord, depends_on, label) in &self.dag {
            let deps = if depends_on.is_empty() {
                "(root)".to_string()
            } else {
                depends_on.join(", ")
            };
            out.push_str(&format!("  {coord:<6} <- {deps:<14} {label}\n"));
        }
        for (coord, guard) in &self.guards {
            out.push_str(&format!("  guard:  {coord} when {guard}\n"));
        }
        if !self.human_steps.is_empty() {
            out.push_str(&format!(
                "  human:  {} (the run parks until a person answers)\n",
                self.human_steps.join(", ")
            ));
        }
        if !self.verifiers.is_empty() {
            out.push_str(&format!("  verifiers: {}\n", self.verifiers.join(", ")));
        }
        if !self.commits.is_empty() {
            out.push_str(&format!(
                "  commits:   {} (flushed only after every verify step passes)\n",
                self.commits.join(", ")
            ));
        }
        out
    }
}

/// Parse one document, validate it, and describe the DAG.
pub fn validate(
    procedure_path: &Path,
    goal_path: Option<&Path>,
) -> Result<ValidationReport, String> {
    let text = read(procedure_path)?;
    let procedure = parse_for_path(&text, &path_label(procedure_path)).map_err(describe)?;

    let goal = match goal_path {
        Some(path) => {
            let goal_text = read(path)?;
            let goal = parse_for_path(&goal_text, &path_label(path)).map_err(describe)?;
            if goal.htn_type != HtnType::Goal {
                return Err(format!(
                    "{} is a {}; `--goal` needs a goal",
                    path.display(),
                    goal.kind().label()
                ));
            }
            Some(goal)
        }
        None => match &procedure.implements {
            Some(reference) => {
                // A procedure's `implements:` names a sibling goal. Validate against it when it is
                // there; a missing one is a warning the publisher can fix, not a hard failure.
                let sibling = procedure_path
                    .parent()
                    .map(|parent| parent.join(reference))
                    .filter(|candidate| candidate.exists());
                match sibling {
                    Some(path) => {
                        let goal_text = read(&path)?;
                        Some(parse_for_path(&goal_text, &path_label(&path)).map_err(describe)?)
                    }
                    None => None,
                }
            }
            None => None,
        },
    };

    ifc::validate_workflow(&procedure, goal.as_ref()).map_err(describe)?;

    let steps: Vec<&htn_core::Step> = procedure
        .steps
        .iter()
        .chain(goal.iter().flat_map(|goal| goal.steps.iter()))
        .collect();

    let verifiers = steps
        .iter()
        .filter(|step| step.url.ends_with(".wasm"))
        .map(|step| step.url.clone())
        .collect();
    let commits = steps
        .iter()
        .filter(|step| step.commit)
        .map(|step| step.coord.raw_id.clone())
        .collect();
    let guards = steps
        .iter()
        .filter_map(|step| {
            step.when
                .as_ref()
                .map(|guard| (step.coord.raw_id.clone(), guard.clone()))
        })
        .collect();
    let human_steps = steps
        .iter()
        .filter(|step| step.is_human())
        .map(|step| step.coord.raw_id.clone())
        .collect();

    Ok(ValidationReport {
        kind: procedure.kind().label().to_string(),
        title: procedure.title.clone(),
        steps: procedure.steps.len() + goal.as_ref().map(|g| g.steps.len()).unwrap_or(0),
        total_step_cost_inr: procedure.total_step_cost()
            + goal.as_ref().map(|g| g.total_step_cost()).unwrap_or(0.0),
        ceiling_inr: match goal.as_ref() {
            Some(goal) if goal.max_cost_inr > 0.0 => goal.max_cost_inr,
            _ => procedure.max_cost_inr,
        },
        dag: procedure
            .steps
            .iter()
            .map(|step| {
                (
                    step.coord.raw_id.clone(),
                    step.depends_on.iter().map(|c| c.raw_id.clone()).collect(),
                    step.label.clone(),
                )
            })
            .collect(),
        verifiers,
        commits,
        guards,
        human_steps,
    })
}

// ------------------------------------------------------------------- running

/// What a run produced.
#[derive(Clone, Debug)]
pub struct RunSummary {
    pub run_id: String,
    pub status: String,
    pub revision: u32,
    pub settled_inr: f64,
    pub workspace_html: String,
}

/// Run a workflow locally, on this machine, with the native host.
///
/// Bundled verifiers are registered for any step whose URL names one, so the day-1 example runs
/// offline without a CDN. Everything else is a real call through the real adapters.
pub async fn run_local(
    procedure_path: &Path,
    goal_path: Option<&Path>,
    inputs_path: Option<&Path>,
    progress: impl FnMut(&str, &str),
) -> Result<RunSummary, String> {
    let text = read(procedure_path)?;
    let procedure = parse_for_path(&text, &path_label(procedure_path)).map_err(describe)?;
    let goal = match goal_path {
        Some(path) => {
            let goal_text = read(path)?;
            Some(parse_for_path(&goal_text, &path_label(path)).map_err(describe)?)
        }
        None => None,
    };
    let inputs = read_inputs(inputs_path)?;

    let hal = NativeHal::new().map_err(|e| e.to_string())?;
    register_bundled_verifiers(&hal, &procedure, goal.as_ref());

    let run_id = format!("cli-{}", now_ms());
    let (mut engine, mut doc) =
        Engine::init(&procedure, goal.as_ref(), inputs, &run_id, now_ms()).map_err(describe)?;

    let mut progress = progress;
    let mut now = now_ms();
    for _ in 0..4096 {
        now += 1;
        let action = engine.step(&mut doc, now).map_err(describe)?;
        match action {
            KernelAction::InvokeStep(invocation) => {
                progress(&invocation.coord.raw_id, "running");
                let outcome = hal.dispatch(&invocation, &run_id, 0).await;
                match outcome {
                    Ok(htn_runtime_native::AdapterOutcome::Completed { output, meter }) => {
                        engine
                            .complete_step(&mut doc, &invocation.coord, output, meter.cost_inr, now)
                            .map_err(describe)?;
                        progress(&invocation.coord.raw_id, "done");
                    }
                    Ok(htn_runtime_native::AdapterOutcome::AsyncPending { .. }) => {
                        return Err(format!(
                            "step {} went asynchronous; `htn run --mode local` does not poll",
                            invocation.coord.raw_id
                        ))
                    }
                    Ok(htn_runtime_native::AdapterOutcome::Suspended { .. }) => {
                        return Err(format!(
                            "step {} needs a person or a device; run it on the server",
                            invocation.coord.raw_id
                        ))
                    }
                    Ok(htn_runtime_native::AdapterOutcome::ToolJobPending { job_id, .. }) => {
                        return Err(format!(
                            "step {} started async tool job {job_id}; a CLI run has nowhere to \
                             receive the callback, so run it as a room",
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
                            .map_err(describe)?;
                        progress(&invocation.coord.raw_id, "failed");
                    }
                }
            }
            KernelAction::InvokeParallelBatch { steps } => {
                let mut results = Vec::new();
                for invocation in steps {
                    progress(&invocation.coord.raw_id, "running");
                    match hal.dispatch(&invocation, &run_id, 0).await {
                        Ok(htn_runtime_native::AdapterOutcome::Completed { output, meter }) => {
                            results.push((invocation.coord.clone(), output, meter.cost_inr));
                            progress(&invocation.coord.raw_id, "done");
                        }
                        other => {
                            return Err(format!(
                                "parallel step {} did not complete: {other:?}",
                                invocation.coord.raw_id
                            ))
                        }
                    }
                }
                engine
                    .complete_parallel_batch(&mut doc, results, now)
                    .map_err(describe)?;
            }
            KernelAction::SpawnSubWorkflow { coord, url, .. } => {
                return Err(format!(
                    "step {} runs {url}; `--mode local` does not spawn child runs",
                    coord.raw_id
                ))
            }
            KernelAction::SuspendForHuman { coord, .. } => {
                return Err(format!(
                    "step {} waits for a person; run it on the server",
                    coord.raw_id
                ))
            }
            KernelAction::PollAsyncStep { coord, .. } => {
                return Err(format!("step {} is asynchronous", coord.raw_id))
            }
            KernelAction::FlushCommitsAndFinish { commits } => {
                let _ = engine.release_after_commit(&mut doc, now);
                progress("run", "verified");
                if !commits.is_empty() {
                    progress(
                        "commits",
                        &format!(
                            "{} staged, not executed (a CLI run has no side-effect channel)",
                            commits.len()
                        ),
                    );
                }
                break;
            }
            KernelAction::RollbackAndFail { message, .. } => {
                progress("run", "rolled back");
                return Err(format!("the run rolled back: {message}"));
            }
            KernelAction::Idle => break,
        }
    }

    Ok(RunSummary {
        run_id,
        status: doc.status.clone(),
        revision: doc.revision,
        settled_inr: htn_core::escrow::settled_inr(&doc),
        workspace_html: doc.to_html(),
    })
}

/// Submit a run to a Cloud Canvas server and stream its status until it ends.
pub async fn run_cloud(
    server: &str,
    procedure_path: &Path,
    goal_path: Option<&Path>,
    inputs_path: Option<&Path>,
    progress: impl FnMut(&str, &str),
) -> Result<RunSummary, String> {
    let procedure = read(procedure_path)?;
    let goal = match goal_path {
        Some(path) => Some(read(path)?),
        None => None,
    };
    let inputs = read_inputs(inputs_path)?;
    let client = reqwest::Client::new();
    let base = server.trim_end_matches('/');

    let created: Value = client
        .post(format!("{base}/api/runs"))
        .json(&serde_json::json!({
            "procedure": procedure,
            "goal": goal,
            "inputs": inputs,
            "procedure_path": path_label(procedure_path),
        }))
        .send()
        .await
        .map_err(|e| format!("POST {base}/api/runs: {e}"))?
        .error_for_status()
        .map_err(|e| format!("POST {base}/api/runs: {e}"))?
        .json()
        .await
        .map_err(|e| format!("POST {base}/api/runs: {e}"))?;
    let run_id = created["run_id"]
        .as_str()
        .ok_or_else(|| format!("the server did not return a run id: {created}"))?
        .to_string();

    let mut progress = progress;
    let mut last = String::new();
    let mut seen: BTreeMap<String, String> = BTreeMap::new();
    for _ in 0..9_000 {
        let state: Value = client
            .get(format!("{base}/api/runs/{run_id}/state"))
            .send()
            .await
            .map_err(|e| format!("GET state: {e}"))?
            .json()
            .await
            .map_err(|e| format!("GET state: {e}"))?;
        if let Some(steps) = state["steps"].as_array() {
            for step in steps {
                let coord = step["coord"].as_str().unwrap_or_default().to_string();
                let status = step["status"].as_str().unwrap_or_default().to_string();
                if seen.get(&coord) != Some(&status) {
                    progress(&coord, &status);
                    seen.insert(coord, status);
                }
            }
        }
        last = state["status"].as_str().unwrap_or_default().to_string();
        if matches!(last.as_str(), "VERIFIED" | "ROLLED_BACK" | "FAILED") {
            break;
        }
        tokio::time::sleep(std::time::Duration::from_millis(120)).await;
    }

    let html = client
        .get(format!("{base}/api/runs/{run_id}/workspace.html"))
        .send()
        .await
        .map_err(|e| format!("GET workspace: {e}"))?
        .text()
        .await
        .map_err(|e| format!("GET workspace: {e}"))?;
    let doc = BlackboardDoc::from_html(&html).map_err(describe)?;

    Ok(RunSummary {
        run_id,
        status: last,
        revision: doc.revision,
        settled_inr: htn_core::escrow::settled_inr(&doc),
        workspace_html: html,
    })
}

/// Register the two verifiers this distribution ships, for any step URL that names one.
fn register_bundled_verifiers(
    hal: &NativeHal,
    procedure: &Workflow,
    goal: Option<&Workflow>,
) {
    let steps = procedure
        .steps
        .iter()
        .chain(goal.iter().flat_map(|goal| goal.steps.iter()));
    for step in steps {
        if !step.url.ends_with(".wasm") {
            continue;
        }
        for name in htn_runtime_native::BUNDLED_VERIFIERS {
            if step.url.contains(name) {
                if let Some(bytes) = htn_runtime_native::bundled_verifier(name) {
                    hal.register_wasm(&step.url, bytes.to_vec());
                }
            }
        }
    }
}

// -------------------------------------------------------------------- signing

/// The result of signing a directory.
#[derive(Clone, Debug)]
pub struct SignedManifest {
    pub manifest: HtnManifest,
    pub jws: String,
    pub public_key_b64: String,
    pub files: Vec<(String, String)>,
}

/// Hash every hypertext and `.wasm` file under `dir` and sign the index.
///
/// All six spellings are included, via the kernel's own classifier, so a manifest cannot disagree
/// with the router about what a procedure is. Hidden directories (`.git`) and build output are
/// skipped; `.well-known` is skipped so the manifest does not try to pin itself.
pub fn sign_manifest(
    dir: &Path,
    seed: [u8; 32],
    base_url: &str,
    issuer: &str,
) -> Result<SignedManifest, String> {
    let base = base_url.trim_end_matches('/');
    let mut files = Vec::new();
    let mut assets = BTreeMap::new();
    collect_assets(dir, dir, &mut files)?;

    for (relative, digest) in &files {
        assets.insert(format!("{base}/{relative}"), digest.clone());
    }
    if assets.is_empty() {
        return Err(format!(
            "{} has no .procedure.md, procedure.md, .proce, .goal.md, goal.md, .goal or .wasm file",
            dir.display()
        ));
    }

    let manifest = HtnManifest {
        issuer: issuer.to_string(),
        issued_at_ms: now_ms(),
        assets,
    };
    let key = SigningKey::from_bytes(&seed);
    let jws = manifest::sign_jws(&manifest, &key).map_err(describe)?;
    Ok(SignedManifest {
        public_key_b64: manifest::public_key_b64(&key),
        jws,
        manifest,
        files,
    })
}

fn collect_assets(
    root: &Path,
    dir: &Path,
    out: &mut Vec<(String, String)>,
) -> Result<(), String> {
    let entries = std::fs::read_dir(dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    let mut paths: Vec<PathBuf> = entries
        .filter_map(|entry| entry.ok().map(|entry| entry.path()))
        .collect();
    paths.sort();

    for path in paths {
        let name = path
            .file_name()
            .and_then(|name| name.to_str())
            .unwrap_or_default()
            .to_string();
        if path.is_dir() {
            if name.starts_with('.') || name == "target" || name == "node_modules" {
                continue;
            }
            collect_assets(root, &path, out)?;
            continue;
        }
        let relative = path
            .strip_prefix(root)
            .unwrap_or(&path)
            .to_string_lossy()
            .replace('\\', "/");
        let kind = match manifest::asset_kind(&relative) {
            Some(kind) => kind,
            None => continue,
        };
        // The manifest describes the other assets; pinning itself would be circular.
        if relative.starts_with(".well-known/") {
            continue;
        }
        let bytes = std::fs::read(&path).map_err(|e| format!("{}: {e}", path.display()))?;
        let digest = hex::encode(Sha256::digest(&bytes));
        let _ = kind;
        out.push((relative, digest));
    }
    Ok(())
}

/// Read a 32-byte Ed25519 seed from hex, from a file, or from the `HTN_MANIFEST_KEY` environment
/// variable. Never from a manifest: a key that arrives with the thing it signs is not a key.
pub fn parse_seed(inline: Option<&str>, file: Option<&Path>) -> Result<[u8; 32], String> {
    let text = match (inline, file) {
        (Some(text), _) => text.to_string(),
        (None, Some(path)) => std::fs::read_to_string(path)
            .map_err(|e| format!("{}: {e}", path.display()))?,
        (None, None) => std::env::var("HTN_MANIFEST_KEY")
            .map_err(|_| "no key: pass --key <hex>, --key-file <path>, or set HTN_MANIFEST_KEY".to_string())?,
    };
    let cleaned: String = text.trim().trim_start_matches("0x").to_string();
    let bytes = hex::decode(&cleaned).map_err(|e| format!("the key is not hex: {e}"))?;
    let bytes: [u8; 32] = bytes
        .try_into()
        .map_err(|_| "an Ed25519 seed is 32 bytes (64 hex characters)".to_string())?;
    Ok(bytes)
}

// --------------------------------------------------------------------- repro

/// Strip private values from a `workspace.html` so it can be attached to a report.
pub fn export_repro(html: &str) -> Result<String, String> {
    let doc = BlackboardDoc::from_html(html).map_err(describe)?;
    Ok(doc.redacted_for_repro().to_html())
}

// ------------------------------------------------------------------- helpers

/// The path as a string, for `classify_path`. A Windows path keeps its backslashes; the classifier
/// only looks at the last segment, which is the same either way.
pub fn path_label(path: &Path) -> String {
    path.to_string_lossy().replace('\\', "/")
}

pub fn read_inputs(path: Option<&Path>) -> Result<IndexMap<String, Value>, String> {
    let Some(path) = path else {
        return Ok(IndexMap::new());
    };
    let text = read(path)?;
    let value: Value = serde_json::from_str(&text).map_err(|e| format!("{}: {e}", path.display()))?;
    match value {
        Value::Object(map) => Ok(map.into_iter().collect()),
        other => Err(format!(
            "{}: inputs must be a JSON object, got {other}",
            path.display()
        )),
    }
}

fn read(path: &Path) -> Result<String, String> {
    std::fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))
}

fn describe(error: impl std::fmt::Display) -> String {
    error.to_string()
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|elapsed| elapsed.as_millis() as u64)
        .unwrap_or(0)
}

/// The steps a document will run, for a caller that wants to print them before running.
pub fn step_coords(workflow: &Workflow) -> Vec<StepCoord> {
    workflow.steps.iter().map(|step| step.coord.clone()).collect()
}

/// True when a document's own filename decides its kind.
pub fn kind_of(path: &Path) -> Option<htn_core::HypertextKind> {
    classify_path(&path_label(path))
}

/// The asset kinds a directory publishes, for a pre-flight check.
pub fn asset_kinds(dir: &Path) -> Result<Vec<(String, AssetKind)>, String> {
    let mut files = Vec::new();
    collect_assets(dir, dir, &mut files)?;
    Ok(files
        .into_iter()
        .filter_map(|(relative, _)| {
            manifest::asset_kind(&relative).map(|kind| (relative, kind))
        })
        .collect())
}

/// `done`/`failed` for a step status, for a caller that prints progress.
pub fn status_label(status: &StepStatus) -> &'static str {
    status.tag()
}
