//! Money and step-life rules the kernel has to get right under retries (S07 §3A.1).
//!
//! Each of these is a way a run could charge twice, refund twice, or lose the money it had already held: a `NaN`
//! slipping past a `>` comparison, a completion that errors after reserving, a second rollback, a step completed
//! twice. They are unit tests because each rule is a few lines and the failure is arithmetic, not a room.

use htn_core::escrow::{self, EscrowEvent};
use htn_core::parser::{parse_procedure, StepCoord};
use htn_core::{Engine, KernelError};

fn coord(raw: &str) -> StepCoord {
    StepCoord::parse(raw).expect("a coordinate")
}

fn engine_with(step: &str) -> (Engine, htn_core::BlackboardDoc) {
    let text = format!(
        "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 10\n---\n# T\n\n## Steps\n\n{step}"
    );
    let workflow = parse_procedure(&text).expect("parses");
    Engine::init(&workflow, None, Default::default(), "run-1", 1).expect("initialises")
}

#[test]
fn a_nan_or_negative_reservation_is_refused() {
    let (_, mut doc) = engine_with(
        "1. [a](https://api.example/x)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n",
    );
    for bad in [f64::NAN, f64::INFINITY, -0.5] {
        let error = escrow::reserve_step(&mut doc, "f", &coord("1"), bad).expect_err("refused");
        assert!(matches!(error, KernelError::Pricing(_)), "{bad} was accepted");
    }
    // Nothing was recorded for a refused amount.
    assert!(escrow::active_reservation(&doc, "f", &coord("1")).is_none());
}

#[test]
fn a_nan_or_negative_settlement_is_refused() {
    let (engine, mut doc) = engine_with(
        "1. [a](https://api.example/x)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n",
    );
    doc.escrow_events.push(EscrowEvent::RunLocked { total_inr: 5.0, at_ms: 1 });
    escrow::reserve_step(&mut doc, &engine.frame_id, &coord("1"), 1.0).expect("reserved");
    for bad in [f64::NAN, -1.0] {
        let error = escrow::settle_step(&mut doc, &engine.frame_id, &coord("1"), bad, "step:1").expect_err("refused");
        assert!(matches!(error, KernelError::Pricing(_)), "{bad} was accepted");
    }
    // The hold is still there: a refused settlement does not silently drop it.
    assert_eq!(escrow::active_reservation(&doc, &engine.frame_id, &coord("1")), Some(1.0));
}

#[test]
fn a_second_rollback_refunds_nothing() {
    let (_, mut doc) = engine_with(
        "1. [a](https://api.example/x)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n",
    );
    doc.escrow_events.push(EscrowEvent::RunLocked { total_inr: 5.0, at_ms: 1 });

    let first = escrow::rollback_and_refund(&mut doc, "failed", 2).expect("first refund");
    let second = escrow::rollback_and_refund(&mut doc, "failed again", 3).expect("second is a no-op");

    assert!(first > 0.0);
    assert_eq!(second, 0.0, "a second rollback must not refund again");
    let refunds = doc
        .escrow_events
        .iter()
        .filter(|event| matches!(event, EscrowEvent::RunRefunded { .. }))
        .count();
    assert_eq!(refunds, 1, "one refund event, however many callers");
}

#[test]
fn a_step_cannot_be_completed_twice() {
    let (mut engine, mut doc) = engine_with(
        "1. [a](https://api.example/x)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - outputs: { ok: $.ok }\n",
    );
    engine
        .complete_step(&mut doc, &coord("1"), serde_json::json!({"ok": true}), 0.5, 2)
        .expect("first completion");

    let again = engine.complete_step(&mut doc, &coord("1"), serde_json::json!({"ok": true}), 0.5, 3);
    assert!(
        matches!(again, Err(KernelError::IllegalTransition { .. })),
        "a second completion would settle the cost twice: {again:?}"
    );
}

