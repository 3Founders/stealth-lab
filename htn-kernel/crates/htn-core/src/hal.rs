//! The host boundary: everything the kernel is not allowed to do itself.
//!
//! [`crate::engine::Engine::step`] is synchronous and side-effect free. When it decides that a
//! step should run, it returns an instruction; the host executes it through this trait. That
//! split is what lets one library serve a browser tab (`wasm32`), a desktop shell and a cloud
//! worker without a `tokio` runtime or a filesystem in the kernel.
//!
//! The trait is `?Send` on purpose: a browser host is single-threaded and its futures are not
//! `Send`, and requiring `Send` would have forced every wasm host to lie. A host that needs to
//! move work across threads wraps it at its own boundary.
//!
//! [`MockHal`] is the in-memory implementation the conformance suite uses: scripted responses,
//! a manual clock and a call log, so a test can assert on exactly what the host was asked to do.

use std::cell::{Cell, RefCell};
use std::collections::HashMap;

use async_trait::async_trait;
use serde_json::Value;

/// Every side effect the kernel needs, and nothing else.
#[async_trait(?Send)]
pub trait PlatformHal {
    /// GET a URL and return the body.
    async fn fetch_url(&self, url: &str) -> Result<Vec<u8>, String>;

    /// Run a `.wasm` module in the host's sandbox and return its JSON output.
    async fn run_wasm_sandbox(&self, wasm_url: &str, input: Value) -> Result<Value, String>;

    /// Call a tool on a local MCP server (stdio or Streamable HTTP).
    async fn invoke_local_mcp(&self, tool: &str, args: Value) -> Result<Value, String>;

    /// Call a tool a page exposed through WebMCP (`document.modelContext`).
    async fn invoke_webmcp(&self, tool: &str, args: Value) -> Result<Value, String>;

    /// Persist a `workspace.html`. Returns where it was stored.
    async fn save_workspace_html(&self, html: &str) -> Result<String, String>;

    /// Read a stored `workspace.html` back.
    async fn load_workspace_html(&self, id: &str) -> Result<String, String>;

    /// Read a secret the host holds on the user's behalf. Never a model-supplied name.
    async fn inject_pinned_secret(&self, key: &str) -> Result<String, String>;

    /// The host's clock. The kernel never reads one itself.
    fn now_epoch_ms(&self) -> u64;
}

/// A scripted host for deterministic tests.
#[derive(Default)]
pub struct MockHal {
    /// Response by key: a URL for `fetch_url`, `wasm:<url>`, `mcp:<tool>`, `webmcp:<tool>`,
    /// `secret:<key>`.
    pub responses: RefCell<HashMap<String, Value>>,
    /// Every call the kernel made, in order.
    pub calls: RefCell<Vec<String>>,
    /// Every document handed to `save_workspace_html`.
    pub saved: RefCell<Vec<String>>,
    pub clock_ms: Cell<u64>,
}

impl MockHal {
    pub fn new() -> Self {
        Self {
            clock_ms: Cell::new(1_000),
            ..Default::default()
        }
    }

    pub fn script(&self, key: &str, value: Value) {
        self.responses.borrow_mut().insert(key.to_string(), value);
    }

    pub fn log(&self) -> Vec<String> {
        self.calls.borrow().clone()
    }

    pub fn advance(&self, by_ms: u64) {
        self.clock_ms.set(self.clock_ms.get() + by_ms);
    }

    fn lookup(&self, key: &str) -> Result<Value, String> {
        self.calls.borrow_mut().push(key.to_string());
        self.responses
            .borrow()
            .get(key)
            .cloned()
            .ok_or_else(|| format!("MockHal has no response for `{key}`"))
    }
}

#[async_trait(?Send)]
impl PlatformHal for MockHal {
    async fn fetch_url(&self, url: &str) -> Result<Vec<u8>, String> {
        let value = self.lookup(&format!("url:{url}"))?;
        Ok(serde_json::to_vec(&value).unwrap_or_default())
    }

    async fn run_wasm_sandbox(&self, wasm_url: &str, input: Value) -> Result<Value, String> {
        let _ = input;
        self.lookup(&format!("wasm:{wasm_url}"))
    }

    async fn invoke_local_mcp(&self, tool: &str, args: Value) -> Result<Value, String> {
        let _ = args;
        self.lookup(&format!("mcp:{tool}"))
    }

    async fn invoke_webmcp(&self, tool: &str, args: Value) -> Result<Value, String> {
        let _ = args;
        self.lookup(&format!("webmcp:{tool}"))
    }

    async fn save_workspace_html(&self, html: &str) -> Result<String, String> {
        self.calls.borrow_mut().push("save".to_string());
        self.saved.borrow_mut().push(html.to_string());
        Ok(format!("memory://workspace/{}", self.saved.borrow().len()))
    }

    async fn load_workspace_html(&self, id: &str) -> Result<String, String> {
        self.calls.borrow_mut().push(format!("load:{id}"));
        self.saved
            .borrow()
            .last()
            .cloned()
            .ok_or_else(|| "MockHal has saved nothing".to_string())
    }

    async fn inject_pinned_secret(&self, key: &str) -> Result<String, String> {
        match self.lookup(&format!("secret:{key}"))? {
            Value::String(s) => Ok(s),
            other => Ok(other.to_string()),
        }
    }

    fn now_epoch_ms(&self) -> u64 {
        self.clock_ms.get()
    }
}
