//! What a procedure needs before it can run.
//!
//! The UI must not parse `.procedure.md` to find out which inputs a document takes. That would be a
//! second parser for a format the kernel owns, and the two would disagree the first time the format
//! moved. So the kernel answers the question: given a document, which inputs does it declare, which
//! of them must be supplied, and what will run.
//!
//! `required` is derived, not declared. `InputDecl` has no `required` flag on purpose — a flag is a
//! second place to be wrong. An input is required when a step's projection reads it and no earlier
//! step produces it. That is the same produced-versus-read analysis the corpus checker needs, so
//! the rule lives here once and both callers use it.

use std::collections::HashSet;

use serde::Serialize;

use crate::parser::{InputDecl, Workflow};

/// One input, as a form should render it.
#[derive(Clone, Debug, Serialize)]
pub struct InputRequirement {
    pub key: String,
    /// The declared type (`text`, `string`, `object`, …), verbatim. The kernel does not police it;
    /// it is the author's word for what the field holds, and the form uses it as a hint.
    pub type_name: String,
    pub sensitivity: String,
    pub required: bool,
    /// The first step that reads it, so the form can say *why* it is asking.
    pub first_read_by: Option<String>,
}

/// One step, as a person reads it before pressing Run.
#[derive(Clone, Debug, Serialize)]
pub struct StepSummary {
    pub coord: String,
    pub label: String,
    pub executor: String,
    pub reads: Vec<String>,
    pub produces: Vec<String>,
}

#[derive(Clone, Debug, Serialize)]
pub struct Report {
    pub inputs: Vec<InputRequirement>,
    pub steps: Vec<StepSummary>,
    /// The goal this procedure says it implements, when it says one.
    pub implements: Option<String>,
}

/// Build the report for a parsed procedure, optionally with its goal.
///
/// Goal steps are included in the step list and in the required-input derivation: a goal's `##
/// Verify` reads the fields the procedure produced, and a goal that reads an input the procedure
/// never produced is a document that cannot verify — the report shows it as required, which is the
/// honest answer, and the corpus checker will refuse it separately.
pub fn report(procedure: &Workflow, goal: Option<&Workflow>) -> Report {
    let mut produced: HashSet<String> = HashSet::new();
    let mut required: HashSet<String> = HashSet::new();
    let mut first_read: std::collections::HashMap<String, String> = std::collections::HashMap::new();
    let mut steps: Vec<StepSummary> = Vec::new();

    let goal_steps = goal.map(|goal| goal.steps.as_slice()).unwrap_or(&[]);
    for step in procedure.steps.iter().chain(goal_steps) {
        let reads = step.read_keys().unwrap_or_default();
        for key in &reads {
            if procedure.inputs.contains_key(key) && !produced.contains(key) {
                required.insert(key.clone());
                first_read
                    .entry(key.clone())
                    .or_insert_with(|| step.coord.raw_id.clone());
            }
        }
        let produces: Vec<String> = step.outputs.keys().cloned().collect();
        produced.extend(produces.iter().cloned());
        steps.push(StepSummary {
            coord: step.coord.raw_id.clone(),
            label: step.label.clone(),
            executor: step.executor.label().to_string(),
            reads,
            produces,
        });
    }

    let inputs = procedure
        .inputs
        .values()
        .map(|decl: &InputDecl| InputRequirement {
            key: decl.key.clone(),
            type_name: decl.type_name.clone(),
            sensitivity: decl.sensitivity.label().to_string(),
            required: required.contains(&decl.key),
            first_read_by: first_read.get(&decl.key).cloned(),
        })
        .collect();

    Report {
        inputs,
        steps,
        implements: procedure.implements.clone(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::parser::{parse_goal, parse_procedure};

    const DOC: &str = r#"---
htn_type: procedure
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 10
---
# Summarise an invoice

## Inputs

- `invoice_text`: text
- `unused`: text
- `already_produced`: text

## Steps

1. [Extract][http][https://api.example/extract]
   - trust: PinnedDomain
   - max_cost_inr: 1
   - inputs: { text: $.invoice_text }
   - outputs: { extracted: $.value, already_produced: $.value }

2. [Summarise][http][https://api.example/summarise]
   - trust: PinnedDomain
   - max_cost_inr: 1
   - inputs: { value: $.extracted, second: $.already_produced }
   - outputs: { summary: $.summary }
"#;

    fn report_of(doc: &str) -> Report {
        let procedure = parse_procedure(doc).expect("the test document parses");
        report(&procedure, None)
    }

    fn input<'a>(report: &'a Report, key: &str) -> &'a InputRequirement {
        report
            .inputs
            .iter()
            .find(|input| input.key == key)
            .unwrap_or_else(|| panic!("no input {key}"))
    }

    #[test]
    fn an_input_a_step_reads_is_required() {
        let report = report_of(DOC);
        let invoice = input(&report, "invoice_text");
        assert!(invoice.required);
        assert_eq!(invoice.first_read_by.as_deref(), Some("1"));
        assert_eq!(invoice.type_name, "text");
        assert_eq!(invoice.sensitivity, "INTERNAL");
    }

    #[test]
    fn an_input_nothing_reads_is_not_required() {
        // It is a parameter for a future version, not a question to ask now.
        assert!(!input(&report_of(DOC), "unused").required);
        assert_eq!(input(&report_of(DOC), "unused").first_read_by, None);
    }

    #[test]
    fn an_input_a_step_produces_before_reading_it_is_not_required() {
        // Step 1 writes `already_produced`; step 2 reads it. Asking the person for it would be wrong.
        assert!(!input(&report_of(DOC), "already_produced").required);
    }

    #[test]
    fn the_steps_are_listed_with_their_executor_and_fields() {
        let report = report_of(DOC);
        assert_eq!(report.steps.len(), 2);
        assert_eq!(report.steps[0].coord, "1");
        assert_eq!(report.steps[0].executor, "http");
        assert_eq!(report.steps[0].reads, vec!["invoice_text"]);
        assert!(report.steps[0].produces.contains(&"extracted".to_string()));
    }

    #[test]
    fn a_goal_step_that_reads_an_input_makes_it_required() {
        let procedure = parse_procedure(
            r#"---
htn_type: procedure
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 10
---
# P

## Inputs

- `expected`: text

## Steps

1. [Do][http][https://api.example/do]
   - trust: PinnedDomain
   - max_cost_inr: 1
   - outputs: { summary: $.summary }
"#,
        )
        .unwrap();
        let goal = parse_goal(
            r#"---
htn_type: goal
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 5
---
# G

## Inputs

- `expected`: text

## Verify

1. [Check][http][https://api.example/check]
   - trust: PinnedDomain
   - max_cost_inr: 1
   - inputs: { want: $.expected }
   - outputs: { ok: $.ok }
   - assert: $.ok == true
"#,
        )
        .unwrap();
        let report = report(&procedure, Some(&goal));
        assert!(input(&report, "expected").required);
        assert_eq!(report.steps.len(), 2, "the goal's verify step is listed");
    }

    #[test]
    fn a_procedure_with_no_inputs_reports_none() {
        let report = report_of(
            r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 1
---
# P

## Steps

1. [Go][http][https://api.example/go]
   - trust: SessionSandbox
   - max_cost_inr: 1
   - outputs: { ok: $.ok }
"#,
        );
        assert!(report.inputs.is_empty());
        assert_eq!(report.steps.len(), 1);
    }
}
