//! LangServe: `langserve+https://…/invoke`.
//!
//! LangServe's `/invoke` endpoint takes `{"input": …}` and answers `{"output": …}` (plus metadata
//! we do not need). Wrapping and unwrapping is the whole adapter; the transport is plain HTTP.
//!
//! This is also how an **LLM judge** is reached in a `## Verify` section: a verify step pointing at
//! a LangServe chain is a model deciding whether the run passed. That is exactly why the
//! settlement layer treats a goal with a LangServe verifier as *non-deterministic* and gives the
//! run a 72-hour dispute window — a model's verdict is contestable in a way a `.wasm` verifier's
//! arithmetic is not.

use serde_json::{json, Value};

pub const PREFIX: &str = "langserve+";

pub fn strip(url: &str) -> &str {
    url.strip_prefix(PREFIX).unwrap_or(url)
}

pub fn wrap(inputs: &Value) -> Value {
    json!({ "input": inputs })
}

pub fn unwrap(body: &Value) -> Value {
    body.get("output").cloned().unwrap_or_else(|| body.clone())
}
