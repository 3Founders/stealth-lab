//! A failed check is a counterexample, and an undecidable one is not a failure (S07 §3.4).
//!
//! These are unit tests: the engine decides the outcome and the host writes it down, so the rules
//! are small and the interesting part is which values the refutation carries.

use htn_core::parser::{parse_procedure, StepCoord};
use htn_core::{Engine, KernelAction, RefutationOutcome};
use serde_json::json;

fn engine_with(step: &str) -> (Engine, htn_core::BlackboardDoc) {
    let text = format!(
        "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 10\n---\n# T\n\n## Steps\n\n{step}"
    );
    let workflow = parse_procedure(&text).expect("parses");
    Engine::init(&workflow, None, Default::default(), "run-1", 1).expect("initialises")
}

fn coord(raw: &str) -> StepCoord {
    StepCoord::parse(raw).expect("a coordinate")
}

#[test]
fn a_false_assertion_carries_the_values_it_read() {
    let (mut engine, mut doc) = engine_with(
        "1. [Check](https://api.example/x)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: { total: $.total }\n   - assert: $.total > 100\n",
    );
    let action = engine
        .complete_step(&mut doc, &coord("1"), json!({ "total": 5 }), 1.0, 10)
        .expect("completes");
    assert!(
        matches!(action, Some(KernelAction::RollbackAndFail { .. })),
        "a false assertion rolls the run back: {action:?}"
    );

    let refutations = engine.take_refutations();
    assert_eq!(refutations.len(), 1, "one counterexample, not a log");
    let refutation = &refutations[0];
    assert_eq!(refutation.coord, "1");
    assert_eq!(refutation.code, "ASSERT_FAILED");
    assert_eq!(refutation.outcome, RefutationOutcome::Failed);
    assert_eq!(refutation.violated, "$.total > 100");
    assert_eq!(refutation.read_set, vec!["total".to_string()]);
    assert_eq!(refutation.values.get("total"), Some(&json!(5)));
    assert!(refutation.minimal, "one read cannot be shrunk");
    assert!(refutation.detail.contains("was false"), "{}", refutation.detail);

    // Drained once.
    assert!(engine.take_refutations().is_empty());
}

#[test]
fn an_assertion_that_cannot_be_evaluated_is_unknown_not_failed() {
    let (mut engine, mut doc) = engine_with(
        "1. [Check](https://api.example/x)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: { total: $.total }\n   - assert: $.missing > 1\n",
    );
    let action = engine
        .complete_step(&mut doc, &coord("1"), json!({ "total": 5 }), 1.0, 10)
        .expect("completes");
    assert!(
        matches!(action, Some(KernelAction::RollbackAndFail { .. })),
        "an unverifiable run cannot be paid: {action:?}"
    );

    let refutations = engine.take_refutations();
    assert_eq!(refutations.len(), 1);
    let refutation = &refutations[0];
    assert_eq!(
        refutation.outcome,
        RefutationOutcome::Unknown,
        "kell could not tell, so it must not accuse the output"
    );
    assert_eq!(refutation.code, "ASSERT_UNKNOWN");
    assert!(refutation.detail.contains("missing"), "{}", refutation.detail);
    assert!(
        !refutation.detail.contains("was false"),
        "the detail must not say the assertion was false: {}",
        refutation.detail
    );
}

#[test]
fn a_step_that_continues_on_error_still_records_its_counterexample() {
    let (mut engine, mut doc) = engine_with(
        "1. [Check](https://api.example/x)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: { total: $.total }\n   - assert: $.total > 100\n   - on_error: continue\n",
    );
    let action = engine
        .complete_step(&mut doc, &coord("1"), json!({ "total": 5 }), 1.0, 10)
        .expect("completes");
    assert_eq!(action, None, "on_error: continue keeps the run alive");
    assert_eq!(doc.status, "RUNNING");

    let refutations = engine.take_refutations();
    assert_eq!(
        refutations.len(),
        1,
        "a step that failed with `continue` produces no rollback for the evidence to ride on"
    );
    assert_eq!(refutations[0].outcome, RefutationOutcome::Failed);
}

#[test]
fn minimality_is_a_reproducibility_claim() {
    // Both values are needed to reproduce the false evaluation: drop either path and the expression
    // cannot be evaluated at all. `minimal` says "no value here can be dropped and the same
    // counterexample reproduced", not "each value is logically load-bearing".
    let (mut engine, mut doc) = engine_with(
        "1. [Check](https://api.example/x)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: { a: $.a, b: $.b }\n   - assert: $.a > 100 or $.b > 100\n",
    );
    engine
        .complete_step(&mut doc, &coord("1"), json!({ "a": 5, "b": 5 }), 1.0, 10)
        .expect("completes");
    let refutation = &engine.take_refutations()[0];
    let mut reads = refutation.read_set.clone();
    reads.sort();
    assert_eq!(reads, vec!["a".to_string(), "b".to_string()]);
    assert!(
        refutation.minimal,
        "neither value can be dropped and the counterexample still reproduced"
    );
}

#[test]
fn minimality_is_true_when_every_read_is_needed() {
    let (mut engine, mut doc) = engine_with(
        "1. [Check](https://api.example/x)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: { a: $.a, b: $.b }\n   - assert: $.a + $.b > 100\n",
    );
    engine
        .complete_step(&mut doc, &coord("1"), json!({ "a": 5, "b": 5 }), 1.0, 10)
        .expect("completes");
    let refutation = &engine.take_refutations()[0];
    assert!(
        refutation.minimal,
        "removing either value makes the sum unevaluable, so both were needed"
    );
}

#[test]
fn an_adapter_failure_is_not_a_refutation() {
    // An adapter error says nothing about the output, so it must not fill the table a creator reads.
    let (mut engine, mut doc) = engine_with(
        "1. [Call](https://api.example/x)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n",
    );
    engine
        .fail_step(&mut doc, &coord("1"), "ADAPTER_ERROR", "the far side answered 500", 10)
        .expect("fails");
    assert!(
        engine.take_refutations().is_empty(),
        "only a counterexample is recorded"
    );
}
