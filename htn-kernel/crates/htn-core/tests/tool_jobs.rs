//! A parked async tool job keeps its money and can be failed without charging (S10 §3.2).
//!
//! The room-level test proves the wiring; this proves the escrow rule underneath it: suspending a
//! step must not release its hold (the tool may still be rendering), and failing it afterwards must
//! release the hold and refund the run exactly once.

use htn_core::escrow::{self, EscrowEvent};
use htn_core::parser::{parse_procedure, StepCoord};
use htn_core::Engine;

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
fn a_paused_tool_job_keeps_its_reservation_until_it_resolves() {
    let (mut engine, mut doc) = engine_with(
        "1. [Render](tool://explee/render)\n   - trust: PinnedDomain\n   - max_cost_inr: 5\n",
    );
    // The host reserved the step before dispatching it, the way `prepare` does.
    escrow::reserve_step(&mut doc, "0", &coord("1"), 5.0).expect("reserved");
    assert_eq!(escrow::active_reservation(&doc, "0", &coord("1")), Some(5.0));

    // Parking the job suspends the step. The hold must survive: the render may still be running, and
    // releasing it here would let the parent spend money already promised to the tool.
    engine
        .suspend_step(
            &mut doc,
            &coord("1"),
            "tool:job-42".to_string(),
            Some(1_000),
            10,
        )
        .expect("suspended");
    assert_eq!(
        escrow::active_reservation(&doc, "0", &coord("1")),
        Some(5.0),
        "a paused job keeps its hold"
    );

    // A failed job releases the hold and refunds the run, once.
    let action = engine
        .fail_step(&mut doc, &coord("1"), "TOOL_JOB_FAILED", "the render failed", 20)
        .expect("fails");
    assert!(action.is_some(), "the run rolls back");
    assert!(escrow::active_reservation(&doc, "0", &coord("1")).is_none());
    assert_eq!(escrow::refunded_inr(&doc), 10.0);
    let refunds = doc
        .escrow_events
        .iter()
        .filter(|event| matches!(event, EscrowEvent::RunRefunded { .. }))
        .count();
    assert_eq!(refunds, 1, "one refund, even though the step is failed once");
}

#[test]
fn a_resumed_tool_job_settles_against_its_hold() {
    let (mut engine, mut doc) = engine_with(
        "1. [Render](tool://explee/render)\n   - trust: PinnedDomain\n   - max_cost_inr: 5\n   \
         - outputs: { video: $.video_url }\n",
    );
    escrow::reserve_step(&mut doc, "0", &coord("1"), 5.0).expect("reserved");
    engine
        .suspend_step(&mut doc, &coord("1"), "tool:job-7".to_string(), None, 10)
        .expect("suspended");
    // The callback's answer is the step's raw output, and completing it settles the hold at what the
    // tool actually charged (here 0, because the bridge charges in `tool_calls`).
    engine
        .resume_human(
            &mut doc,
            &coord("1"),
            "tool:job-7",
            serde_json::json!({ "video_url": "https://cdn.example/v.mp4" }),
            20,
        )
        .expect("resumed");
    assert_eq!(doc.fields["video"].value, serde_json::json!("https://cdn.example/v.mp4"));
    assert!(escrow::active_reservation(&doc, "0", &coord("1")).is_none());
    assert_eq!(escrow::settled_inr(&doc), 0.0);
}
