//! Open Polsia in a browser tab or a phone WebView.
//!
//! The kernel is the same `htn-core` that runs on a server: this crate is the `PlatformHal` that
//! makes it work where there is no filesystem, no child process and no socket — only `fetch`, a
//! Worker and `navigator.modelContext`.
//!
//! ## What runs where
//!
//! * REST, LangServe, Streamable HTTP MCP and A2A are `fetch` calls. A browser can make them, so a
//!   browser can run a workflow that uses them.
//! * `.wasm` steps go to [`crate::worker_shim`] — a dedicated sub-Worker that instantiates the
//!   module with `{}` as its import object and terminates it after 500 ms. The page never runs an
//!   untrusted module on its own thread.
//! * `mcp+stdio://` cannot exist here: a page cannot spawn a process. The step fails with that
//!   sentence rather than pretending.
//! * `webmcp://` is the one protocol a *page* has and a server does not: it calls
//!   `navigator.modelContext` directly.
//!
//! ## Honest scope
//!
//! A browser cannot enforce the fuel or memory limits a native host can. The worker shim enforces
//! the deadline by terminating the Worker, and the module itself is capability-zero by
//! construction (empty import object), but "bounded work" is a promise only the native sandbox
//! keeps. That is why a run that must be auditable is verified on the server, and a run that must
//! be private can happen here.

#![cfg(target_arch = "wasm32")]

use std::cell::RefCell;
use std::collections::HashMap;

use async_trait::async_trait;
use htn_core::PlatformHal;
use js_sys::Reflect;
use serde_json::Value;
use wasm_bindgen::prelude::*;
use wasm_bindgen_futures::JsFuture;

thread_local! {
    static WORKSPACE: RefCell<HashMap<String, String>> = RefCell::new(HashMap::new());
    static NEXT_ID: RefCell<u64> = const { RefCell::new(1) };
}

#[wasm_bindgen]
extern "C" {
    /// `worker_shim.js` installs this: it fetches the module, runs it in a sub-Worker, and
    /// resolves to the JSON string the module returned.
    #[wasm_bindgen(js_name = __htnRunWasm, catch)]
    fn run_wasm_bridge(url: &str, input: &str) -> Result<js_sys::Promise, JsValue>;
}

pub struct BrowserHal;

impl BrowserHal {
    pub fn new() -> Self {
        Self
    }
}

impl Default for BrowserHal {
    fn default() -> Self {
        Self::new()
    }
}

async fn fetch_bytes(url: &str) -> Result<Vec<u8>, String> {
    let window = web_sys::window().ok_or_else(|| "no window".to_string())?;
    let response_value = JsFuture::from(window.fetch_with_str(url))
        .await
        .map_err(|error| format!("fetch {url}: {}", describe(&error)))?;
    let response: web_sys::Response = response_value
        .dyn_into()
        .map_err(|_| format!("{url} did not answer with a Response"))?;
    if !response.ok() {
        return Err(format!("fetch {url} answered {}", response.status()));
    }
    let buffer = JsFuture::from(
        response
            .array_buffer()
            .map_err(|error| format!("{url} body: {}", describe(&error)))?,
    )
    .await
    .map_err(|error| format!("{url} body: {}", describe(&error)))?;
    let array = js_sys::Uint8Array::new(&buffer);
    let mut bytes = vec![0u8; array.length() as usize];
    array.copy_to(&mut bytes);
    Ok(bytes)
}

fn describe(value: &JsValue) -> String {
    value
        .as_string()
        .or_else(|| js_sys::JSON::stringify(value).ok().and_then(|s| s.as_string()))
        .unwrap_or_else(|| format!("{value:?}"))
}

#[async_trait(?Send)]
impl PlatformHal for BrowserHal {
    async fn fetch_url(&self, url: &str) -> Result<Vec<u8>, String> {
        fetch_bytes(url).await
    }

    async fn run_wasm_sandbox(&self, wasm_url: &str, input: Value) -> Result<Value, String> {
        let payload = serde_json::to_string(&input).map_err(|e| e.to_string())?;
        let promise = run_wasm_bridge(wasm_url, &payload)
            .map_err(|error| format!("the worker bridge is not installed: {}", describe(&error)))?;
        let value = JsFuture::from(promise)
            .await
            .map_err(|error| format!("wasm {wasm_url}: {}", describe(&error)))?;
        let text = value
            .as_string()
            .ok_or_else(|| format!("wasm {wasm_url} returned a non-string"))?;
        serde_json::from_str(&text).map_err(|e| format!("wasm {wasm_url} returned bad JSON: {e}"))
    }

    async fn invoke_local_mcp(&self, _tool: &str, _args: Value) -> Result<Value, String> {
        Err("a page cannot spawn a local process; use mcp+https:// in the browser".to_string())
    }

    async fn invoke_webmcp(&self, tool: &str, args: Value) -> Result<Value, String> {
        let window = web_sys::window().ok_or_else(|| "no window".to_string())?;
        let navigator = window.navigator();
        let context = Reflect::get(&navigator, &JsValue::from_str("modelContext"))
            .map_err(|_| "this browser has no navigator.modelContext".to_string())?;
        if context.is_undefined() || context.is_null() {
            return Err("this browser has no navigator.modelContext".to_string());
        }
        let call = Reflect::get(&context, &JsValue::from_str("callTool"))
            .map_err(|_| "navigator.modelContext has no callTool".to_string())?;
        let function: js_sys::Function = call
            .dyn_into()
            .map_err(|_| "navigator.modelContext.callTool is not a function".to_string())?;
        let arguments = serde_wasm_bindgen::to_value(&args).map_err(|e| e.to_string())?;
        let request = js_sys::Object::new();
        Reflect::set(&request, &JsValue::from_str("name"), &JsValue::from_str(tool)).ok();
        Reflect::set(&request, &JsValue::from_str("arguments"), &arguments).ok();
        let result = function
            .call1(&context, &request)
            .map_err(|error| format!("WebMCP {tool}: {}", describe(&error)))?;
        let awaited = JsFuture::from(js_sys::Promise::resolve(&result))
            .await
            .map_err(|error| format!("WebMCP {tool}: {}", describe(&error)))?;
        serde_wasm_bindgen::from_value(awaited).map_err(|e| e.to_string())
    }

    async fn save_workspace_html(&self, html: &str) -> Result<String, String> {
        let id = NEXT_ID.with(|next| {
            let mut next = next.borrow_mut();
            let id = format!("ws-{next}");
            *next += 1;
            id
        });
        WORKSPACE.with(|store| store.borrow_mut().insert(id.clone(), html.to_string()));
        Ok(format!("memory://workspace/{id}"))
    }

    async fn load_workspace_html(&self, id: &str) -> Result<String, String> {
        let key = id.strip_prefix("memory://workspace/").unwrap_or(id);
        WORKSPACE
            .with(|store| store.borrow().get(key).cloned())
            .ok_or_else(|| format!("no stored workspace `{id}`"))
    }

    async fn inject_pinned_secret(&self, _key: &str) -> Result<String, String> {
        Err("a page holds no pinned secrets; the run must use a server".to_string())
    }

    fn now_epoch_ms(&self) -> u64 {
        js_sys::Date::now() as u64
    }
}
