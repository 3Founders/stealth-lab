//! `context_group`: opt-in shared threads for sequential model steps
//! (docs/blinkit/slice03spec.md §3.7).
//!
//! The default must stay as it was: one isolated prompt per step, so any step can be re-run on its
//! own. A group is the exception a document asks for by name, and it carries only steps that asked
//! for the same name.

use indexmap::IndexMap;
use serde_json::{json, Value};

use htn_core::engine::{Engine, KernelAction};
use htn_core::parser::parse_procedure;

const GROUPED: &str = r#"---
htn_type: procedure
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 10
---
# Two turns in one thread

## Steps

1. [First][model][https://api.example/v1/chat/completions]
   - trust: PinnedDomain
   - prompt: "first question"
   - context_group: drafting
   - model_name: m
   - outputs: { answer: $.text }

2. [Second][model][https://api.example/v1/chat/completions]
   - trust: PinnedDomain
   - after: 1
   - prompt: "second question"
   - context_group: drafting
   - model_name: m
   - outputs: { answer: $.text }

3. [Apart][model][https://api.example/v1/chat/completions]
   - trust: PinnedDomain
   - after: 2
   - prompt: "unrelated question"
   - model_name: m
   - outputs: { answer: $.text }
"#;

fn init() -> (Engine, htn_core::blackboard::BlackboardDoc) {
    let workflow = parse_procedure(GROUPED).expect("the document parses");
    Engine::init(&workflow, None, IndexMap::new(), "run-group", 1_000).expect("the run initialises")
}

fn invocation(engine: &mut Engine, doc: &mut htn_core::blackboard::BlackboardDoc) -> Value {
    match engine.step(doc, 1_100).expect("a step is ready") {
        KernelAction::InvokeStep(invocation) => invocation.inputs,
        other => panic!("expected InvokeStep, got {other:?}"),
    }
}

#[test]
fn a_step_in_a_group_sees_the_turns_before_it() {
    let (mut engine, mut doc) = init();
    let first = invocation(&mut engine, &mut doc);
    assert_eq!(first["messages"].as_array().unwrap().len(), 1, "the first turn stands alone");
    let coord = engine.steps[0].coord.clone();
    engine
        .complete_step(&mut doc, &coord, json!({"text": "first answer"}), 0.0, 1_200)
        .expect("step 1 completes");

    let second = invocation(&mut engine, &mut doc);
    let messages = second["messages"].as_array().expect("messages");
    assert_eq!(messages.len(), 3, "user, the first answer, and the new question");
    assert_eq!(messages[0]["role"], json!("user"));
    assert_eq!(messages[0]["content"], json!("first question"));
    assert_eq!(messages[1]["role"], json!("assistant"));
    assert_eq!(messages[1]["content"], json!("first answer"));
    assert_eq!(messages[2]["role"], json!("user"));
    assert_eq!(messages[2]["content"], json!("second question"));
}

#[test]
fn a_step_outside_the_group_stays_one_isolated_prompt() {
    let (mut engine, mut doc) = init();
    let first = invocation(&mut engine, &mut doc);
    let one = engine.steps[0].coord.clone();
    engine.complete_step(&mut doc, &one, json!({"text": "first answer"}), 0.0, 1_200).expect("step 1");
    let _ = first;
    let _second = invocation(&mut engine, &mut doc);
    let two = engine.steps[1].coord.clone();
    engine.complete_step(&mut doc, &two, json!({"text": "second answer"}), 0.0, 1_300).expect("step 2");

    let third = invocation(&mut engine, &mut doc);
    let messages = third["messages"].as_array().expect("messages");
    assert_eq!(messages.len(), 1, "no group declared, no history carried");
    assert_eq!(messages[0]["content"], json!("unrelated question"));
}

#[test]
fn a_context_group_without_a_prompt_is_refused() {
    let doc = r#"---
htn_type: procedure
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 1
---
# Bad

## Steps

1. [Fetch][http][https://api.example/x]
   - context_group: drafting
"#;
    let error = parse_procedure(doc).expect_err("context_group only means something on a model step");
    assert!(format!("{error}").contains("context_group"));
}
