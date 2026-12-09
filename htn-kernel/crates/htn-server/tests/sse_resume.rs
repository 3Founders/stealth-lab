//! The room's live stream, resumable (docs/blinkit/slice02spec.md §3.1, §3.2, §5 tests 1–3).
//!
//! The event id IS the revision, and a reconnect says `Last-Event-ID: N` to ask for "what came after N". The
//! window is bounded per run, so a cursor the window no longer covers falls back to ONE `snapshot` — never silence.
//! A finished run sends its snapshot, then `done`, and the stream ends so the client stops reconnecting.
//!
//! These tests speak to the ring and to the frame directly; the HTTP route is the same code path plus `load_room`
//! and `authorize`, which `execution_room_e2e.rs` already covers for every other room route.

use serde_json::json;
use htn_server::{event_id, EventRing, RunEvent};

fn event(run: &str, revision: u32, kind: &str) -> RunEvent {
    RunEvent {
        kind: kind.to_string(),
        run_id: run.to_string(),
        revision,
        status: "RUNNING".to_string(),
        detail: json!({ "revision": revision }),
    }
}

#[test]
fn the_event_id_is_the_revision() {
    let e = event("run-a", 7, "revision_updated");
    assert_eq!(event_id(&e), "7");
}

#[test]
fn a_reconnect_gets_only_what_came_after_its_cursor() {
    let mut ring = EventRing::default();
    for revision in 1..=5 {
        ring.record(event("run-a", revision, "revision_updated"));
    }
    let replayed: Vec<u32> = ring.replay("run-a", 5).iter().map(|e| e.revision).collect();
    assert!(replayed.is_empty(), "nothing after 5 yet");
    ring.record(event("run-a", 6, "revision_updated"));
    ring.record(event("run-a", 7, "step_status_changed"));
    let replayed: Vec<u32> = ring.replay("run-a", 5).iter().map(|e| e.revision).collect();
    assert_eq!(replayed, vec![6, 7], "6 and 7 only: 1..5 are never re-sent");
}

#[test]
fn the_window_is_bounded_and_evicts_the_oldest_first() {
    let mut ring = EventRing::default();
    for revision in 1..=300 {
        ring.record(event("run-a", revision, "revision_updated"));
    }
    let kept: Vec<u32> = ring.replay("run-a", 0).iter().map(|e| e.revision).collect();
    assert_eq!(kept.len(), 256, "256 events per run, whatever the run's length");
    assert_eq!(kept.first(), Some(&45), "the oldest were evicted");
    assert_eq!(kept.last(), Some(&300));
}

#[test]
fn a_cursor_older_than_the_window_is_a_gap_the_ring_can_report() {
    let mut ring = EventRing::default();
    for revision in 1..=300 {
        ring.record(event("run-a", revision, "revision_updated"));
    }
    // 1 was evicted with the rest of the first 44: nothing at or after it is contiguous with it.
    let held = ring.replay("run-a", 1);
    assert!(held.iter().all(|e| e.revision > 1));
    assert!(
        held.iter().map(|e| e.revision).min() != Some(2),
        "the caller sees 45 as the oldest, which does not continue from 1, so it sends a snapshot"
    );
}

#[test]
fn runs_are_kept_apart() {
    let mut ring = EventRing::default();
    ring.record(event("run-a", 1, "revision_updated"));
    ring.record(event("run-b", 9, "revision_updated"));
    assert_eq!(ring.replay("run-a", 0).len(), 1);
    assert_eq!(ring.replay("run-b", 0).len(), 1);
    assert_eq!(ring.replay("run-b", 0)[0].revision, 9);
}

#[test]
fn a_finished_run_is_dropped_rather_than_leaked() {
    let mut ring = EventRing::default();
    ring.record(event("run-a", 1, "revision_updated"));
    ring.record(event("run-a", 2, "done"));
    assert!(!ring.holds("run-a"), "a terminal run holds no window: it is never replayed again");
}
