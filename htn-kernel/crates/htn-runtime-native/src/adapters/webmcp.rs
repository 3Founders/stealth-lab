//! Chrome WebMCP: `webmcp://origin/tool_name`.
//!
//! WebMCP is a tool a *page* exposes to an agent running in that page. It cannot be reached from a
//! server: `navigator.modelContext` exists only inside a browser tab that opted in. So this
//! adapter has two lives:
//!
//! * in the browser runtime (`htn-wasm-worker`) it calls `navigator.modelContext` directly;
//! * everywhere else it enqueues a **hybrid device task** and suspends the step until a connected
//!   tab claims it and posts the result back.
//!
//! That is the honest shape of the capability. A cloud server that pretended to run it would be
//! lying, and a workflow that silently skipped it would produce a wrong answer with no record.

use serde_json::Value;

use crate::HalError;

pub const PREFIX: &str = "webmcp://";

/// `webmcp://shop.example/apply_coupon` -> (`shop.example`, `apply_coupon`).
pub fn parse(url: &str) -> Result<(String, String), HalError> {
    let url = htn_core::urn::legacy(url);
    let url = url.as_ref();
    let rest = url
        .strip_prefix(PREFIX)
        .ok_or_else(|| HalError::Url(format!("`{url}` is not a webmcp:// URL")))?;
    let (origin, tool) = rest
        .split_once('/')
        .ok_or_else(|| HalError::Url(format!("a webmcp URL needs an origin and a tool: `{url}`")))?;
    if origin.is_empty() || tool.is_empty() {
        return Err(HalError::Url(format!(
            "a webmcp URL needs an origin and a tool: `{url}`"
        )));
    }
    Ok((origin.to_string(), tool.to_string()))
}

/// The body a browser tab receives when it claims the task.
pub fn task_payload(origin: &str, tool: &str, inputs: &Value) -> Value {
    serde_json::json!({
        "kind": "webmcp",
        "origin": origin,
        "tool": tool,
        "arguments": inputs,
    })
}
