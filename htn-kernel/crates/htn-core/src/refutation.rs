//! A failed check, as a counterexample rather than a sentence.
//!
//! When `assert:` is false, the useful artefact is not "the assertion failed" — it is *which values
//! made it false*, so a creator can replay the case against a draft. That is a refutation: the
//! expression verbatim, exactly the fields it read, their values at evaluation, and whether the
//! check decided the output was wrong or could not decide at all.
//!
//! ## `unknown` is not `failed`
//!
//! A missing field, an unresolvable path or a type error means the assertion *could not be
//! evaluated*. Reporting that as a failure accuses the output of being wrong when the truth is that
//! kell could not tell, and a creator would chase a bug that does not exist. `ASSERT_UNKNOWN` keeps
//! the distinction: the run still cannot verify (an unverifiable run must not be paid), but the
//! evidence says "unknown", and the proof viewer says so.
//!
//! ## Honest scope
//!
//! `minimal` is a one-step check, not a minimiser: it is true when removing any single read makes
//! the assertion stop being false. A full shrinker (delta debugging over the read set) is out of
//! scope, and the flag says which one this is.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use serde_json::Value;

/// Whether the check decided the output was wrong, or could not decide.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RefutationOutcome {
    Failed,
    Unknown,
}

impl RefutationOutcome {
    pub fn as_str(self) -> &'static str {
        match self {
            RefutationOutcome::Failed => "failed",
            RefutationOutcome::Unknown => "unknown",
        }
    }
}

/// A counterexample: the assertion that did not hold, and the values that decided it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Refutation {
    /// The step that produced it.
    pub coord: String,
    /// `ASSERT_FAILED` | `ASSERT_UNKNOWN` (or the host's own code for a step that failed without one).
    pub code: String,
    pub outcome: RefutationOutcome,
    /// The expression exactly as the document wrote it.
    pub violated: String,
    /// Exactly the fields the expression read, sorted.
    pub read_set: Vec<String>,
    /// Their values at evaluation. Only these keys — a refutation is a counterexample, not a dump.
    pub values: BTreeMap<String, Value>,
    /// Every value in `values` was needed: removing any one of them changes the outcome.
    pub minimal: bool,
    pub detail: String,
    /// The `.wasm` module that produced the value, when one did.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub module_digest: Option<String>,
}

impl Refutation {
    /// A failure with no read set: the host knows the step failed, not which values decided it.
    pub fn plain(
        coord: impl Into<String>,
        code: impl Into<String>,
        detail: impl Into<String>,
    ) -> Self {
        Self {
            coord: coord.into(),
            code: code.into(),
            outcome: RefutationOutcome::Failed,
            violated: String::new(),
            read_set: Vec::new(),
            values: BTreeMap::new(),
            minimal: false,
            detail: detail.into(),
            module_digest: None,
        }
    }
}
