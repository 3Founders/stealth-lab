//! # `htn-runtime-native` — the native Kell host
//!
//! Three things live here, and only three:
//!
//! * [`wasm_sandbox`] runs a capability-zero `.wasm` module — zero imports, a memory cap, fuel and
//!   a wall-clock deadline — and returns its JSON plus what it cost.
//! * [`adapters`] speaks the wire protocols a step's URL can name: REST, LangServe, Streamable
//!   HTTP MCP, local stdio MCP, A2A, WebMCP, `htn://human`, and recursive `.procedure.md`.
//! * [`native_hal`] implements [`htn_core::PlatformHal`] and routes a step to the right one.
//!
//! The kernel is not modified by any of this. `htn-core` still compiles to `wasm32-unknown-unknown`
//! with no runtime; this crate is what a host that *does* have a runtime looks like.

#![forbid(unsafe_code)]

pub mod adapters;
pub mod manifest;
pub mod native_hal;
pub mod wasm_sandbox;

pub use adapters::AdapterOutcome;
pub use manifest::{sign_jws, verify_jws, AssetKind, HtnManifest};
pub use native_hal::{BlobReader, HybridTask, MeterReading, NativeHal, INR_PER_MILLION_FUEL};
pub use wasm_sandbox::{
    SandboxLimits, SandboxOutcome, WasmSandbox, DEFAULT_MAX_FUEL, DEFAULT_MAX_MEMORY_BYTES,
    DEFAULT_TIMEOUT_MS,
};

/// The three verifiers this crate ships, by the name a workflow uses.
pub const BUNDLED_VERIFIERS: [&str; 3] = ["pii-tokenizer", "tds-gst-math-lint", "field-equality"];

/// The compiled bytes of a verifier that ships with this crate.
///
/// `build.rs` compiles every verifier for `wasm32-unknown-unknown` into `OUT_DIR`, which only this
/// crate can read. The CLI, the seed-pack example and the server tests all need real bytes, so they
/// are embedded here once: a host that registers `bundled_verifier("tds-gst-math-lint")` runs the
/// exact module the sandbox tests ran, not a copy that could drift.
pub fn bundled_verifier(name: &str) -> Option<&'static [u8]> {
    match name {
        "pii-tokenizer" | "pii_tokenizer" => {
            Some(include_bytes!(concat!(env!("OUT_DIR"), "/pii-tokenizer.wasm")))
        }
        "tds-gst-math-lint" | "tds_gst_math_lint" => {
            Some(include_bytes!(concat!(env!("OUT_DIR"), "/tds-gst-math-lint.wasm")))
        }
        "field-equality" | "field_equality" => {
            Some(include_bytes!(concat!(env!("OUT_DIR"), "/field-equality.wasm")))
        }
        _ => None,
    }
}

/// Every way a host call can refuse.
///
/// The variants are separated because a caller treats them differently: a digest mismatch is a
/// supply-chain alarm, a capability violation is a policy refusal, an exhausted guest is a budget
/// outcome, and a protocol error is the far side's fault. Collapsing them into one string would
/// lose that.
#[derive(Debug, Clone, PartialEq, thiserror::Error)]
pub enum HalError {
    #[error("digest mismatch: pinned {expected}, got {actual}")]
    DigestMismatch { expected: String, actual: String },

    #[error("the module imports {imports:?}; a capability-zero module must import nothing")]
    SandboxCapabilityViolation { imports: Vec<String> },

    #[error("the guest returned a pointer outside its memory: {detail}")]
    SandboxOutOfBounds { detail: String },

    #[error("the guest was stopped: {detail}")]
    SandboxExhausted { detail: String },

    #[error("the guest trapped: {0}")]
    GuestTrap(String),

    #[error("the guest violated the ABI: {detail}")]
    GuestAbi { detail: String },

    #[error("the guest returned invalid JSON: {0}")]
    GuestJson(String),

    #[error("sandbox setup failed: {0}")]
    Setup(String),

    #[error("transport: {0}")]
    Transport(String),

    #[error("protocol: {0}")]
    Protocol(String),

    #[error("manifest: {0}")]
    Manifest(String),

    #[error("bad URL: {0}")]
    Url(String),

    #[error("timed out: {0}")]
    Timeout(String),

    #[error("workflow: {0}")]
    Workflow(String),

    #[error("recursion depth {0} is over the cap")]
    RecursionDepth(u32),

    #[error("{0}")]
    Other(String),
}
