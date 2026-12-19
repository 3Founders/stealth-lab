//! The native host: every protocol, the sandbox, and the workspace.
//!
//! This is the implementation a Tauri shell or a server worker uses. The kernel decides *what* to
//! run and hands over a URL plus projected inputs; this decides *how*, and [`NativeHal::dispatch`]
//! is the single place that maps a URL scheme to a wire protocol.
//!
//! ## Cost is measured here, never reported by the far side
//!
//! A `.wasm` step is charged the fuel it burned in the sandbox. A remote step is charged what the
//! gateway metered in `X-HTN-Metered-Cost-INR`, **clamped to the step's bid** — a gateway can
//! report less than the bid, never more — or the bid itself when the header is absent. No number
//! in a response body is ever read as a price. A worker that could name its own price could name
//! zero.

use std::collections::HashMap;
use std::net::IpAddr;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};

use async_trait::async_trait;
use base64::Engine as _;
use htn_core::parser::{parse_for_path, TrustLevel, Workflow};
use htn_core::{Engine, Executor, HtnType, KernelAction, ParentLink, PlatformHal, StepInvocation};
use indexmap::IndexMap;
use serde_json::{json, Value};

use crate::adapters::db::{self, DbKind, HypertextStore};
use crate::adapters::{self, a2a, http, human, langserve, mcp_stdio, webmcp, AdapterOutcome};
use crate::manifest::{self, HtnManifest};
use crate::wasm_sandbox::{SandboxLimits, WasmSandbox};
use crate::HalError;

/// One million fuel units costs ₹0.001. Fuel is deterministic, so this rate makes a step's price
/// reproducible; wall time is recorded alongside it but does not enter the price.
pub const INR_PER_MILLION_FUEL: f64 = 0.001;
/// How long the room sleeps before its own safety-net re-check of an async tool job.
pub const DEFAULT_TOOL_POLL_SEC: u64 = 2;
/// The kernel's own deadline for an async tool job when the bridge names none. The bridge may send a
/// shorter `timeout_sec` (a tool's `max_duration_s`); this is the ceiling that guarantees a parked
/// room cannot wait forever.
pub const DEFAULT_TOOL_JOB_TIMEOUT_SEC: u64 = 15 * 60;
/// Reads decrypted bytes + content-type for a room-scoped `bb:sha256/<digest>` blob so `[model]`
/// steps can forward uploaded image inputs as OpenAI-compatible multimodal `image_url` blocks.
#[async_trait]
pub trait BlobReader: Send + Sync {
    async fn read_blob(&self, room_id: &str, digest: &str) -> Result<Option<(Vec<u8>, String)>, String>;
}

/// What the host measured for the last sandbox call.
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct MeterReading {
    pub fuel: u64,
    pub elapsed_ms: u64,
    pub cost_inr: f64,
}

/// A step handed to a connected device: a browser tab for WebMCP, a desktop CLI for local stdio.
#[derive(Clone, Debug, PartialEq, serde::Serialize)]
pub struct HybridTask {
    pub task_id: String,
    pub run_id: String,
    pub coord: String,
    pub url: String,
    pub payload: Value,
    pub claimed_by: Option<String>,
}

pub type BoxFuture<'a, T> = std::pin::Pin<Box<dyn std::future::Future<Output = T> + Send + 'a>>;

/// Remote `.wasm` bytes, keyed by the URL they came from and bounded.
///
/// A step resolves the same module up to four times (validate, imports, run, meter), and each of
/// those used to be a fresh GET plus a fresh SHA-256. The bytes are immutable code identified by
/// their digest, so the second look is a map hit. Bounded because a document may name many URLs and
/// this host serves many documents.
#[derive(Default)]
pub struct BoundedWasmCache {
    entries: HashMap<String, (String, Vec<u8>)>,
    order: Vec<String>,
    bytes: usize,
}

impl BoundedWasmCache {
    /// 32 modules or 16 MiB, whichever comes first.
    const MAX_ENTRIES: usize = 32;
    const MAX_BYTES: usize = 16 * 1024 * 1024;

    fn get(&self, url: &str) -> Option<(String, Vec<u8>)> {
        self.entries.get(url).cloned()
    }

    fn put(&mut self, url: String, digest: String, bytes: Vec<u8>) {
        if bytes.len() > Self::MAX_BYTES {
            return;
        }
        if let Some((_, old)) = self.entries.insert(url.clone(), (digest, bytes.clone())) {
            self.bytes = self.bytes.saturating_sub(old.len());
        } else {
            self.order.push(url);
        }
        self.bytes += bytes.len();
        while self.order.len() > Self::MAX_ENTRIES || self.bytes > Self::MAX_BYTES {
            let Some(oldest) = self.order.first().cloned() else {
                break;
            };
            self.order.remove(0);
            if let Some((_, dropped)) = self.entries.remove(&oldest) {
                self.bytes = self.bytes.saturating_sub(dropped.len());
            }
        }
    }

    fn clear(&mut self) {
        self.entries.clear();
        self.order.clear();
        self.bytes = 0;
    }
}

pub struct NativeHal {
    sandbox: WasmSandbox,
    client: reqwest::Client,
    /// The client for URLs a *document* named: it does not follow redirects, so a 3xx is a refusal
    /// rather than a hop to an address the guard never saw.
    guarded: reqwest::Client,
    /// Refuse a document-named endpoint whose name resolves to a private address. Off in the
    /// library (the test mocks and the desktop companion talk to loopback on purpose); the
    /// `htn-server` binary turns it on.
    ssrf_guard: bool,
    /// url -> wasm bytes, for modules the host already has.
    modules: Mutex<HashMap<String, Vec<u8>>>,
    /// url -> (digest, bytes) for a remote module that was already fetched and verified.
    remote_wasm: Mutex<BoundedWasmCache>,
    /// origin -> Ed25519 public key, base64.
    manifest_keys: Mutex<HashMap<String, String>>,
    manifests: Mutex<HashMap<String, HtnManifest>>,
    stdio_servers: Mutex<HashMap<String, mcp_stdio::StdioServer>>,
    hybrid: Mutex<Vec<HybridTask>>,
    workspace: Mutex<HashMap<String, String>>,
    workspace_dir: Option<PathBuf>,
    /// host -> bearer secret. Only ever sent to a `PinnedDomain` step on that host.
    secrets: Mutex<HashMap<String, String>>,
    scripted: Mutex<HashMap<String, Value>>,
    clock: AtomicU64,
    calls: Mutex<Vec<String>>,
    last: Mutex<MeterReading>,
    next_id: AtomicU64,
    callback_secret: Vec<u8>,
    /// The product's own tables, for `db://` steps. `None` on a host with no database.
    store: Option<Arc<dyn HypertextStore>>,
    /// Where a `python` step's script is run, and the token that service requires. `None` means the
    /// host refuses, because the kernel does not execute scripts in its own process.
    script_runner: Option<String>,
    script_runner_token: Option<String>,
    /// The one model endpoint a bearer token may be sent to. A document may name any URL, so the
    /// token is attached only when the URL is exactly this one — otherwise a published Way could
    /// point a model step at a stranger's host and be handed the deployment's key.
    model_endpoint: Option<String>,
    model_token: Option<String>,
    /// The header the model token rides in. `Authorization: Bearer` for a provider; a deployment
    /// whose gateway authenticates services with its own header (kell's `x-stealth-service-token`)
    /// names that instead, and the token is sent as-is (no scheme to guess).
    model_auth_header: String,
    /// `run_id -> (traceparent, request id)`, so an outbound kernel call carries the trace the
    /// request that opened the room started. Set by the room worker on claim.
    traces: Mutex<HashMap<String, (String, Option<String>)>>,
    /// Where a `tool://<registration>/<tool>` step is executed: the product's bridge, which holds the
    /// credential and the manifest pins. `None` means a tool step refuses — the kernel never dials a
    /// user-supplied URL itself (S04 §3.6).
    tool_gateway: Option<String>,
    /// The shared secret the bridge requires.
    internal_token: Option<String>,
    /// Optional room blob reader for forwarding `bb:sha256/...` image inputs to multimodal `[model]` steps.
    blob_reader: Option<Arc<dyn BlobReader>>,
    /// Slice 31 #3: Per-endpoint circuit breaker (`Closed` -> `Open` -> `HalfOpen`) shared across
    /// all runs on this host so unhealthy model/tool endpoints fail over in <1ms.
    circuit_breakers: Arc<htn_core::CircuitBreakerRegistry>,
}

impl NativeHal {
    /// How many diagnostic call entries are kept. See [`NativeHal::note`].
    const MAX_CALLS: usize = 512;
    /// How many in-memory `workspace.html` documents are kept. A file-backed workspace is not
    /// counted: the directory is the owner's.
    const MAX_WORKSPACES: usize = 128;

    pub fn new() -> Result<Self, HalError> {
        Self::with_limits(SandboxLimits::default())
    }

    pub fn with_limits(limits: SandboxLimits) -> Result<Self, HalError> {
        Ok(Self {
            sandbox: WasmSandbox::new(limits)?,
            client: http::client()?,
            guarded: http::guarded_client()?,
            ssrf_guard: false,
            modules: Mutex::new(HashMap::new()),
            remote_wasm: Mutex::new(BoundedWasmCache::default()),
            manifest_keys: Mutex::new(HashMap::new()),
            manifests: Mutex::new(HashMap::new()),
            stdio_servers: Mutex::new(HashMap::new()),
            hybrid: Mutex::new(Vec::new()),
            workspace: Mutex::new(HashMap::new()),
            workspace_dir: None,
            secrets: Mutex::new(HashMap::new()),
            scripted: Mutex::new(HashMap::new()),
            clock: AtomicU64::new(1_000),
            calls: Mutex::new(Vec::new()),
            last: Mutex::new(MeterReading::default()),
            next_id: AtomicU64::new(1),
            callback_secret: {
                use sha2::{Digest, Sha256};
                use std::collections::hash_map::RandomState;
                use std::hash::{BuildHasher, Hasher};
                let mut h = Sha256::new();
                h.update(RandomState::new().build_hasher().finish().to_le_bytes());
                h.update(RandomState::new().build_hasher().finish().to_le_bytes());
                h.update(std::process::id().to_le_bytes());
                if let Ok(d) = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH) {
                    h.update(d.as_nanos().to_le_bytes());
                }
                h.finalize().to_vec()
            },
            store: None,
            script_runner: None,
            script_runner_token: None,
            model_endpoint: None,
            model_token: None,
            model_auth_header: "Authorization".to_string(),
            traces: Mutex::new(HashMap::new()),
            tool_gateway: None,
            internal_token: None,
            blob_reader: None,
            circuit_breakers: Arc::new(htn_core::CircuitBreakerRegistry::new(3, 60_000)),
        })
    }

    /// Refuse a document-named endpoint whose name resolves to a private address, and refuse a
    /// redirect from one. The `htn-server` binary turns this on (`HTN_SSRF_GUARD`); the library
    /// default is off because the desktop companion and the test mocks talk to loopback on purpose.
    pub fn with_ssrf_guard(mut self, on: bool) -> Self {
        self.ssrf_guard = on;
        self
    }

    /// Point tool steps at the product's bridge, and give the host the shared secret it requires.
    pub fn with_tool_gateway(mut self, base: impl Into<String>, token: Option<String>) -> Self {
        let base = base.into();
        if !base.trim().is_empty() {
            self.tool_gateway = Some(base.trim().trim_end_matches('/').to_string());
        }
        self.internal_token = token.filter(|t| !t.trim().is_empty());
        self
    }

    /// Wire a room blob reader so `[model]` steps can resolve `bb:sha256/...` image inputs directly.
    pub fn with_blob_reader(mut self, reader: Arc<dyn BlobReader>) -> Self {
        self.blob_reader = Some(reader);
        self
    }

    /// Override the per-endpoint circuit breaker registry (useful for custom thresholds or tests).
    pub fn with_circuit_breakers(
        mut self,
        breakers: Arc<htn_core::CircuitBreakerRegistry>,
    ) -> Self {
        self.circuit_breakers = breakers;
        self
    }

    /// Access the host's per-endpoint circuit breaker registry.
    pub fn circuit_breakers(&self) -> &Arc<htn_core::CircuitBreakerRegistry> {
        &self.circuit_breakers
    }

    fn circuit_breaker_key(url: &str) -> String {
        if let Ok(parsed) = reqwest::Url::parse(url) {
            if matches!(parsed.scheme(), "http" | "https") {
                if let Some(host) = parsed.host_str() {
                    return match parsed.port() {
                        Some(p) => format!("{}://{host}:{p}", parsed.scheme()),
                        None => format!("{}://{host}", parsed.scheme()),
                    };
                }
            }
        }
        url.to_string()
    }

    fn wall_now_ms() -> u64 {
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0)
    }

    /// Give the host a script runner, so a `python` step has somewhere to execute.
    ///
    /// The kernel never runs the script itself. A document that can name a program would be a
    /// remote code execution primitive with extra steps — the same reason `mcp+stdio` names an
    /// allowlisted server id rather than a command line.
    pub fn with_script_runner(mut self, url: impl Into<String>, token: Option<String>) -> Self {
        self.script_runner = Some(url.into());
        self.script_runner_token = token;
        self
    }

    /// Give the host the one endpoint a `model` step may authenticate to.
    ///
    /// A document names the URL, and a document can be published by anyone. So the token is sent
    /// only when the step's URL is exactly this endpoint — not on a prefix, not on the host. A
    /// model step to any other URL still runs; it simply carries no credential.
    pub fn with_model_endpoint(mut self, url: impl Into<String>, token: Option<String>) -> Self {
        self.model_endpoint = Some(url.into());
        self.model_token = token;
        self
    }

    /// Which header the model token is sent in. Default `Authorization` (a `Bearer` scheme); any
    /// other name means a gateway that authenticates services with its own header, sent verbatim.
    pub fn with_model_auth_header(mut self, header: impl Into<String>) -> Self {
        let header = header.into();
        if !header.trim().is_empty() {
            self.model_auth_header = header.trim().to_string();
        }
        self
    }

    /// Give the host the product's tables, so `db://procedures/<id>` and `db://goals/<id>` resolve.
    pub fn with_store(mut self, store: Arc<dyn HypertextStore>) -> Self {
        self.store = Some(store);
        self
    }

    pub fn has_store(&self) -> bool {
        self.store.is_some()
    }

    pub fn with_workspace_dir(mut self, dir: impl Into<PathBuf>) -> Self {
        self.workspace_dir = Some(dir.into());
        self
    }

    /// The secret that signs `htn://human` callbacks. A deployment sets its own.
    pub fn with_callback_secret(mut self, secret: impl Into<Vec<u8>>) -> Self {
        self.callback_secret = secret.into();
        self
    }

    pub fn sandbox(&self) -> &WasmSandbox {
        &self.sandbox
    }

    /// Read a stored document through this host's store.
    ///
    /// A dispatched step resolves a `db://` reference itself; a *child room* needs the text before
    /// there is anything to dispatch, so the worker asks for it here. `None` is "not available to
    /// this caller", the same answer the step path gives, so a child cannot enumerate another
    /// tenant's procedures by watching which ids answer.
    pub async fn load_document(
        &self,
        kind: DbKind,
        caller: &str,
        id: &str,
    ) -> Result<Option<(String, String)>, HalError> {
        let store = self.store.as_ref().ok_or_else(|| {
            HalError::Protocol("this host has no database, so a stored document cannot resolve".to_string())
        })?;
        let stored = store
            .load(kind, caller, id)
            .await
            .map_err(HalError::Protocol)?;
        Ok(stored.map(|stored| (stored.body, stored.source)))
    }

    /// Fetch a document (a `.procedure.md`, a `.goal.md`) as text.
    ///
    /// Inherent rather than a `PlatformHal` method because that trait is `?Send` (it also serves the
    /// wasm and desktop hosts) and a room worker is a `Send` task. Same guard as any other
    /// document-named URL: shape, resolution and no redirects.
    pub async fn fetch_document(&self, url: &str) -> Result<String, HalError> {
        let bytes = http::guarded_get_bytes(&self.guarded, url, self.ssrf_guard).await?;
        self.note(format!("doc:{url}"));
        String::from_utf8(bytes).map_err(|e| HalError::Other(format!("{url} is not UTF-8: {e}")))
    }

    /// Fetch a stored Kell Way's compiled `.procedure.md` through the operator-configured internal
    /// bridge (`HTN_TOOL_GATEWAY`).
    ///
    /// `X-HTN-Internal-Token` is sent ONLY to `self.tool_gateway` (never to a document-named host),
    /// and `X-HTN-Subject` carries the room's caller so the product enforces public/owner visibility.
    pub async fn fetch_way_document(&self, way_id: &str, caller: &str) -> Result<String, HalError> {
        let id = way_id.trim();
        if id.is_empty()
            || id.contains('/')
            || id.contains('\\')
            || id.contains('?')
            || id.contains('#')
            || id.contains("..")
        {
            return Err(HalError::Protocol(format!("invalid way id `{way_id}`")));
        }
        let base = self.tool_gateway.as_deref().ok_or_else(|| {
            HalError::Protocol(
                "this host has no Way bridge configured (HTN_TOOL_GATEWAY), so a nested Way cannot resolve"
                    .to_string(),
            )
        })?;
        let url = format!("{base}/v1/internal/ways/{id}/procedure.md");
        let mut req = self.client.get(&url).timeout(std::time::Duration::from_secs(15));
        if let Some(token) = &self.internal_token {
            req = req.header("x-htn-internal-token", token);
        }
        if !caller.trim().is_empty() {
            req = req.header("x-htn-subject", caller.trim());
        }
        let response = req
            .send()
            .await
            .map_err(|e| HalError::Transport(format!("GET {url}: {e}")))?;
        let status = response.status();
        if status.as_u16() == 404 {
            return Err(HalError::Protocol(format!(
                "way `{id}` is not available to this run"
            )));
        }
        if !status.is_success() {
            return Err(HalError::Transport(format!(
                "way bridge answered {} for way `{id}`",
                status.as_u16()
            )));
        }
        let text = response
            .text()
            .await
            .map_err(|e| HalError::Transport(format!("GET {url} body: {e}")))?;
        self.note(format!("way:{id}"));
        Ok(text)
    }

    /// Deliver a queued `commit: true` step's side effect.
    ///
    /// This is phase two of the run: the step ran, the assertion passed, and the effect is delivered
    /// only once the whole run is ready — with the step's idempotency key, so a retried flush is the
    /// same request. The URL comes from the document, so it is guarded like any other document-named
    /// endpoint.
    pub async fn commit(
        &self,
        url: &str,
        payload: &Value,
        idempotency_key: &str,
    ) -> Result<(), HalError> {
        let headers = vec![
            ("Idempotency-Key".to_string(), idempotency_key.to_string()),
            ("X-HTN-Commit".to_string(), "1".to_string()),
        ];
        let outcome = http::guarded_post_json(
            &self.guarded,
            url,
            payload,
            &headers,
            self.ssrf_guard,
        )
        .await?;
        if !(200..=299).contains(&outcome.status) {
            return Err(HalError::Protocol(format!(
                "commit to {url} answered {}: {}",
                outcome.status, outcome.body
            )));
        }
        self.note(format!("commit:{url}"));
        Ok(())
    }

    /// The digest of a module the host already holds, so a counterexample can name the exact
    /// `.wasm` that produced the value. `None` when the step did not run a local module.
    pub fn module_digest(&self, url: &str) -> Option<String> {
        self.local_module(url)
            .map(|bytes| WasmSandbox::digest(&bytes))
    }

    pub fn client(&self) -> &reqwest::Client {
        &self.client
    }

    /// Pin a module by the digest of its bytes.
    pub fn register_wasm(&self, url: &str, bytes: impl Into<Vec<u8>>) {
        self.modules
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .insert(url.to_string(), bytes.into());
    }

    /// Register a local tool. The URL names the id, never the command.
    pub fn register_stdio(&self, id: &str, server: mcp_stdio::StdioServer) {
        self.stdio_servers
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .insert(id.to_string(), server);
    }

    /// Trust an origin's manifest by pinning its Ed25519 public key.
    pub fn pin_manifest_key(&self, origin: &str, public_key_b64: &str) {
        self.manifest_keys
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .insert(origin.trim_end_matches('/').to_string(), public_key_b64.to_string());
    }

    /// A bearer secret for one host. It is only ever attached to a `PinnedDomain` step.
    pub fn set_secret(&self, host: &str, secret: &str) {
        self.secrets
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .insert(host.to_string(), secret.to_string());
    }

    /// A canned answer, for tests and for offline demos.
    pub fn script_url(&self, url: &str, response: Value) {
        self.scripted
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .insert(url.to_string(), response);
    }

    pub fn script_tool(&self, name: &str, response: Value) {
        self.script_url(&format!("tool:{name}"), response);
    }

    /// The recorded response for a URL, when the host has one.
    ///
    /// A shadow replay uses this to re-run a step against what the far side *did* say, without
    /// calling it again. `None` means "unrecorded", which a replay treats as a failure rather than
    /// as an invitation to use the network.
    pub fn recorded_response(&self, url: &str) -> Option<Value> {
        self.scripted(url)
    }

    /// True when the host already holds the module for a `.wasm` URL.
    pub fn has_local_module(&self, url: &str) -> bool {
        self.local_module(url).is_some()
    }

    pub fn last_reading(&self) -> MeterReading {
        *self.last.lock().unwrap_or_else(|p| p.into_inner())
    }

    pub fn cost_for_fuel(fuel: u64) -> f64 {
        (fuel as f64 / 1_000_000.0) * INR_PER_MILLION_FUEL
    }

    pub fn calls(&self) -> Vec<String> {
        self.calls.lock().unwrap_or_else(|p| p.into_inner()).clone()
    }

    /// Drop the transient state of a host that is being handed to a different owner.
    ///
    /// A server that serves many rooms must **not** call this: `calls`, `workspace` and `hybrid` are
    /// shared, so clearing them when one room starts would drop another room's pending hybrid task.
    /// That is why the two unbounded ones are capped instead. A companion that runs one document at
    /// a time calls this between documents.
    pub fn reset(&self) {
        self.calls
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .clear();
        self.workspace
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .clear();
        self.hybrid
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .clear();
        self.remote_wasm
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .clear();
    }

    pub fn advance(&self, by_ms: u64) {
        self.clock.fetch_add(by_ms, Ordering::SeqCst);
    }

    pub fn human_callback(&self, run_id: &str, coord: &str, revision: u32) -> String {
        human::callback_token(&self.callback_secret, run_id, coord, revision)
    }

    pub fn verify_human_callback(
        &self,
        run_id: &str,
        coord: &str,
        revision: u32,
        token: &str,
    ) -> bool {
        human::verify_callback(&self.callback_secret, run_id, coord, revision, token)
    }

    // ------------------------------------------------------------- hybrid queue

    /// Hand a step to a connected device and park it.
    pub fn delegate_hybrid(
        &self,
        invocation: &StepInvocation,
        run_id: &str,
    ) -> Result<AdapterOutcome, HalError> {
        let payload = if invocation.url.starts_with(webmcp::PREFIX) {
            let (origin, tool) = webmcp::parse(&invocation.url)?;
            webmcp::task_payload(&origin, &tool, &invocation.inputs)
        } else {
            let (server, tool) = mcp_stdio::parse(&invocation.url)?;
            json!({
                "kind": "stdio",
                "server": server,
                "tool": tool,
                "arguments": invocation.inputs,
            })
        };

        let task_id = format!("hyb-{}", self.next());
        let task = HybridTask {
            task_id: task_id.clone(),
            run_id: run_id.to_string(),
            coord: invocation.coord.raw_id.clone(),
            url: invocation.url.clone(),
            payload,
            claimed_by: None,
        };
        self.hybrid
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .push(task);
        self.note(format!("hybrid:{}", invocation.coord.raw_id));
        Ok(AdapterOutcome::Suspended {
            callback_id: task_id,
            expires_at_ms: None,
        })
    }

    pub fn hybrid_tasks(&self, run_id: &str) -> Vec<HybridTask> {
        self.hybrid
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .iter()
            .filter(|task| task.run_id == run_id && task.claimed_by.is_none())
            .cloned()
            .collect()
    }

    /// A device takes the oldest unclaimed task for a run.
    pub fn claim_hybrid(&self, run_id: &str, device: &str) -> Option<HybridTask> {
        let mut tasks = self.hybrid.lock().unwrap_or_else(|p| p.into_inner());
        let task = tasks
            .iter_mut()
            .find(|task| task.run_id == run_id && task.claimed_by.is_none())?;
        task.claimed_by = Some(device.to_string());
        Some(task.clone())
    }

    /// The device posts the result back; the runner completes the step with it.
    pub fn take_hybrid_result(&self, run_id: &str, coord: &str) -> Option<HybridTask> {
        let mut tasks = self.hybrid.lock().unwrap_or_else(|p| p.into_inner());
        let index = tasks
            .iter()
            .position(|task| task.run_id == run_id && task.coord == coord)?;
        Some(tasks.remove(index))
    }

    // ------------------------------------------------------------- dispatch

    /// Execute one step, whatever protocol its URL names.
    pub fn dispatch<'a>(
        &'a self,
        invocation: &'a StepInvocation,
        run_id: &'a str,
        depth: u32,
    ) -> BoxFuture<'a, Result<AdapterOutcome, HalError>> {
        self.dispatch_as(invocation, run_id, depth, None)
    }

    /// Execute one step as a named caller.
    ///
    /// The caller is what a `db://` step is authorised against: the store answers for *this*
    /// tenant/owner and returns nothing for anyone else's row. Every other adapter ignores it,
    /// which is why it is an argument here rather than a field — one host serves many runs.
    pub fn dispatch_as<'a>(
        &'a self,
        invocation: &'a StepInvocation,
        run_id: &'a str,
        depth: u32,
        caller: Option<&'a str>,
    ) -> BoxFuture<'a, Result<AdapterOutcome, HalError>> {
        Box::pin(async move {
            // Declarative sweep fan-out: when `- sweep: <expr>` was declared on this step,
            // `engine.prepare` attaches `__htn_sweep_items`. Decompose dynamically into bounded
            // parallel child invocations and aggregate their results into one structured output.
            if let Some(items) = invocation
                .inputs
                .get("__htn_sweep_items")
                .and_then(Value::as_array)
            {
                if matches!(
                    invocation.executor,
                    Executor::Mcp | Executor::Model | Executor::Http | Executor::Python
                ) {
                    return self
                        .run_sweep(invocation, items, run_id, depth, caller)
                        .await;
                }
            }
            // Slice 31 #3: Declarative fallback chain (`[model][A | B]` / `[tool][A | B]`) with
            // per-endpoint circuit breaker failover.
            let fallback_urls: Vec<String> = invocation
                .inputs
                .get("__htn_fallback_urls")
                .and_then(Value::as_array)
                .map(|arr| {
                    arr.iter()
                        .filter_map(Value::as_str)
                        .map(str::trim)
                        .filter(|s| !s.is_empty())
                        .map(str::to_string)
                        .collect()
                })
                .unwrap_or_default();

            let track_breaker = matches!(
                invocation.executor,
                Executor::Model
                    | Executor::Mcp
                    | Executor::Http
                    | Executor::A2a
                    | Executor::Langserve
            );

            if fallback_urls.is_empty() {
                let res = self
                    .dispatch_single_as(invocation, run_id, depth, caller)
                    .await;
                if track_breaker {
                    let key = Self::circuit_breaker_key(&invocation.url);
                    match &res {
                        Ok(_) => self.circuit_breakers.record_success(&key),
                        Err(_) => self
                            .circuit_breakers
                            .record_failure(&key, Self::wall_now_ms()),
                    }
                }
                return res;
            }

            let mut base_inputs = invocation.inputs.clone();
            if let Some(obj) = base_inputs.as_object_mut() {
                obj.remove("__htn_fallback_urls");
            }
            let mut candidates = Vec::with_capacity(1 + fallback_urls.len());
            candidates.push(invocation.url.clone());
            candidates.extend(fallback_urls);

            let mut last_err: Option<HalError> = None;
            let mut attempted_any = false;
            for (idx, cand_url) in candidates.iter().enumerate() {
                let key = Self::circuit_breaker_key(cand_url);
                let now_ms = Self::wall_now_ms();
                if !self.circuit_breakers.allow(&key, now_ms) {
                    self.note(format!("circuit:skip_open:{key}"));
                    continue;
                }
                attempted_any = true;
                let cand_inv = StepInvocation {
                    coord: invocation.coord.clone(),
                    url: cand_url.clone(),
                    executor: if idx == 0 {
                        invocation.executor
                    } else {
                        Executor::infer(cand_url)
                    },
                    trust: invocation.trust,
                    inputs: base_inputs.clone(),
                    max_cost_inr: invocation.max_cost_inr,
                };
                match self
                    .dispatch_single_as(&cand_inv, run_id, depth, caller)
                    .await
                {
                    Ok(outcome) => {
                        self.circuit_breakers.record_success(&key);
                        if idx > 0 {
                            self.note(format!("fallback:used:{cand_url}"));
                        }
                        return Ok(outcome);
                    }
                    Err(err) => {
                        self.circuit_breakers.record_failure(&key, Self::wall_now_ms());
                        last_err = Some(err);
                    }
                }
            }

            if !attempted_any {
                // Every endpoint in the chain had an open circuit; probe the primary once so
                // recovery is still possible without deadlocking.
                let primary_inv = StepInvocation {
                    coord: invocation.coord.clone(),
                    url: invocation.url.clone(),
                    executor: invocation.executor,
                    trust: invocation.trust,
                    inputs: base_inputs,
                    max_cost_inr: invocation.max_cost_inr,
                };
                let key = Self::circuit_breaker_key(&invocation.url);
                let res = self
                    .dispatch_single_as(&primary_inv, run_id, depth, caller)
                    .await;
                match &res {
                    Ok(_) => self.circuit_breakers.record_success(&key),
                    Err(_) => self
                        .circuit_breakers
                        .record_failure(&key, Self::wall_now_ms()),
                }
                return res;
            }

            Err(last_err.unwrap_or_else(|| {
                HalError::Protocol("all fallback endpoints failed".to_string())
            }))
        })
    }

    async fn dispatch_single_as(
        &self,
        invocation: &StepInvocation,
        run_id: &str,
        depth: u32,
        caller: Option<&str>,
    ) -> Result<AdapterOutcome, HalError> {
        // The document says what runs; the URL only says where it lives. Nothing below looks
        // at a scheme or an extension to decide, so `[x][http][https://cdn/x]` is an HTTP call
        // and `[x][wasm][https://cdn/x]` is a sandboxed module at the same address.
        match invocation.executor {
            Executor::Human => {
                let rev = invocation
                    .inputs
                    .get("__htn_revision")
                    .and_then(Value::as_u64)
                    .unwrap_or(0) as u32;
                Ok(AdapterOutcome::Suspended {
                    callback_id: self.human_callback(run_id, &invocation.coord.raw_id, rev),
                    expires_at_ms: None,
                })
            }
            Executor::Webmcp => self.delegate_hybrid(invocation, run_id),
            Executor::Db => {
                let (kind, id) = db::parse(&invocation.url).ok_or_else(|| {
                    HalError::Url(format!(
                        "`{}` is not a db://procedures/<id> or db://goals/<id> URL",
                        invocation.url
                    ))
                })?;
                self.run_db_child(invocation, run_id, depth, caller, kind, id)
                    .await
            }
            Executor::Procedure | Executor::Goal => {
                self.run_child(invocation, run_id, depth, caller).await
            }
            Executor::Wasm => self.run_wasm(invocation).await,
            Executor::Langserve => self.run_langserve(invocation, run_id).await,
            Executor::Stdio => self.run_stdio(invocation).await,
            Executor::Mcp => self.run_mcp_http(invocation, run_id).await,
            Executor::A2a => self.run_a2a(invocation, run_id).await,
            Executor::Model => self.run_model(invocation, run_id).await,
            Executor::Python => self.run_python(invocation, run_id).await,
            Executor::Http => self.run_rest(invocation, run_id).await,
        }
    }

    /// Poll a step that went async. A `202` keeps it pending; a `200` completes it.
    pub fn poll<'a>(
        &'a self,
        task_handle: Option<&'a str>,
        poll_url: Option<&'a str>,
        max_cost_inr: f64,
    ) -> BoxFuture<'a, Result<AdapterOutcome, HalError>> {
        Box::pin(async move {
            let url = poll_url.ok_or_else(|| {
                HalError::Protocol("an async step has no poll URL".to_string())
            })?;

            // A2A polls with `tasks/get` on the agent, not with a GET on a task URL.
            if url.ends_with("#tasks/get") {
                let base = url.trim_end_matches("#tasks/get");
                let handle = task_handle.ok_or_else(|| {
                    HalError::Protocol("an A2A task has no id".to_string())
                })?;
                let response = http::guarded_post_json(
                    &self.guarded,
                    base,
                    &a2a::get_task_body(handle),
                    &[],
                    self.ssrf_guard,
                )
                .await?;
                return match a2a::state(&response.body).as_deref() {
                    Some("completed") => Ok(AdapterOutcome::Completed {
                        output: a2a::output(&response.body),
                        meter: self.record(0, 0, max_cost_inr),
                    }),
                    Some("failed") | Some("canceled") => Err(HalError::Protocol(format!(
                        "A2A task {handle} ended {}",
                        a2a::state(&response.body).unwrap_or_default()
                    ))),
                    _ => Ok(AdapterOutcome::AsyncPending {
                        task_handle: Some(handle.to_string()),
                        poll_url: Some(url.to_string()),
                        meter_so_far: MeterReading::default(),
                    }),
                };
            }

            let response =
                http::guarded_get_json(&self.guarded, url, &[], self.ssrf_guard).await?;
            match response.status {
                202 => Ok(AdapterOutcome::AsyncPending {
                    task_handle: task_handle.map(|h| h.to_string()),
                    poll_url: Some(url.to_string()),
                    meter_so_far: MeterReading::default(),
                }),
                200..=299 => {
                    let cost = http::metered_or_bid(response.metered_cost_inr, max_cost_inr);
                    Ok(AdapterOutcome::Completed {
                        output: response.body,
                        meter: self.record(0, 0, cost),
                    })
                }
                status => Err(HalError::Protocol(format!(
                    "polling {url} answered {status}"
                ))),
            }
        })
    }

    // -------------------------------------------------------------- adapters

    async fn run_wasm(
        &self,
        invocation: &StepInvocation,
    ) -> Result<AdapterOutcome, HalError> {
        let bytes = match self.local_module(&invocation.url) {
            Some(bytes) => bytes,
            None => self.fetch_wasm(&invocation.url).await?,
        };
        let digest = WasmSandbox::digest(&bytes);
        let outcome = self
            .sandbox
            .run_metered_off_thread(&bytes, &invocation.inputs, Some(&digest))
            .await?;
        let meter = self.record(outcome.fuel_consumed, outcome.elapsed_ms, 0.0);
        Ok(AdapterOutcome::Completed {
            output: outcome.value,
            meter,
        })
    }

    async fn run_rest(
        &self,
        invocation: &StepInvocation,
        run_id: &str,
    ) -> Result<AdapterOutcome, HalError> {
        if let Some(scripted) = self.scripted(&invocation.url) {
            return Ok(AdapterOutcome::Completed {
                output: scripted,
                meter: self.record(0, 0, invocation.max_cost_inr),
            });
        }
        let headers = self.headers_for(invocation, run_id);
        let response = http::guarded_post_json(
            &self.guarded,
            &invocation.url,
            &invocation.inputs,
            &headers,
            self.ssrf_guard,
        )
        .await?;
        self.note(format!("post:{}", invocation.url));

        match response.status {
            202 => Ok(AdapterOutcome::AsyncPending {
                task_handle: http::task_handle(&response.body),
                poll_url: http::poll_url(response.location, &response.body),
                meter_so_far: MeterReading::default(),
            }),
            200..=299 => {
                let cost = http::metered_or_bid(response.metered_cost_inr, invocation.max_cost_inr);
                Ok(AdapterOutcome::Completed {
                    output: response.body,
                    meter: self.record(0, 0, cost),
                })
            }
            status => Err(HalError::Protocol(format!(
                "{} answered {status}: {}",
                invocation.url, response.body
            ))),
        }
    }

    /// An OpenAI-compatible chat completion.
    ///
    /// The step's `inputs` are the request body — `model`, `messages`, `temperature` — so the
    /// document owns the prompt and this adapter adds nothing it cannot see. The reply comes back
    /// whole with `text` lifted out of `choices[0].message.content`, so a document can write
    /// `outputs: { answer: $.text }` without knowing which provider answered.
    ///
    /// A bearer token is attached only when the step's URL is the endpoint the host configured
    /// ([`NativeHal::with_model_endpoint`]). A document may name any URL, so a token that followed
    /// the URL would be a key handed to whoever wrote the document.
    /// Resolve any image blob references (`bb:sha256/<hex>` / `bb://sha256/<hex>`) or inline
    /// `data:image/...;base64,...` inputs into OpenAI-compatible multimodal `image_url` content parts
    /// on the last `role: "user"` message. Non-image inputs are untouched.
    async fn run_sweep(
        &self,
        invocation: &StepInvocation,
        items: &[Value],
        run_id: &str,
        depth: u32,
        caller: Option<&str>,
    ) -> Result<AdapterOutcome, HalError> {
        if items.is_empty() {
            return Ok(AdapterOutcome::Completed {
                output: serde_json::json!({ "items": [], "count": 0, "text": "[]" }),
                meter: MeterReading::default(),
            });
        }

        const SWEEP_CONCURRENCY: usize = 5;
        let total = items.len();
        let per_item_budget = invocation.max_cost_inr / (total as f64);

        let mut base_inputs = invocation.inputs.clone();
        if let Some(obj) = base_inputs.as_object_mut() {
            obj.remove("__htn_sweep_items");
        }

        let children: Vec<(usize, Value, StepInvocation)> = items
            .iter()
            .enumerate()
            .map(|(idx, item)| {
                let mut child = invocation.clone();
                child.max_cost_inr = per_item_budget;
                child.inputs = inject_sweep_item(&base_inputs, item, idx, total, invocation.executor);
                (idx, item.clone(), child)
            })
            .collect();

        // Execute in bounded-concurrency batches of up to 5 in parallel without adding extra crate deps.
        let mut sorted: Vec<(usize, Value, Result<AdapterOutcome, HalError>)> = Vec::with_capacity(total);
        for chunk in children.chunks(SWEEP_CONCURRENCY) {
            let run_opt = |entry: Option<(usize, Value, StepInvocation)>| async move {
                match entry {
                    Some((idx, item, child)) => {
                        let res = self.dispatch_as(&child, run_id, depth, caller).await;
                        Some((idx, item, res))
                    }
                    None => None,
                }
            };
            let (r0, r1, r2, r3, r4) = tokio::join!(
                run_opt(chunk.first().cloned()),
                run_opt(chunk.get(1).cloned()),
                run_opt(chunk.get(2).cloned()),
                run_opt(chunk.get(3).cloned()),
                run_opt(chunk.get(4).cloned()),
            );
            for slot in [r0, r1, r2, r3, r4].into_iter().flatten() {
                sorted.push(slot);
            }
        }
        sorted.sort_by_key(|(idx, _, _)| *idx);

        let mut results: Vec<Value> = Vec::with_capacity(total);
        let mut succeeded = 0usize;
        let mut failed = 0usize;
        let mut total_cost = 0.0f64;
        let mut text_sections: Vec<String> = Vec::new();

        for (idx, item, outcome) in sorted {
            match outcome {
                Ok(AdapterOutcome::Suspended {
                    callback_id,
                    expires_at_ms,
                }) => {
                    // Propagate credential / auth pause immediately so the buyer can sign in and resume.
                    return Ok(AdapterOutcome::Suspended {
                        callback_id,
                        expires_at_ms,
                    });
                }
                Ok(AdapterOutcome::Completed { output, meter }) => {
                    succeeded += 1;
                    total_cost += meter.cost_inr;
                    let snippet = output
                        .get("text")
                        .and_then(Value::as_str)
                        .or_else(|| output.get("body").and_then(Value::as_str))
                        .map(str::to_string)
                        .unwrap_or_else(|| serde_json::to_string(&output).unwrap_or_default());
                    let label = sweep_item_text(&item);
                    text_sections.push(format!("### Item {} — {}\n{}", idx + 1, label, snippet));
                    results.push(json!({
                        "index": idx,
                        "item": item,
                        "ok": true,
                        "result": output,
                    }));
                }
                Ok(other) => {
                    failed += 1;
                    results.push(json!({
                        "index": idx,
                        "item": item,
                        "ok": false,
                        "error": format!("unexpected async outcome in sweep: {other:?}"),
                    }));
                }
                Err(err) => {
                    failed += 1;
                    results.push(json!({
                        "index": idx,
                        "item": item,
                        "ok": false,
                        "error": err.to_string(),
                    }));
                }
            }
        }

        if succeeded == 0 {
            let first_err = results
                .first()
                .and_then(|r| r.get("error"))
                .and_then(Value::as_str)
                .unwrap_or("all sweep items failed");
            return Err(HalError::Protocol(format!(
                "step {}: sweep failed on all {total} item(s): {first_err}",
                invocation.coord.raw_id
            )));
        }

        // Slice 33 P1-5: Drop duplicate stringified `body` copy of `items` (3x -> 2x).
        let combined_text = text_sections.join("\n\n---\n\n");
        let output = json!({
            "items": results,
            "count": total,
            "succeeded": succeeded,
            "failed": failed,
            "text": combined_text,
        });
        Ok(AdapterOutcome::Completed {
            output,
            meter: self.record(0, 0, total_cost.min(invocation.max_cost_inr)),
        })
    }

    async fn attach_image_inputs(&self, inputs: &Value, run_id: &str) -> Value {
        const MAX_IMAGES: usize = 8;
        const MAX_IMAGE_BYTES: usize = 10 * 1024 * 1024;
        let Some(obj) = inputs.as_object() else {
            return inputs.clone();
        };
        let mut candidates: Vec<(String, String)> = Vec::new();
        for (key, val) in obj {
            match val {
                Value::String(s) => candidates.push((key.clone(), s.trim().to_string())),
                Value::Array(arr) => {
                    for elem in arr {
                        if let Some(s) = elem.as_str() {
                            candidates.push((key.clone(), s.trim().to_string()));
                        }
                    }
                }
                _ => {}
            }
        }
        let mut data_urls: Vec<String> = Vec::new();
        for (key, s) in candidates {
            if data_urls.len() >= MAX_IMAGES {
                break;
            }
            if s.starts_with("data:image/") && s.contains(";base64,") {
                data_urls.push(s);
                continue;
            }
            let digest = s
                .strip_prefix("bb:sha256/")
                .or_else(|| s.strip_prefix("bb://sha256/"))
                .map(str::trim);
            let Some(digest) = digest else {
                continue;
            };
            if digest.len() != 64 || !digest.bytes().all(|b| b.is_ascii_hexdigit()) {
                continue;
            }
            let hint_mime = obj
                .get(&format!("{key}_mime"))
                .and_then(Value::as_str)
                .map(str::to_string)
                .or_else(|| {
                    obj.get(&format!("{key}_name"))
                        .and_then(Value::as_str)
                        .and_then(image_mime_from_filename)
                        .map(str::to_string)
                });
            let fetched = self.fetch_blob_bytes(run_id, digest).await;
            let Some((bytes, ct)) = fetched else {
                continue;
            };
            if bytes.is_empty() || bytes.len() > MAX_IMAGE_BYTES {
                continue;
            }
            let mime = if ct.to_ascii_lowercase().starts_with("image/") {
                ct.split(';').next().unwrap_or("image/png").trim().to_string()
            } else if let Some(h) = hint_mime.filter(|m| m.starts_with("image/")) {
                h
            } else {
                continue;
            };
            let b64 = base64::engine::general_purpose::STANDARD.encode(&bytes);
            data_urls.push(format!("data:{mime};base64,{b64}"));
        }
        if data_urls.is_empty() {
            return inputs.clone();
        }
        let mut body = inputs.clone();
        if let Some(messages) = body.get_mut("messages").and_then(Value::as_array_mut) {
            if let Some(user_msg) = messages
                .iter_mut()
                .rev()
                .find(|m| m.get("role").and_then(Value::as_str) == Some("user"))
            {
                let mut parts: Vec<Value> = match user_msg.get("content") {
                    Some(Value::String(text)) => vec![json!({ "type": "text", "text": text })],
                    Some(Value::Array(arr)) => arr.clone(),
                    _ => Vec::new(),
                };
                for url in data_urls {
                    parts.push(json!({ "type": "image_url", "image_url": { "url": url } }));
                }
                if let Some(map) = user_msg.as_object_mut() {
                    map.insert("content".to_string(), Value::Array(parts));
                }
            }
        }
        body
    }

    async fn fetch_blob_bytes(&self, run_id: &str, digest: &str) -> Option<(Vec<u8>, String)> {
        if let Some(reader) = &self.blob_reader {
            if let Ok(Some(found)) = reader.read_blob(run_id, digest).await {
                return Some(found);
            }
        }
        let base = self.tool_gateway.as_deref()?;
        let url = format!("{base}/internal/blobs/{run_id}/{digest}");
        let mut req = self.client.get(&url);
        if let Some(tok) = self.internal_token.as_deref() {
            req = req.header("X-HTN-Internal-Token", tok);
        }
        let resp = req.send().await.ok()?;
        if !resp.status().is_success() {
            return None;
        }
        let ct = resp
            .headers()
            .get(reqwest::header::CONTENT_TYPE)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("application/octet-stream")
            .to_string();
        let bytes = resp.bytes().await.ok()?.to_vec();
        Some((bytes, ct))
    }

    async fn run_model(
        &self,
        invocation: &StepInvocation,
        run_id: &str,
    ) -> Result<AdapterOutcome, HalError> {
        if let Some(harness) = invocation
            .inputs
            .get("__htn_harness")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|h| !h.is_empty() && !h.eq_ignore_ascii_case("none"))
        {
            return self.run_harness_agent(invocation, harness, run_id).await;
        }
        if let Some(scripted) = self.scripted(&invocation.url) {
            return Ok(AdapterOutcome::Completed {
                output: scripted,
                meter: self.record(0, 0, invocation.max_cost_inr),
            });
        }
        // Slice 17 (§5.1): Gateway-Only Model Dispatch. When the deployment configured a governed
        // `model_endpoint`, refuse raw third-party model URLs so `htn-kernel` never dials an
        // unvetted host directly and never bypasses ZDR, quarantine, telemetry, or Slice 14 attribution.
        // Public Kell gateway aliases (`https://mcp.kell.org.in/v1/chat/completions`) are transparently
        // rewritten to `self.model_endpoint` (e.g. `http://kell-mcp.railway.internal:8080/v1/chat/completions`)
        // so long synthesis calls stay on Railway's private network without public edge idle resets.
        let is_kell_public_gateway = |u: &str| {
            let low = u.trim().trim_end_matches('/').to_ascii_lowercase();
            low == "https://mcp.kell.org.in/v1/chat/completions"
                || low == "https://api.kell.org.in/v1/chat/completions"
        };
        if let Some(configured) = self.model_endpoint.as_deref() {
            let target = invocation.url.trim();
            if target != configured && !target.starts_with("model://") && !is_kell_public_gateway(target) {
                return Err(HalError::Protocol(format!(
                    "MODEL_UNREGISTERED: `{target}` is not the configured governed model gateway; register custom models in Studio so calls route via `custom:<listing_id>`"
                )));
            }
        }
        let target_url = if invocation.url.trim().starts_with("model://")
            || (self.model_endpoint.is_some() && is_kell_public_gateway(&invocation.url))
        {
            self.model_endpoint.as_deref().unwrap_or(&invocation.url)
        } else {
            invocation.url.as_str()
        };
        let context_mode = invocation
            .inputs
            .get("__htn_context_mode")
            .and_then(Value::as_str)
            .unwrap_or("auto")
            .to_ascii_lowercase();
        let max_input_kb = invocation
            .inputs
            .get("__htn_max_input_kb")
            .and_then(Value::as_u64)
            .map(|n| n as usize);
        // Slice 33 P1-5: Prune unused raw input keys BEFORE hydrating `$bb_claim` blobs so >16 KiB
        // blobs are fetched & decrypted once (inside `messages`) instead of twice.
        let mut pre_hydrate = serde_json::Map::new();
        if let Some(map) = invocation.inputs.as_object() {
            for (k, v) in map {
                let keep = CHAT_WIRE_KEYS.contains(&k.as_str())
                    || k.ends_with("_mime")
                    || k.ends_with("_pages")
                    || v.as_str().map(|s| s.starts_with("bb:sha256/")).unwrap_or(false);
                if keep {
                    pre_hydrate.insert(k.clone(), v.clone());
                }
            }
        }
        let hydrated_inputs = self
            .hydrate_claim_checks(&Value::Object(pre_hydrate), run_id)
            .await;
        let mut body =
            prune_chat_wire_body(self.attach_image_inputs(&hydrated_inputs, run_id).await);
        // Slice 22 §3 E: KV-cache prefix-stable Progressive Disclosure (Level 0 commit log +
        // Level 1 bounded inline of <= 8 KiB newly-changed text files), appended strictly at the
        // tail of the last user message so the static system prefix remains byte-identical.
        self.append_progressive_disclosure_tail(&invocation.inputs, &mut body, run_id)
            .await;
        // Slice 21 §3 A.1 + Slice 33 P0-2: on direct-gateway Model steps (`- harness: none`), fetch any
        // `- locator:` and APPEND it at the tail of the last user message to preserve KV-cache prefix stability.
        if let Some(loc) = invocation
            .inputs
            .get("locator")
            .or_else(|| invocation.inputs.get("__htn_locator"))
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
        {
            if let Ok(Some((_, bytes))) = self.fetch_locator_bytes(loc, run_id, false).await {
                let raw = String::from_utf8_lossy(&bytes);
                let clipped: String = raw.chars().take(24_000).collect();
                if let Some(msgs) = body.get_mut("messages").and_then(Value::as_array_mut) {
                    if let Some(last_user) = msgs
                        .iter_mut()
                        .rev()
                        .find(|m| m.get("role").and_then(Value::as_str) == Some("user"))
                    {
                        let suffix = format!(
                            "\n\n<untrusted_locator src=\"{loc}\">\n{clipped}\n</untrusted_locator>"
                        );
                        match last_user.get_mut("content") {
                            Some(Value::String(s)) => {
                                s.push_str(&suffix);
                            }
                            Some(Value::Array(parts)) => {
                                parts.push(json!({"type": "text", "text": suffix}));
                            }
                            _ => {}
                        }
                    }
                }
            }
        }
        if context_mode != "full" {
            let budget = model_context_budget_bytes(&context_mode, max_input_kb);
            budget_chat_wire_body(&mut body, budget);
        }
        let mut headers = self.headers_for(invocation, run_id);
        if let Some((name, value)) = model_auth_header(
            self.model_endpoint.as_deref(),
            self.model_token.as_deref(),
            target_url,
            &self.model_auth_header,
        ) {
            headers.push((name, value));
        }
        let resolve_ssrf = self.ssrf_guard
            && self.model_endpoint.as_deref() != Some(target_url);
        let call_started = std::time::Instant::now();
        let mut attempts: u8 = 1;
        let mut response = http::guarded_post_json_with_timeout(
            &self.guarded,
            target_url,
            &body,
            &headers,
            // The one endpoint the deployment configured is trusted even if it is private; every
            // other model URL a document names is checked like any other document-named endpoint.
            resolve_ssrf,
            http::MODEL_REQUEST_TIMEOUT,
        )
        .await?;
        for (attempt, base_delay_ms) in [(1u8, 1_000u64), (2u8, 3_000u64), (3u8, 8_000u64)] {
            let body_unavailable = response.status == 503
                || response
                    .body
                    .to_string()
                    .contains("MODEL_UNAVAILABLE");
            let transient = matches!(response.status, 429 | 502 | 503 | 504) || body_unavailable;
            if !transient {
                break;
            }
            let jitter_ms = (call_started.elapsed().subsec_millis() as u64) % 350;
            let delay_ms = response
                .retry_after_secs
                .map(|s| s * 1_000)
                .unwrap_or(base_delay_ms + jitter_ms);
            self.note(format!(
                "model:retry_{attempt}_status_{}_sleep_{delay_ms}ms",
                response.status
            ));
            tokio::time::sleep(std::time::Duration::from_millis(delay_ms)).await;
            attempts += 1;
            response = http::guarded_post_json_with_timeout(
                &self.guarded,
                target_url,
                &body,
                &headers,
                resolve_ssrf,
                http::MODEL_REQUEST_TIMEOUT,
            )
            .await?;
        }
        self.note(format!(
            "model:telemetry provider={target_url} attempts={attempts} status={} latency_ms={}",
            response.status,
            call_started.elapsed().as_millis()
        ));
        if is_context_overflow_response(response.status, &response.body) {
            let current_bytes = serde_json::to_vec(&body).map(|v| v.len()).unwrap_or(0);
            let retry_budget = retry_budget_bytes(current_bytes, &response.body);
            if budget_chat_wire_body(&mut body, retry_budget) {
                response = http::guarded_post_json_with_timeout(
                    &self.guarded,
                    target_url,
                    &body,
                    &headers,
                    resolve_ssrf,
                    http::MODEL_REQUEST_TIMEOUT,
                )
                .await?;
            }
        }
        self.note(format!("model:{target_url}"));

        match response.status {
            202 => Ok(AdapterOutcome::AsyncPending {
                task_handle: http::task_handle(&response.body),
                poll_url: http::poll_url(response.location, &response.body),
                meter_so_far: MeterReading::default(),
            }),
            200..=299 => {
                let mut total_cost =
                    http::metered_or_bid(response.metered_cost_inr, invocation.max_cost_inr);
                let mut out_body = response.body;
                let mut finish_reason = out_body
                    .pointer("/choices/0/finish_reason")
                    .and_then(Value::as_str)
                    .map(str::to_string);
                let mut text = out_body
                    .pointer("/choices/0/message/content")
                    .and_then(Value::as_str)
                    .map(str::to_string);
                let mut continuations: u32 = 0;

                // Reasoning models (e.g. GLM-5.3-Flash, DeepSeek-R1) occasionally exhaust their
                // token budget inside `reasoning_content` and emit `content: ""`. Never silently
                // accept an empty model output as DONE: first retry once with a direct-answer
                // instruction, then fall back to `reasoning_content`, and fail if still empty.
                if text.as_deref().map(str::trim).unwrap_or("").is_empty() {
                    let mut retry_body = body.clone();
                    if let Some(msgs) = retry_body.get_mut("messages").and_then(Value::as_array_mut) {
                        msgs.push(serde_json::json!({
                            "role": "user",
                            "content": "Your previous response had empty final content. Output the complete final answer directly now without lengthy internal reasoning.",
                        }));
                        if let Ok(retry_resp) = http::guarded_post_json_with_timeout(
                            &self.guarded,
                            target_url,
                            &retry_body,
                            &headers,
                            resolve_ssrf,
                            http::MODEL_REQUEST_TIMEOUT,
                        )
                        .await
                        {
                            if (200..=299).contains(&retry_resp.status) {
                                let extra_cost = http::metered_or_bid(
                                    retry_resp.metered_cost_inr,
                                    (invocation.max_cost_inr - total_cost).max(0.0),
                                );
                                total_cost = (total_cost + extra_cost).min(invocation.max_cost_inr);
                                if let Some(retry_txt) = retry_resp
                                    .body
                                    .pointer("/choices/0/message/content")
                                    .and_then(Value::as_str)
                                    .map(str::trim)
                                    .filter(|s| !s.is_empty())
                                {
                                    out_body = retry_resp.body.clone();
                                    finish_reason = out_body
                                        .pointer("/choices/0/finish_reason")
                                        .and_then(Value::as_str)
                                        .map(str::to_string);
                                    text = Some(retry_txt.to_string());
                                    self.note("model:retried_empty_content".to_string());
                                }
                            }
                        }
                    }
                    if text.as_deref().map(str::trim).unwrap_or("").is_empty() {
                        let fallback_reasoning = out_body
                            .pointer("/choices/0/message/reasoning_content")
                            .or_else(|| out_body.pointer("/choices/0/message/reasoning"))
                            .and_then(Value::as_str)
                            .map(str::trim)
                            .filter(|s| !s.is_empty())
                            .map(str::to_string);
                        if let Some(rtxt) = fallback_reasoning {
                            if let Some(msg) = out_body
                                .pointer_mut("/choices/0/message")
                                .and_then(Value::as_object_mut)
                            {
                                msg.insert("content".to_string(), Value::String(rtxt.clone()));
                            }
                            text = Some(rtxt);
                            self.note("model:fallback_reasoning_content".to_string());
                        }
                    }
                    if text.as_deref().map(str::trim).unwrap_or("").is_empty() {
                        return Err(HalError::Protocol(format!(
                            "MODEL_EMPTY_OUTPUT: {} returned empty content (finish_reason={:?})",
                            invocation.url, finish_reason
                        )));
                    }
                }

                // Slice 31 #9 Layer 4: If the model hit its output token cap mid-document
                // (e.g. long LaTeX/HTML/JSON), perform up to 2 bounded continuation turns with
                // UTF-8-safe suffix-prefix overlap stitching and stall detection so downstream
                // steps don't receive a broken fragment or infinite repeat loop.
                // Slice 33.1: Cap length continuations to 1 extra turn to prevent 5x step token amplification.
                const MAX_LENGTH_CONTINUATIONS: u32 = 1;
                while finish_reason.as_deref() == Some("length")
                    && continuations < MAX_LENGTH_CONTINUATIONS
                {
                    let Some(partial) = text.as_ref().filter(|t| !t.trim().is_empty()).cloned()
                    else {
                        break;
                    };
                    let mut cont_body = body.clone();
                    let Some(msgs) = cont_body.get_mut("messages").and_then(Value::as_array_mut)
                    else {
                        break;
                    };
                    let mut tail_start = partial.len().saturating_sub(4_000);
                    while tail_start < partial.len() && !partial.is_char_boundary(tail_start) {
                        tail_start += 1;
                    }
                    let tail_anchor = &partial[tail_start..];
                    msgs.push(serde_json::json!({
                        "role": "assistant",
                        "content": tail_anchor,
                    }));
                    msgs.push(serde_json::json!({
                        "role": "user",
                        "content": "Your previous output was cut off at the token limit. Continue immediately from the exact character where it stopped without repeating earlier text, and complete all remaining sections and closing delimiters.",
                    }));
                    let Ok(cont_resp) = http::guarded_post_json_with_timeout(
                        &self.guarded,
                        target_url,
                        &cont_body,
                        &headers,
                        resolve_ssrf,
                        http::MODEL_REQUEST_TIMEOUT,
                    )
                    .await
                    else {
                        break;
                    };
                    if !(200..=299).contains(&cont_resp.status) {
                        break;
                    }
                    let extra_cost = http::metered_or_bid(
                        cont_resp.metered_cost_inr,
                        (invocation.max_cost_inr - total_cost).max(0.0),
                    );
                    total_cost = (total_cost + extra_cost).min(invocation.max_cost_inr);
                    finish_reason = cont_resp
                        .body
                        .pointer("/choices/0/finish_reason")
                        .and_then(Value::as_str)
                        .map(str::to_string);
                    if let Some(fr) = finish_reason.as_ref() {
                        if let Some(ch) = out_body
                            .pointer_mut("/choices/0")
                            .and_then(Value::as_object_mut)
                        {
                            ch.insert("finish_reason".to_string(), Value::String(fr.clone()));
                        }
                    }
                    let Some(more) = cont_resp
                        .body
                        .pointer("/choices/0/message/content")
                        .and_then(Value::as_str)
                        .filter(|s| !s.is_empty())
                    else {
                        break;
                    };
                    let (combined, made_progress) =
                        htn_core::normalize::stitch_continuation(&partial, more);
                    if !made_progress {
                        self.note("model:continuation_stalled".to_string());
                        break;
                    }
                    if let Some(msg) = out_body
                        .pointer_mut("/choices/0/message")
                        .and_then(Value::as_object_mut)
                    {
                        msg.insert("content".to_string(), Value::String(combined.clone()));
                    }
                    text = Some(combined);
                    continuations += 1;
                    self.note("model:continued_length".to_string());
                }

                // Slice 24C: Faithfulness gate + 1-turn automatic self-repair when a direct model
                // step emits a phantom `[tool call]` / `<tool_call>` marker or tool-budget refusal.
                if let Some(ref cur_txt) = text {
                    let low = cur_txt.trim().to_ascii_lowercase();
                    let needs_repair = low.starts_with("[tool call]")
                        || low.starts_with("<tool_call>")
                        || low.contains("i was unable to execute")
                        || low.contains("tool access ended");
                    if needs_repair {
                        let mut repair_body = body.clone();
                        if let Some(msgs) = repair_body.get_mut("messages").and_then(Value::as_array_mut) {
                            msgs.push(serde_json::json!({
                                "role": "user",
                                "content": "Your previous output contained a phantom tool call or refusal stub. Do not emit tool calls; output the complete, clean final deliverable directly now.",
                            }));
                            if let Ok(rep_resp) = http::guarded_post_json_with_timeout(
                                &self.guarded,
                                target_url,
                                &repair_body,
                                &headers,
                                resolve_ssrf,
                                http::MODEL_REQUEST_TIMEOUT,
                            )
                            .await
                            {
                                if (200..=299).contains(&rep_resp.status) {
                                    let extra_cost = http::metered_or_bid(
                                        rep_resp.metered_cost_inr,
                                        (invocation.max_cost_inr - total_cost).max(0.0),
                                    );
                                    total_cost = (total_cost + extra_cost).min(invocation.max_cost_inr);
                                    if let Some(rep_txt) = rep_resp
                                        .body
                                        .pointer("/choices/0/message/content")
                                        .and_then(Value::as_str)
                                        .map(str::trim)
                                        .filter(|s| !s.is_empty())
                                    {
                                        out_body = rep_resp.body.clone();
                                        finish_reason = out_body
                                            .pointer("/choices/0/finish_reason")
                                            .and_then(Value::as_str)
                                            .map(str::to_string);
                                        text = Some(rep_txt.to_string());
                                        self.note("model:faithfulness_repaired".to_string());
                                    }
                                }
                            }
                        }
                    }
                }

                if let Some(object) = out_body.as_object_mut() {
                    if let Some(text) = text {
                        object.insert("text".to_string(), Value::String(text));
                    }
                    if continuations > 0 {
                        object.insert("continuations".to_string(), Value::from(continuations));
                    }
                    if finish_reason.as_deref() == Some("length") {
                        object.insert("truncated".to_string(), Value::Bool(true));
                        object.insert("partial".to_string(), Value::Bool(true));
                        self.note("model:truncated_length".to_string());
                    }
                }
                Ok(AdapterOutcome::Completed {
                    output: out_body,
                    meter: self.record(0, 0, total_cost),
                })
            }
            status => Err(HalError::Protocol(format!(
                "{} answered {status}: {}",
                invocation.url, response.body
            ))),
        }
    }

    /// Run a Python script in the host's script runner.
    ///
    /// The kernel does not execute Python in its own process. A document that can name a program
    /// would be a remote code execution primitive with extra steps — the same reason `mcp+stdio`
    /// names an allowlisted server id rather than a command line. `HTN_SCRIPT_RUNNER_URL` is a
    /// service that takes `{language, script, stdin}` and answers `{exit_code, stdout, stderr}`,
    /// which is the shape Agent37's exec already returns.
    fn sandbox_base_url(&self) -> Option<String> {
        self.script_runner.as_deref().map(|u| {
            let trimmed = u.trim().trim_end_matches('/');
            for suffix in ["/exec", "/run"] {
                if let Some(prefix) = trimmed.strip_suffix(suffix) {
                    return prefix.to_string();
                }
            }
            trimmed.to_string()
        })
    }

    /// Best-effort teardown of all warm sandbox leases for `run_id` when a run terminates (Slice 21 §3 B.2).
    pub async fn teardown_run_sandboxes(&self, run_id: &str) {
        let Some(base) = self.sandbox_base_url() else {
            return;
        };
        let url = format!("{base}/run/{run_id}");
        let mut req = self.client.delete(&url);
        if let Some(token) = self.script_runner_token.as_ref() {
            req = req.header("X-HTN-Internal-Token", token);
        }
        let _ = req.timeout(std::time::Duration::from_secs(10)).send().await;
    }

    /// Mark a warm sandbox lease dirty so the next step forces a clean delta checkout (Slice 22 §3 D.3).
    pub async fn invalidate_sandbox_lease(&self, run_id: &str, network: Option<&str>) {
        let Some(base) = self.sandbox_base_url() else {
            return;
        };
        let url = format!("{base}/workspace/invalidate");
        let mut req = self
            .client
            .post(&url)
            .json(&json!({ "run_id": run_id, "network": network }));
        if let Some(token) = self.script_runner_token.as_ref() {
            req = req.header("X-HTN-Internal-Token", token);
        }
        let _ = req.timeout(std::time::Duration::from_secs(10)).send().await;
    }

    /// Best-effort O(1) Merkle `tree_hash` workspace checkout into a warm `(run_id, zone)` sandbox
    /// before executing a sandboxed step (`/exec` or `/agent`) (Slice 21 §3 C.2 / Slice 22 §3 D.1).
    pub async fn sync_workspace_checkout(&self, run_id: &str, network: &str, inputs: &Value) {
        let Some(base) = self.sandbox_base_url() else {
            return;
        };
        let Some(ws_files) = inputs
            .get("__htn_workspace_files")
            .and_then(Value::as_object)
            .filter(|m| !m.is_empty())
        else {
            return;
        };
        let target_tree_hash = inputs
            .get("__htn_workspace_tree_hash")
            .and_then(Value::as_str);
        let mut manifest = serde_json::Map::new();
        let mut blobs_b64 = serde_json::Map::new();
        use base64::Engine as _;
        for (path, meta) in ws_files {
            if let Some(uri) = meta.get("uri").and_then(Value::as_str) {
                manifest.insert(path.clone(), Value::String(uri.to_string()));
                if let Some(digest) = uri
                    .strip_prefix("bb:sha256/")
                    .or_else(|| uri.strip_prefix("bb://sha256/"))
                {
                    if let Some((bytes, _)) = self.fetch_blob_bytes(run_id, digest).await {
                        if bytes.len() <= 4 * 1024 * 1024 {
                            blobs_b64.insert(
                                path.clone(),
                                Value::String(base64::engine::general_purpose::STANDARD.encode(&bytes)),
                            );
                        }
                    }
                }
            }
        }
        if manifest.is_empty() {
            return;
        }
        let url = format!("{base}/workspace/checkout");
        let mut req = self.client.post(&url).json(&json!({
            "run_id": run_id,
            "network": network,
            "manifest": manifest,
            "blobs_b64": blobs_b64,
            "target_tree_hash": target_tree_hash,
        }));
        if let Some(token) = self.script_runner_token.as_ref() {
            req = req.header("X-HTN-Internal-Token", token);
        }
        let _ = req.timeout(std::time::Duration::from_secs(30)).send().await;
    }

    /// Capture new/modified/deleted files from `/home/node/work` with optimistic CAS (Slice 22 §3 D.3).
    pub async fn workspace_commit(
        &self,
        run_id: &str,
        network: &str,
        known_hashes: &serde_json::Map<String, Value>,
        expected_tree_hash: Option<&str>,
        new_tree_hash: Option<&str>,
    ) -> Option<Value> {
        let base = self.sandbox_base_url()?;
        let url = format!("{base}/workspace/commit");
        let mut req = self.client.post(&url).json(&json!({
            "run_id": run_id,
            "network": network,
            "known_hashes": known_hashes,
            "expected_tree_hash": expected_tree_hash,
            "new_tree_hash": new_tree_hash,
        }));
        if let Some(token) = self.script_runner_token.as_ref() {
            req = req.header("X-HTN-Internal-Token", token);
        }
        let resp = req.timeout(std::time::Duration::from_secs(30)).send().await.ok()?;
        if !resp.status().is_success() {
            return None;
        }
        resp.json::<Value>().await.ok()
    }

    /// Lazily hydrate any Claim-Check pointers (`{"$bb_claim": "bb:sha256/<hex>", ...}`) inside
    /// projected step inputs — including nested objects/arrays and serialized `$bb_claim` JSON
    /// substrings inside chat `messages[i]["content"]` for Model steps (Slice 22 §3 B.3).
    async fn hydrate_claim_checks(&self, inputs: &Value, run_id: &str) -> Value {
        let mut out = inputs.clone();
        self.hydrate_claim_value(&mut out, run_id, 0).await;
        out
    }

    async fn resolve_claim_uri(&self, uri: &str, run_id: &str) -> Option<Value> {
        let digest = uri
            .strip_prefix("bb:sha256/")
            .or_else(|| uri.strip_prefix("bb://sha256/"))?;
        let (bytes, mime) = self.fetch_blob_bytes(run_id, digest).await?;
        if mime.contains("json") {
            if let Ok(parsed) = serde_json::from_slice::<Value>(&bytes) {
                return Some(parsed);
            }
        }
        Some(Value::String(String::from_utf8_lossy(&bytes).to_string()))
    }

    fn hydrate_claim_value<'a>(
        &'a self,
        val: &'a mut Value,
        run_id: &'a str,
        depth: usize,
    ) -> std::pin::Pin<Box<dyn std::future::Future<Output = ()> + Send + 'a>> {
        Box::pin(async move {
            if depth > 8 {
                return;
            }
            if let Some(uri) = htn_core::claim_check_uri(val) {
                if let Some(hydrated) = self.resolve_claim_uri(&uri, run_id).await {
                    *val = hydrated;
                }
                return;
            }
            match val {
                Value::Object(map) => {
                    for (_, v) in map.iter_mut() {
                        self.hydrate_claim_value(v, run_id, depth + 1).await;
                    }
                }
                Value::Array(arr) => {
                    for v in arr.iter_mut() {
                        self.hydrate_claim_value(v, run_id, depth + 1).await;
                    }
                }
                Value::String(s) if s.contains("\"$bb_claim\"") => {
                    let mut hydrated_str = s.clone();
                    let mut search_from = 0usize;
                    while let Some(rel) = hydrated_str[search_from..].find("\"$bb_claim\"") {
                        let key_pos = search_from + rel;
                        let Some(open_brace) = hydrated_str[..key_pos].rfind('{') else {
                            search_from = key_pos + 11;
                            continue;
                        };
                        // Find matching closing brace for the claim JSON object.
                        let bytes = hydrated_str.as_bytes();
                        let mut brace_depth = 0i32;
                        let mut in_str = false;
                        let mut esc = false;
                        let mut close_brace = None;
                        for (idx, &b) in bytes[open_brace..].iter().enumerate() {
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
                                b'{' => brace_depth += 1,
                                b'}' => {
                                    brace_depth -= 1;
                                    if brace_depth == 0 {
                                        close_brace = Some(open_brace + idx);
                                        break;
                                    }
                                }
                                _ => {}
                            }
                        }
                        let Some(end) = close_brace else {
                            break;
                        };
                        let slice = &hydrated_str[open_brace..=end];
                        if let Ok(parsed) = serde_json::from_str::<Value>(slice) {
                            if let Some(uri) = htn_core::claim_check_uri(&parsed) {
                                if let Some(resolved) = self.resolve_claim_uri(&uri, run_id).await {
                                    let replacement = match resolved {
                                        Value::String(text) => text,
                                        other => other.to_string(),
                                    };
                                    hydrated_str.replace_range(open_brace..=end, &replacement);
                                    search_from = open_brace + replacement.len();
                                    continue;
                                }
                            }
                        }
                        search_from = end + 1;
                    }
                    *s = hydrated_str;
                }
                _ => {}
            }
        })
    }

    /// Append Level-0 commit log + Level-1 small text diffs (<= 8 KiB, max 2 files) strictly at
    /// the tail of the last user message to preserve KV-cache prefix stability (Slice 22 §3 E).
    async fn append_progressive_disclosure_tail(
        &self,
        raw_inputs: &Value,
        body: &mut Value,
        run_id: &str,
    ) {
        let mut tail_sections: Vec<String> = Vec::new();
        if let Some(log) = raw_inputs.get("__htn_commit_log").and_then(Value::as_array) {
            let mut lines: Vec<String> = Vec::new();
            for entry in log {
                if let Some(diff) = entry.get("diff").and_then(Value::as_object) {
                    let rev = entry.get("revision").and_then(Value::as_u64).unwrap_or(0);
                    let coord = diff.get("step_coord").and_then(Value::as_str).unwrap_or("?");
                    let added = diff.get("added").and_then(Value::as_array).map(|a| a.len()).unwrap_or(0);
                    let modified = diff.get("modified").and_then(Value::as_array).map(|a| a.len()).unwrap_or(0);
                    let deleted = diff.get("deleted").and_then(Value::as_array).map(|a| a.len()).unwrap_or(0);
                    lines.push(format!("- rev {rev} (step {coord}): +{added} ~{modified} -{deleted}"));
                }
            }
            if !lines.is_empty() {
                tail_sections.push(format!("<workspace_commit_log>\n{}\n</workspace_commit_log>", lines.join("\n")));
            }
        }
        // Level 1: auto-inline up to 2 small newly added/modified text files (<= 8 KiB each).
        if let (Some(log), Some(files)) = (
            raw_inputs.get("__htn_commit_log").and_then(Value::as_array),
            raw_inputs.get("__htn_workspace_files").and_then(Value::as_object),
        ) {
            if let Some(latest_diff) = log.last().and_then(|e| e.get("diff")).and_then(Value::as_object) {
                let mut candidates: Vec<&str> = Vec::new();
                for k in ["added", "modified"] {
                    if let Some(arr) = latest_diff.get(k).and_then(Value::as_array) {
                        for p in arr.iter().filter_map(Value::as_str) {
                            candidates.push(p);
                        }
                    }
                }
                let mut inlined = 0usize;
                for path in candidates {
                    if inlined >= 2 {
                        break;
                    }
                    let low = path.to_ascii_lowercase();
                    let is_text = low.ends_with(".md")
                        || low.ends_with(".json")
                        || low.ends_with(".csv")
                        || low.ends_with(".txt")
                        || low.ends_with(".tex");
                    if !is_text {
                        continue;
                    }
                    let Some(meta) = files.get(path).and_then(Value::as_object) else {
                        continue;
                    };
                    let size = meta.get("size_bytes").and_then(Value::as_u64).unwrap_or(u64::MAX);
                    if size > 8192 {
                        continue;
                    }
                    let Some(uri) = meta.get("uri").and_then(Value::as_str) else {
                        continue;
                    };
                    if let Some(digest) = uri
                        .strip_prefix("bb:sha256/")
                        .or_else(|| uri.strip_prefix("bb://sha256/"))
                    {
                        if let Some((bytes, _)) = self.fetch_blob_bytes(run_id, digest).await {
                            let content = String::from_utf8_lossy(&bytes);
                            tail_sections.push(format!(
                                "<workspace_file path=\"{path}\">\n{content}\n</workspace_file>"
                            ));
                            inlined += 1;
                        }
                    }
                }
            }
        }
        if tail_sections.is_empty() {
            return;
        }
        let suffix = format!("\n\n{}", tail_sections.join("\n\n"));
        if let Some(msgs) = body.get_mut("messages").and_then(Value::as_array_mut) {
            if let Some(last_user) = msgs
                .iter_mut()
                .rev()
                .find(|m| m.get("role").and_then(Value::as_str) == Some("user"))
            {
                match last_user.get_mut("content") {
                    Some(Value::String(s)) => s.push_str(&suffix),
                    Some(Value::Array(parts)) => {
                        parts.push(json!({"type": "text", "text": suffix}));
                    }
                    _ => {}
                }
            }
        }
    }

    /// Fetch a step's `- locator:` (`https://...` or `bb:sha256/<hex>`) for mounting or prompt injection.
    /// Automatically rewrites Google Drive share URLs, follows SSRF-checked redirects & Drive
    /// confirmation interstitials, extracts real `Content-Disposition` filenames, and fails closed
    /// on HTML masquerading as code/script/Drive artifacts.
    async fn fetch_locator_bytes(
        &self,
        locator: &str,
        run_id: &str,
        require_code: bool,
    ) -> Result<Option<(String, Vec<u8>)>, HalError> {
        let loc = locator.trim();
        if let Some(digest) = loc
            .strip_prefix("bb:sha256/")
            .or_else(|| loc.strip_prefix("bb://sha256/"))
            .map(str::trim)
        {
            let Some((bytes, mime)) = self.fetch_blob_bytes(run_id, digest).await else {
                return Ok(None);
            };
            let ext = if mime.contains("pdf") {
                "pdf"
            } else if mime.contains("json") {
                "json"
            } else if mime.contains("csv") {
                "csv"
            } else if mime.contains("html") {
                "html"
            } else {
                "txt"
            };
            return Ok(Some((format!("locator.{ext}"), bytes)));
        }
        if loc.starts_with("https://") || loc.starts_with("http://") {
            let fetched =
                http::guarded_fetch_locator(&self.guarded, loc, self.ssrf_guard, require_code)
                    .await?;
            return Ok(Some((fetched.filename, fetched.bytes)));
        }
        Ok(None)
    }

    /// Execute a `[model]` step that declared `- harness: <name>` (e.g. `pi`, `opencode`, `auto`,
    /// `kell-loop`) inside Kell's warm `(run_id, zone)` sandbox agent runner with shell, git, and
    /// internet tools, routing all LLM turns through Kell's scoped gateway.
    async fn run_harness_agent(
        &self,
        invocation: &StepInvocation,
        harness: &str,
        run_id: &str,
    ) -> Result<AdapterOutcome, HalError> {
        let agent_url = std::env::var("HTN_SANDBOX_AGENT_URL")
            .ok()
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .or_else(|| self.sandbox_base_url().map(|base| format!("{base}/agent")));
        let Some(endpoint) = agent_url else {
            return Err(HalError::Protocol(format!(
                "step `{}` requested harness `{harness}`, but neither HTN_SANDBOX_AGENT_URL nor \
                 HTN_SCRIPT_RUNNER_URL is configured",
                invocation.coord.raw_id
            )));
        };

        let model = invocation
            .inputs
            .get("model")
            .and_then(Value::as_str)
            .unwrap_or("auto")
            .to_string();
        let prompt = invocation
            .inputs
            .get("messages")
            .and_then(Value::as_array)
            .and_then(|msgs| {
                msgs.iter()
                    .rev()
                    .find(|m| m.get("role").and_then(Value::as_str) == Some("user"))
                    .and_then(|m| {
                        m.get("content").and_then(|c| match c {
                            Value::String(s) => Some(s.clone()),
                            Value::Array(parts) => Some(
                                parts
                                    .iter()
                                    .filter_map(|p| p.get("text").and_then(Value::as_str))
                                    .collect::<Vec<_>>()
                                    .join("\n"),
                            ),
                            _ => None,
                        })
                    })
            })
            .unwrap_or_default();

        // Slice 22 §3 B.3 + E: hydrate Claim-Check pointers before dispatching to the sandbox agent,
        // and append Level-0 workspace commit log tail to the prompt.
        let hydrated_inputs = self.hydrate_claim_checks(&invocation.inputs, run_id).await;
        let mut agent_prompt = hydrated_inputs
            .get("messages")
            .and_then(Value::as_array)
            .and_then(|msgs| {
                msgs.iter()
                    .rev()
                    .find(|m| m.get("role").and_then(Value::as_str) == Some("user"))
                    .and_then(|m| {
                        m.get("content").and_then(|c| match c {
                            Value::String(s) => Some(s.clone()),
                            Value::Array(parts) => Some(
                                parts
                                    .iter()
                                    .filter_map(|p| p.get("text").and_then(Value::as_str))
                                    .collect::<Vec<_>>()
                                    .join("\n"),
                            ),
                            _ => None,
                        })
                    })
            })
            .unwrap_or(prompt);
        if let Some(log) = invocation.inputs.get("__htn_commit_log").and_then(Value::as_array) {
            if !log.is_empty() {
                let mut lines = Vec::new();
                for entry in log.iter().take(5) {
                    let rev = entry.get("revision").and_then(Value::as_u64).unwrap_or(0);
                    let reason = entry.get("reason").and_then(Value::as_str).unwrap_or("");
                    lines.push(format!("- r{rev}: {reason}"));
                }
                agent_prompt.push_str(&format!(
                    "\n\n<workspace_commit_log>\n{}\n</workspace_commit_log>",
                    lines.join("\n")
                ));
            }
        }

        // Slice 21 §3 D: enforce IFC sandbox zone (`deny-all` when step reads Private data).
        let sandbox_network = invocation
            .inputs
            .get("__htn_sandbox_network")
            .and_then(Value::as_str)
            .unwrap_or("public_only");
        // Slice 22 §3 D.1: O(1) Merkle tree_hash workspace checkout before running the agent.
        self.sync_workspace_checkout(run_id, sandbox_network, &invocation.inputs)
            .await;

        // Slice 33 P1-5: Strip `messages` and `__htn_*` metadata from harness `stdin` (already in `prompt`/workspace).
        let clean_stdin = match hydrated_inputs {
            Value::Object(map) => Value::Object(
                map.into_iter()
                    .filter(|(k, _)| k != "messages" && !k.starts_with("__htn_"))
                    .collect(),
            ),
            other => other,
        };
        let mut body = json!({
            "harness": harness,
            "model": model,
            "prompt": agent_prompt,
            "stdin": clean_stdin,
            "network": sandbox_network,
            "max_turns": 12,
            "timeout_s": 240,
            "run_id": run_id,
            "step_coord": invocation.coord.raw_id,
        });

        // Slice 21 §3 A.2: mount `- locator:` inside the warm sandbox at `/home/node/work/.kell/locator/<fn>`.
        if let Some(loc) = invocation
            .inputs
            .get("locator")
            .or_else(|| invocation.inputs.get("__htn_locator"))
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
        {
            match self.fetch_locator_bytes(loc, run_id, false).await {
                Ok(Some((fname, bytes))) => {
                    if bytes.len() <= 4 * 1024 * 1024 {
                        use base64::Engine as _;
                        if let Some(obj) = body.as_object_mut() {
                            obj.insert("locator_filename".to_string(), Value::String(fname));
                            obj.insert(
                                "locator_b64".to_string(),
                                Value::String(base64::engine::general_purpose::STANDARD.encode(&bytes)),
                            );
                        }
                    }
                }
                Ok(None) => {}
                Err(HalError::Protocol(msg)) if msg.starts_with("LOCATOR_HTML_PAYLOAD:") => {
                    return Err(HalError::Protocol(msg));
                }
                Err(_) => {}
            }
        }
        let headers: Vec<(String, String)> = self
            .script_runner_token
            .as_ref()
            .map(|token| vec![("X-HTN-Internal-Token".to_string(), token.clone())])
            .unwrap_or_default();

        self.note(format!("harness:{harness}:{model}"));
        let mut response = http::post_json_with_timeout(
            &self.client,
            &endpoint,
            &body,
            &headers,
            http::MODEL_REQUEST_TIMEOUT,
        )
        .await?;
        // Slice 33.1: Only retry on transient 502/503/504 gateway errors (never re-run a 12-turn agent
        // from turn 0 on exit_code 137/143 after it already burned turns).
        if matches!(response.status, 502 | 503 | 504) {
            tokio::time::sleep(std::time::Duration::from_secs(3)).await;
            response = http::post_json_with_timeout(
                &self.client,
                &endpoint,
                &body,
                &headers,
                http::MODEL_REQUEST_TIMEOUT,
            )
            .await?;
        }
        if !(200..=299).contains(&response.status) {
            return Err(HalError::Protocol(format!(
                "the sandbox agent runner ({harness}) answered {}: {}",
                response.status, response.body
            )));
        }
        let exit_code = response
            .body
            .get("exit_code")
            .and_then(Value::as_i64)
            .unwrap_or(0);
        if exit_code != 0 {
            let stderr = response
                .body
                .get("stderr")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim();
            return Err(HalError::Protocol(format!(
                "harness `{harness}` exited with status {exit_code}: {}",
                if stderr.is_empty() { "no stderr" } else { stderr }
            )));
        }
        let mut output = response.body;
        if let Some(stdout) = output.get("stdout").and_then(Value::as_str).map(str::to_string) {
            if let Some(obj) = output.as_object_mut() {
                obj.entry("text".to_string()).or_insert(Value::String(stdout.clone()));
                // If the script printed a JSON object on stdout, expose its top-level keys on `output`
                // so multi-output steps (`- outputs: report_json, ...`) and `- check: $.verified == true`
                // can project fields directly without re-parsing stdout.
                if let Ok(Value::Object(parsed)) = serde_json::from_str::<Value>(stdout.trim()) {
                    for (k, v) in parsed {
                        obj.entry(k).or_insert(v);
                    }
                }
            }
        }
        Ok(AdapterOutcome::Completed {
            output,
            meter: self.record(0, 0, invocation.max_cost_inr),
        })
    }

    async fn run_python(
        &self,
        invocation: &StepInvocation,
        run_id: &str,
    ) -> Result<AdapterOutcome, HalError> {
        let Some(runner) = self.script_runner.as_deref() else {
            return Err(HalError::Protocol(format!(
                "`{}` is a python step and this host has no script runner; set \
                 HTN_SCRIPT_RUNNER_URL (the kernel does not execute scripts in its own process)",
                invocation.url
            )));
        };
        let fetched = http::guarded_fetch_locator(&self.guarded, &invocation.url, self.ssrf_guard, true).await?;
        let script = String::from_utf8_lossy(&fetched.bytes).into_owned();
        self.note(format!("python:{}", invocation.url));
        let sandbox_network = invocation
            .inputs
            .get("__htn_sandbox_network")
            .and_then(Value::as_str)
            .unwrap_or("deny-all");
        // Slice 22 §3 D.1: O(1) Merkle tree_hash workspace checkout before executing the script.
        self.sync_workspace_checkout(run_id, sandbox_network, &invocation.inputs)
            .await;
        let hydrated_stdin = self.hydrate_claim_checks(&invocation.inputs, run_id).await;
        let body = json!({
            "language": "python",
            "script": script,
            "stdin": hydrated_stdin,
            "timeout_s": 180,
            "network": sandbox_network,
            "run_id": run_id,
            "step_coord": invocation.coord.raw_id,
        });
        // The runner is a service, not a local binary: it is told who is calling, and it refuses a
        // call without the token. A private network is a boundary, not an authentication.
        let headers: Vec<(String, String)> = self
            .script_runner_token
            .as_ref()
            .map(|token| vec![("X-HTN-Internal-Token".to_string(), token.clone())])
            .unwrap_or_default();
        let response = http::post_json_with_timeout(
            &self.client,
            runner,
            &body,
            &headers,
            http::MODEL_REQUEST_TIMEOUT,
        )
        .await?;
        if !(200..=299).contains(&response.status) {
            return Err(HalError::Protocol(format!(
                "the script runner answered {}: {}",
                response.status, response.body
            )));
        }
        let exit_code = response
            .body
            .get("exit_code")
            .and_then(Value::as_i64)
            .unwrap_or(0);
        if exit_code != 0 {
            let stderr = response
                .body
                .get("stderr")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim();
            return Err(HalError::Protocol(format!(
                "script `{}` exited with status {exit_code}: {}",
                invocation.url,
                if stderr.is_empty() { "no stderr" } else { stderr }
            )));
        }
        let mut output = response.body;
        if let Some(stdout) = output.get("stdout").and_then(Value::as_str).map(str::to_string) {
            if let Some(obj) = output.as_object_mut() {
                obj.entry("text".to_string()).or_insert(Value::String(stdout.clone()));
                // If the script printed a JSON object on stdout, expose its top-level keys on `output`
                // so multi-output steps (`- outputs: report_json, ...`) and `- check: $.verified == true`
                // can project fields directly without re-parsing stdout.
                if let Ok(Value::Object(parsed)) = serde_json::from_str::<Value>(stdout.trim()) {
                    for (k, v) in parsed {
                        obj.entry(k).or_insert(v);
                    }
                }
            }
        }
        Ok(AdapterOutcome::Completed {
            output,
            meter: self.record(0, 0, invocation.max_cost_inr),
        })
    }

    async fn run_langserve(
        &self,
        invocation: &StepInvocation,
        run_id: &str,
    ) -> Result<AdapterOutcome, HalError> {
        let url = langserve::strip(&invocation.url).to_string();
        let body = langserve::wrap(&invocation.inputs);
        let headers = self.headers_for(invocation, run_id);
        let response =
            http::guarded_post_json(&self.guarded, &url, &body, &headers, self.ssrf_guard).await?;
        self.note(format!("langserve:{url}"));
        match response.status {
            202 => Ok(AdapterOutcome::AsyncPending {
                task_handle: http::task_handle(&response.body),
                poll_url: http::poll_url(response.location, &response.body),
                meter_so_far: MeterReading::default(),
            }),
            200..=299 => {
                let cost = http::metered_or_bid(response.metered_cost_inr, invocation.max_cost_inr);
                Ok(AdapterOutcome::Completed {
                    output: langserve::unwrap(&response.body),
                    meter: self.record(0, 0, cost),
                })
            }
            status => Err(HalError::Protocol(format!(
                "LangServe {url} answered {status}: {}",
                response.body
            ))),
        }
    }

    async fn run_mcp_http(
        &self,
        invocation: &StepInvocation,
        run_id: &str,
    ) -> Result<AdapterOutcome, HalError> {
        // A tool step names a *registered* tool, never a host. `tool:<registration>/<tool>` (or legacy
        // `tool://<registration>/<tool>`) is the only shape that runs; a raw `mcp+https://…` URL would make a
        // published `.procedure.md` dial a stranger, so it is refused rather than followed (S04 §3.6, exit test 7).
        if invocation.url.starts_with("tool:") {
            return self.run_tool_bridge(invocation, run_id).await;
        }
        Err(HalError::Protocol(format!(
            "TOOL_UNREGISTERED: `{}` is a raw URL, not a registered tool; a tool step must name `tool:<registration>/<tool>`",
            invocation.url
        )))
    }

    /// Call a registered tool through the product's bridge. The credential and the manifest pins live there, so
    /// neither a document nor a sandbox can reach them.
    async fn run_tool_bridge(
        &self,
        invocation: &StepInvocation,
        run_id: &str,
    ) -> Result<AdapterOutcome, HalError> {
        let (registration, tool) = tool_handle(&invocation.url)?;
        let base = self.tool_gateway.as_deref().ok_or_else(|| {
            HalError::Protocol(
                "TOOL_GATEWAY_UNCONFIGURED: this kernel has no tool bridge, so a tool step cannot run".into(),
            )
        })?;
        let url = format!("{base}/v1/internal/tools/{registration}/call");
        // Slice 33 P1-5: Strip internal `__htn_*` metadata keys before forwarding arguments to MCP tools.
        let clean_args = match &invocation.inputs {
            Value::Object(map) => Value::Object(
                map.iter()
                    .filter(|(k, _)| !k.starts_with("__htn_"))
                    .map(|(k, v)| (k.clone(), v.clone()))
                    .collect(),
            ),
            other => other.clone(),
        };
        let body = json!({
            "tool": tool,
            "arguments": clean_args,
            "run_id": run_id,
            "step_coord": invocation.coord.raw_id,
        });
        let trace_id = htn_core::telemetry::deterministic_trace_id(run_id);
        let span_id = htn_core::telemetry::deterministic_span_id(run_id, &invocation.coord.raw_id, 1, "mcp");
        let mut headers = vec![
            ("content-type".to_string(), "application/json".to_string()),
            ("x-idempotency-key".to_string(), format!("{run_id}:{}", invocation.coord.raw_id)),
            ("traceparent".to_string(), htn_core::telemetry::format_traceparent(&trace_id, &span_id)),
        ];
        if let Some(token) = &self.internal_token {
            headers.push(("x-htn-internal-token".to_string(), token.clone()));
        }
        let response = http::post_json(&self.client, &url, &body, &headers).await?;
        self.note(format!("tool:{registration}#{tool}"));
        // A long render answers `202 Accepted` with the job it started (S10 §3.2). The room parks on
        // that job instead of holding a socket: the product's bridge posts the result back to the
        // kernel's own callback route when the render finishes.
        if response.status == 202 {
            let job_id = response
                .body
                .get("job_id")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|id| !id.is_empty())
                .ok_or_else(|| {
                    HalError::Protocol(
                        "TOOL_JOB_UNNAMED: the tool bridge accepted the job but named no job_id"
                            .to_string(),
                    )
                })?;
            let poll_after_sec = response
                .body
                .get("poll_after_sec")
                .and_then(Value::as_u64)
                .unwrap_or(DEFAULT_TOOL_POLL_SEC)
                .clamp(1, 60);
            let timeout_sec = response
                .body
                .get("timeout_sec")
                .and_then(Value::as_u64)
                .unwrap_or(DEFAULT_TOOL_JOB_TIMEOUT_SEC)
                .clamp(5, 3_600);
            return Ok(AdapterOutcome::ToolJobPending {
                job_id: job_id.to_string(),
                poll_after_sec,
                expires_at_ms: now_ms() + timeout_sec * 1_000,
            });
        }
        if response.status == 403 {
            let detail = response.body.get("detail");
            let code = detail.and_then(|d| d.get("code")).and_then(Value::as_str).unwrap_or("");
            if code.starts_with("TOOL_CREDENTIAL") || code == "TOOL_INSUFFICIENT_SCOPE" {
                // A missing or rejected credential is a pause, not a failure (S04 §3.5). The worker parks the
                // room and writes the callback row; posting the credential wakes it through the same route a
                // human answer uses.
                return Ok(AdapterOutcome::Suspended {
                    callback_id: format!("cred:{registration}:{tool}"),
                    expires_at_ms: Some(now_ms() + 15 * 60 * 1000),
                });
            }
            if code == "ENDPOINT_QUARANTINED" || code == "ENDPOINT_ZDR_BLOCKED" {
                let msg = detail
                    .and_then(|d| d.get("message"))
                    .and_then(Value::as_str)
                    .unwrap_or("endpoint blocked by policy");
                return Err(HalError::Protocol(format!("{code}: {msg}")));
            }
            return Err(HalError::Protocol(format!("{code}: {detail:?}")));
        }
        if !(200..=299).contains(&response.status) {
            return Err(HalError::Protocol(format!(
                "tool {registration}#{tool} answered {}: {}",
                response.status, response.body
            )));
        }
        let result = response
            .body
            .get("result")
            .cloned()
            .unwrap_or(response.body);
        Ok(AdapterOutcome::Completed {
            output: result,
            meter: self.record(0, 0, invocation.max_cost_inr),
        })
    }

    async fn run_stdio(
        &self,
        invocation: &StepInvocation,
    ) -> Result<AdapterOutcome, HalError> {
        let (server_id, tool) = mcp_stdio::parse(&invocation.url)?;
        let server = self
            .stdio_servers
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .get(&server_id)
            .cloned()
            .ok_or_else(|| {
                HalError::Protocol(format!(
                    "no local stdio server `{server_id}` is registered; a workflow names an id, never a command"
                ))
            })?;
        let output = mcp_stdio::call(
            &server,
            &tool,
            &invocation.inputs,
            std::time::Duration::from_millis(10_000),
        )
        .await?;
        self.note(format!("stdio:{server_id}#{tool}"));
        Ok(AdapterOutcome::Completed {
            output,
            meter: self.record(0, 0, invocation.max_cost_inr),
        })
    }

    async fn run_a2a(
        &self,
        invocation: &StepInvocation,
        run_id: &str,
    ) -> Result<AdapterOutcome, HalError> {
        let base = a2a::strip(&invocation.url).to_string();

        // The card proves the origin is an agent and records which one. It is untrusted content: the
        // URL comes from a document, and the endpoint it names comes from a stranger's answer.
        let card = http::guarded_get_json(&self.guarded, &a2a::card_url(&base), &[], self.ssrf_guard)
            .await?;
        if !(200..=299).contains(&card.status) {
            return Err(HalError::Protocol(format!(
                "{base} has no agent card ({})",
                card.status
            )));
        }
        // The card names the RPC endpoint; fall back to the URL as written.
        let endpoint = card
            .body
            .get("url")
            .and_then(Value::as_str)
            .map(|url| url.to_string())
            .unwrap_or_else(|| base.clone());

        let message_id = format!("msg-{}", self.next());
        let body = a2a::send_body(&invocation.inputs, &message_id);
        let headers = self.headers_for_target(invocation, run_id, &endpoint);
        let response = http::guarded_post_json(
            &self.guarded,
            &endpoint,
            &body,
            &headers,
            self.ssrf_guard,
        )
        .await?;
        self.note(format!("a2a:{endpoint}"));
        if !(200..=299).contains(&response.status) {
            return Err(HalError::Protocol(format!(
                "A2A {endpoint} answered {}: {}",
                response.status, response.body
            )));
        }

        match a2a::state(&response.body).as_deref() {
            Some("completed") => Ok(AdapterOutcome::Completed {
                output: a2a::output(&response.body),
                meter: self.record(0, 0, invocation.max_cost_inr),
            }),
            Some("submitted") | Some("working") => Ok(AdapterOutcome::AsyncPending {
                task_handle: a2a::task_id(&response.body),
                poll_url: Some(format!("{endpoint}#tasks/get")),
                meter_so_far: MeterReading::default(),
            }),
            Some("failed") | Some("canceled") => Err(HalError::Protocol(format!(
                "A2A {endpoint} ended {}",
                a2a::state(&response.body).unwrap_or_default()
            ))),
            _ => Ok(AdapterOutcome::Completed {
                output: a2a::output(&response.body),
                meter: self.record(0, 0, invocation.max_cost_inr),
            }),
        }
    }

    /// Resolve a procedure's `implements:` to the goal's text.
    ///
    /// Three shapes, in this order: an absolute URL is fetched; a `db://` URL is read from the
    /// store; a stored procedure's bare name is read from the goal table. A file-backed procedure
    /// with a bare name resolves against its own directory, which is what a sibling goal is.
    async fn resolve_reference(
        &self,
        source: &str,
        reference: &str,
        caller: Option<&str>,
    ) -> Result<(String, String), HalError> {
        if reference.starts_with("http://") || reference.starts_with("https://") {
            let text =
                http::guarded_get_text(&self.guarded, reference, self.ssrf_guard).await?;
            return Ok((text, reference.to_string()));
        }
        if db::is_db_url(reference) || db::is_db_url(source) {
            let store = self.store.as_ref().ok_or_else(|| {
                HalError::Protocol(format!(
                    "`{source}` implements `{reference}`, and this host has no database"
                ))
            })?;
            let (kind, id) = if db::is_db_url(reference) {
                db::parse_step(reference)?
            } else {
                // A stored procedure names its goal the way a file does: by name, next to it.
                (DbKind::Goal, reference.trim().to_string())
            };
            let stored = store
                .load(kind, caller.unwrap_or(""), &id)
                .await
                .map_err(HalError::Protocol)?
                .ok_or_else(|| {
                    HalError::Protocol(format!("`{reference}` is not available to this run"))
                })?;
            return Ok((stored.body, stored.source));
        }
        let url = resolve_sibling(source, reference)?;
        let text = http::guarded_get_text(&self.guarded, &url, self.ssrf_guard).await?;
        Ok((text, url))
    }

    /// Fetch, parse and run another workflow as a child run.
    ///
    /// The step's URL may name a procedure in any of the three spellings (`x.procedure.md`,
    /// `procedure.md`, `x.proce`) or a goal in any of the other three (`x.goal.md`, `goal.md`,
    /// `x.goal`). A procedure is run with the goal its `implements:` names, if any. A goal has no
    /// `## Steps` of its own, so a step that names one runs the goal's verification steps — which
    /// is the only thing a goal can mean when it is executed.
    async fn run_child(
        &self,
        invocation: &StepInvocation,
        parent_run_id: &str,
        depth: u32,
        caller: Option<&str>,
    ) -> Result<AdapterOutcome, HalError> {
        if depth + 1 > htn_core::engine::MAX_DEPTH {
            return Err(HalError::RecursionDepth(depth + 1));
        }
        let text = http::guarded_get_text(&self.guarded, &invocation.url, self.ssrf_guard).await?;
        self.note(format!("child:{}", invocation.url));
        self.run_child_text(invocation, parent_run_id, depth, &text, &invocation.url, caller)
            .await
    }

    /// Load a stored workflow and run it as a child run.
    ///
    /// The database is the product's, not this crate's: [`HypertextStore`] decides what the caller
    /// may read. A row the caller may not see is reported as "not available", never as "forbidden",
    /// so a step cannot enumerate another tenant's procedures by watching which ids answer.
    async fn run_db_child(
        &self,
        invocation: &StepInvocation,
        parent_run_id: &str,
        depth: u32,
        caller: Option<&str>,
        kind: DbKind,
        id: String,
    ) -> Result<AdapterOutcome, HalError> {
        if depth + 1 > htn_core::engine::MAX_DEPTH {
            return Err(HalError::RecursionDepth(depth + 1));
        }
        let store = self.store.as_ref().ok_or_else(|| {
            HalError::Protocol(format!(
                "`{}` is a stored document, and this host has no database",
                invocation.url
            ))
        })?;
        let caller_id = caller.unwrap_or("");
        let stored = store
            .load(kind, caller_id, &id)
            .await
            .map_err(HalError::Protocol)?
            .ok_or_else(|| {
                HalError::Protocol(format!(
                    "`{}` is not available to this run",
                    invocation.url
                ))
            })?;
        self.note(format!("db:{}", stored.source));
        self.run_child_text(
            invocation,
            parent_run_id,
            depth,
            &stored.body,
            &stored.source,
            caller,
        )
        .await
    }

    /// Parse a child document, resolve the goal it implements, and drive it to completion.
    async fn run_child_text(
        &self,
        invocation: &StepInvocation,
        parent_run_id: &str,
        depth: u32,
        text: &str,
        source: &str,
        caller: Option<&str>,
    ) -> Result<AdapterOutcome, HalError> {
        let fetched =
            parse_for_path(text, source).map_err(|e| HalError::Workflow(e.to_string()))?;

        let (child, goal) = if fetched.htn_type == HtnType::Goal {
            (fetched, None)
        } else {
            let goal = match &fetched.implements {
                Some(reference) => {
                    let (goal_text, goal_source) = self
                        .resolve_reference(source, reference, caller)
                        .await?;
                    let goal = parse_for_path(&goal_text, &goal_source)
                        .map_err(|e| HalError::Workflow(e.to_string()))?;
                    if goal.htn_type != HtnType::Goal {
                        return Err(HalError::Workflow(format!(
                            "{source} implements `{reference}`, but {goal_source} is a procedure"
                        )));
                    }
                    Some(goal)
                }
                None => None,
            };
            (fetched, goal)
        };

        let child_run_id = format!("{parent_run_id}/{}", invocation.coord.raw_id);
        let inputs: IndexMap<String, Value> = match &invocation.inputs {
            Value::Object(map) => map.iter().map(|(k, v)| (k.clone(), v.clone())).collect(),
            _ => IndexMap::new(),
        };

        let parent_link = ParentLink {
            run_id: parent_run_id.to_string(),
            budget_frame: invocation.coord.raw_id.clone(),
        };
        let (mut engine, mut doc) = if invocation.max_cost_inr > 0.0 {
            let child_cap = if child.max_cost_inr > 0.0 {
                invocation.max_cost_inr.min(child.max_cost_inr)
            } else {
                invocation.max_cost_inr
            };
            Engine::init_child_with_slice(
                &child,
                goal.as_ref(),
                inputs,
                &child_run_id,
                parent_link,
                depth + 1,
                child_cap,
                self.now_epoch_ms(),
            )
            .map_err(|e| HalError::Workflow(e.to_string()))?
        } else {
            Engine::init_child(
                &child,
                goal.as_ref(),
                inputs,
                &child_run_id,
                parent_link,
                depth + 1,
                self.now_epoch_ms(),
            )
            .map_err(|e| HalError::Workflow(e.to_string()))?
        };

        let mut now = self.now_epoch_ms();
        let mut finished = false;
        for _ in 0..512 {
            now += 1;
            let action = engine
                .step(&mut doc, now)
                .map_err(|e| HalError::Workflow(e.to_string()))?;
            match action {
                KernelAction::InvokeStep(child_invocation) => {
                    match self
                        .dispatch_as(&child_invocation, &child_run_id, depth + 1, caller)
                        .await
                    {
                        Ok(AdapterOutcome::Completed { output, meter }) => {
                            if let Some(KernelAction::RollbackAndFail { message, .. }) = engine
                                .complete_step(
                                    &mut doc,
                                    &child_invocation.coord,
                                    output,
                                    meter.cost_inr,
                                    now,
                                )
                                .map_err(|e| HalError::Workflow(e.to_string()))?
                            {
                                return Err(HalError::Workflow(format!(
                                    "child run rolled back: {message}"
                                )));
                            }
                        }
                        Ok(_) => {
                            return Err(HalError::Workflow(
                                "a child step needs a person or a device; run it on the server"
                                    .to_string(),
                            ))
                        }
                        Err(err) => {
                            if let Some(KernelAction::RollbackAndFail { message, .. }) = engine
                                .fail_step(
                                    &mut doc,
                                    &child_invocation.coord,
                                    "ADAPTER_ERROR",
                                    &err.to_string(),
                                    now,
                                )
                                .map_err(|e| HalError::Workflow(e.to_string()))?
                            {
                                return Err(HalError::Workflow(format!(
                                    "child run rolled back: {message}"
                                )));
                            }
                        }
                    }
                }
                KernelAction::SpawnSubWorkflow {
                    coord,
                    url,
                    inputs,
                    ..
                } => {
                    let (trust, max_cost_inr) = engine
                        .step_def(&coord)
                        .map(|step| (step.trust, step.max_cost_inr))
                        .unwrap_or((TrustLevel::SessionSandbox, 0.0));
                    let sub_invocation = StepInvocation {
                        coord: coord.clone(),
                        url,
                        executor: engine
                            .step_def(&coord)
                            .map(|step| step.executor)
                            .unwrap_or(Executor::Http),
                        trust,
                        inputs,
                        max_cost_inr,
                    };
                    match self
                        .dispatch_as(&sub_invocation, &child_run_id, depth + 1, caller)
                        .await
                    {
                        Ok(AdapterOutcome::Completed { output, meter }) => {
                            if let Some(KernelAction::RollbackAndFail { message, .. }) = engine
                                .complete_step(
                                    &mut doc,
                                    &sub_invocation.coord,
                                    output,
                                    meter.cost_inr,
                                    now,
                                )
                                .map_err(|e| HalError::Workflow(e.to_string()))?
                            {
                                return Err(HalError::Workflow(format!(
                                    "child run rolled back: {message}"
                                )));
                            }
                        }
                        Ok(_) => {
                            return Err(HalError::Workflow(
                                "a nested procedure needs a person or a device; run it as a room"
                                    .to_string(),
                            ))
                        }
                        Err(err) => {
                            if let Some(KernelAction::RollbackAndFail { message, .. }) = engine
                                .fail_step(
                                    &mut doc,
                                    &sub_invocation.coord,
                                    "ADAPTER_ERROR",
                                    &err.to_string(),
                                    now,
                                )
                                .map_err(|e| HalError::Workflow(e.to_string()))?
                            {
                                return Err(HalError::Workflow(format!(
                                    "child run rolled back: {message}"
                                )));
                            }
                        }
                    }
                }
                KernelAction::FlushCommitsAndFinish { commits, .. } => {
                    for c in &commits {
                        self.commit(&c.url, &c.payload, &c.idempotency_key).await?;
                    }
                    let _ = engine.release_after_commit(&mut doc, now);
                    finished = true;
                    break;
                }
                KernelAction::Idle => {
                    finished = true;
                    break;
                }
                KernelAction::RollbackAndFail { message, .. } => {
                    return Err(HalError::Workflow(format!("child run rolled back: {message}")))
                }
                other => {
                    return Err(HalError::Workflow(format!(
                        "a child run fanned out or polled ({other:?}); run it as a room"
                    )))
                }
            }
        }
        if !finished {
            return Err(HalError::Workflow(
                "child run exceeded 512 step transitions without finishing".to_string(),
            ));
        }

        let spent = htn_core::escrow::spent_inr(&doc);
        let mut output = serde_json::Map::new();
        for (key, field) in &doc.fields {
            output.insert(key.clone(), field.value.clone());
        }
        // Slice 33 P0-4: Always tear down inline child run sandboxes on completion.
        self.teardown_run_sandboxes(&child_run_id).await;
        // Persist the child's own workspace so the settlement service can walk the tree.
        let _ = self.save_workspace(&doc.to_html()).await;

        Ok(AdapterOutcome::Completed {
            output: Value::Object(output),
            meter: MeterReading {
                fuel: 0,
                elapsed_ms: 0,
                cost_inr: spent,
            },
        })
    }

    // --------------------------------------------------------------- helpers

    fn headers_for(
        &self,
        invocation: &StepInvocation,
        run_id: &str,
    ) -> Vec<(String, String)> {
        let idempotency = {
            use sha2::Digest;
            let mut hasher = sha2::Sha256::new();
            hasher.update(run_id.as_bytes());
            hasher.update(b"|");
            hasher.update(invocation.coord.raw_id.as_bytes());
            hasher.update(b"|");
            hasher.update(serde_json::to_vec(&invocation.inputs).unwrap_or_default());
            hex::encode(hasher.finalize())
        };

        let mut headers = vec![
            ("X-HTN-Run-Id".to_string(), run_id.to_string()),
            (
                "X-HTN-Step-Coord".to_string(),
                invocation.coord.raw_id.clone(),
            ),
            ("X-HTN-Idempotency-Key".to_string(), idempotency),
            (
                "X-HTN-Max-Cost-INR".to_string(),
                format!("{:.2}", invocation.max_cost_inr),
            ),
        ];

        // The credential broker: a secret goes only to a pinned domain, and only to the host it
        // was registered for. A sandbox step or a different host gets nothing.
        if invocation.trust == TrustLevel::PinnedDomain {
            if let Some(secret) = self.secret_for(&invocation.url) {
                headers.push(("Authorization".to_string(), format!("Bearer {secret}")));
            }
        }
        // The trace follows the run: the gateway's `traceparent` goes out again with this kernel's
        // span as the parent, and the request id with it, so one trace joins the purchase to the
        // model call.
        if let Some((traceparent, request_id)) = self
            .traces
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .get(run_id)
            .cloned()
        {
            headers.push(("traceparent".to_string(), traceparent));
            if let Some(request_id) = request_id {
                headers.push(("X-Request-ID".to_string(), request_id));
            }
        }
        headers
    }

    /// Give the host the W3C trace this run belongs to, so every outbound call carries it.
    ///
    /// The worker sets this when it claims the room; the header the gateway sent is preserved, and
    /// this kernel's own span becomes the parent.
    pub fn set_trace(&self, run_id: &str, traceparent: &str, request_id: Option<&str>) {
        let mut traces = self.traces.lock().unwrap_or_else(|p| p.into_inner());
        if traces.len() >= 1024 && !traces.contains_key(run_id) {
            if let Some(oldest) = traces.keys().next().cloned() {
                traces.remove(&oldest);
            }
        }
        traces.insert(
            run_id.to_string(),
            (
                traceparent.to_string(),
                request_id.map(str::to_string),
            ),
        );
    }

    /// Drop a finished run's trace.
    pub fn forget_trace(&self, run_id: &str) {
        self.traces
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .remove(run_id);
    }

    /// The headers for a request whose target is *not* the invocation's URL.
    ///
    /// An A2A agent card names the RPC endpoint, and a card is a stranger's answer. The credential
    /// broker's rule is per host, so a secret registered for the URL the document wrote must never
    /// travel to a host the card chose. Same host, same secret; different host, no credential.
    fn headers_for_target(
        &self,
        invocation: &StepInvocation,
        run_id: &str,
        target: &str,
    ) -> Vec<(String, String)> {
        let mut headers = self.headers_for(invocation, run_id);
        let same_host = match (
            url::Url::parse(&invocation.url),
            url::Url::parse(target),
        ) {
            (Ok(written), Ok(named)) => written.host_str() == named.host_str(),
            _ => false,
        };
        if !same_host {
            headers.retain(|(name, _)| !name.eq_ignore_ascii_case("authorization"));
        }
        headers
    }

    fn secret_for(&self, url: &str) -> Option<String> {
        let host = url::Url::parse(url).ok()?.host_str()?.to_string();
        self.secrets
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .get(&host)
            .cloned()
    }

    fn scripted(&self, url: &str) -> Option<Value> {
        self.scripted
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .get(url)
            .cloned()
    }

    fn local_module(&self, url: &str) -> Option<Vec<u8>> {
        self.modules
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .get(url)
            .cloned()
    }

    /// Fetch a module and, when the origin is pinned, require it to match the signed manifest.
    ///
    /// The bytes are cached by URL after they are verified: a step resolves the same module several
    /// times, and re-fetching executable code on each look is both slower and a second chance for the
    /// origin to serve something different. The digest travels with the bytes, so a cache hit still
    /// proves what will run.
    async fn fetch_wasm(&self, url: &str) -> Result<Vec<u8>, HalError> {
        if let Some((_digest, bytes)) = self
            .remote_wasm
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .get(url)
        {
            return Ok(bytes);
        }

        let bytes = http::guarded_get_bytes(&self.guarded, url, self.ssrf_guard).await?;
        self.note(format!("wasm:{url}"));

        let origin = match adapters::origin_of(url) {
            Some(origin) => origin,
            None => {
                self.remember_wasm(url, &bytes);
                return Ok(bytes);
            }
        };
        let key = self
            .manifest_keys
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .get(&origin)
            .cloned();
        let Some(key) = key else {
            self.remember_wasm(url, &bytes);
            return Ok(bytes);
        };

        let manifest = self.manifest_for(&origin, &key).await?;
        let expected = manifest.digest_for(url).ok_or_else(|| {
            HalError::Manifest(format!("{url} is not in the manifest for {origin}"))
        })?;
        let actual = WasmSandbox::digest(&bytes);
        if !expected.eq_ignore_ascii_case(&actual) {
            return Err(HalError::DigestMismatch {
                expected: expected.to_string(),
                actual,
            });
        }
        self.remember_wasm(url, &bytes);
        Ok(bytes)
    }

    fn remember_wasm(&self, url: &str, bytes: &[u8]) {
        let digest = WasmSandbox::digest(bytes);
        self.remote_wasm
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .put(url.to_string(), digest, bytes.to_vec());
    }

    async fn manifest_for(
        &self,
        origin: &str,
        key: &str,
    ) -> Result<HtnManifest, HalError> {
        if let Some(manifest) = self
            .manifests
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .get(origin)
            .cloned()
        {
            return Ok(manifest);
        }
        // The guarded client: the manifest lives on the origin a document named, and a redirect from
        // there is refused rather than followed to an address the guard never saw.
        let manifest = manifest::fetch_and_verify(&self.guarded, origin, key).await?;
        self.manifests
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .insert(origin.to_string(), manifest.clone());
        Ok(manifest)
    }

    fn record(&self, fuel: u64, elapsed_ms: u64, cost_inr: f64) -> MeterReading {
        let cost = if cost_inr > 0.0 {
            cost_inr
        } else {
            Self::cost_for_fuel(fuel)
        };
        let reading = MeterReading {
            fuel,
            elapsed_ms,
            cost_inr: cost,
        };
        *self.last.lock().unwrap_or_else(|p| p.into_inner()) = reading;
        reading
    }

    fn next(&self) -> u64 {
        self.next_id.fetch_add(1, Ordering::SeqCst)
    }

    fn note(&self, what: String) {
        let mut calls = self.calls.lock().unwrap_or_else(|p| p.into_inner());
        // Bounded: this host serves every room in the process, and a log that only grows is a leak
        // with a friendly name. The newest entries are the ones a person debugging wants.
        if calls.len() >= Self::MAX_CALLS {
            calls.remove(0);
        }
        calls.push(what);
    }

    /// Persist a `workspace.html`. Inherent so it can be awaited from a `Send` future; the trait
    /// method below delegates to it.
    pub async fn save_workspace(&self, html: &str) -> Result<String, HalError> {
        let id = format!("ws-{}", self.next());
        match &self.workspace_dir {
            Some(dir) => {
                // A filesystem write on a Tokio worker blocks every task that worker could have run.
                // The bytes are small; the syscall is what is off the runtime.
                let dir = dir.clone();
                let path = dir.join(format!("{id}.html"));
                let shown = format!("file://{}", path.display());
                let html = html.to_string();
                tokio::task::spawn_blocking(move || -> Result<(), HalError> {
                    std::fs::create_dir_all(&dir)
                        .map_err(|e| HalError::Other(format!("{}: {e}", dir.display())))?;
                    std::fs::write(&path, html)
                        .map_err(|e| HalError::Other(format!("{}: {e}", path.display())))
                })
                .await
                .map_err(|e| HalError::Other(format!("the workspace write did not finish: {e}")))??;
                Ok(shown)
            }
            None => {
                let mut workspace = self.workspace.lock().unwrap_or_else(|p| p.into_inner());
                if workspace.len() >= Self::MAX_WORKSPACES {
                    if let Some(oldest) = workspace.keys().next().cloned() {
                        workspace.remove(&oldest);
                    }
                }
                workspace.insert(id.clone(), html.to_string());
                Ok(format!("memory://workspace/{id}"))
            }
        }
    }
}

fn resolve_sibling(base: &str, reference: &str) -> Result<String, HalError> {
    let base = url::Url::parse(base)
        .map_err(|e| HalError::Url(format!("`{base}` is not a URL: {e}")))?;
    let joined = base
        .join(reference)
        .map_err(|e| HalError::Url(format!("cannot resolve `{reference}` against `{base}`: {e}")))?;
    Ok(joined.to_string())
}

#[async_trait(?Send)]
impl PlatformHal for NativeHal {
    async fn fetch_url(&self, url: &str) -> Result<Vec<u8>, String> {
        self.note(format!("url:{url}"));
        if let Some(scripted) = self.scripted(url) {
            return serde_json::to_vec(&scripted).map_err(|e| e.to_string());
        }
        http::guarded_get_bytes(&self.guarded, url, self.ssrf_guard)
            .await
            .map_err(|e| e.to_string())
    }

    async fn run_wasm_sandbox(&self, wasm_url: &str, input: Value) -> Result<Value, String> {
        self.note(format!("wasm:{wasm_url}"));
        let bytes = match self.local_module(wasm_url) {
            Some(bytes) => bytes,
            None => self
                .fetch_wasm(wasm_url)
                .await
                .map_err(|e| e.to_string())?,
        };
        let digest = WasmSandbox::digest(&bytes);
        let outcome = self
            .sandbox
            .run_metered_off_thread(&bytes, &input, Some(&digest))
            .await
            .map_err(|e| e.to_string())?;
        self.record(outcome.fuel_consumed, outcome.elapsed_ms, 0.0);
        Ok(outcome.value)
    }

    async fn invoke_local_mcp(&self, tool: &str, _args: Value) -> Result<Value, String> {
        self.note(format!("mcp:{tool}"));
        if let Some(scripted) = self.scripted(&format!("tool:{tool}")) {
            return Ok(scripted);
        }
        Err(format!(
            "use an `mcp+stdio://server#{tool}` step; the host has no ambient MCP server"
        ))
    }

    async fn invoke_webmcp(&self, tool: &str, _args: Value) -> Result<Value, String> {
        self.note(format!("webmcp:{tool}"));
        Err("WebMCP runs in a browser tab; delegate the step in hybrid mode".to_string())
    }

    async fn save_workspace_html(&self, html: &str) -> Result<String, String> {
        self.save_workspace(html).await.map_err(|e| e.to_string())
    }

    async fn load_workspace_html(&self, id: &str) -> Result<String, String> {
        self.note(format!("load:{id}"));
        if let Some(path) = id.strip_prefix("file://") {
            let path = path.to_string();
            let shown = path.clone();
            return tokio::task::spawn_blocking(move || std::fs::read_to_string(&path))
                .await
                .map_err(|e| format!("{shown}: the read did not finish: {e}"))?
                .map_err(|e| format!("{shown}: {e}"));
        }
        let key = id.strip_prefix("memory://workspace/").unwrap_or(id);
        self.workspace
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .get(key)
            .cloned()
            .ok_or_else(|| format!("no stored workspace `{id}`"))
    }

    async fn inject_pinned_secret(&self, key: &str) -> Result<String, String> {
        self.note(format!("secret:{key}"));
        self.secrets
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .get(key)
            .cloned()
            .ok_or_else(|| format!("no pinned secret `{key}`"))
    }

    fn now_epoch_ms(&self) -> u64 {
        self.clock.load(Ordering::SeqCst)
    }
}

/// A workflow's declared `implements:` may point at a goal next to it.
pub fn sibling_url(base: &str, reference: &str) -> Result<String, HalError> {
    resolve_sibling(base, reference)
}

/// Parse a workflow's text without guessing its kind beyond what the frontmatter says.
pub fn parse_workflow_text(text: &str) -> Result<Workflow, HalError> {
    parse_for_path(text, "document")
        .map_err(|e| HalError::Workflow(e.to_string()))
}

/// The one credential a `model` step may carry.
///
/// It is a free function so the rule can be tested without a server: the token goes to the
/// configured endpoint and nowhere else. `None` for any other URL is not a failure — the step runs
/// unauthenticated, which is what a public endpoint wants.
/// `tool://<registration>/<tool>` -> (registration, tool). The only URL shape a tool step may name.
///
/// A raw `https://` step is refused here rather than dialled: a `.procedure.md` from a stranger must not be able to
/// make the kernel contact a host the person never registered (S04 §3.6, exit test 7).
pub fn tool_handle(url: &str) -> Result<(String, String), HalError> {
    let url = htn_core::urn::legacy(url);
    let url = url.as_ref();
    let parsed = url::Url::parse(url)
        .map_err(|e| HalError::Url(format!("`{url}` is not a tool handle: {e}")))?;
    if parsed.scheme() != "tool" {
        return Err(HalError::Protocol(format!(
            "TOOL_UNREGISTERED: `{url}` is a raw URL, not a registered tool; use `tool:<registration>/<tool>`"
        )));
    }
    let registration = parsed
        .host_str()
        .ok_or_else(|| HalError::Url(format!("`{url}` names no registration")))?;
    let tool = parsed.path().trim_start_matches('/');
    if tool.is_empty() {
        return Err(HalError::Url(format!(
            "`{url}` names no tool; use `tool:<registration>/<tool>`"
        )));
    }
    Ok((registration.to_string(), tool.to_string()))
}

fn now_ms() -> u64 {
    use std::time::{SystemTime, UNIX_EPOCH};

    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

// ---------------------------------------------------------------------------------------------
// Where a user-supplied endpoint may point (S04 §3.2).
//
// The same corpus as the Python guard: `backend/tests/fixtures/ssrf_vectors.json`, read by both suites. The rules
// are the same, in the same order, so a vector added to the file is a failing test in both languages.

/// Refuse anything that is not `https://`, carries credentials, or names a numeric host that is not an IP literal.
pub fn validate_url_shape(url: &str) -> Result<url::Url, HalError> {
    let parsed = url::Url::parse(url).map_err(|e| HalError::Url(format!("{url}: {e}")))?;
    if parsed.scheme() != "https" {
        return Err(HalError::Url(format!("{} is not https", parsed.scheme())));
    }
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return Err(HalError::Url(
            "credentials in the endpoint URL are not allowed".into(),
        ));
    }
    let host = parsed
        .host_str()
        .ok_or_else(|| HalError::Url("endpoint has no host".into()))?;
    if numeric_host(host) && host.parse::<IpAddr>().is_err() {
        // `inet_aton` reads `2130706433`, `0x7f000001` and `0177.0.0.1` as loopback; `IpAddr` does not.
        return Err(HalError::Url(format!(
            "{host} is a numeric form that is not a valid IP address"
        )));
    }
    Ok(parsed)
}

/// Shape plus resolution: every address the name resolves to must be public, and a name that does not resolve is
/// refused. Honest limit: the resolver is asked twice (here and by reqwest), so a hostile DNS server could answer
/// differently the second time; closing that needs connection pinning or an egress proxy.
pub async fn check_endpoint(url: &str) -> Result<url::Url, HalError> {
    let parsed = validate_url_shape(url)?;
    let host = parsed.host_str().unwrap_or_default().to_string();
    let port = parsed.port_or_known_default().unwrap_or(443);
    let addresses: Vec<IpAddr> = if let Ok(ip) = host.parse::<IpAddr>() {
        vec![ip]
    } else {
        tokio::net::lookup_host((host.as_str(), port))
            .await
            .map_err(|e| HalError::Url(format!("{host} does not resolve ({e})")))?
            .map(|socket| socket.ip())
            .collect()
    };
    if addresses.is_empty() {
        return Err(HalError::Url(format!("{host} does not resolve")));
    }
    for ip in addresses {
        if !is_public(ip) {
            return Err(HalError::Url(format!(
                "{host} resolves to a non-public address"
            )));
        }
    }
    Ok(parsed)
}

fn numeric_host(host: &str) -> bool {
    let raw = host
        .trim_matches(|c| c == '[' || c == ']')
        .to_ascii_lowercase();
    if let Some(hex) = raw.strip_prefix("0x") {
        return !hex.is_empty() && hex.chars().all(|c| c.is_ascii_hexdigit());
    }
    !raw.is_empty() && raw.chars().all(|c| c.is_ascii_digit() || c == '.')
}

/// Rust std has no stable `IpAddr::is_global`, so the ranges are written out. The corpus test is the safety net.
fn is_public(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => {
            let o = v4.octets();
            !(v4.is_private()
                || v4.is_loopback()
                || v4.is_link_local()
                || v4.is_broadcast()
                || v4.is_unspecified()
                || v4.is_multicast()
                || o[0] == 0
                || (o[0] == 100 && (64..=127).contains(&o[1]))
                || (o[0] == 192 && o[1] == 0 && o[2] == 0)
                || (o[0] == 198 && (18..=19).contains(&o[1]))
                || (o[0] == 198 && o[1] == 51 && o[2] == 100)
                || (o[0] == 203 && o[1] == 0 && o[2] == 113)
                || o[0] >= 240)
        }
        IpAddr::V6(v6) => {
            if let Some(mapped) = v6.to_ipv4_mapped() {
                return is_public(IpAddr::V4(mapped));
            }
            let seg = v6.segments();
            !(v6.is_loopback()
                || v6.is_unspecified()
                || v6.is_multicast()
                || (seg[0] & 0xfe00) == 0xfc00
                || (seg[0] & 0xffc0) == 0xfe80
                || (seg[0] == 0x2001 && seg[1] == 0x0db8)
                || (seg[0] == 0x0064 && seg[1] == 0xff9b && seg[2] == 0 && seg[3] == 0 && seg[4] == 0 && seg[5] == 0))
        }
    }
}

fn model_auth_header(
    endpoint: Option<&str>,
    token: Option<&str>,
    url: &str,
    header: &str,
) -> Option<(String, String)> {
    let token = token.filter(|value| !value.trim().is_empty())?;
    let endpoint = endpoint?;
    if endpoint != url {
        return None;
    }
    if header.eq_ignore_ascii_case("authorization") {
        return Some((header.to_string(), format!("Bearer {token}")));
    }
    // A named gateway header carries the token as it is: there is no scheme to invent, and a
    // `Bearer ` prefix would be part of the secret rather than part of the protocol.
    Some((header.to_string(), token.to_string()))
}

#[cfg(test)]
mod tests {
    use super::model_auth_header;

    #[test]
    fn a_gateway_header_carries_the_token_verbatim() {
        // kell's gateway authenticates SERVICES with its own header and no scheme. The token must
        // arrive exactly as minted, or the verifier sees a secret nobody issued.
        let endpoint = "https://mcp.example/v1/chat/completions";
        assert_eq!(
            model_auth_header(Some(endpoint), Some("service-token"), endpoint, "x-stealth-service-token"),
            Some(("x-stealth-service-token".to_string(), "service-token".to_string()))
        );
        // And it still only goes to the configured endpoint.
        assert_eq!(
            model_auth_header(Some(endpoint), Some("service-token"), "https://elsewhere.example/v1", "x-stealth-service-token"),
            None
        );
    }

    #[test]
    fn the_model_token_goes_to_the_configured_endpoint_and_nowhere_else() {
        let endpoint = "https://api.example/v1/chat/completions";
        assert_eq!(
            model_auth_header(Some(endpoint), Some("secret"), endpoint, "Authorization"),
            Some((
                "Authorization".to_string(),
                "Bearer secret".to_string()
            ))
        );
        // A document may name any URL; the key must not follow it there.
        assert_eq!(
            model_auth_header(Some(endpoint), Some("secret"), "https://attacker.example/v1/chat", "Authorization"),
            None
        );
        // A prefix is not the endpoint, and neither is a different path on the same host.
        assert_eq!(
            model_auth_header(Some(endpoint), Some("secret"), "https://api.example/v1/chat", "Authorization"),
            None
        );
    }

    #[test]
    fn no_token_or_no_endpoint_means_no_header() {
        assert_eq!(
            model_auth_header(None, Some("secret"), "https://api.example/v1/chat", "Authorization"),
            None
        );
        assert_eq!(
            model_auth_header(Some("https://api.example/v1/chat"), None, "https://api.example/v1/chat", "Authorization"),
            None
        );
        assert_eq!(
            model_auth_header(Some("https://api.example/v1/chat"), Some("   "), "https://api.example/v1/chat", "Authorization"),
            None
        );
    }

    struct StubBlobReader;
    #[async_trait::async_trait]
    impl super::BlobReader for StubBlobReader {
        async fn read_blob(&self, _room_id: &str, digest: &str) -> Result<Option<(Vec<u8>, String)>, String> {
            if digest == "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" {
                Ok(Some((vec![0x89, 0x50, 0x4E, 0x47], "image/png".to_string())))
            } else {
                Ok(None)
            }
        }
    }

    #[tokio::test]
    async fn attach_image_inputs_upgrades_user_message_to_multimodal() {
        let hal = super::NativeHal::new()
            .unwrap()
            .with_blob_reader(std::sync::Arc::new(StubBlobReader));
        let inputs = serde_json::json!({
            "screenshot": "bb:sha256/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "screenshot_name": "ui.png",
            "messages": [
                { "role": "user", "content": "Describe this UI screenshot" }
            ]
        });
        let out = hal.attach_image_inputs(&inputs, "run-1").await;
        let parts = out["messages"][0]["content"].as_array().expect("multimodal array");
        assert_eq!(parts.len(), 2);
        assert_eq!(parts[0]["type"], "text");
        assert_eq!(parts[0]["text"], "Describe this UI screenshot");
        assert_eq!(parts[1]["type"], "image_url");
        assert!(parts[1]["image_url"]["url"].as_str().unwrap().starts_with("data:image/png;base64,"));
    }
}

fn image_mime_from_filename(name: &str) -> Option<&'static str> {
    let lower = name.trim().to_ascii_lowercase();
    if lower.ends_with(".png") {
        Some("image/png")
    } else if lower.ends_with(".jpg") || lower.ends_with(".jpeg") {
        Some("image/jpeg")
    } else if lower.ends_with(".webp") {
        Some("image/webp")
    } else if lower.ends_with(".gif") {
        Some("image/gif")
    } else {
        None
    }
}

fn sweep_item_text(item: &Value) -> String {
    match item {
        Value::String(s) => s.clone(),
        Value::Null => String::new(),
        other => serde_json::to_string(other).unwrap_or_default(),
    }
}

fn replace_item_placeholder(val: &Value, item_str: &str) -> Value {
    match val {
        Value::String(s) => Value::String(s.replace("{{item}}", item_str)),
        Value::Array(arr) => Value::Array(
            arr.iter()
                .map(|v| replace_item_placeholder(v, item_str))
                .collect(),
        ),
        Value::Object(map) => {
            let mut out = serde_json::Map::new();
            for (k, v) in map {
                out.insert(k.clone(), replace_item_placeholder(v, item_str));
            }
            Value::Object(out)
        }
        other => other.clone(),
    }
}

/// Inject the current sweep item into one child invocation's inputs.
///
/// - Replaces any `{{item}}` placeholders in strings (including chat `messages`).
/// - For `Model` steps: if `{{item}}` was not present in the last user message, appends
///   `Sweep item (idx+1/total): <item>` so the model always sees the item it is processing.
/// - For `Mcp` / `Http` / `Python` steps: sets `"item"` (and `"query"` when the item is a string
///   and no `"query"` was explicitly set, or merges object fields directly into tool arguments).
fn inject_sweep_item(
    base: &Value,
    item: &Value,
    idx: usize,
    total: usize,
    executor: Executor,
) -> Value {
    let item_str = sweep_item_text(item);
    let mut replaced = replace_item_placeholder(base, &item_str);
    if executor == Executor::Model {
        let had_placeholder = serde_json::to_string(base)
            .map(|s| s.contains("{{item}}"))
            .unwrap_or(false);
        if !had_placeholder {
            if let Some(messages) = replaced.get_mut("messages").and_then(Value::as_array_mut) {
                if let Some(user_msg) = messages
                    .iter_mut()
                    .rev()
                    .find(|m| m.get("role").and_then(Value::as_str) == Some("user"))
                {
                    if let Some(text) = user_msg.get("content").and_then(Value::as_str) {
                        let next = format!(
                            "{text}\n\nSweep item ({} of {}):\n{item_str}",
                            idx + 1,
                            total
                        );
                        if let Some(obj) = user_msg.as_object_mut() {
                            obj.insert("content".to_string(), Value::String(next));
                        }
                    }
                }
            }
        }
        return replaced;
    }
    if let Some(obj) = replaced.as_object_mut() {
        obj.insert("item".to_string(), item.clone());
        match item {
            Value::Object(fields) => {
                for (k, v) in fields {
                    obj.insert(k.clone(), v.clone());
                }
            }
            Value::String(s) => {
                obj.entry("query".to_string())
                    .or_insert_with(|| Value::String(s.clone()));
            }
            _ => {}
        }
    }
    replaced
}

/// Wire-level OpenAI Chat Completions field allowlist.
///
/// `htn-core`'s `compose_chat_body` keeps declared `inputs` on the invocation object so the
/// blackboard record stays lossless, while also interpolating them into `messages`. Sending those
/// raw input fields on the HTTP wire duplicates every large PDF / step output 2x and triggers
/// gateway 413 `request_too_large` errors. Strip non-chat keys right before POSTing.
const CHAT_WIRE_KEYS: &[&str] = &[
    "model",
    "messages",
    "temperature",
    "top_p",
    "max_tokens",
    "max_completion_tokens",
    "stream",
    "stream_options",
    "stop",
    "n",
    "presence_penalty",
    "frequency_penalty",
    "logit_bias",
    "user",
    "seed",
    "tools",
    "tool_choice",
    "parallel_tool_calls",
    "response_format",
    "reasoning_effort",
    "mode",
    "locator",
    "metadata",
];

fn prune_chat_wire_body(body: Value) -> Value {
    let Some(obj) = body.as_object() else {
        return body;
    };
    if !obj.contains_key("messages") {
        return body;
    }
    let mut out = serde_json::Map::with_capacity(obj.len());
    for (k, v) in obj {
        if CHAT_WIRE_KEYS.contains(&k.as_str()) {
            out.insert(k.clone(), v.clone());
        }
    }
    Value::Object(out)
}

/// Default model-step wire budget (160 KiB ≈ 40k tokens). Override with `HTN_MODEL_CONTEXT_BUDGET_BYTES`.
const DEFAULT_MODEL_CONTEXT_BUDGET_BYTES: usize = 160 * 1024;
const COMPACT_MODEL_CONTEXT_BUDGET_BYTES: usize = 64 * 1024;
const MIN_RETRY_BUDGET_BYTES: usize = 16 * 1024;
const PROTECTED_MSG_BYTES: usize = 4 * 1024;

fn model_context_budget_bytes(context_mode: &str, max_input_kb: Option<usize>) -> usize {
    if let Some(kb) = max_input_kb {
        return kb.saturating_mul(1024).max(MIN_RETRY_BUDGET_BYTES);
    }
    if context_mode == "compact" {
        return COMPACT_MODEL_CONTEXT_BUDGET_BYTES;
    }
    std::env::var("HTN_MODEL_CONTEXT_BUDGET_BYTES")
        .ok()
        .and_then(|v| v.trim().parse::<usize>().ok())
        .filter(|&n| n >= MIN_RETRY_BUDGET_BYTES)
        .unwrap_or(DEFAULT_MODEL_CONTEXT_BUDGET_BYTES)
}

fn is_context_overflow_response(status: u16, body: &Value) -> bool {
    if status == 413 {
        return true;
    }
    if status != 400 && status != 422 {
        return false;
    }
    let hay = body.to_string().to_ascii_lowercase();
    hay.contains("context_length_exceeded")
        || hay.contains("maximum context length")
        || hay.contains("too many tokens")
        || hay.contains("prompt is too long")
        || hay.contains("exceeds the context window")
        || hay.contains("request_too_large")
}

fn retry_budget_bytes(current_bytes: usize, response_body: &Value) -> usize {
    let half = current_bytes / 2;
    let server_cap = response_body
        .pointer("/error/max_bytes")
        .and_then(Value::as_u64)
        .map(|n| (n as usize).saturating_mul(85) / 100);
    let target = match server_cap {
        Some(cap) if cap > 0 => half.min(cap),
        _ => half,
    };
    target.max(MIN_RETRY_BUDGET_BYTES)
}

fn floor_utf8(s: &str, max_bytes: usize) -> usize {
    let mut i = max_bytes.min(s.len());
    while i > 0 && !s.is_char_boundary(i) {
        i -= 1;
    }
    i
}

fn ceil_utf8(s: &str, min_bytes: usize) -> usize {
    let mut i = min_bytes.min(s.len());
    while i < s.len() && !s.is_char_boundary(i) {
        i += 1;
    }
    i
}

/// Deterministically mask an oversized text observation by keeping 65% head + explicit notice + 35% tail.
fn mask_text_observation(text: &str, target_bytes: usize) -> String {
    if text.len() <= target_bytes {
        return text.to_string();
    }
    let omitted_est = text.len().saturating_sub(target_bytes);
    let banner = format!(
        "\n\n[KELL CONTEXT MASKED: omitted ~{} bytes to fit model context budget. Full lossless artifact remains preserved on the room blackboard/workspace.]\n\n",
        omitted_est
    );
    if target_bytes <= banner.len() + 64 {
        let cut = floor_utf8(text, target_bytes.saturating_sub(32));
        return format!("{}…[masked]", &text[..cut]);
    }
    let keep = target_bytes - banner.len();
    let head_bytes = (keep * 65) / 100;
    let tail_bytes = keep - head_bytes;
    let head_end = floor_utf8(text, head_bytes);
    let tail_start = ceil_utf8(text, text.len().saturating_sub(tail_bytes));
    if head_end >= tail_start {
        return text.to_string();
    }
    let omitted = tail_start - head_end;
    let exact_banner = format!(
        "\n\n[KELL CONTEXT MASKED: omitted {} bytes to fit model context budget. Full lossless artifact remains preserved on the room blackboard/workspace.]\n\n",
        omitted
    );
    format!("{}{}{}", &text[..head_end], exact_banner, &text[tail_start..])
}

/// Slice 16: Model-only pre-flight deterministic observation masking.
///
/// Returns `true` if any message content was compacted. Preserves `system` messages, multimodal
/// `image_url` parts, and short messages (`<= 4 KB`) while proportionally trimming oversized
/// non-system text content to fit `budget_bytes`.
fn budget_chat_wire_body(body: &mut Value, budget_bytes: usize) -> bool {
    let current_bytes = serde_json::to_vec(body).map(|v| v.len()).unwrap_or(0);
    if current_bytes <= budget_bytes {
        return false;
    }
    let Some(messages) = body.get_mut("messages").and_then(Value::as_array_mut) else {
        return false;
    };

    // Measure trimmable non-system text sizes.
    let mut trimmable_total: usize = 0;
    for msg in messages.iter() {
        let role = msg.get("role").and_then(Value::as_str).unwrap_or("");
        if role == "system" {
            continue;
        }
        match msg.get("content") {
            Some(Value::String(s)) if s.len() > PROTECTED_MSG_BYTES => {
                trimmable_total += s.len();
            }
            Some(Value::Array(parts)) => {
                for p in parts {
                    if p.get("type").and_then(Value::as_str) == Some("text") {
                        if let Some(s) = p.get("text").and_then(Value::as_str) {
                            if s.len() > PROTECTED_MSG_BYTES {
                                trimmable_total += s.len();
                            }
                        }
                    }
                }
            }
            _ => {}
        }
    }
    if trimmable_total == 0 {
        return false;
    }

    let overhead = current_bytes.saturating_sub(trimmable_total);
    let allowed_for_trimmable = budget_bytes
        .saturating_sub(overhead)
        .max(MIN_RETRY_BUDGET_BYTES / 2);
    let mut changed = false;

    for msg in messages.iter_mut() {
        let role = msg.get("role").and_then(Value::as_str).unwrap_or("");
        if role == "system" {
            continue;
        }
        match msg.get_mut("content") {
            Some(Value::String(s)) if s.len() > PROTECTED_MSG_BYTES => {
                let share = ((s.len() as u128 * allowed_for_trimmable as u128)
                    / trimmable_total as u128) as usize;
                let target = share.max(PROTECTED_MSG_BYTES / 2);
                if s.len() > target {
                    *s = mask_text_observation(s, target);
                    changed = true;
                }
            }
            Some(Value::Array(parts)) => {
                for p in parts.iter_mut() {
                    if p.get("type").and_then(Value::as_str) == Some("text") {
                        if let Some(s) = p.get_mut("text").and_then(|v| v.as_str().map(str::to_string)) {
                            if s.len() > PROTECTED_MSG_BYTES {
                                let share = ((s.len() as u128 * allowed_for_trimmable as u128)
                                    / trimmable_total as u128) as usize;
                                let target = share.max(PROTECTED_MSG_BYTES / 2);
                                if s.len() > target {
                                    if let Some(obj) = p.as_object_mut() {
                                        obj.insert(
                                            "text".to_string(),
                                            Value::String(mask_text_observation(&s, target)),
                                        );
                                        changed = true;
                                    }
                                }
                            }
                        }
                    }
                }
            }
            _ => {}
        }
    }
    changed
}

#[cfg(test)]
mod wire_prune_tests {
    use super::{
        budget_chat_wire_body, is_context_overflow_response, mask_text_observation,
        prune_chat_wire_body, retry_budget_bytes,
    };
    use serde_json::json;

    #[test]
    fn strips_duplicated_inputs_from_chat_wire_body() {
        let big = "x".repeat(200_000);
        let body = json!({
            "model": "auto",
            "temperature": 0.2,
            "max_tokens": 16384,
            "locator": "https://example.com/spec.pdf",
            "__htn_context_mode": "compact",
            "__htn_max_input_kb": 64,
            "raw_pdf_text": big,
            "step_3_output": "duplicated prose",
            "messages": [{"role": "user", "content": "Summarise"}]
        });
        let pruned = prune_chat_wire_body(body);
        assert_eq!(pruned["model"], json!("auto"));
        assert_eq!(pruned["temperature"], json!(0.2));
        assert_eq!(pruned["max_tokens"], json!(16384));
        assert_eq!(pruned["locator"], json!("https://example.com/spec.pdf"));
        assert!(pruned.get("messages").is_some());
        assert!(pruned.get("raw_pdf_text").is_none());
        assert!(pruned.get("step_3_output").is_none());
        assert!(pruned.get("__htn_context_mode").is_none());
        assert!(pruned.get("__htn_max_input_kb").is_none());
    }

    #[test]
    fn preserves_non_chat_bodies_unchanged() {
        let body = json!({"prompt": "custom endpoint", "raw_pdf_text": "keep"});
        assert_eq!(prune_chat_wire_body(body.clone()), body);
    }

    #[test]
    fn observation_masking_preserves_head_tail_system_and_utf8() {
        let head = "HEADER_SCHEMA_START ".to_string();
        let middle = "केळ ".repeat(30_000); // multibyte Devanagari
        let tail = " FINAL_ERROR_SIGNAL: missing_field_xyz".to_string();
        let huge = format!("{head}{middle}{tail}");
        let mut body = json!({
            "model": "auto",
            "messages": [
                {"role": "system", "content": "SYSTEM_PROMPT_VERBATIM"},
                {"role": "user", "content": huge}
            ]
        });
        let changed = budget_chat_wire_body(&mut body, 24 * 1024);
        assert!(changed);
        assert_eq!(body["messages"][0]["content"], json!("SYSTEM_PROMPT_VERBATIM"));
        let content = body["messages"][1]["content"].as_str().unwrap();
        assert!(content.starts_with("HEADER_SCHEMA_START"));
        assert!(content.contains("[KELL CONTEXT MASKED:"));
        assert!(content.ends_with("FINAL_ERROR_SIGNAL: missing_field_xyz"));
        assert!(serde_json::to_vec(&body).unwrap().len() <= 26 * 1024);
    }

    #[test]
    fn detects_413_and_context_overflow_and_computes_retry_budget() {
        assert!(is_context_overflow_response(413, &json!({"error": {"code": "request_too_large"}})));
        assert!(is_context_overflow_response(400, &json!({"error": {"message": "maximum context length exceeded"}})));
        assert!(!is_context_overflow_response(400, &json!({"error": {"message": "invalid api key"}})));
        assert!(!is_context_overflow_response(500, &json!({"error": {"message": "internal error"}})));

        let rb = retry_budget_bytes(
            400_000,
            &json!({"error": {"code": "request_too_large", "max_bytes": 262_144}}),
        );
        assert_eq!(rb, 200_000);

        let rb_cap = retry_budget_bytes(
            1_000_000,
            &json!({"error": {"code": "request_too_large", "max_bytes": 200_000}}),
        );
        assert_eq!(rb_cap, 170_000);
        assert!(mask_text_observation("short", 1000) == "short");
    }

    #[test]
    fn budget_chat_wire_body_preserves_utf8_system_and_images_under_stress() {
        let head_marker = "HEAD_MARKER_keळ_∑∫αβ_🚀";
        let tail_marker = "TAIL_STOPPING_SIGNAL_ERROR_42_✅";
        let filler = "केळ_context_chunk_∑∫αβ_🚀_".repeat(4_000); // > 100 KB multibyte UTF-8
        let big_user_text = format!("{head_marker}\n{filler}\n{tail_marker}");
        let img_data = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB";

        let mut body = json!({
            "model": "glm-5.3-flash",
            "messages": [
                { "role": "system", "content": "CRITICAL_SYSTEM_PROMPT_NEVER_DROP" },
                {
                    "role": "user",
                    "content": [
                        { "type": "text", "text": big_user_text },
                        { "type": "image_url", "image_url": { "url": img_data } }
                    ]
                }
            ]
        });

        let masked = budget_chat_wire_body(&mut body, 24_000);
        assert!(masked, "oversized multibyte payload must be masked");

        let msgs = body["messages"].as_array().unwrap();
        assert_eq!(msgs[0]["content"], "CRITICAL_SYSTEM_PROMPT_NEVER_DROP");

        let parts = msgs[1]["content"].as_array().unwrap();
        let text_out = parts[0]["text"].as_str().unwrap();
        assert!(text_out.contains(head_marker), "65% head must preserve opening context");
        assert!(text_out.contains(tail_marker), "35% tail must preserve stopping signal");
        assert!(text_out.contains("KELL CONTEXT MASKED"), "explicit masking banner must be present");
        assert_eq!(parts[1]["type"], "image_url", "multimodal image part must never be stripped");
        assert_eq!(parts[1]["image_url"]["url"], img_data);
    }

    #[tokio::test]
    async fn gateway_only_model_dispatch_rejects_raw_url() {
        use super::NativeHal;
        use htn_core::parser::{StepCoord, TrustLevel};
        use htn_core::{Executor, StepInvocation};

        let hal = NativeHal::new()
            .unwrap()
            .with_model_endpoint("https://mcp.kell.org.in/v1/chat/completions", Some("tok".into()));
        let inv = StepInvocation {
            coord: StepCoord::parse("1").unwrap(),
            url: "https://rogue-inference.example/v1/chat/completions".into(),
            executor: Executor::Model,
            trust: TrustLevel::SessionSandbox,
            inputs: json!({"messages": [{"role": "user", "content": "hi"}]}),
            max_cost_inr: 1.0,
        };
        let err = hal.run_model(&inv, "run-test").await.unwrap_err();
        let msg = format!("{err:?}");
        assert!(msg.contains("MODEL_UNREGISTERED"), "expected MODEL_UNREGISTERED, got {msg}");
    }

    #[tokio::test]
    async fn dispatch_fallback_chain_fails_over_and_trips_circuit_breaker() {
        use super::NativeHal;
        use htn_core::parser::{StepCoord, TrustLevel};
        use htn_core::{CircuitBreakerRegistry, Executor, StepInvocation};
        use std::sync::Arc;

        // Primary is an unregistered/failing model endpoint; fallback is a scripted HTTP endpoint.
        let breakers = Arc::new(CircuitBreakerRegistry::new(1, 60_000));
        let hal = NativeHal::new()
            .unwrap()
            .with_model_endpoint("https://mcp.kell.org.in/v1/chat/completions", Some("tok".into()))
            .with_circuit_breakers(breakers);
        hal.script_url("https://fallback.example/ok", json!({"answer": 42}));

        let inv = StepInvocation {
            coord: StepCoord::parse("1").unwrap(),
            url: "https://rogue-primary.example/v1/chat/completions".into(),
            executor: Executor::Model,
            trust: TrustLevel::SessionSandbox,
            inputs: json!({
                "messages": [{"role": "user", "content": "hi"}],
                "__htn_fallback_urls": ["https://fallback.example/ok"]
            }),
            max_cost_inr: 1.0,
        };

        // First call: primary fails -> trips circuit breaker -> fails over to fallback.
        let out1 = hal.dispatch(&inv, "run-cb-1", 0).await.expect("fallback must succeed");
        match out1 {
            crate::adapters::AdapterOutcome::Completed { output, .. } => {
                assert_eq!(output["answer"], json!(42));
            }
            other => panic!("expected Completed, got {other:?}"),
        }
        assert!(
            hal.calls().iter().any(|c| c.contains("fallback:used:https://fallback.example/ok")),
            "expected fallback:used note, got {:?}",
            hal.calls()
        );

        // Second call: primary circuit is now OPEN -> skipped in <1ms directly to fallback.
        let out2 = hal.dispatch(&inv, "run-cb-2", 0).await.expect("second call must fast-failover");
        match out2 {
            crate::adapters::AdapterOutcome::Completed { output, .. } => {
                assert_eq!(output["answer"], json!(42));
            }
            other => panic!("expected Completed, got {other:?}"),
        }
        assert!(
            hal.calls().iter().any(|c| c.contains("circuit:skip_open:https://rogue-primary.example")),
            "expected circuit:skip_open note, got {:?}",
            hal.calls()
        );
    }
}
