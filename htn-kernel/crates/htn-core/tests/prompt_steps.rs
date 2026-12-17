//! The prompt form: `[label][model][url]` plus `prompt` / `system` / `model_name`.
//!
//! The point of these tests is not that a string is concatenated. It is that the prompt cannot
//! become a way around the two rules the kernel already enforces: a step may only read what it
//! declares (so the static taint pass can see every egress), and a model step's budget is reserved
//! before it runs. Both are asserted here rather than assumed.

use indexmap::IndexMap;
use serde_json::{json, Value};

use htn_core::engine::{Engine, KernelAction};
use htn_core::parser::parse_procedure;
use htn_core::KernelError;

fn inputs(pairs: &[(&str, Value)]) -> IndexMap<String, Value> {
    pairs.iter().map(|(k, v)| (k.to_string(), v.clone())).collect()
}

const PROMPT_PROCEDURE: &str = r#"---
htn_type: procedure
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 10
---
# Summarise an invoice

## Inputs

- `invoice`: text

## Steps

1. [Summarise the invoice][model][https://api.example/v1/chat/completions]
   - trust: PinnedDomain
   - max_cost_inr: 2
   - prompt: "Summarise this invoice in two lines.\n\n{{invoice}}"
   - system: "You are a bookkeeper. Answer only from the text."
   - model_name: gpt-4o-mini
   - inputs: { invoice: $.invoice, temperature: 0.2 }
   - outputs: { answer: $.text }
"#;

fn first_invocation(procedure: &str, passed: IndexMap<String, Value>) -> Value {
    let workflow = parse_procedure(procedure).expect("the document parses");
    let (mut engine, mut doc) =
        Engine::init(&workflow, None, passed, "run-prompt", 1_000).expect("the run initialises");
    match engine.step(&mut doc, 1_100).expect("a step is ready") {
        KernelAction::InvokeStep(invocation) => invocation.inputs,
        other => panic!("expected InvokeStep, got {other:?}"),
    }
}

#[test]
fn a_prompt_step_composes_a_chat_body() {
    let body = first_invocation(PROMPT_PROCEDURE, inputs(&[("invoice", json!("INV-1"))]));

    assert_eq!(body["model"], json!("gpt-4o-mini"));
    let messages = body["messages"].as_array().expect("messages is an array");
    assert_eq!(messages.len(), 2, "system then user");
    assert_eq!(messages[0]["role"], json!("system"));
    assert_eq!(
        messages[0]["content"],
        json!("You are a bookkeeper. Answer only from the text.")
    );
    assert_eq!(messages[1]["role"], json!("user"));
    assert_eq!(
        messages[1]["content"],
        json!("Summarise this invoice in two lines.\n\nINV-1")
    );
}

#[test]
fn a_prompt_passes_the_other_inputs_through() {
    // `temperature` is not part of the prompt; it is part of the body, and the document owns it.
    let body = first_invocation(PROMPT_PROCEDURE, inputs(&[("invoice", json!("INV-1"))]));
    assert_eq!(body["temperature"], json!(0.2));
    // The interpolated field stays in the body too: it is a declared input, and dropping it would
    // make the invocation a lossy record of what the step was given.
    assert_eq!(body["invoice"], json!("INV-1"));
}

#[test]
fn a_prompt_without_a_system_message_has_one_message() {
    let body = first_invocation(
        &PROMPT_PROCEDURE.replace("   - system: \"You are a bookkeeper. Answer only from the text.\"\n", ""),
        inputs(&[("invoice", json!("INV-1"))]),
    );
    assert_eq!(body["messages"].as_array().map(Vec::len), Some(1));
}

#[test]
fn a_placeholder_must_name_a_declared_input() {
    let document = PROMPT_PROCEDURE.replace("{{invoice}}", "{{customer_name}}");
    let error = parse_procedure(&document).expect_err("an undeclared placeholder is a parse error");
    let message = error.to_string();
    assert!(message.contains("customer_name"), "{message}");
    assert!(
        message.contains("invoice"),
        "the error lists what the step does declare: {message}"
    );
}

#[test]
fn prompt_on_a_non_model_step_is_refused() {
    let document = PROMPT_PROCEDURE.replace("[model][https://api.example/v1/chat/completions]", "[http][https://api.example/v1/chat/completions]");
    let error = parse_procedure(&document).expect_err("a prompt on an http step is a parse error");
    assert!(error.to_string().contains("`model` step"), "{error}");
}

#[test]
fn a_system_message_without_a_prompt_uses_the_step_goal() {
    // S09 §3.6: the step's `[label]` is its goal, and the goal is the instruction when no explicit
    // `prompt:` is written. A `system` message alone used to be refused; it is now a model step
    // whose user message is the goal.
    let document = PROMPT_PROCEDURE
        .replace("   - prompt: \"Summarise this invoice in two lines.\\n\\n{{invoice}}\"\n", "");
    let workflow = parse_procedure(&document).expect("the label is the prompt");
    let step = &workflow.steps[0];
    assert!(step.prompt.is_none());
    assert_eq!(step.label, "Summarise the invoice");
    assert_eq!(
        step.system.as_deref(),
        Some("You are a bookkeeper. Answer only from the text.")
    );
}

#[test]
fn an_unclosed_placeholder_is_refused() {
    let document = PROMPT_PROCEDURE.replace("{{invoice}}", "{{invoice");
    let error = parse_procedure(&document).expect_err("an unclosed placeholder is a parse error");
    assert!(error.to_string().contains("unclosed"), "{error}");
}

#[test]
fn an_empty_prompt_is_refused() {
    let document = PROMPT_PROCEDURE
        .replace("   - prompt: \"Summarise this invoice in two lines.\\n\\n{{invoice}}\"", "   - prompt: \"   \"");
    let error = parse_procedure(&document).expect_err("an empty prompt is a parse error");
    assert!(error.to_string().contains("empty"), "{error}");
}

#[test]
fn a_private_field_in_a_prompt_is_still_refused_at_an_external_trust() {
    // The prompt interpolates `invoice`, and `invoice` is Private. The step runs at PinnedDomain
    // with no sanitizer, so this must be refused *before* the run starts — the prompt is a new way
    // to write the message, not a new way to skip the check.
    let document = r#"---
htn_type: procedure
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 10
---
# Send it out

## Inputs

- `invoice`: text (sensitivity: PRIVATE)

## Steps

1. [Summarise][model][https://api.example/v1/chat/completions]
   - trust: PinnedDomain
   - max_cost_inr: 1
   - prompt: "Summarise this: {{invoice}}"
   - inputs: { invoice: $.invoice }
   - outputs: { answer: $.text }
"#;
    let workflow = parse_procedure(document).expect("parses");
    match Engine::init(&workflow, None, IndexMap::new(), "run-priv-prompt", 1_000) {
        Err(KernelError::PrivacyViolation { coord, detail }) => {
            assert_eq!(coord, "1");
            assert!(detail.contains("invoice"), "{detail}");
        }
        other => panic!("expected PrivacyViolation, got {other:?}"),
    }
}

#[test]
fn the_shipped_prompt_example_parses() {
    // The example is documentation that runs: if this fails, the README is teaching a shape the
    // parser rejects.
    let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../examples/prompt-summary/summarise-invoice.procedure.md");
    let text = std::fs::read_to_string(&path).expect("the shipped example exists");
    let workflow = parse_procedure(&text).expect("the shipped example parses");
    let step = workflow.steps.first().expect("it has a step");
    assert_eq!(step.executor, htn_core::parser::Executor::Model);
    assert!(step.prompt.is_some(), "the prompt survived the block scalar");
    assert!(step.system.is_some());
    assert_eq!(step.model_name.as_deref(), Some("gpt-4o-mini"));
}

#[test]
fn the_synthesized_trial_parses() {
    // Generated by `backend/app/services/github_importer.py::synthesize_procedure_md` for
    // `kothari-nikunj/nock` with a model endpoint configured, and kept as a fixture because the two
    // languages have to agree on one document format and only this side can prove it parses.
    // Regenerate it when the synthesizer changes.
    let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures/synthesized-trial.procedure.md");
    let text = std::fs::read_to_string(&path).expect("the fixture exists");
    let workflow = parse_procedure(&text).expect("the synthesized trial parses");
    let step = workflow.steps.first().expect("it has a step");
    assert_eq!(step.executor, htn_core::parser::Executor::Model);
    let prompt = step.prompt.as_deref().unwrap_or_default();
    assert!(prompt.contains("HTTP mocking for node"), "the source travelled: {prompt}");
    assert!(
        !prompt.contains("{{"),
        "a template in the upstream source was made inert"
    );
    assert_eq!(step.model_name.as_deref(), Some("gpt-4o-mini"));
}

#[test]
fn a_prompt_step_reserves_its_budget_before_it_runs() {
    // The same rule as every other step, asserted for this one because a model call is the step
    // most likely to be added without a price.
    let workflow = parse_procedure(PROMPT_PROCEDURE).expect("parses");
    let (mut engine, mut doc) =
        Engine::init(&workflow, None, inputs(&[("invoice", json!("INV-1"))]), "run-budget", 1_000)
            .expect("initialises");
    engine.step(&mut doc, 1_100).expect("a step is ready");

    let locked = htn_core::escrow::locked_inr(&doc);
    assert!(
        locked >= 2.0,
        "the step's max_cost_inr is reserved before the call, not after it: {locked}"
    );
}

#[test]
fn slice16_context_hints_parse_on_model_and_refuse_on_deterministic_steps() {
    let doc = PROMPT_PROCEDURE.replace(
        "   - model_name: gpt-4o-mini\n",
        "   - model_name: gpt-4o-mini\n   - context: compact\n   - max_input_kb: 96\n",
    );
    let workflow = parse_procedure(&doc).expect("context hints parse on model step");
    assert_eq!(workflow.steps[0].context_mode.as_deref(), Some("compact"));
    assert_eq!(workflow.steps[0].max_input_kb, Some(96));

    let body = first_invocation(&doc, inputs(&[("invoice", json!("INV-1"))]));
    assert_eq!(body["__htn_context_mode"], json!("compact"));
    assert_eq!(body["__htn_max_input_kb"], json!(96));

    // Deterministic steps must reject `context` / `max_input_kb` so scripts always stay lossless.
    let bad_http = r#"---
htn_type: procedure
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 10
---
# Deterministic script

## Inputs

- `invoice`: text

## Steps

1. [Run python][python][https://runner.example/exec]
   - trust: PinnedDomain
   - max_cost_inr: 1
   - context: compact
   - inputs: { invoice: $.invoice }
   - outputs: { out: $.stdout }
"#;
    let err = parse_procedure(bad_http).expect_err("context hint on python step must fail");
    assert!(
        err.to_string().contains("lossless"),
        "expected lossless message, got: {err}"
    );
}

#[test]
fn check_alias_and_json_text_assert_evaluate_parsed_fields() {
    let doc_src = r#"---
htn_type: procedure
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 10
---
# Check parsed JSON in model text output

## Inputs

- `repo_link`: text

## Steps

1. [Inspect repo][model][https://api.example/v1/chat/completions]
   - trust: PinnedDomain
   - max_cost_inr: 2
   - prompt: "Inspect {{repo_link}} and emit JSON"
   - inputs: { repo_link: $.repo_link }
   - outputs: { step_1: $.text }
   - check: "$.detected_stack != '' && $.file_count > 0"
"#;
    let workflow = parse_procedure(doc_src).expect("check alias parses");
    assert_eq!(
        workflow.steps[0].assert.as_deref(),
        Some("$.detected_stack != '' && $.file_count > 0")
    );

    // Passing case: fenced JSON inside `text` satisfies `$.detected_stack != '' && $.file_count > 0`
    let (mut engine, mut doc) = Engine::init(
        &workflow,
        None,
        inputs(&[("repo_link", json!("https://github.com/pallets/itsdangerous"))]),
        "run-check-pass",
        1_000,
    )
    .expect("init");
    let coord = match engine.step(&mut doc, 1_100).expect("step") {
        KernelAction::InvokeStep(inv) => inv.coord,
        other => panic!("expected InvokeStep, got {other:?}"),
    };
    let res = engine
        .complete_step(
            &mut doc,
            &coord,
            json!({
                "text": "```json\n{\"detected_stack\": \"python\", \"file_count\": 12}\n```"
            }),
            0.1,
            1_200,
        )
        .expect("assertion passes on parsed JSON text");
    assert!(res.is_none(), "expected normal completion, got {res:?}");

    // Failing case: empty `detected_stack` triggers assertion failure (Refuted)
    let (mut engine2, mut doc2) = Engine::init(
        &workflow,
        None,
        inputs(&[("repo_link", json!("https://github.com/pallets/itsdangerous"))]),
        "run-check-fail",
        1_000,
    )
    .expect("init");
    let coord2 = match engine2.step(&mut doc2, 1_100).expect("step") {
        KernelAction::InvokeStep(inv) => inv.coord,
        other => panic!("expected InvokeStep, got {other:?}"),
    };
    let fail_res = engine2
        .complete_step(
            &mut doc2,
            &coord2,
            json!({
                "text": "{\"detected_stack\": \"\", \"file_count\": 12}"
            }),
            0.1,
            1_200,
        )
        .expect("complete_step returns Halt/Refuted action");
    assert!(
        matches!(fail_res, Some(KernelAction::RollbackAndFail { .. })),
        "expected RollbackAndFail on failed assertion, got {fail_res:?}"
    );
}
