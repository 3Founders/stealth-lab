//! # `htn-core` — the Kell kernel
//!
//! One pure-Rust library that turns a *hypertext workflow* into a running, auditable job:
//!
//! * [`parser`] reads a `.procedure.md` (or a `.goal.md`, or the `.proce` / `.goal` shorthand) and
//!   compiles its hierarchical step coordinates (`1.`, `1.1.`, `2a.`, `2a.1.`) into a fork-join DAG.
//! * [`blackboard`] is the run state: a `BlackboardDoc` that serialises to `workspace.html`, a
//!   document a person can open, read and edit, and that parses back losslessly.
//! * [`projection`] is the bounded expression evaluator behind `inputs:`, `outputs:`, `when:`
//!   and `assert:`. It reports which fields it read, which is what makes taint tracking real.
//! * [`ifc`] is the information-flow policy: a confidentiality lattice, static taint analysis,
//!   sanitizer declassification and the rule of two.
//! * [`escrow`] is the money: a locked run budget, recursive sub-budgets, per-step holds,
//!   settlement, royalty splits and refunds.
//! * [`engine`] is the pull-based state machine. [`engine::Engine::step`] inspects the
//!   blackboard and returns a [`engine::KernelAction`] — it never awaits, never touches the
//!   network, and never reads the clock. The host shell does those things through [`hal`].
//!
//! ## Why this shape
//!
//! The engine is synchronous and pull-based on purpose. A `step()` that held a future across
//! an `.await` would need a runtime, which would need `tokio`, which would not compile to
//! `wasm32-unknown-unknown`. Instead the kernel is a pure function of (procedure, blackboard)
//! and the host — a browser tab, a Tauri shell, a Wasmtime worker — owns every side effect.
//! That keeps the same binary honest in all three places and makes every conformance test
//! deterministic: the clock is a parameter, the network is a trait.
//!
//! ## Honest scope
//!
//! This is Milestone 1. It parses, validates, records and drives. It does not itself call a
//! model, sign a payment or enforce a trust boundary — those are the host's job through
//! [`hal::PlatformHal`]. The IFC checks are static analysis over what a workflow *declares*;
//! they cannot prove that a remote service behaved.

#![forbid(unsafe_code)]

pub mod blackboard;
pub mod engine;
pub mod escrow;
pub mod hal;
pub mod ifc;
pub mod merge;
pub mod normalize;
pub mod parser;
pub mod preflight;
pub mod pricing;
pub mod projection;
pub mod refutation;
pub mod telemetry;
pub mod urn;

pub use blackboard::{
    claim_check_uri, make_claim_check, upcast_blackboard, BlackboardDoc, FieldEntry, PendingCommit,
    RevisionSnapshot, StepRecord, StepStatus, WorkspaceBlobRef, WorkspaceCommitDiff,
    WorkspaceConflict, WorkspaceOp, CURRENT_SCHEMA_VERSION, FIELD_CLAIM_CHECK_THRESHOLD_BYTES,
};
pub use engine::{Engine, KernelAction, ParentLink, StepInvocation};
pub use escrow::{EscrowEvent, RoyaltySplit};
pub use hal::{MockHal, PlatformHal};
pub use ifc::validate_workflow;
pub use normalize::{
    accepts_media_type, canonicalize_procedure_md, compute_step_cache_key, escape_latex_texttt,
    media_type_from_filename, normalize_step_output, repair_json_str, sniff_media_type_bytes,
    step_idempotency_key, stitch_continuation, strip_think_tags, CachePolicy, CanonicalizeResult,
    CircuitBreakerRegistry, NormalizedOutput, StepActionCache,
};
pub use refutation::{Refutation, RefutationOutcome};
pub use parser::{
    classify_path, parse_document, parse_for_path, parse_goal, parse_procedure, CoordSegment,
    ExecutionMode, Executor, HtnType, HypertextKind, InputDecl, Integrity, OnError, Sanitizer,
    Sensitivity, Settlement, Step, StepCoord, TrustLevel, Workflow,
};

/// Everything the kernel can refuse to do, and why.
///
/// Every variant is a *deterministic* refusal: the same input produces the same error, with no
/// clock and no network in the decision. That property is what lets the conformance suite assert
/// on errors rather than on messages.
#[derive(Debug, Clone, PartialEq, thiserror::Error)]
pub enum KernelError {
    #[error("parse error: {0}")]
    Parse(String),

    #[error("invalid step coordinate: {0}")]
    InvalidCoord(String),

    #[error("duplicate step coordinate: {0}")]
    DuplicateCoord(String),

    #[error("step {coord}: a URL must be static, but {url} interpolates a value")]
    UrlInterpolation { coord: String, url: String },

    #[error("step budgets total {total}, above the document ceiling {ceiling}")]
    BudgetOverflow { total: f64, ceiling: f64 },

    #[error("expression is larger than {limit} nodes: {expr}")]
    ExpressionTooComplex { limit: usize, expr: String },

    #[error("expression syntax error at offset {at} in `{expr}`")]
    ExprSyntax { expr: String, at: usize },

    #[error("no such path: {0}")]
    UnknownPath(String),

    #[error("type mismatch: {0}")]
    TypeMismatch(String),

    #[error("division by zero in `{0}`")]
    DivisionByZero(String),

    #[error("workspace merge conflict on `{path}` between branches {branches:?}")]
    WorkspaceMergeConflict {
        path: String,
        branches: Vec<String>,
    },

    #[error("pricing: {0}")]
    Pricing(String),

    #[error("step {coord}: {detail}")]
    PrivacyViolation { coord: String, detail: String },

    #[error("step {coord}: integrity violation — {detail}")]
    IntegrityViolation { coord: String, detail: String },

    #[error("step {coord}: rule of two — {detail}")]
    RuleOfTwoViolation { coord: String, detail: String },

    #[error("step {coord} asks for trust {trust}, above the ceiling {ceiling}")]
    TrustCeiling {
        coord: String,
        trust: String,
        ceiling: String,
    },

    #[error("sanitizer {name} produced output outside allowed_output_schema: {detail}")]
    SanitizerSchema { name: String, detail: String },

    #[error("parallel write conflict: {a} and {b} both write `{key}`")]
    ParallelWriteConflict { key: String, a: String, b: String },

    #[error("recursion depth {depth} would exceed the cap {cap}")]
    RecursionDepth { depth: u32, cap: u32 },

    #[error("no such step: {0}")]
    UnknownStep(String),

    #[error("step {coord} depends on {dep}, which does not exist")]
    MissingDependency { coord: String, dep: String },

    #[error("step {coord}: illegal transition — {detail}")]
    IllegalTransition { coord: String, detail: String },

    #[error("stale edit: the document is at revision {expected}, the edit was made at {actual}")]
    StaleEdit { expected: u32, actual: u32 },

    #[error("frame {frame} cannot reserve {requested}; only {available} is available")]
    BudgetExhausted {
        frame: String,
        requested: f64,
        available: f64,
    },

    #[error("frame {frame} has no live reservation for step {coord}")]
    NoReservation { frame: String, coord: String },

    #[error("step {coord} settled at {actual}, above its reservation of {reserved}")]
    SettlementExceedsReservation {
        coord: String,
        actual: f64,
        reserved: f64,
    },

    #[error("workspace.html: {0}")]
    Html(String),

    #[error("invalid document: {0}")]
    InvalidDocument(String),
}

pub type KernelResult<T> = Result<T, KernelError>;
