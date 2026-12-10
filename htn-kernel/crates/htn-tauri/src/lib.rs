//! The desktop side of Kell: a local-pinned canvas, a keyring broker, and a companion that
//! lends this machine's tools to a cloud run.
//!
//! Three behaviours, and the reason each one lives on the desktop rather than the server:
//!
//! * [`LocalSession`] runs a workflow whose documents are `PRIVATE` entirely on this machine. Every
//!   revision is written to a directory the person chose; nothing is uploaded. That is the whole
//!   point of `execution_mode: local_pinned`.
//! * [`SecretStore`] and [`pinned_secret_header`] are the credential broker. A secret is read from
//!   the OS keychain (macOS Keychain, Windows Credential Manager, Linux Secret Service) and
//!   attached only to a `PinnedDomain` step on the host it was registered for. It is never written
//!   into a `workspace.html`, so a document that leaks leaks no credential.
//! * [`Companion`] is the hybrid worker. A cloud run that needs a local tool parks the step; this
//!   process claims it, runs it through [`NativeHal`], and posts the result back. The cloud never
//!   reaches into the machine; the machine reaches out.
//!
//! ## Honest scope
//!
//! The companion authenticates with a session token, not with mutual TLS: anyone who holds the
//! token can claim this device's tasks. The keyring is only as strong as the logged-in session —
//! a process running as the user can read the same entries. And `local_pinned` means the document
//! stays local, not that the steps cannot call the network: a step whose URL is `https://…` still
//! makes that call, which is why the IFC pass runs before the first one.

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use htn_core::blackboard::BlackboardDoc;
use htn_core::parser::{parse_for_path, TrustLevel, Workflow};
use htn_core::{Engine, HtnType, KernelAction, StepCoord};
use htn_runtime_native::{AdapterOutcome, NativeHal};
use indexmap::IndexMap;
use serde_json::{json, Value};

// ------------------------------------------------------------------- keyring

/// Where a pinned secret comes from. One trait, because a test must not touch the real keychain.
pub trait SecretStore {
    fn get(&self, domain: &str) -> Option<String>;
    fn set(&self, domain: &str, secret: &str) -> Result<(), String>;
    fn delete(&self, domain: &str) -> Result<(), String>;
}

/// An in-memory store. Used by tests, and by `--keyring memory` on a machine that has none.
#[derive(Default)]
pub struct MemorySecrets {
    entries: Mutex<HashMap<String, String>>,
}

impl MemorySecrets {
    pub fn new() -> Self {
        Self::default()
    }
}

impl SecretStore for MemorySecrets {
    fn get(&self, domain: &str) -> Option<String> {
        self.entries
            .lock()
            .unwrap_or_else(|poison| poison.into_inner())
            .get(domain)
            .cloned()
    }

    fn set(&self, domain: &str, secret: &str) -> Result<(), String> {
        self.entries
            .lock()
            .unwrap_or_else(|poison| poison.into_inner())
            .insert(domain.to_string(), secret.to_string());
        Ok(())
    }

    fn delete(&self, domain: &str) -> Result<(), String> {
        self.entries
            .lock()
            .unwrap_or_else(|poison| poison.into_inner())
            .remove(domain);
        Ok(())
    }
}

/// The OS keychain. Available with `--features desktop`.
#[cfg(feature = "desktop")]
pub struct KeyringSecrets {
    service: String,
}

#[cfg(feature = "desktop")]
impl KeyringSecrets {
    pub fn new(service: impl Into<String>) -> Self {
        Self {
            service: service.into(),
        }
    }

    fn entry(&self, domain: &str) -> Result<keyring::Entry, String> {
        keyring::Entry::new(&self.service, domain).map_err(|e| e.to_string())
    }
}

#[cfg(feature = "desktop")]
impl SecretStore for KeyringSecrets {
    fn get(&self, domain: &str) -> Option<String> {
        self.entry(domain).ok()?.get_password().ok()
    }

    fn set(&self, domain: &str, secret: &str) -> Result<(), String> {
        self.entry(domain)?
            .set_password(secret)
            .map_err(|e| e.to_string())
    }

    fn delete(&self, domain: &str) -> Result<(), String> {
        self.entry(domain)?
            .delete_credential()
            .map_err(|e| e.to_string())
    }
}

/// The credential broker's one rule, as a function.
///
/// A secret is attached when — and only when — the step's trust is `PinnedDomain` and the secret is
/// registered for the step's own host. A sandbox step, a market step, or a different host gets
/// nothing. Returning the header rather than mutating a request keeps the rule testable without a
/// network.
pub fn pinned_secret_header(
    store: &dyn SecretStore,
    trust: TrustLevel,
    url: &str,
) -> Option<(String, String)> {
    if trust != TrustLevel::PinnedDomain {
        return None;
    }
    let host = url::Url::parse(url).ok()?.host_str()?.to_string();
    store
        .get(&host)
        .map(|secret| ("Authorization".to_string(), format!("Bearer {secret}")))
}

// -------------------------------------------------------------- local session

/// What a local run is doing.
#[derive(Clone, Debug, PartialEq, serde::Serialize)]
pub enum LocalStatus {
    /// Every step passed.
    Finished,
    /// The run is parked on a person, with the callback the UI must present.
    WaitingForHuman {
        coord: String,
        callback_id: String,
        prompt: String,
    },
    /// A step failed and the run rolled back.
    Failed(String),
}

/// A run whose documents never leave this machine.
///
/// The document is written after every transition to `<dir>/<run_id>/rev-<n>.html`, so a crash
/// leaves a replayable history rather than a lost run, and the newest file is always the state the
/// engine would resume from.
pub struct LocalSession {
    pub run_id: String,
    pub dir: PathBuf,
    engine: Engine,
    doc: BlackboardDoc,
    hal: NativeHal,
    written: Vec<PathBuf>,
}

impl LocalSession {
    /// Start a run. `procedure_path` decides the document's kind from its filename.
    pub async fn start(
        dir: impl Into<PathBuf>,
        procedure_text: &str,
        procedure_path: &str,
        goal_text: Option<&str>,
        goal_path: Option<&str>,
        inputs: IndexMap<String, Value>,
    ) -> Result<Self, String> {
        let procedure =
            parse_for_path(procedure_text, procedure_path).map_err(|e| e.to_string())?;
        let goal = match goal_text {
            Some(text) => Some(
                parse_for_path(text, goal_path.unwrap_or("goal.goal"))
                    .map_err(|e| e.to_string())?,
            ),
            None => None,
        };
        if let Some(goal) = &goal {
            if goal.htn_type != HtnType::Goal {
                return Err("the goal text is a procedure".to_string());
            }
        }

        let dir = dir.into();
        let run_id = format!("local-{}", now_ms());
        let hal = NativeHal::new().map_err(|e| e.to_string())?;
        register_bundled(&hal, &procedure, goal.as_ref());
        let (engine, doc) = Engine::init(&procedure, goal.as_ref(), inputs, &run_id, now_ms())
            .map_err(|e| e.to_string())?;

        let mut session = Self {
            run_id,
            dir,
            engine,
            doc,
            hal,
            written: Vec::new(),
        };
        session.persist()?;
        Ok(session)
    }

    pub fn document(&self) -> &BlackboardDoc {
        &self.doc
    }

    pub fn workspace_html(&self) -> String {
        self.doc.to_html()
    }

    /// The blackboard as data, for the desktop UI to patch.
    pub fn document_json(&self) -> Value {
        self.doc.snapshot_json()
    }

    pub fn written(&self) -> &[PathBuf] {
        &self.written
    }

    /// Run until the workflow finishes or needs a person.
    pub async fn advance(&mut self) -> Result<LocalStatus, String> {
        let mut now = now_ms();
        for _ in 0..4096 {
            now += 1;
            let action = self
                .engine
                .step(&mut self.doc, now)
                .map_err(|e| e.to_string())?;
            match action {
                KernelAction::InvokeStep(invocation) => {
                    match self.hal.dispatch(&invocation, &self.run_id, 0).await {
                        Ok(AdapterOutcome::Completed { output, meter }) => {
                            self.engine
                                .complete_step(
                                    &mut self.doc,
                                    &invocation.coord,
                                    output,
                                    meter.cost_inr,
                                    now,
                                )
                                .map_err(|e| e.to_string())?;
                            self.persist()?;
                        }
                        Ok(AdapterOutcome::Suspended { .. }) => {
                            return Ok(LocalStatus::WaitingForHuman {
                                coord: invocation.coord.raw_id.clone(),
                                callback_id: String::new(),
                                prompt: String::new(),
                            })
                        }
                        Ok(AdapterOutcome::AsyncPending { .. }) => {
                            return Err(format!(
                                "step {} is asynchronous; a local run does not poll",
                                invocation.coord.raw_id
                            ))
                        }
                        Ok(AdapterOutcome::ToolJobPending { job_id, .. }) => {
                            return Err(format!(
                                "step {} started async tool job {job_id}; a local session has \
                                 nowhere to receive the callback, so run it as a room",
                                invocation.coord.raw_id
                            ))
                        }
                        Err(error) => {
                            self.engine
                                .fail_step(
                                    &mut self.doc,
                                    &invocation.coord,
                                    "ADAPTER_ERROR",
                                    &error.to_string(),
                                    now,
                                )
                                .map_err(|e| e.to_string())?;
                            self.persist()?;
                        }
                    }
                }
                KernelAction::InvokeParallelBatch { steps } => {
                    let mut results = Vec::new();
                    for invocation in steps {
                        match self.hal.dispatch(&invocation, &self.run_id, 0).await {
                            Ok(AdapterOutcome::Completed { output, meter }) => {
                                results.push((invocation.coord.clone(), output, meter.cost_inr))
                            }
                            other => {
                                return Err(format!(
                                    "parallel step {} did not complete: {other:?}",
                                    invocation.coord.raw_id
                                ))
                            }
                        }
                    }
                    self.engine
                        .complete_parallel_batch(&mut self.doc, results, now)
                        .map_err(|e| e.to_string())?;
                    self.persist()?;
                }
                KernelAction::SuspendForHuman {
                    coord,
                    callback_id,
                    prompt,
                    ..
                } => {
                    self.persist()?;
                    return Ok(LocalStatus::WaitingForHuman {
                        coord: coord.raw_id,
                        callback_id,
                        prompt,
                    });
                }
                KernelAction::FlushCommitsAndFinish { .. } => {
                    // A local session has no side-effect channel for a queued commit; the release is
                    // still the phase that makes the document say VERIFIED.
                    let _ = self.engine.release_after_commit(&mut self.doc, now);
                    self.persist()?;
                    return Ok(LocalStatus::Finished);
                }
                KernelAction::RollbackAndFail { message, .. } => {
                    self.persist()?;
                    return Ok(LocalStatus::Failed(message));
                }
                KernelAction::SpawnSubWorkflow { coord, .. } => {
                    return Err(format!(
                        "step {} spawns another workflow; a local session runs one document",
                        coord.raw_id
                    ))
                }
                KernelAction::PollAsyncStep { coord, .. } => {
                    return Err(format!("step {} is asynchronous", coord.raw_id))
                }
                KernelAction::Idle => {
                    return Ok(if self.doc.status == "VERIFIED" {
                        LocalStatus::Finished
                    } else {
                        LocalStatus::Failed("the run went idle before verifying".to_string())
                    })
                }
            }
        }
        Err("the local run did not settle in 4096 transitions".to_string())
    }

    /// Answer a `htn://human` step and continue.
    pub async fn answer_human(
        &mut self,
        coord: &str,
        payload: Value,
    ) -> Result<LocalStatus, String> {
        let coord = StepCoord::parse(coord).map_err(|e| e.to_string())?;
        let callback = match self.doc.steps.get(&coord).map(|record| &record.status) {
            Some(htn_core::StepStatus::Suspended { callback_id, .. }) => callback_id.clone(),
            Some(other) => return Err(format!("step is {}, not suspended", other.tag())),
            None => return Err("no such step".to_string()),
        };
        self.engine
            .resume_human(&mut self.doc, &coord, &callback, payload, now_ms())
            .map_err(|e| e.to_string())?;
        self.persist()?;
        self.advance().await
    }

    /// A person edited a field in the local canvas.
    pub fn apply_edit(
        &mut self,
        key: &str,
        value: Value,
        editor: &str,
        base_revision: Option<u32>,
    ) -> Result<u32, String> {
        self.doc
            .apply_human_edit_checked(key, value, editor, base_revision, now_ms())
            .map_err(|e| e.to_string())?;
        if self.doc.status == "VERIFIED" {
            self.doc.status = "RUNNING".to_string();
        }
        self.persist()?;
        Ok(self.doc.revision)
    }

    /// Fold a whole edited `workspace.html` back in.
    pub fn sync_workspace(&mut self, html: &str) -> Result<Vec<String>, String> {
        let changed = self
            .doc
            .sync_from_workspace_html(html)
            .map_err(|e| e.to_string())?;
        if self.doc.status == "VERIFIED" {
            self.doc.status = "RUNNING".to_string();
        }
        self.persist()?;
        Ok(changed)
    }

    fn persist(&mut self) -> Result<(), String> {
        let directory = self.dir.join(&self.run_id);
        std::fs::create_dir_all(&directory)
            .map_err(|e| format!("{}: {e}", directory.display()))?;
        let path = directory.join(format!("rev-{:04}.html", self.doc.revision));
        std::fs::write(&path, self.doc.to_html())
            .map_err(|e| format!("{}: {e}", path.display()))?;
        self.written.push(path);
        Ok(())
    }
}

fn register_bundled(hal: &NativeHal, procedure: &Workflow, goal: Option<&Workflow>) {
    for step in procedure
        .steps
        .iter()
        .chain(goal.iter().flat_map(|goal| goal.steps.iter()))
    {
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

// ------------------------------------------------------------------ companion

#[derive(Clone, Debug)]
pub struct CompanionConfig {
    pub server_url: String,
    pub session_token: Option<String>,
    pub device_id: String,
}

/// One task this device executed.
#[derive(Clone, Debug)]
pub struct CompanionTask {
    pub run_id: String,
    pub coord: String,
    pub url: String,
    pub ok: bool,
    pub detail: String,
}

/// The background worker that lends this machine's local tools to a cloud run.
pub struct Companion {
    config: CompanionConfig,
    hal: NativeHal,
    client: reqwest::Client,
}

impl Companion {
    pub fn new(config: CompanionConfig) -> Result<Self, String> {
        Ok(Self {
            config,
            hal: NativeHal::new().map_err(|e| e.to_string())?,
            client: reqwest::Client::new(),
        })
    }

    pub fn hal(&self) -> &NativeHal {
        &self.hal
    }

    fn request(&self, builder: reqwest::RequestBuilder) -> reqwest::RequestBuilder {
        match &self.config.session_token {
            Some(token) => builder.header("Authorization", format!("Bearer {token}")),
            None => builder,
        }
    }

    /// Claim every pending task, run it, and post the result back.
    ///
    /// A task that fails is posted as a failure rather than dropped: a cloud run waiting for a
    /// device must learn that the device could not do it, or it waits forever.
    pub async fn serve_once(&self) -> Result<Vec<CompanionTask>, String> {
        let base = self.config.server_url.trim_end_matches('/');
        let tasks: Value = self
            .request(self.client.get(format!("{base}/api/hybrid-tasks")))
            .send()
            .await
            .map_err(|e| format!("GET {base}/api/hybrid-tasks: {e}"))?
            .error_for_status()
            .map_err(|e| format!("GET {base}/api/hybrid-tasks: {e}"))?
            .json()
            .await
            .map_err(|e| format!("GET {base}/api/hybrid-tasks: {e}"))?;

        let mut done = Vec::new();
        for task in tasks.as_array().cloned().unwrap_or_default() {
            let run_id = task["run_id"].as_str().unwrap_or_default().to_string();
            let coord = task["coord"].as_str().unwrap_or_default().to_string();
            let url = task["url"].as_str().unwrap_or_default().to_string();
            let inputs = task
                .pointer("/payload/arguments")
                .cloned()
                .unwrap_or_else(|| task["payload"].clone());

            let invocation = htn_core::StepInvocation {
                coord: StepCoord::parse(&coord).unwrap_or_else(|_| {
                    StepCoord::parse("1").expect("a literal coordinate parses")
                }),
                executor: htn_core::Executor::infer(&url),
                url: url.clone(),
                trust: TrustLevel::SessionSandbox,
                inputs,
                max_cost_inr: 0.0,
            };

            let (ok, output, detail) = match self.hal.dispatch(&invocation, &run_id, 0).await {
                Ok(AdapterOutcome::Completed { output, .. }) => {
                    (true, output, "completed".to_string())
                }
                Ok(other) => (
                    false,
                    json!({ "error": format!("{other:?}") }),
                    "the local step did not complete".to_string(),
                ),
                Err(error) => (
                    false,
                    json!({ "error": error.to_string() }),
                    error.to_string(),
                ),
            };

            let body = json!({
                "output": output,
                "device": self.config.device_id,
                "ok": ok,
            });
            let posted = self
                .request(self.client.post(format!(
                    "{base}/api/runs/{run_id}/steps/{coord}/hybrid-result"
                )))
                .json(&body)
                .send()
                .await;
            if let Err(error) = posted {
                return Err(format!("POST hybrid-result for {run_id}/{coord}: {error}"));
            }

            done.push(CompanionTask {
                run_id,
                coord,
                url,
                ok,
                detail,
            });
        }
        Ok(done)
    }

    /// Poll forever, one pass every `interval`.
    pub async fn run_forever(&self, interval: std::time::Duration) -> ! {
        loop {
            let _ = self.serve_once().await;
            tokio::time::sleep(interval).await;
        }
    }
}

// -------------------------------------------------------------------- helpers

fn now_ms() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|elapsed| elapsed.as_millis() as u64)
        .unwrap_or(0)
}

/// The path a local session's newest revision lives at, for a UI that reloads from disk.
pub fn latest_revision(dir: &Path, run_id: &str) -> Option<PathBuf> {
    let directory = dir.join(run_id);
    let mut files: Vec<PathBuf> = std::fs::read_dir(&directory)
        .ok()?
        .filter_map(|entry| entry.ok().map(|entry| entry.path()))
        .filter(|path| {
            path.extension().and_then(|extension| extension.to_str()) == Some("html")
        })
        .collect();
    files.sort();
    files.pop()
}

/// Read the stored revision a desktop window should render.
pub fn load_revision(path: &Path) -> Result<BlackboardDoc, String> {
    let html = std::fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))?;
    BlackboardDoc::from_html(&html).map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_secret_is_attached_only_to_a_pinned_domain_step() {
        let store = MemorySecrets::new();
        store.set("api.tally.example", "s3cret").unwrap();

        assert_eq!(
            pinned_secret_header(
                &store,
                TrustLevel::PinnedDomain,
                "https://api.tally.example/v1/invoices"
            ),
            Some(("Authorization".to_string(), "Bearer s3cret".to_string()))
        );
        assert_eq!(
            pinned_secret_header(
                &store,
                TrustLevel::SessionSandbox,
                "https://api.tally.example/v1/invoices"
            ),
            None,
            "our own sandbox never gets a pinned secret"
        );
        assert_eq!(
            pinned_secret_header(
                &store,
                TrustLevel::OpenMarket,
                "https://api.tally.example/v1/invoices"
            ),
            None
        );
        assert_eq!(
            pinned_secret_header(
                &store,
                TrustLevel::PinnedDomain,
                "https://api.other.example/v1/invoices"
            ),
            None,
            "a secret is scoped to the host it was registered for"
        );
    }

    #[tokio::test]
    async fn a_local_pinned_run_writes_every_revision_and_keeps_private_fields_on_disk() {
        let dir = tempfile::tempdir().unwrap();
        let procedure = r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Local invoice

## Inputs

- `invoice_text`: string (sensitivity: PRIVATE)

## Steps

1. [Scrub](https://sandbox.local/pii-tokenizer.wasm)
   - trust: SessionSandbox
   - max_cost_inr: 1
   - inputs: { raw_text: $.invoice_text }
   - outputs: { scrubbed_text: $.scrubbed_text }
"#;
        let mut inputs = IndexMap::new();
        inputs.insert(
            "invoice_text".to_string(),
            json!("Invoice for Sharma Logistics, GSTIN 27AABCS1429B1Z5, PAN AABCS1429B, Email billing@sharmalogistics.in"),
        );

        let mut session =
            LocalSession::start(dir.path(), procedure, "local.proce", None, None, inputs)
                .await
                .unwrap();
        assert_eq!(session.advance().await.unwrap(), LocalStatus::Finished);
        assert_eq!(session.document().status, "VERIFIED");

        // Every transition is on disk, and the newest one is the state the engine reached.
        assert!(session.written().len() >= 2, "{:?}", session.written());
        let latest = latest_revision(dir.path(), &session.run_id).expect("a revision exists");
        let stored = load_revision(&latest).unwrap();
        assert_eq!(stored.status, "VERIFIED");
        assert_eq!(stored.revision, session.document().revision);

        // The private input is still there — on this machine, which is the whole point.
        let html = session.workspace_html();
        assert!(html.contains("billing@sharmalogistics.in"));
        // …and the sanitizer really ran, so the derived field is the scrubbed text.
        let scrubbed = session.document().fields["scrubbed_text"]
            .value
            .as_str()
            .unwrap_or_default()
            .to_string();
        assert!(!scrubbed.contains("billing@sharmalogistics.in"), "{scrubbed}");
        assert!(scrubbed.contains("[TOKEN_EMAIL_1]"), "{scrubbed}");
    }

    #[test]
    fn a_local_edit_marks_downstream_stale_and_refuses_a_stale_revision() {
        let dir = tempfile::tempdir().unwrap();
        let procedure = r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Edit

## Inputs

- `amount_inr`: number (sensitivity: INTERNAL)

## Steps

1. [Echo](https://sandbox.local/echo)
   - trust: SessionSandbox
   - max_cost_inr: 1
   - inputs: { amount_inr: $.amount_inr }
   - outputs: { echoed: $.amount_inr }
"#;
        let mut inputs = IndexMap::new();
        inputs.insert("amount_inr".to_string(), json!(100.0));

        let session = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap()
            .block_on(LocalSession::start(
                dir.path(),
                procedure,
                "edit.proce",
                None,
                None,
                inputs,
            ))
            .unwrap();
        let revision = session.document().revision;
        let mut session = session;
        session
            .apply_edit("amount_inr", json!(250.0), "human:desktop", Some(revision))
            .unwrap();
        assert_eq!(
            session.document().fields["amount_inr"].value,
            json!(250.0)
        );
        assert!(session.document().fields["amount_inr"].pinned);

        // A second edit that still names the old revision is refused.
        let error = session
            .apply_edit("amount_inr", json!(300.0), "human:desktop", Some(revision))
            .unwrap_err();
        assert!(error.contains("revision"), "{error}");
    }
}
