//! Real wire protocols, one module per scheme.
//!
//! A step's URL decides how it is executed. There is no wrapper server in front of any of this:
//! the kernel hands the host a URL and a projected input object, and the host speaks the protocol
//! the URL names.
//!
//! | URL | what the host does |
//! |---|---|
//! | `https://…/x.wasm` | fetch, pin by digest, run in the sandbox |
//! | `https://…/x.procedure.md`, `x.goal.md`, `x.proce`, `x.goal`, `procedure.md`, `goal.md` | fetch, parse, run as a child run with a `ParentLink` |
//! | `https://…` | POST the projected inputs as JSON |
//! | `langserve+https://…/invoke` | POST `{"input": …}`, unwrap `{"output": …}` |
//! | `mcp+https://…/mcp#tool` | stateless Streamable HTTP JSON-RPC `tools/call` |
//! | `mcp+stdio://server#tool` | JSON-RPC `tools/call` on a child process's stdin/stdout |
//! | `a2a+https://…` | `message/send`, then `tasks/get` while it works |
//! | `webmcp://origin/tool` | delegated to a browser tab (hybrid) |
//! | `htn://human` | suspended, with an HMAC-signed callback |
//!
//! ## What is deliberately not here
//!
//! There is no registry of vendor SDKs and no per-vendor translation layer. Each scheme is a thin
//! function over HTTP, JSON-RPC or a child process, because that is what the protocols are. The
//! value is in the uniform *outcome* — completed, async-pending or suspended — so the kernel does
//! not care which one a step used.

pub mod a2a;
pub mod db;
pub mod http;
pub mod human;
pub mod langserve;
pub mod mcp_http;
pub mod mcp_stdio;
pub mod webmcp;

use serde_json::Value;

use crate::MeterReading;

/// What executing one step produced.
#[derive(Clone, Debug, PartialEq)]
pub enum AdapterOutcome {
    /// The step finished now.
    Completed { output: Value, meter: MeterReading },
    /// The far side accepted the work and will report later. The kernel marks the step `Running`
    /// and polls.
    AsyncPending {
        task_handle: Option<String>,
        poll_url: Option<String>,
        meter_so_far: MeterReading,
    },
    /// Something outside this host has to act — a person, or a browser tab in hybrid mode.
    Suspended {
        callback_id: String,
        expires_at_ms: Option<u64>,
    },
    /// The far side accepted a long job and will call the kernel back (S10 §3.2).
    ///
    /// Unlike [`AdapterOutcome::AsyncPending`], nobody polls: the product's bridge posts to
    /// `POST /api/rooms/{id}/tool-callback` when the render finishes. The room parks with a durable
    /// callback row so a restart never loses the job, and the step's escrow reservation stays held.
    ToolJobPending {
        job_id: String,
        /// How long the room may sleep before its own safety-net wake.
        poll_after_sec: u64,
        /// The deadline: past it the step fails and the run refunds.
        expires_at_ms: u64,
    },
}

impl AdapterOutcome {
    pub fn completed(output: Value, meter: MeterReading) -> Self {
        AdapterOutcome::Completed { output, meter }
    }
}

/// True when a URL names another workflow rather than a service.
///
/// All six spellings count, and the rule lives in the kernel's
/// [`htn_core::parser::classify_path`] so this router and the engine cannot disagree about which
/// URLs are child runs.
pub fn is_sub_workflow(url: &str) -> bool {
    htn_core::parser::classify_path(url).is_some()
}

/// The origin of an absolute URL — scheme, host **and port** — or `None` when it is not one.
///
/// The port matters: a manifest pinned for `http://127.0.0.1:8080` must not authorise a module
/// fetched from `http://127.0.0.1:9090`.
pub fn origin_of(url: &str) -> Option<String> {
    let parsed = url::Url::parse(url).ok()?;
    let host = parsed.host_str()?;
    match parsed.port() {
        Some(port) => Some(format!("{}://{}:{}", parsed.scheme(), host, port)),
        None => Some(format!("{}://{}", parsed.scheme(), host)),
    }
}
