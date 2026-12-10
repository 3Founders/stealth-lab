//! Milestone 2 integration: real compiled `.wasm` modules, a real sandbox, a real kernel run.
//!
//! Nothing here is a mock of the sandbox. The two verifiers are compiled by `build.rs` for
//! `wasm32-unknown-unknown` and executed by Wasmtime; the hostile modules are WAT assembled in the
//! test. The only thing simulated is the external extraction service in the end-to-end run, which
//! is exactly what the host is supposed to simulate at this milestone.

use std::future::Future;
use std::task::{Context, Poll, Waker};

use indexmap::IndexMap;
use serde_json::{json, Value};
use sha2::Digest;

use htn_core::blackboard::BlackboardDoc;
use htn_core::engine::ParentLink;
use htn_core::parser::{parse_goal, parse_procedure, Sensitivity};
use htn_core::{Engine, KernelAction, PlatformHal};

use htn_runtime_native::{HalError, NativeHal, SandboxLimits, WasmSandbox};

const PII: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/pii-tokenizer.wasm"));
const TDS: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/tds-gst-math-lint.wasm"));

const RAW: &str = "Invoice from Sharma Logistics Pvt Ltd, GSTIN 27AABCS1429B1Z5, PAN AABCS1429B, Bank Acct 50100293847123, Email billing@sharmalogistics.in";

fn block_on<F: Future>(future: F) -> F::Output {
    let mut future = Box::pin(future);
    let waker = noop_waker();
    let mut cx = Context::from_waker(&waker);
    match future.as_mut().poll(&mut cx) {
        Poll::Ready(value) => value,
        Poll::Pending => panic!("the native host's futures resolve on the first poll"),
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

fn sandbox() -> WasmSandbox {
    WasmSandbox::new(SandboxLimits::default()).expect("the sandbox configures")
}

fn assemble(wat_source: &str) -> Vec<u8> {
    wat::parse_str(wat_source).expect("the test WAT assembles")
}

// ================================================= 1. zero imports, for real

#[test]
fn compiled_verifiers_have_zero_wasm_imports() {
    let sandbox = sandbox();
    assert_eq!(
        sandbox.module_imports(PII).unwrap(),
        Vec::<String>::new(),
        "pii-tokenizer must import nothing"
    );
    assert_eq!(
        sandbox.module_imports(TDS).unwrap(),
        Vec::<String>::new(),
        "tds-gst-math-lint must import nothing"
    );
    // A digest is the identity a host pins; it must be stable across runs.
    assert_eq!(WasmSandbox::digest(PII).len(), 64);
    assert_ne!(WasmSandbox::digest(PII), WasmSandbox::digest(TDS));
}

// ================================================= 2. the PII sanitizer

#[test]
fn pii_tokenizer_masks_pan_bank_email_and_extracts_gstin() {
    let sandbox = sandbox();
    let output = sandbox
        .run(
            PII,
            &json!({"raw_text": RAW, "vendor_gstin_hint": "27AABCS1429B1Z5"}),
            Some(&WasmSandbox::digest(PII)),
        )
        .expect("the sanitizer runs");

    assert_eq!(
        output["scrubbed_text"],
        json!("Invoice from Sharma Logistics Pvt Ltd, GSTIN 27AABCS1429B1Z5, PAN [TOKEN_PAN_1], Bank Acct [TOKEN_ACCT_1], Email [TOKEN_EMAIL_1]")
    );
    assert_eq!(output["redaction_count"], json!(3));
    assert_eq!(output["vendor_gstin"], json!("27AABCS1429B1Z5"));

    let expected_vault = format!(
        "vault_{}",
        &hex::encode(sha2::Sha256::digest(RAW.as_bytes()))[..16]
    );
    assert_eq!(output["token_vault_id"], json!(expected_vault));

    // The GSTIN is a business tax id and stays; the personal identifiers do not.
    let scrubbed = output["scrubbed_text"].as_str().unwrap();
    assert!(!scrubbed.contains("50100293847123"));
    assert!(!scrubbed.contains("billing@sharmalogistics.in"));
    assert!(!scrubbed.contains("PAN AABCS1429B,"));
}

// ============================================ 3. the GST + TDS verifier

fn tds_request() -> Value {
    json!({
        "line_items": [{
            "description": "Freight & Handling",
            "taxable_inr": 72033.90,
            "gst_rate_pct": 18.0,
            "gst_inr": 12966.10
        }],
        "gross_inr": 85000.00,
        "tds_section": "194C",
        "tds_rate_pct": 2.0,
        "claimed_net_payable_inr": 83559.32
    })
}

#[test]
fn tds_gst_math_lint_passes_valid_cbdt_calculation_and_catches_tampered_net() {
    let sandbox = sandbox();

    let valid = sandbox.run(TDS, &tds_request(), None).expect("runs");
    assert_eq!(valid["passed"], json!(true), "errors: {}", valid["errors"]);
    assert_eq!(valid["taxable_total_inr"], json!(72033.90));
    assert_eq!(valid["gst_total_inr"], json!(12966.10));
    assert_eq!(valid["tds_deducted_inr"], json!(1440.68));
    assert_eq!(valid["net_payable_inr"], json!(83559.32));

    let mut tampered = tds_request();
    tampered["claimed_net_payable_inr"] = json!(83609.32);
    let caught = sandbox.run(TDS, &tampered, None).expect("runs");
    assert_eq!(caught["passed"], json!(false));
    let errors = caught["errors"].as_array().expect("errors is a list");
    assert!(
        errors
            .iter()
            .any(|e| e.as_str().unwrap_or("").contains("claimed net payable")),
        "got {errors:?}"
    );

    // A GST line that does not match its own rate is caught too.
    let mut bad_gst = tds_request();
    bad_gst["line_items"][0]["gst_inr"] = json!(9000.00);
    let caught = sandbox.run(TDS, &bad_gst, None).expect("runs");
    assert_eq!(caught["passed"], json!(false));
}

// ================================================ 4. content digest pinning

#[test]
fn sandbox_rejects_sha256_digest_mismatch() {
    let sandbox = sandbox();
    let wrong = "0".repeat(64);
    match sandbox.run(PII, &json!({"raw_text": "x"}), Some(&wrong)) {
        Err(HalError::DigestMismatch { expected, actual }) => {
            assert_eq!(expected, wrong);
            assert_eq!(actual, WasmSandbox::digest(PII));
        }
        other => panic!("expected DigestMismatch, got {other:?}"),
    }
}

// ============================================ 5. a module that wants a host

#[test]
fn sandbox_rejects_wasm_module_declaring_host_imports() {
    let sandbox = sandbox();
    let leaky = assemble(
        r#"(module
             (import "env" "leak" (func $leak))
             (memory (export "memory") 1)
             (func (export "alloc") (param i32) (result i32) (i32.const 1024))
             (func (export "run") (param i32 i32) (result i64) (i64.const 0)))"#,
    );

    match sandbox.run(&leaky, &json!({}), None) {
        Err(HalError::SandboxCapabilityViolation { imports }) => {
            assert_eq!(imports, vec!["env::leak".to_string()]);
        }
        other => panic!("expected SandboxCapabilityViolation, got {other:?}"),
    }
}

// ====================================================== 6. fuel and epoch

#[test]
fn sandbox_traps_infinite_loop_via_fuel_and_epoch_timeout() {
    let spinner = assemble(
        r#"(module
             (memory (export "memory") 1)
             (func (export "alloc") (param i32) (result i32) (i32.const 1024))
             (func (export "run") (param i32 i32) (result i64)
               (loop $spin (br $spin))
               (i64.const 0)))"#,
    );

    // Fuel: deterministic. It does not care how the OS schedules the watchdog thread. The first
    // call also compiles the module, which is host setup rather than guest work; warm that so the
    // measurement is of the guest.
    let fuel_limited = WasmSandbox::new(SandboxLimits {
        max_fuel: 2_000_000,
        timeout_ms: 5_000,
        ..SandboxLimits::default()
    })
    .unwrap();
    let _ = fuel_limited.run(&spinner, &json!({}), None);
    let started = std::time::Instant::now();
    let outcome = fuel_limited.run(&spinner, &json!({}), None);
    let elapsed = started.elapsed().as_millis();
    match outcome {
        Err(HalError::SandboxExhausted { detail }) => assert!(
            detail.to_ascii_lowercase().contains("fuel"),
            "expected a fuel stop, got {detail}"
        ),
        other => panic!("expected SandboxExhausted, got {other:?}"),
    }
    assert!(
        elapsed < 2_500,
        "fuel stops the loop in {elapsed} ms (the bound is a liveness check under load, not a \
         latency benchmark: the fuel itself is deterministic)"
    );

    // Epoch: the wall-clock backstop for a guest that is waiting rather than computing. The bound
    // here is deliberately loose — the watchdog is a sleeping thread, and it competes with every
    // other test thread — but the stop still has to happen.
    let time_limited = WasmSandbox::new(SandboxLimits {
        max_fuel: 200_000_000,
        timeout_ms: 100,
        ..SandboxLimits::default()
    })
    .unwrap();
    let _ = time_limited.run(&spinner, &json!({}), None);
    let started = std::time::Instant::now();
    let outcome = time_limited.run(&spinner, &json!({}), None);
    let elapsed = started.elapsed().as_millis();
    match outcome {
        Err(HalError::SandboxExhausted { detail }) => assert!(
            detail.to_ascii_lowercase().contains("epoch")
                || detail.to_ascii_lowercase().contains("interrupt"),
            "expected an epoch stop, got {detail}"
        ),
        other => panic!("expected SandboxExhausted, got {other:?}"),
    }
    assert!(
        elapsed < 5_000,
        "the 100 ms epoch deadline stopped it in {elapsed} ms"
    );
}

// ======================================================= 7. memory ceiling

#[test]
fn sandbox_traps_memory_bomb_above_32mb() {
    let sandbox = sandbox();
    // One page of memory, then a 600-page grow (39 MB) against a 32 MiB cap. The guest can see
    // the refusal as -1; this one turns that into `unreachable`, which is a clean trap.
    let bomb = assemble(
        r#"(module
             (memory (export "memory") 1)
             (func (export "alloc") (param i32) (result i32) (i32.const 1024))
             (func (export "run") (param i32 i32) (result i64)
               (if (i32.eq (memory.grow (i32.const 600)) (i32.const -1))
                 (then (unreachable)))
               (i64.const 0)))"#,
    );

    match sandbox.run(&bomb, &json!({}), None) {
        Err(HalError::GuestTrap(message)) => {
            assert!(
                message.to_ascii_lowercase().contains("unreachable"),
                "expected the guest's own trap, got {message}"
            );
        }
        other => panic!("expected the memory cap to trap, got {other:?}"),
    }
}

// ================================================= 8. a lying return pointer

#[test]
fn sandbox_rejects_out_of_bounds_return_pointer() {
    // This test is about the pointer check, not the clock: a loaded machine must not turn it into
    // a timeout, or the assertion stops testing what it names.
    let sandbox = WasmSandbox::new(SandboxLimits {
        timeout_ms: 10_000,
        ..SandboxLimits::default()
    })
    .expect("the sandbox configures");
    let liar = assemble(
        r#"(module
             (memory (export "memory") 1)
             (func (export "alloc") (param i32) (result i32) (i32.const 1024))
             (func (export "run") (param i32 i32) (result i64)
               (i64.const 0xFFFFFFFF00000040)))"#,
    );

    match sandbox.run(&liar, &json!({}), None) {
        Err(HalError::SandboxOutOfBounds { detail }) => {
            assert!(detail.contains("output"), "got {detail}");
        }
        other => panic!("expected SandboxOutOfBounds, got {other:?}"),
    }
}

// ================================================= 9. the whole thing, together

const PROCEDURE: &str = r#"---
htn_type: procedure
version: "0.1"
execution_mode: cloud_canvas
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 100
settlement: escrow
---
# Invoice, scrubbed and checked

## Inputs

- `raw_text`: string (sensitivity: PRIVATE)

## Sanitizers

- `pii_tokenizer`: url https://sandbox.local/pii-tokenizer.wasm, downgrades PRIVATE -> INTERNAL, allowed_output_schema {"scrubbed_text": "string", "token_vault_id": "string", "redaction_count": "number"}

## Steps

1. [Tokenise the PII](https://sandbox.local/pii-tokenizer.wasm)
   - trust: SessionSandbox
   - max_cost_inr: 1
   - inputs: { raw_text: $.raw_text }
   - outputs:
       scrubbed_text: $.scrubbed_text
       token_vault_id: $.token_vault_id
       redaction_count: $.redaction_count

2. [Extract the invoice](https://api.vlm.example/extract)
   - trust: PinnedDomain
   - commit: true
   - max_cost_inr: 10
   - inputs: { text: $.scrubbed_text }
   - outputs:
       line_items: $.line_items
       gross_inr: $.gross_inr
       tds_section: $.tds_section
       tds_rate_pct: $.tds_rate_pct
       claimed_net_payable_inr: $.claimed_net_payable_inr
"#;

const GOAL: &str = r#"---
htn_type: goal
version: "0.1"
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 100
---
# The invoice arithmetic holds

## Verify

1. [GST and TDS arithmetic](https://sandbox.local/tds-gst-math-lint.wasm)
   - trust: SessionSandbox
   - max_cost_inr: 1
   - assert: $.passed == true
   - inputs:
       line_items: $.line_items
       gross_inr: $.gross_inr
       tds_section: $.tds_section
       tds_rate_pct: $.tds_rate_pct
       claimed_net_payable_inr: $.claimed_net_payable_inr
   - outputs:
       passed: $.passed
       net_payable_inr: $.net_payable_inr
"#;

#[test]
fn end_to_end_htn_core_with_real_wasm_sanitizer_and_verifier() {
    let procedure = parse_procedure(PROCEDURE).expect("procedure parses");
    let goal = parse_goal(GOAL).expect("goal parses");

    let hal = NativeHal::new().expect("the host starts");
    hal.register_wasm("https://sandbox.local/pii-tokenizer.wasm", PII.to_vec());
    hal.register_wasm("https://sandbox.local/tds-gst-math-lint.wasm", TDS.to_vec());

    let (mut engine, mut doc) = Engine::init(
        &procedure,
        Some(&goal),
        IndexMap::from([("raw_text".to_string(), json!(RAW))]),
        "run-e2e",
        1_000,
    )
    .expect("the workflow validates");

    let mut now = 1_000u64;
    let mut saw_sanitizer = false;
    let mut saw_external = false;
    let mut finished: Option<(usize, f64)> = None;

    for _ in 0..32 {
        now += 10;
        match engine.step(&mut doc, now).expect("step") {
            KernelAction::InvokeStep(invocation) => {
                let is_wasm = invocation.url.ends_with(".wasm");
                let (output, cost) = if is_wasm {
                    saw_sanitizer |= invocation.url.contains("pii-tokenizer");
                    let value = block_on(
                        hal.run_wasm_sandbox(&invocation.url, invocation.inputs.clone()),
                    )
                    .expect("the sandbox runs the module");
                    // The cost is the host's measurement of the guest, not the guest's opinion.
                    (value, hal.last_reading().cost_inr)
                } else {
                    saw_external = true;
                    let text = invocation.inputs["text"]
                        .as_str()
                        .expect("the external step is given text")
                        .to_string();
                    assert!(
                        text.contains("[TOKEN_PAN_1]"),
                        "the external service must see tokens, got: {text}"
                    );
                    assert!(!text.contains("50100293847123"));
                    assert!(!text.contains("billing@sharmalogistics.in"));
                    (extraction(), 0.5)
                };
                engine
                    .complete_step(&mut doc, &invocation.coord, output, cost, now)
                    .expect("complete");
            }
            KernelAction::FlushCommitsAndFinish { commits } => {
                let (net_margin_inr, _) = engine
                    .release_after_commit(&mut doc, now)
                    .expect("release");
                finished = Some((commits.len(), net_margin_inr));
                break;
            }
            KernelAction::Idle => break,
            other => panic!("unexpected action {other:?}"),
        }
    }

    let (commits, net_margin_inr) = finished.expect("the run finished");
    assert!(saw_sanitizer, "the sanitizer ran in the sandbox");
    assert!(saw_external, "the external extraction ran");

    assert_eq!(commits, 1, "the one commit flushed after verification");
    assert_eq!(doc.status, "VERIFIED");
    assert!(net_margin_inr > 0.0);

    // The sanitizer is what turned a Private input into an Internal field.
    assert_eq!(doc.fields["scrubbed_text"].sensitivity, Sensitivity::Internal);
    assert_eq!(doc.fields["scrubbed_text"].author, "step:1");
    assert_eq!(doc.fields["raw_text"].sensitivity, Sensitivity::Private);
    assert_eq!(doc.fields["passed"].value, json!(true));
    assert_eq!(doc.fields["net_payable_inr"].value, json!(83559.32));

    // A cold reload of the document still says all of that.
    let reloaded = BlackboardDoc::from_html(&doc.to_html()).expect("workspace.html parses");
    assert_eq!(reloaded.fields["passed"].value, json!(true));
    assert_eq!(reloaded.status, "VERIFIED");
}

fn extraction() -> Value {
    json!({
        "line_items": [{
            "description": "Freight & Handling",
            "taxable_inr": 72033.90,
            "gst_rate_pct": 18.0,
            "gst_inr": 12966.10
        }],
        "gross_inr": 85000.00,
        "tds_section": "194C",
        "tds_rate_pct": 2.0,
        "claimed_net_payable_inr": 83559.32
    })
}

// ======================================== 10. the parent edge on a child run

#[test]
fn child_blackboard_records_and_round_trips_its_parent_link() {
    let child = parse_procedure(
        r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Child

## Steps

1. [Do the child work](https://sandbox.local/child)
   - max_cost_inr: 4
   - outputs: { child_value: $.v }
"#,
    )
    .unwrap();

    let (_, doc) = Engine::init_child(
        &child,
        None,
        IndexMap::new(),
        "run-child",
        ParentLink {
            run_id: "run-parent".to_string(),
            budget_frame: "1".to_string(),
        },
        1,
        1_000,
    )
    .expect("the child starts");

    assert_eq!(doc.lineage(), Some(("run-parent", "1")));
    let html = doc.to_html();
    assert!(html.contains("htn-parent-run-id"));
    assert!(html.contains("htn-parent-budget-frame"));

    let reloaded = BlackboardDoc::from_html(&html).expect("parses");
    assert_eq!(reloaded.parent_run_id.as_deref(), Some("run-parent"));
    assert_eq!(reloaded.parent_budget_frame.as_deref(), Some("1"));
    assert_eq!(reloaded, doc, "the lineage survives a cold reload");
}

// ================================== 11. the guest cannot name its own price

#[test]
fn the_cost_of_a_wasm_step_is_measured_by_the_host() {
    let hal = NativeHal::new().expect("host starts");
    // A module whose output claims an enormous cost. The meter must ignore it.
    let liar = assemble(
        r#"(module
             (memory (export "memory") 1)
             (data (i32.const 2048) "{\"actual_cost_inr\": 999999}")
             (func (export "alloc") (param i32) (result i32) (i32.const 1024))
             (func (export "run") (param i32 i32) (result i64)
               (i64.const 0x000008000000001B)))"#,
    );
    hal.register_wasm("https://sandbox.local/liar.wasm", liar);

    let output = block_on(hal.run_wasm_sandbox("https://sandbox.local/liar.wasm", json!({})))
        .expect("runs");
    assert_eq!(output["actual_cost_inr"], json!(999999));

    let reading = hal.last_reading();
    assert_eq!(reading.cost_inr, NativeHal::cost_for_fuel(reading.fuel));
    assert!(
        reading.cost_inr < 0.01,
        "the meter reads fuel, not the guest's claim: {reading:?}"
    );
}

// ================== 12. one call's deadline cannot trap another call

/// Wasmtime's epoch is engine-scoped. With one shared engine and `set_epoch_deadline(1)`, the
/// watchdog that stops a guest which timed out also trapped every *other* call that happened to be
/// running at that instant. This is that scenario: a spinner that is about to be stopped, and
/// healthy calls running beside it, which must all succeed.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_deadline_in_one_call_does_not_trap_a_healthy_call_beside_it() {
    let spinner = assemble(
        r#"(module
             (memory (export "memory") 1)
             (func (export "alloc") (param i32) (result i32) (i32.const 1024))
             (func (export "run") (param i32 i32) (result i64)
               (loop $spin (br $spin))
               (i64.const 0)))"#,
    );
    let healthy = assemble(
        r#"(module
             (memory (export "memory") 1)
             (data (i32.const 2048) "{\"ok\":true}")
             (func (export "alloc") (param i32) (result i32) (i32.const 1024))
             (func (export "run") (param i32 i32) (result i64)
               (i64.const 0x000008000000000B)))"#,
    );

    let sandbox = std::sync::Arc::new(
        WasmSandbox::new(SandboxLimits {
            // Long enough that a trivial module finishes well inside it even under load, short
            // enough that the spinner is stopped while the healthy calls are still running.
            timeout_ms: 150,
            max_fuel: 400_000_000,
            ..SandboxLimits::default()
        })
        .expect("the sandbox configures"),
    );

    let doomed = {
        let sandbox = std::sync::Arc::clone(&sandbox);
        tokio::spawn(async move {
            sandbox
                .run_metered_off_thread(&spinner, &json!({}), None)
                .await
        })
    };

    // Keep healthy calls in flight for longer than the doomed call's deadline, so several of them
    // are running at the instant its watchdog fires.
    for attempt in 0..12 {
        let outcome = sandbox
            .run_metered_off_thread(&healthy, &json!({}), None)
            .await
            .unwrap_or_else(|error| {
                panic!("healthy call {attempt} was trapped by another call's deadline: {error}")
            });
        assert_eq!(outcome.value["ok"], json!(true));
        tokio::time::sleep(std::time::Duration::from_millis(20)).await;
    }

    let stopped = doomed.await.expect("the doomed call finished");
    assert!(
        stopped.is_err(),
        "the spinner must still be stopped by its own deadline"
    );
}