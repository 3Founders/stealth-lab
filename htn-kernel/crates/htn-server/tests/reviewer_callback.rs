//! A reviewer may answer a human step, and may not edit the room (S06 §3.1, prepared here).
//!
//! S06 hands a paused step to an expert who is not the buyer. The kernel already has the two halves of that
//! permission — `way_run_acl` carries the role, and `authorize` reads it — but nothing proved which verbs a reviewer
//! gets. The line is deliberate: answering the question the step is waiting for is the job; changing the blackboard
//! the answer is checked against is not. A reviewer who could edit a field could make their own answer true.
//!
//! The *claim* half of the rule (`claimed_by = subject AND status = 'claimed'` for this coord) needs a `human_jobs`
//! row, which only Postgres has, so it is covered by `pg_rooms.rs::a_human_pause_opens_a_review_job_and_reports_its_claim`
//! and the SQLite store's `human_job_claim` answering `None` is what keeps these tests on the ACL alone.

use std::time::Duration;

use htn_server::db::RoomRole;
use htn_server::room_worker::WorkerConfig;
use serde_json::{json, Value};

const TOKEN: &str = "shared-secret";

fn client() -> reqwest::Client {
    reqwest::Client::builder()
        .timeout(Duration::from_secs(30))
        .build()
        .expect("client")
}

async fn send(
    base: &str,
    method: reqwest::Method,
    path: &str,
    subject: &str,
    body: Option<Value>,
) -> (reqwest::StatusCode, Value) {
    let mut request = client()
        .request(method, format!("{base}{path}"))
        .header("x-htn-internal-token", TOKEN)
        .header("x-htn-subject", subject);
    if let Some(body) = body {
        request = request.json(&body);
    }
    let response = request.send().await.expect("the request goes out");
    let status = response.status();
    let body = response.json().await.unwrap_or(Value::Null);
    (status, body)
}

async fn start() -> (htn_server::Server, tempfile::TempDir) {
    let dir = tempfile::tempdir().unwrap();
    let mut config = htn_server::ServerConfig::new(dir.path().join("reviewer.sqlite"));
    config.internal_token = Some(TOKEN.to_string());
    config.workers = WorkerConfig {
        workers: 1,
        lease_ms: 5_000,
        poll_ms: 10,
        poll_backoff_ms: 20,
        max_transitions: 256,
        max_claim_attempts: 8,
    };
    let server = htn_server::Server::start(config).await.expect("the server starts");
    (server, dir)
}

fn procedure() -> String {
    "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 10\n---\n\
     # A reviewed Way\n\n## Steps\n\n\
     1. [Check the invoice](htn://human/review)\n   - trust: SessionSandbox\n   - max_cost_inr: 1\n   \
     - outputs: { approved: $.approved }\n"
        .to_string()
}

/// The room's suspended step, read the way a client reads it.
async fn suspended(base: &str, room_id: &str) -> Value {
    for _ in 0..1_000 {
        let (_, room) = send(base, reqwest::Method::GET, &format!("/api/rooms/{room_id}"), "alice", None).await;
        if room["room_status"] == json!("SUSPENDED") {
            return room;
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    panic!("the room never suspended");
}

#[tokio::test]
async fn a_reviewer_answers_the_step_and_cannot_edit_the_room() {
    let (server, _dir) = start().await;
    let base = server.base_url();

    let (status, created) = send(
        &base,
        reqwest::Method::POST,
        "/api/rooms",
        "alice",
        Some(json!({ "procedure": procedure(), "owner_id": "alice", "tenant_id": "alice" })),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::ACCEPTED, "{created}");
    let room_id = created["room_id"].as_str().unwrap().to_string();

    // S06 grants this when an expert claims the job; here the grant is the whole setup.
    server
        .state
        .rooms
        .grant(&room_id, "bob", RoomRole::Reviewer)
        .await
        .expect("the reviewer is granted");

    let room = suspended(&base, &room_id).await;
    let callback_id = room["suspended"][0]["callback_id"]
        .as_str()
        .expect("the step is waiting on a token")
        .to_string();

    // The reviewer answers the step.
    let (answered, body) = send(
        &base,
        reqwest::Method::POST,
        &format!("/api/rooms/{room_id}/steps/1/human-callback"),
        "bob",
        Some(json!({ "callback_id": callback_id, "payload": { "approved": true } })),
    )
    .await;
    assert_eq!(answered, reqwest::StatusCode::OK, "{body}");

    // The reviewer may not edit the blackboard the answer is checked against.
    let (edited, refusal) = send(
        &base,
        reqwest::Method::PATCH,
        &format!("/api/rooms/{room_id}/fields"),
        "bob",
        Some(json!({ "key": "approved", "value": true })),
    )
    .await;
    assert_eq!(edited, reqwest::StatusCode::FORBIDDEN, "{refusal}");
}

#[tokio::test]
async fn a_viewer_may_not_answer_the_step() {
    // The other half of the line: being able to *see* a room is not being asked a question in it.
    let (server, _dir) = start().await;
    let base = server.base_url();
    let (_, created) = send(
        &base,
        reqwest::Method::POST,
        "/api/rooms",
        "alice",
        Some(json!({ "procedure": procedure(), "owner_id": "alice", "tenant_id": "alice" })),
    )
    .await;
    let room_id = created["room_id"].as_str().unwrap().to_string();
    server
        .state
        .rooms
        .grant(&room_id, "carol", RoomRole::Viewer)
        .await
        .expect("the viewer is granted");

    let room = suspended(&base, &room_id).await;
    let callback_id = room["suspended"][0]["callback_id"].as_str().unwrap().to_string();
    let (status, body) = send(
        &base,
        reqwest::Method::POST,
        &format!("/api/rooms/{room_id}/steps/1/human-callback"),
        "carol",
        Some(json!({ "callback_id": callback_id, "payload": {} })),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::FORBIDDEN, "{body}");
}
