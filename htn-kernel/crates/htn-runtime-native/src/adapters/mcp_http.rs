//! Stateless Streamable HTTP MCP: `mcp+https://host/mcp#tool_name`.
//!
//! The 2026 Streamable HTTP transport is a POST of one JSON-RPC message. There is no session to
//! establish and no SSE stream to keep open, which is what makes it usable from a serverless host:
//! one request in, one JSON response out.
//!
//! The `Mcp-*` headers are sent because a gateway can route on them without parsing the body, and
//! because they make a proxy's logs legible. `result.structuredContent` is preferred when the tool
//! returns it; otherwise the first text content block is parsed as JSON and, failing that, kept as
//! a string.

use serde_json::{json, Value};

use crate::HalError;

pub const PROTOCOL_VERSION: &str = "2026-07-28";

/// `mcp+https://host/mcp#tool` -> (`https://host/mcp`, `tool`).
pub fn parse(url: &str) -> Result<(String, String), HalError> {
    let url = htn_core::urn::legacy(url);
    let url = url.as_ref();
    let rest = url
        .strip_prefix("mcp+")
        .ok_or_else(|| HalError::Url(format!("`{url}` is not an mcp+ URL")))?;
    let (base, tool) = rest
        .rsplit_once('#')
        .ok_or_else(|| HalError::Url(format!("an mcp+ URL needs a #tool: `{url}`")))?;
    if base.is_empty() || tool.is_empty() {
        return Err(HalError::Url(format!(
            "an mcp+ URL needs a host and a #tool: `{url}`"
        )));
    }
    Ok((base.to_string(), tool.to_string()))
}

pub fn call_body(tool: &str, arguments: &Value) -> Value {
    call_body_with_trace(tool, arguments, None)
}

/// Build an MCP `tools/call` JSON-RPC body with optional W3C `traceparent` in `params._meta`
/// (Slice 27: works across Streamable HTTP, SSE, and stdio transports).
pub fn call_body_with_trace(tool: &str, arguments: &Value, traceparent: Option<&str>) -> Value {
    let mut params = serde_json::Map::new();
    params.insert("name".to_string(), json!(tool));
    params.insert("arguments".to_string(), arguments.clone());
    if let Some(tp) = traceparent.filter(|s| !s.trim().is_empty()) {
        params.insert("_meta".to_string(), json!({ "traceparent": tp.trim() }));
    }
    json!({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": Value::Object(params),
    })
}

pub fn headers(tool: &str) -> Vec<(String, String)> {
    vec![
        ("MCP-Protocol-Version".to_string(), PROTOCOL_VERSION.to_string()),
        ("Mcp-Method".to_string(), "tools/call".to_string()),
        ("Mcp-Name".to_string(), tool.to_string()),
        ("Accept".to_string(), "application/json".to_string()),
    ]
}

/// The useful part of a `tools/call` response.
pub fn unwrap(body: &Value) -> Result<Value, HalError> {
    if let Some(error) = body.get("error") {
        if !error.is_null() {
            return Err(HalError::Protocol(format!("MCP error: {error}")));
        }
    }
    let result = body
        .get("result")
        .ok_or_else(|| HalError::Protocol(format!("an MCP response has no `result`: {body}")))?;

    // Slice 27: MCP servers often return HTTP 200 OK with `result.isError = true` inside the JSON-RPC
    // payload. Surface it as a real HalError so step status and OTel spans mark Error, not Ok.
    if result.get("isError").and_then(Value::as_bool) == Some(true) {
        let msg = result
            .get("content")
            .and_then(Value::as_array)
            .and_then(|arr| arr.first())
            .and_then(|block| block.get("text"))
            .and_then(Value::as_str)
            .map(str::to_string)
            .unwrap_or_else(|| result.to_string());
        return Err(HalError::Protocol(format!("MCP tool error (isError=true): {msg}")));
    }

    if let Some(structured) = result.get("structuredContent") {
        if !structured.is_null() {
            return Ok(structured.clone());
        }
    }
    if let Some(content) = result.get("content").and_then(Value::as_array) {
        if let Some(text) = content
            .first()
            .and_then(|block| block.get("text"))
            .and_then(Value::as_str)
        {
            return Ok(serde_json::from_str(text).unwrap_or_else(|_| Value::String(text.to_string())));
        }
    }
    Ok(result.clone())
}
