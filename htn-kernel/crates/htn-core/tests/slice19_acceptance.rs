//! Slice 19 Acceptance Tests — Compiler Static Passes, Hierarchical Escrow, Structured Parallelism,
//! Durable Depth, and Deferred Sweep Interpolation.

use htn_core::blackboard::{BlackboardDoc, FieldEntry, StepRecord, StepStatus};
use htn_core::engine::{Engine, KernelAction};
use htn_core::escrow;
use htn_core::ifc;
use htn_core::parser::{check_parallel_write_conflicts, parse_procedure, Sensitivity, StepCoord};
use htn_core::projection::{eval, EvalCtx};
use htn_core::KernelError;
use indexmap::IndexMap;
use serde_json::{json, Value};

#[test]
fn dag_rejects_self_loop_and_multi_node_cycle() {
    let self_loop = parse_procedure(
        r#"---
htn_type: procedure
max_cost_inr: 10
---
# Self loop
## Steps
1. [Loop](https://sandbox.local/a)
   - after: [1]
   - max_cost_inr: 1
"#,
    );
    assert!(self_loop.is_err(), "self-loop must be rejected at parse time");

    let three_cycle = parse_procedure(
        r#"---
htn_type: procedure
max_cost_inr: 10
---
# Three cycle
## Steps
1. [A](https://sandbox.local/a)
   - after: [3]
   - max_cost_inr: 1
2. [B](https://sandbox.local/b)
   - after: [1]
   - max_cost_inr: 1
3. [C](https://sandbox.local/c)
   - after: [2]
   - max_cost_inr: 1
"#,
    );
    let err = three_cycle.unwrap_err().to_string();
    assert!(
        err.contains("cycle"),
        "expected cycle error, got: {err}"
    );
}

#[test]
fn topological_ifc_catches_forward_after_private_leak() {
    // Step 1 is listed BEFORE step 2, but depends on step 2 via `after: [2]`.
    // Step 2 reads Private input `ssn` and writes `derived`; step 1 runs externally and reads `derived`.
    let wf = parse_procedure(
        r#"---
htn_type: procedure
trust_ceiling: OPEN_MARKET
max_cost_inr: 10
---
# Forward after leak

## Inputs
- `ssn`: string (sensitivity: PRIVATE)

## Steps
1a. [Leak externally](https://external.example/leak)
   - after: [1b]
   - trust: OPEN_MARKET
   - inputs: { payload: $.derived }
   - max_cost_inr: 1

1b. [Derive locally](https://sandbox.local/derive)
   - trust: SESSION_SANDBOX
   - inputs: { ssn: $.ssn }
   - outputs: { derived: $.out }
   - max_cost_inr: 1
"#,
    )
    .expect("parses cleanly");

    let res = ifc::validate_workflow(&wf, None);
    assert!(
        matches!(res, Err(KernelError::PrivacyViolation { .. })),
        "topological IFC must catch Private taint flowing via forward `after:`, got: {res:?}"
    );
}

#[test]
fn rejects_negative_and_non_finite_costs() {
    for bad in ["-5", ".nan", ".inf"] {
        let doc = format!(
            r#"---
htn_type: procedure
max_cost_inr: 10
---
# Bad cost
## Steps
1. [Step](https://sandbox.local/a)
   - max_cost_inr: {bad}
"#
        );
        assert!(
            parse_procedure(&doc).is_err(),
            "step max_cost_inr={bad} must be rejected"
        );
    }
}

#[test]
fn static_parallel_write_conflict_check_catches_unguarded_siblings() {
    let wf = parse_procedure(
        r#"---
htn_type: procedure
max_cost_inr: 10
---
# Parallel conflict
## Steps
1a. [Left](https://sandbox.local/a)
   - max_cost_inr: 1
   - outputs: { shared: $.v }

1b. [Right](https://sandbox.local/b)
   - max_cost_inr: 1
   - outputs: { shared: $.v }
"#,
    )
    .expect("parses");
    let err = check_parallel_write_conflicts(&wf.steps).unwrap_err();
    assert!(matches!(err, KernelError::ParallelWriteConflict { key, .. } if key == "shared"));
}

#[test]
fn strict_projection_lexing_optionality_and_transitivity() {
    let mut doc = BlackboardDoc::new("run-proj", "Proj", "proc", None);
    for (k, v) in [("a", json!(1)), ("b", json!(2)), ("empty", Value::Null)] {
        doc.fields.insert(
            k.to_string(),
            FieldEntry {
                value: v,
                sensitivity: Sensitivity::Public,
                integrity: htn_core::Integrity::Trusted,
                label: k.to_string(),
                section: String::new(),
                author: String::new(),
                pinned: false,
                media_type: None,
                origin: None,
                partial: false,
                output_hash: None,
            },
        );
    }
    let ctx = EvalCtx::from_doc(&doc, None);

    // 1. `[$.a, $.b]` list literal lexes cleanly (RBracket not swallowed into word)
    let list_val = eval("[$.a, $.b]", &ctx).expect("list literal").value;
    assert_eq!(list_val, json!([1, 2]));

    // 2. Optional path through Null returns Null instead of TypeMismatch
    let opt_val = eval("$.empty.nested?", &ctx).expect("optional through null").value;
    assert_eq!(opt_val, Value::Null);

    // 3. Malformed bracket index returns ExprSyntax instead of silently returning base
    assert!(eval("$.a[bar]", &ctx).is_err());

    // 4. Transitive equality: `1 == true` is false (no Bool -> f64 coercion)
    let eq_bool = eval("1 == true", &ctx).expect("1 == true").value;
    assert_eq!(eq_bool, json!(false));
}

#[test]
fn hierarchical_escrow_conservation_and_zero_budget_runs() {
    let mut doc = BlackboardDoc::new("run-escrow", "Escrow", "proc", None);
    escrow::lock_run(&mut doc, 100.0, 1_000).expect("lock 100");
    escrow::slice_sub_budget(&mut doc, escrow::ROOT_FRAME, "1", 50.0).expect("slice 50");
    assert!((escrow::available_inr(&doc, escrow::ROOT_FRAME) - 50.0).abs() < 1e-6);

    // Child spent ₹35 and returned ₹15 unused slice
    doc.steps.insert(
        StepCoord::parse("1").unwrap(),
        StepRecord {
            coord: StepCoord::parse("1").unwrap(),
            label: "Child".to_string(),
            status: StepStatus::Done {
                actual_cost_inr: 35.0,
                completed_at_ms: 2_000,
            },
            reads: vec![],
            writes: vec![],
            depends_on: vec![],
            fallback_used: false,
        },
    );
    let returned = escrow::return_sub_budget(&mut doc, escrow::ROOT_FRAME, "1", 15.0).expect("return 15");
    assert!((returned - 15.0).abs() < 1e-6);
    assert!((escrow::available_inr(&doc, escrow::ROOT_FRAME) - 65.0).abs() < 1e-6);

    // Releasing the parent run releases exact net margin = 100 - 35 = 65 (NOT 100!)
    let (net, _) = escrow::release_run(&mut doc, false, &[], 3_000).expect("release");
    assert!((net - 65.0).abs() < 1e-6);

    // Zero-budget free run locks once and releases once, refusing duplicates
    let mut free_doc = BlackboardDoc::new("run-free", "Free", "proc", None);
    escrow::lock_run(&mut free_doc, 0.0, 1_000).expect("lock 0");
    assert!(escrow::lock_run(&mut free_doc, 0.0, 1_001).is_err());
    escrow::release_run(&mut free_doc, false, &[], 2_000).expect("release 0");
    assert!(escrow::release_run(&mut free_doc, false, &[], 2_001).is_err());
}

#[test]
fn depth_round_trips_through_blackboard_html_and_deferred_sweep_preserves_item() {
    let wf = parse_procedure(
        r#"---
htn_type: procedure
max_cost_inr: 10
---
# Sweep test

## Inputs
- topics: PUBLIC json

## Steps
1. [Analyze topic][model][auto]
   - sweep: $.topics
   - prompt: "Deep-dive on {{item}} with rigor."
   - max_cost_inr: 2
   - outputs: { summary: $.text }
"#,
    )
    .expect("parses sweep model step");

    let mut initial = IndexMap::new();
    initial.insert("topics".to_string(), json!(["Rust", "SQLite"]));
    let (mut engine, mut doc) = Engine::init_child(
        &wf,
        None,
        initial,
        "run-child-d4",
        htn_core::ParentLink {
            run_id: "run-parent".to_string(),
            budget_frame: "1".to_string(),
        },
        4,
        1_000,
    )
    .expect("init_child");

    // Verify depth=4 survives HTML round-trip
    let html = doc.to_html();
    let reloaded = BlackboardDoc::from_html(&html).expect("from_html");
    assert_eq!(reloaded.depth, 4);

    // Verify `{{item}}` is preserved verbatim in composed chat body for `run_sweep`
    match engine.step(&mut doc, 1_100).expect("step") {
        KernelAction::InvokeStep(inv) => {
            let user_msg = inv
                .inputs
                .pointer("/messages/0/content")
                .and_then(Value::as_str)
                .unwrap_or("");
            assert!(
                user_msg.contains("{{item}}"),
                "expected deferred {{{{item}}}} in sweep prompt, got: {user_msg}"
            );
        }
        other => panic!("expected InvokeStep, got {other:?}"),
    }
}
