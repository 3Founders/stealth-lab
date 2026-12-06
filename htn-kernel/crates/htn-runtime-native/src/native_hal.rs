//! The native host: a `PlatformHal` that runs `.wasm` in the sandbox and keeps the workspace.
//!
//! This is the implementation a Tauri shell or a server worker uses. It is deliberately thin: the
//! kernel decides *what* to run, this decides *how*, and the two only meet at [`PlatformHal`].
//!
//! ## Cost is measured here, never reported by the guest
//!
//! [`NativeHal::last_reading`] is the host's own measurement — fuel burned inside the sandbox and
//! the wall time the call took. [`NativeHal::cost_for_fuel`] turns that into rupees with one
//! documented rate. A step's `actual_cost_inr` comes from this reading, never from a number in the
//! JSON a worker returned: a worker that could name its own price could name zero.
//!
//! ## What is not here yet
//!
//! `fetch_url`, `invoke_local_mcp` and `invoke_webmcp` are scripted lookups. The real protocol
//! adapters — REST, Streamable HTTP MCP, A2A, WebMCP — are Milestone 3. Returning a scripted value
//! or a named error is honest about that; silently pretending to reach the network would not be.

use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::path::PathBuf;

use async_trait::async_trait;
use htn_core::PlatformHal;
use serde_json::Value;

use crate::wasm_sandbox::{SandboxLimits, WasmSandbox};
use crate::HalError;

/// One million fuel units costs ₹0.001. Fuel is deterministic, so this rate makes a step's price
/// reproducible; wall time is recorded alongside it but does not enter the price.
pub const INR_PER_MILLION_FUEL: f64 = 0.001;

/// What the host measured for the last sandbox call.
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct MeterReading {
    pub fuel: u64,
    pub elapsed_ms: u64,
    pub cost_inr: f64,
}

pub struct NativeHal {
    sandbox: WasmSandbox,
    /// url -> (bytes, sha256). A module is pinned by digest, not by where it came from.
    modules: RefCell<HashMap<String, (Vec<u8>, String)>>,
    responses: RefCell<HashMap<String, Value>>,
    tools: RefCell<HashMap<String, Value>>,
    workspace: RefCell<HashMap<String, String>>,
    workspace_dir: Option<PathBuf>,
    secrets: RefCell<HashMap<String, String>>,
    clock: Cell<u64>,
    calls: RefCell<Vec<String>>,
    last: Cell<MeterReading>,
    next_workspace: Cell<u64>,
}

impl NativeHal {
    pub fn new() -> Result<Self, HalError> {
        Self::with_limits(SandboxLimits::default())
    }

    pub fn with_limits(limits: SandboxLimits) -> Result<Self, HalError> {
        Ok(Self {
            sandbox: WasmSandbox::new(limits)?,
            modules: RefCell::new(HashMap::new()),
            responses: RefCell::new(HashMap::new()),
            tools: RefCell::new(HashMap::new()),
            workspace: RefCell::new(HashMap::new()),
            workspace_dir: None,
            secrets: RefCell::new(HashMap::new()),
            clock: Cell::new(1_000),
            calls: RefCell::new(Vec::new()),
            last: Cell::new(MeterReading::default()),
            next_workspace: Cell::new(1),
        })
    }

    /// Persist `workspace.html` under `dir` instead of in memory.
    pub fn with_workspace_dir(mut self, dir: impl Into<PathBuf>) -> Self {
        self.workspace_dir = Some(dir.into());
        self
    }

    pub fn sandbox(&self) -> &WasmSandbox {
        &self.sandbox
    }

    /// Pin a module by the digest of its bytes.
    pub fn register_wasm(&self, url: &str, bytes: impl Into<Vec<u8>>) {
        let bytes = bytes.into();
        let digest = WasmSandbox::digest(&bytes);
        self.modules
            .borrow_mut()
            .insert(url.to_string(), (bytes, digest));
    }

    /// Pin a module to a digest you already have — used to prove that a mismatch is refused.
    pub fn register_wasm_with_digest(&self, url: &str, bytes: impl Into<Vec<u8>>, digest: &str) {
        self.modules
            .borrow_mut()
            .insert(url.to_string(), (bytes.into(), digest.to_string()));
    }

    pub fn script_url(&self, url: &str, response: Value) {
        self.responses
            .borrow_mut()
            .insert(url.to_string(), response);
    }

    pub fn script_tool(&self, name: &str, response: Value) {
        self.tools.borrow_mut().insert(name.to_string(), response);
    }

    pub fn set_secret(&self, key: &str, value: &str) {
        self.secrets
            .borrow_mut()
            .insert(key.to_string(), value.to_string());
    }

    /// The host's measurement of the last sandbox call. This is what a step's cost comes from.
    pub fn last_reading(&self) -> MeterReading {
        self.last.get()
    }

    pub fn cost_for_fuel(fuel: u64) -> f64 {
        (fuel as f64 / 1_000_000.0) * INR_PER_MILLION_FUEL
    }

    pub fn calls(&self) -> Vec<String> {
        self.calls.borrow().clone()
    }

    pub fn advance(&self, by_ms: u64) {
        self.clock.set(self.clock.get() + by_ms);
    }

    fn note(&self, what: String) {
        self.calls.borrow_mut().push(what);
    }
}

#[async_trait(?Send)]
impl PlatformHal for NativeHal {
    async fn fetch_url(&self, url: &str) -> Result<Vec<u8>, String> {
        self.note(format!("url:{url}"));
        let value = self
            .responses
            .borrow()
            .get(url)
            .cloned()
            .ok_or_else(|| format!("no scripted response for `{url}` (HTTP is Milestone 3)"))?;
        serde_json::to_vec(&value).map_err(|e| e.to_string())
    }

    async fn run_wasm_sandbox(&self, wasm_url: &str, input: Value) -> Result<Value, String> {
        self.note(format!("wasm:{wasm_url}"));
        let (bytes, digest) = self
            .modules
            .borrow()
            .get(wasm_url)
            .cloned()
            .ok_or_else(|| format!("no module registered for `{wasm_url}`"))?;

        let outcome = self
            .sandbox
            .run_metered(&bytes, &input, Some(&digest))
            .map_err(|error| error.to_string())?;

        self.last.set(MeterReading {
            fuel: outcome.fuel_consumed,
            elapsed_ms: outcome.elapsed_ms,
            cost_inr: Self::cost_for_fuel(outcome.fuel_consumed),
        });
        Ok(outcome.value)
    }

    async fn invoke_local_mcp(&self, tool: &str, _args: Value) -> Result<Value, String> {
        self.note(format!("mcp:{tool}"));
        self.tools
            .borrow()
            .get(&format!("mcp:{tool}"))
            .cloned()
            .ok_or_else(|| format!("no scripted MCP tool `{tool}` (MCP is Milestone 3)"))
    }

    async fn invoke_webmcp(&self, tool: &str, _args: Value) -> Result<Value, String> {
        self.note(format!("webmcp:{tool}"));
        self.tools
            .borrow()
            .get(&format!("webmcp:{tool}"))
            .cloned()
            .ok_or_else(|| format!("no scripted WebMCP tool `{tool}` (WebMCP is Milestone 3)"))
    }

    async fn save_workspace_html(&self, html: &str) -> Result<String, String> {
        let id = format!("ws-{}", self.next_workspace.get());
        self.next_workspace.set(self.next_workspace.get() + 1);
        self.note(format!("save:{id}"));

        match &self.workspace_dir {
            Some(dir) => {
                std::fs::create_dir_all(dir).map_err(|e| format!("{}: {e}", dir.display()))?;
                let path = dir.join(format!("{id}.html"));
                std::fs::write(&path, html).map_err(|e| format!("{}: {e}", path.display()))?;
                Ok(format!("file://{}", path.display()))
            }
            None => {
                self.workspace
                    .borrow_mut()
                    .insert(id.clone(), html.to_string());
                Ok(format!("memory://workspace/{id}"))
            }
        }
    }

    async fn load_workspace_html(&self, id: &str) -> Result<String, String> {
        self.note(format!("load:{id}"));
        if let Some(path) = id.strip_prefix("file://") {
            return std::fs::read_to_string(path).map_err(|e| format!("{path}: {e}"));
        }
        let key = id.strip_prefix("memory://workspace/").unwrap_or(id);
        self.workspace
            .borrow()
            .get(key)
            .cloned()
            .ok_or_else(|| format!("no stored workspace `{id}`"))
    }

    async fn inject_pinned_secret(&self, key: &str) -> Result<String, String> {
        self.note(format!("secret:{key}"));
        self.secrets
            .borrow()
            .get(key)
            .cloned()
            .ok_or_else(|| format!("no pinned secret `{key}`"))
    }

    fn now_epoch_ms(&self) -> u64 {
        self.clock.get()
    }
}
