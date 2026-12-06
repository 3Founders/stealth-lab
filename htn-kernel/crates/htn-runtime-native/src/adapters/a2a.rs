//! Agent2Agent `v1.0`: `a2a+https://agent.example`.
//!
//! The agent publishes a card at `/.well-known/agent.json`. Work is sent with `message/send` as a
//! `DataPart`; if the agent answers `completed` the step is done, and if it answers `submitted` or
//! `working` the step becomes async and is polled with `tasks/get`.
//!
//! ## Why the card is fetched first
//!
//! The card is the agent's own declaration of what it is. Fetching it is a cheap check that the
//! origin really is an A2A agent and not a URL that happens to answer JSON-RPC, and it gives the
//! run an auditable record of *which* agent version it called. It is not a trust decision on its
//! own — the trust decision is the step's `trust` level and the document's ceiling.

use serde_json::{json, Value};

use crate::HalError;

pub const PREFIX: &str = "a2a+";

pub fn strip(url: &str) -> &str {
    url.strip_prefix(PREFIX).unwrap_or(url)
}

pub fn card_url(base: &str) -> String {
    // The card lives at the origin, not at the RPC path: `https://agent.example/a2a` publishes
    // `https://agent.example/.well-known/agent.json`.
    let origin = super::origin_of(base).unwrap_or_else(|| base.trim_end_matches('/').to_string());
    format!("{origin}/.well-known/agent.json")
}

pub fn send_body(inputs: &Value, message_id: &str) -> Value {
    json!({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "message/send",
        "params": {
            "message": {
                "role": "user",
                "messageId": message_id,
                "parts": [ { "kind": "data", "data": inputs } ],
            }
        },
    })
}

pub fn get_task_body(task_id: &str) -> Value {
    json!({
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tasks/get",
        "params": { "id": task_id },
    })
}

fn result(body: &Value) -> Result<&Value, HalError> {
    if let Some(error) = body.get("error") {
        if !error.is_null() {
            return Err(HalError::Protocol(format!("A2A error: {error}")));
        }
    }
    body.get("result")
        .ok_or_else(|| HalError::Protocol(format!("an A2A response has no `result`: {body}")))
}

/// `completed` | `submitted` | `working` | `failed` | `canceled` | `input-required`.
pub fn state(body: &Value) -> Option<String> {
    let result = result(body).ok()?;
    result
        .get("status")
        .and_then(|status| status.get("state"))
        .or_else(|| result.get("state"))
        .and_then(Value::as_str)
        .map(|state| state.to_ascii_lowercase())
}

pub fn task_id(body: &Value) -> Option<String> {
    let result = result(body).ok()?;
    result
        .get("id")
        .or_else(|| result.get("taskId"))
        .and_then(Value::as_str)
        .map(|id| id.to_string())
}

/// The artifacts of a completed task, as one JSON object.
pub fn output(body: &Value) -> Value {
    let result = match result(body) {
        Ok(result) => result,
        Err(_) => return body.clone(),
    };
    if let Some(artifacts) = result.get("artifacts").and_then(Value::as_array) {
        let parts: Vec<Value> = artifacts
            .iter()
            .flat_map(|artifact| {
                artifact
                    .get("parts")
                    .and_then(Value::as_array)
                    .cloned()
                    .unwrap_or_default()
            })
            .filter_map(|part| {
                part.get("data")
                    .cloned()
                    .or_else(|| part.get("text").cloned())
            })
            .collect();
        if parts.len() == 1 {
            return parts.into_iter().next().unwrap_or(Value::Null);
        }
        if !parts.is_empty() {
            return Value::Array(parts);
        }
    }
    result
        .get("status")
        .and_then(|status| status.get("message"))
        .cloned()
        .unwrap_or_else(|| result.clone())
}
