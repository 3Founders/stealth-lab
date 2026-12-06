//! # `htn-runtime-native` — the native Open Polsia host
//!
//! Two things live here, and only two:
//!
//! * [`wasm_sandbox`] runs a capability-zero `.wasm` module — zero imports, a memory cap, fuel and
//!   a wall-clock deadline — and returns its JSON plus what it cost.
//! * [`native_hal`] implements [`htn_core::PlatformHal`] for a desktop or server process: the
//!   sandbox for `.wasm`, a workspace store, and scripted stand-ins for the network.
//!
//! The kernel is not modified by any of this. `htn-core` still compiles to `wasm32-unknown-unknown`
//! with no runtime; this crate is what a host that *does* have a runtime looks like.

#![forbid(unsafe_code)]

pub mod native_hal;
pub mod wasm_sandbox;

pub use native_hal::{MeterReading, NativeHal, INR_PER_MILLION_FUEL};
pub use wasm_sandbox::{
    SandboxLimits, SandboxOutcome, WasmSandbox, DEFAULT_MAX_FUEL, DEFAULT_MAX_MEMORY_BYTES,
    DEFAULT_TIMEOUT_MS,
};

/// Every way a host call can refuse.
///
/// The variants are separated because a caller treats them differently: a digest mismatch is a
/// supply-chain alarm, a capability violation is a policy refusal, and an exhausted guest is a
/// budget outcome. Collapsing them into one string would lose that.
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

    #[error("{0}")]
    Other(String),
}
