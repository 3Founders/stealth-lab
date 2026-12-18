//! Information-flow control: what a workflow may read, where it may go, and what comes back.
//!
//! Three rules, all checked before a single step runs:
//!
//! 1. **The lattice.** A field is `Public`, `Internal` or `Private`, ordered. A step may not read
//!    above what its trust level permits, and no step may ask for more trust than the document's
//!    `trust_ceiling`.
//! 2. **Taint travels.** A step's output is as sensitive as the most sensitive thing it read. The
//!    read set comes from [`crate::projection`] — from the expressions that will actually
//!    evaluate — not from a hand-written annotation, so a step cannot launder a private value
//!    into a summary by naming the summary something innocuous.
//! 3. **The rule of two.** One step may not simultaneously read private data, run outside the
//!    sandbox, and write to the outside world. Any two of those are allowed; all three is how a
//!    private field ends up in someone else's logs.
//!
//! A declared sanitizer is the one way out: it is the step that is *allowed* to take `Private`
//! data across the boundary, and only if its output matches its declared
//! `allowed_output_schema`. That check happens at run time, on the actual output.
//!
//! ## Honest scope
//!
//! This is static analysis over declarations plus a schema check on the way out. It cannot prove
//! that a pinned domain honoured its contract, and it does not inspect the bytes a service
//! returns for a smuggled copy of the input. It raises the cost of an accident; it is not a
//! proof against a hostile endpoint, and the docs say so rather than implying otherwise.

use indexmap::IndexMap;
use serde_json::Value;

use crate::blackboard::BlackboardDoc;
use crate::parser::{Executor, Integrity, Sanitizer, Sensitivity, Step, TrustLevel, Workflow};
use crate::KernelError;

pub type Result<T> = std::result::Result<T, KernelError>;

/// Every trust ceiling, sanitizer and taint edge a run must satisfy before it starts.
pub fn validate_workflow(procedure: &Workflow, goal: Option<&Workflow>) -> Result<()> {
    let ceiling = match goal {
        Some(goal) => procedure.trust_ceiling.min(goal.trust_ceiling),
        None => procedure.trust_ceiling,
    };

    let mut steps: Vec<&Step> = procedure.steps.iter().collect();
    if let Some(goal) = goal {
        steps.extend(goal.steps.iter());
    }

    // 1. nobody may exceed the ceiling
    for step in &steps {
        if step.trust > ceiling {
            return Err(KernelError::TrustCeiling {
                coord: step.coord.raw_id.clone(),
                trust: step.trust.label().to_string(),
                ceiling: ceiling.label().to_string(),
            });
        }
    }

    // The combined budget must fit the goal's ceiling when the goal sets one.
    let cost = procedure.total_step_cost() + goal.map(|g| g.total_step_cost()).unwrap_or(0.0);
    let cap = match goal {
        Some(goal) if goal.max_cost_inr > 0.0 => goal.max_cost_inr,
        _ => procedure.max_cost_inr,
    };
    if cap > 0.0 && cost > cap + 1e-9 {
        return Err(KernelError::BudgetOverflow {
            total: cost,
            ceiling: cap,
        });
    }

    // 2. static taint, in topological order so forward `after:` edges cannot bypass taint checks
    let owned_steps: Vec<crate::parser::Step> = steps.iter().map(|s| (*s).clone()).collect();
    let order = crate::parser::topo_order(&owned_steps);
    let mut declared: IndexMap<String, Sensitivity> = IndexMap::new();
    let mut integrity_map: IndexMap<String, Integrity> = IndexMap::new();
    for (key, input) in &procedure.inputs {
        declared.insert(key.clone(), input.sensitivity);
        integrity_map.insert(key.clone(), Integrity::Trusted);
    }
    if let Some(goal) = goal {
        for (key, input) in &goal.inputs {
            let entry = declared.entry(key.clone()).or_insert(input.sensitivity);
            *entry = (*entry).max(input.sensitivity);
            integrity_map.entry(key.clone()).or_insert(Integrity::Trusted);
        }
    }

    for &idx in &order {
        let step = &steps[idx];
        let reads = step.read_keys()?;
        let read_sensitivity = reads
            .iter()
            .filter_map(|key| declared.get(key).copied())
            .max();
        let read_integrity = reads
            .iter()
            .filter_map(|key| integrity_map.get(key).copied())
            .max()
            .unwrap_or(Integrity::Trusted);
        // A goal may declare the sanitizer that declassifies a procedure step — that is what makes
        // the goal the contract rather than a comment. Both documents are consulted, the same way
        // the engine merges them at run time.
        let sanitizer = procedure
            .sanitizer_for(&step.url)
            .or_else(|| goal.and_then(|goal| goal.sanitizer_for(&step.url)));

        // FIDES / CaMeL Integrity Check: untrusted third-party tool data cannot directly drive
        // a mutating side-effect (`commit: true`) without a declared sanitizer or human gate.
        if read_integrity == Integrity::Untrusted
            && step.commit
            && sanitizer.is_none()
            && !step.is_human()
        {
            return Err(KernelError::IntegrityViolation {
                coord: step.coord.raw_id.clone(),
                detail: format!(
                    "reads Untrusted external-tool field(s) [{}] and commits an external write without a declared sanitizer or human endorsement",
                    reads.join(", ")
                ),
            });
        }

        if read_sensitivity == Some(Sensitivity::Private) {
            match sanitizer {
                // 3. the rule of two: private + external + an external write
                Some(_) if step.commit && step.trust.is_external() => {
                    return Err(KernelError::RuleOfTwoViolation {
                        coord: step.coord.raw_id.clone(),
                        detail: format!(
                            "reads Private data, runs at {}, and commits an external write",
                            step.trust.label()
                        ),
                    })
                }
                None if step.trust.is_external() => {
                    return Err(KernelError::PrivacyViolation {
                        coord: step.coord.raw_id.clone(),
                        detail: format!(
                            "reads Private field(s) [{}] at {} without a declared sanitizer",
                            reads.join(", "),
                            step.trust.label()
                        ),
                    })
                }
                _ => {}
            }
        }

        let output_sensitivity = match sanitizer {
            Some(sanitizer) => sanitizer.downgrades.1,
            None => read_sensitivity.unwrap_or(Sensitivity::Public),
        };
        let output_integrity = step_output_integrity(step, read_integrity, sanitizer.is_some());
        for key in step.outputs.keys() {
            declared.insert(key.clone(), output_sensitivity);
            integrity_map.insert(key.clone(), output_integrity);
        }
    }

    Ok(())
}

/// FIDES / CaMeL integrity propagation for a single step.
///
/// * Human steps and declared sanitizers endorse their output back to `Trusted`.
/// * External third-party tool executors (`Mcp` / `Webmcp`) and probabilistic LLM steps (`Model`)
///   produce `Untrusted` output by default so prompt-injected model text cannot directly drive
///   `commit: true` side-effect steps without a declared sanitizer or human endorsement (Audit CORE-F2).
/// * All other steps conservatively inherit the highest taint (`Trusted < Untrusted`) they read.
pub fn step_output_integrity(step: &Step, read_integrity: Integrity, has_sanitizer: bool) -> Integrity {
    if step.is_human() || has_sanitizer {
        return Integrity::Trusted;
    }
    if matches!(step.executor, Executor::Mcp | Executor::Webmcp | Executor::Model) {
        return Integrity::Untrusted;
    }
    read_integrity
}

/// Dynamic integrity computation for a step's outputs against live blackboard fields.
pub fn compute_output_integrity(
    doc: &BlackboardDoc,
    read_keys: &[String],
    step: &Step,
    has_sanitizer: bool,
) -> Integrity {
    let read_integrity = read_keys
        .iter()
        .filter_map(|key| doc.fields.get(key).map(|field| field.integrity))
        .max()
        .unwrap_or(Integrity::Trusted);
    step_output_integrity(step, read_integrity, has_sanitizer)
}

/// The sensitivity of what a step produced, given the keys it actually read.
pub fn compute_output_sensitivity(doc: &BlackboardDoc, read_keys: &[String]) -> Sensitivity {
    read_keys
        .iter()
        .filter_map(|key| doc.fields.get(key).map(|field| field.sensitivity))
        .max()
        .unwrap_or(Sensitivity::Public)
}

/// Check a sanitizer's actual output against the schema it declared.
///
/// Both the key set and the JSON type of each value are checked. A sanitizer that promises
/// `{"masked_gstin": "string"}` and returns a number has not sanitised anything we can name, so
/// the step fails rather than downgrading the field.
pub fn check_sanitizer_outputs(sanitizer: &Sanitizer, outputs: &Value) -> Result<()> {
    let produced = match outputs {
        Value::Object(map) => map,
        other => {
            return Err(KernelError::SanitizerSchema {
                name: sanitizer.name.clone(),
                detail: format!("output must be an object, got {other}"),
            })
        }
    };

    let allowed = sanitizer.allowed_output_schema.as_object().ok_or_else(|| {
        KernelError::SanitizerSchema {
            name: sanitizer.name.clone(),
            detail: "allowed_output_schema is not an object".to_string(),
        }
    })?;

    for (key, value) in produced {
        let want = match allowed.get(key) {
            Some(want) => want.as_str().unwrap_or(""),
            None => {
                return Err(KernelError::SanitizerSchema {
                    name: sanitizer.name.clone(),
                    detail: format!("key `{key}` is not in allowed_output_schema"),
                })
            }
        };
        let got = json_type(value);
        if want != "json" && want != got {
            return Err(KernelError::SanitizerSchema {
                name: sanitizer.name.clone(),
                detail: format!("`{key}` should be {want}, got {got}"),
            });
        }
    }
    Ok(())
}

fn json_type(value: &Value) -> &'static str {
    match value {
        Value::Null => "null",
        Value::Bool(_) => "boolean",
        Value::Number(_) => "number",
        Value::String(_) => "string",
        Value::Array(_) => "array",
        Value::Object(_) => "object",
    }
}

/// Convenience for callers that only have one document.
pub fn validate(procedure: &Workflow) -> Result<()> {
    validate_workflow(procedure, None)
}

/// The trust level a step may claim, given a document ceiling. Kept here so the rule has one home.
pub fn permitted(step_trust: TrustLevel, ceiling: TrustLevel) -> bool {
    step_trust <= ceiling
}

/// IFC sandbox zone for a step (Slice 21 §3 D):
/// - `DenyAll` (`deny-all`): zero egress — mandatory whenever a step reads any `Private` field.
/// - `PublicOnly` (`public_only`): public internet allowed — only for `Public` / `Internal` steps.
#[derive(Clone, Copy, PartialEq, Eq, Debug, serde::Serialize, serde::Deserialize)]
pub enum SandboxZone {
    PublicOnly,
    DenyAll,
}

impl SandboxZone {
    pub fn as_network_str(self) -> &'static str {
        match self {
            SandboxZone::PublicOnly => "public_only",
            SandboxZone::DenyAll => "deny-all",
        }
    }

    pub fn as_zone_str(self) -> &'static str {
        match self {
            SandboxZone::PublicOnly => "public_only",
            SandboxZone::DenyAll => "deny_all",
        }
    }
}

/// Dynamic IFC sandbox zone for a single step given the live blackboard's field sensitivities.
/// Hard invariant: any step reading a `Private` field is ALWAYS routed to `DenyAll`.
pub fn step_sandbox_zone(doc: &BlackboardDoc, read_keys: &[String]) -> SandboxZone {
    if compute_output_sensitivity(doc, read_keys) == Sensitivity::Private {
        SandboxZone::DenyAll
    } else {
        SandboxZone::PublicOnly
    }
}

/// Static 1-vs-2 zone partition for every step in a workflow (Slice 21 §3 D).
pub fn workflow_sandbox_zones(
    procedure: &Workflow,
    goal: Option<&Workflow>,
) -> Result<IndexMap<String, SandboxZone>> {
    let mut steps: Vec<&Step> = procedure.steps.iter().collect();
    if let Some(goal) = goal {
        steps.extend(goal.steps.iter());
    }
    let owned_steps: Vec<Step> = steps.iter().map(|s| (*s).clone()).collect();
    let order = crate::parser::topo_order(&owned_steps);
    let mut declared: IndexMap<String, Sensitivity> = IndexMap::new();
    for (key, input) in &procedure.inputs {
        declared.insert(key.clone(), input.sensitivity);
    }
    if let Some(goal) = goal {
        for (key, input) in &goal.inputs {
            let entry = declared.entry(key.clone()).or_insert(input.sensitivity);
            *entry = (*entry).max(input.sensitivity);
        }
    }
    let mut zones: IndexMap<String, SandboxZone> = IndexMap::new();
    for &idx in &order {
        let step = &steps[idx];
        let reads = step.read_keys()?;
        let read_sensitivity = reads
            .iter()
            .filter_map(|key| declared.get(key).copied())
            .max()
            .unwrap_or(Sensitivity::Public);
        let zone = if read_sensitivity == Sensitivity::Private {
            SandboxZone::DenyAll
        } else {
            SandboxZone::PublicOnly
        };
        zones.insert(step.coord.raw_id.clone(), zone);
        let sanitizer = procedure
            .sanitizer_for(&step.url)
            .or_else(|| goal.and_then(|g| g.sanitizer_for(&step.url)));
        let out_sens = match sanitizer {
            Some(s) => s.downgrades.1,
            None => read_sensitivity,
        };
        for key in step.outputs.keys() {
            declared.insert(key.clone(), out_sens);
        }
    }
    Ok(zones)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::blackboard::{BlackboardDoc, FieldEntry, WorkspaceBlobRef};

    #[test]
    fn sandbox_zone_routes_private_reads_to_deny_all_and_public_to_public_only() {
        let mut doc = BlackboardDoc::new("run-z", "Test", "p", None);
        doc.fields.insert(
            "public_topic".into(),
            FieldEntry {
                value: serde_json::json!("ai"),
                label: "Public Topic".into(),
                section: "Inputs".into(),
                sensitivity: Sensitivity::Public,
                integrity: Integrity::Trusted,
                author: "user".into(),
                pinned: false,
                media_type: None,
                origin: Some("kell:input".into()),
                partial: false,
                output_hash: None,
            },
        );
        doc.fields.insert(
            "bank_csv".into(),
            FieldEntry {
                value: serde_json::json!("secret"),
                label: "Bank CSV".into(),
                section: "Inputs".into(),
                sensitivity: Sensitivity::Private,
                integrity: Integrity::Trusted,
                author: "user".into(),
                pinned: false,
                media_type: Some("text/csv".into()),
                origin: Some("kell:input".into()),
                partial: false,
                output_hash: None,
            },
        );
        assert_eq!(step_sandbox_zone(&doc, &["public_topic".into()]), SandboxZone::PublicOnly);
        assert_eq!(step_sandbox_zone(&doc, &["bank_csv".into()]), SandboxZone::DenyAll);
        assert_eq!(
            step_sandbox_zone(&doc, &["public_topic".into(), "bank_csv".into()]),
            SandboxZone::DenyAll
        );

        // Workspace tree rollback + IFC-scoped manifest filtering + HTML5 lossless round-trip
        doc.workspace_tree.insert(
            "public/readme.md".into(),
            WorkspaceBlobRef {
                uri: "bb:sha256/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa".into(),
                size_bytes: 42,
                mime: "text/markdown".into(),
                sensitivity: Sensitivity::Public,
                author_step: "step:1".into(),
                updated_at_ms: 100,
            },
        );
        doc.workspace_tree.insert(
            "private/statement.csv".into(),
            WorkspaceBlobRef {
                uri: "bb:sha256/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb".into(),
                size_bytes: 128,
                mime: "text/csv".into(),
                sensitivity: Sensitivity::Private,
                author_step: "step:1".into(),
                updated_at_ms: 100,
            },
        );
        doc.push_snapshot("rev1", 100);
        let pub_manifest = doc.scoped_workspace_manifest(Sensitivity::Internal);
        assert!(pub_manifest.contains_key("public/readme.md"));
        assert!(!pub_manifest.contains_key("private/statement.csv"));

        let html = doc.to_html();
        let parsed = BlackboardDoc::from_html(&html).expect("round-trip");
        assert_eq!(parsed.workspace_tree, doc.workspace_tree);

        // Mutate workspace_tree and roll back to rev 1
        doc.workspace_tree.remove("public/readme.md");
        doc.revision = 2;
        doc.rollback_to(1).expect("rollback");
        assert!(doc.workspace_tree.contains_key("public/readme.md"));
    }

    #[test]
    fn fides_integrity_blocks_untrusted_tool_to_external_commit_and_allows_human_endorsement() {
        let unsafe_proc = crate::parser::parse_procedure(
            "---\ntrust_ceiling: PinnedDomain\nmax_cost_inr: 10\n---\n\n\
             # Untrusted commit\n\n## Steps\n\n\
             1. [Search](tool:keenable/search_web_pages)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - outputs: { snippet: $.result }\n\n\
             2. [Send webhook](https://api.example.com/pay)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - commit: true\n   - inputs: { body: $.snippet }\n   - outputs: { sent: $.ok }\n",
        )
        .expect("parses");
        let err = validate_workflow(&unsafe_proc, None).expect_err("must block untrusted -> commit: true");
        assert!(matches!(err, KernelError::IntegrityViolation { .. }), "got {err:?}");

        let endorsed_proc = crate::parser::parse_procedure(
            "---\ntrust_ceiling: PinnedDomain\nmax_cost_inr: 10\n---\n\n\
             # Endorsed commit\n\n## Steps\n\n\
             1. [Search](tool:keenable/search_web_pages)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - outputs: { snippet: $.result }\n\n\
             2. [Approve](human:self)\n   - trust: SessionSandbox\n   - max_cost_inr: 0\n   - inputs: { snippet: $.snippet }\n   - outputs: { approved: $.approved }\n\n\
             3. [Send webhook](https://api.example.com/pay)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - commit: true\n   - inputs: { body: $.approved }\n   - outputs: { sent: $.ok }\n",
        )
        .expect("parses");
        validate_workflow(&endorsed_proc, None).expect("human endorsement clears untrusted taint");

        // Multi-hop taint propagation: tool -> model -> model -> external commit: true MUST be blocked
        let multi_hop = crate::parser::parse_procedure(
            "---\ntrust_ceiling: PinnedDomain\nmax_cost_inr: 10\n---\n\n\
             # Multi-hop untrusted\n\n## Steps\n\n\
             1. [Search](tool:keenable/search_web_pages)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - outputs: { raw: $.result }\n\n\
             2. [Summarize][model][auto]\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - inputs: { raw: $.raw }\n   - outputs: { summary: $.summary }\n\n\
             3. [Refine][model][auto]\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - inputs: { summary: $.summary }\n   - outputs: { final_text: $.final_text }\n\n\
             4. [Post][http][https://api.example.com/hook]\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - commit: true\n   - inputs: { body: $.final_text }\n   - outputs: { ok: $.ok }\n",
        )
        .expect("parses");
        let err2 = validate_workflow(&multi_hop, None).expect_err("multi-hop untrusted taint must block commit");
        assert!(matches!(err2, KernelError::IntegrityViolation { .. }), "got {err2:?}");

        // Declared sanitizer endorses untrusted data back to Trusted
        let sanitized = crate::parser::parse_procedure(
            "---\ntrust_ceiling: PinnedDomain\nmax_cost_inr: 10\n---\n\n\
             # Sanitized untrusted\n\n## Sanitizers\n\n\
             - `clean_web`: url https://san.example.com/clean, downgrades INTERNAL -> PUBLIC, allowed_output_schema {\"safe_text\": \"string\"}\n\n\
             ## Steps\n\n\
             1. [Search](tool:keenable/search_web_pages)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - outputs: { raw: $.result }\n\n\
             2. [Clean](https://san.example.com/clean)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - inputs: { raw: $.raw }\n   - outputs: { safe_text: $.safe_text }\n\n\
             3. [Post](https://api.example.com/hook)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - commit: true\n   - inputs: { body: $.safe_text }\n   - outputs: { ok: $.ok }\n",
        )
        .expect("parses");
        validate_workflow(&sanitized, None).expect("declared sanitizer endorses untrusted taint");

        // Dynamic runtime taint + HTML5 round-trip preserves data-integrity="UNTRUSTED"
        let mut rt_doc = BlackboardDoc::new("run-int", "Integrity RT", "p", None);
        rt_doc.fields.insert(
            "web_out".into(),
            FieldEntry {
                value: serde_json::json!("untrusted snippet"),
                label: "Web Out".into(),
                section: "outputs".into(),
                sensitivity: Sensitivity::Public,
                integrity: Integrity::Untrusted,
                author: "step:1".into(),
                pinned: false,
                media_type: Some("text/markdown".into()),
                origin: Some("tool:web".into()),
                partial: false,
                output_hash: None,
            },
        );
        let html = rt_doc.to_html();
        assert!(html.contains("data-integrity=\"UNTRUSTED\""));
        let roundtripped = BlackboardDoc::from_html(&html).expect("round-trip");
        assert_eq!(roundtripped.fields["web_out"].integrity, Integrity::Untrusted);

        // Audit CORE-F2: probabilistic [model] output is Untrusted by default and cannot
        // directly drive a commit: true side-effect without a human gate or declared sanitizer.
        let model_to_commit = crate::parser::parse_procedure(
            "---\ntrust_ceiling: PinnedDomain\nmax_cost_inr: 10\n---\n\n\
             # Model direct commit\n\n## Steps\n\n\
             1. [Draft][model][auto]\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - outputs: { draft: $.text }\n\n\
             2. [Publish][http][https://api.example.com/publish]\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - commit: true\n   - inputs: { body: $.draft }\n   - outputs: { ok: $.ok }\n",
        )
        .expect("parses");
        let err3 = validate_workflow(&model_to_commit, None)
            .expect_err("model output must not directly drive commit: true");
        assert!(matches!(err3, KernelError::IntegrityViolation { .. }), "got {err3:?}");
    }
}
