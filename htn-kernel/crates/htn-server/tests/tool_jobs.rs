//! Async tool jobs end to end (S10 §3.2) and the `room_runs.start` cutover support (S10 §2).
//!
//! The bridge is a real HTTP server: a `tool://` step posts to it, it answers `202 Accepted` with a
//! job, and the kernel parks. The product then posts the result to the kernel's own callback route —
//! which is the whole point: no worker holds a socket for the length of a render.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use axum::routing::post;
use axum::{Json, Router};
use htn_server::repo::FixtureStore;
use htn_server::room_worker::WorkerConfig;
use serde_json::{json, Value};

#[derive(Clone)]
struct Mock {
    base: String,
    renders: Arc<AtomicU64>,
    journal: Arc<AtomicU64>,
}

async fn start_mock() -> Mock {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    let mock = Mock {
        base,
        renders: Arc::new(AtomicU64::new(0)),
        journal: Arc::new(AtomicU64::new(0)),
    };
    let router = Router::new()
        .route("/v1/internal/tools/explee/call", post(render))
        .route("/journal", post(journal))
        .with_state(mock.clone());
    tokio::spawn(async move {
        let _ = axum::serve(listener, router).await;
    });
    mock
}

async fn render(axum::extract::State(mock): axum::extract::State<Mock>) -> (axum::http::StatusCode, Json<Value>) {
    mock.renders.fetch_add(1, Ordering::SeqCst);
    (
        axum::http::StatusCode::ACCEPTED,
        Json(json!({ "job_id": "job-42", "poll_after_sec": 1, "timeout_sec": 60 })),
    )
}

async fn journal(axum::extract::State(mock): axum::extract::State<Mock>) -> Json<Value> {
    mock.journal.fetch_add(1, Ordering::SeqCst);
    Json(json!({ "posted": true }))
}

fn client() -> reqwest::Client {
    reqwest::Client::new()
}

async fn start_server(database: &std::path::Path, gateway: &str, workers: usize) -> htn_server::Server {
    let mut config = htn_server::ServerConfig::new(database);
    config.store = Some(Arc::new(FixtureStore::new()));
    config.trust_subject_header = true;
    config.tool_gateway = Some(gateway.to_string());
    config.workers = WorkerConfig {
        workers,
        lease_ms: 5_000,
        poll_ms: 10,
        poll_backoff_ms: 20,
        max_transitions: 256,
        max_claim_attempts: 8,
    };
    htn_server::Server::start(config)
        .await
        .expect("the server starts")
}

async fn post_json(base: &str, path: &str, body: Value) -> (reqwest::StatusCode, Value) {
    let response = client()
        .post(format!("{base}{path}"))
        .json(&body)
        .send()
        .await
        .expect("the request goes out");
    let status = response.status();
    (status, response.json().await.unwrap_or(Value::Null))
}

async fn get_json(base: &str, path: &str) -> Value {
    client()
        .get(format!("{base}{path}"))
        .send()
        .await
        .expect("the request goes out")
        .json()
        .await
        .expect("the response is JSON")
}

async fn wait_room(base: &str, room_id: &str, status: &str, timeout: Duration) -> Value {
    let started = Instant::now();
    loop {
        let room = get_json(base, &format!("/api/rooms/{room_id}")).await;
        if room["room_status"] == status {
            return room;
        }
        if started.elapsed() > timeout {
            panic!("timed out waiting for {status}; last: {room}");
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
}

fn worker_config() -> WorkerConfig {
    WorkerConfig {
        workers: 0,
        lease_ms: 5_000,
        poll_ms: 10,
        poll_backoff_ms: 20,
        max_transitions: 256,
        max_claim_attempts: 8,
    }
}

fn procedure(steps: &str) -> String {
    format!(
        "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 20\n---\n\
         # Render\n\n## Steps\n\n{steps}"
    )
}

fn render_then_journal(mock: &Mock) -> String {
    procedure(&format!(
        "1. [Render](tool://explee/render)\n   - trust: PinnedDomain\n   - max_cost_inr: 5\n   \
         - outputs: {{ video: $.video_url }}\n\n\
         2. [Journal]({base}/journal)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - inputs: {{ video: $.video }}\n   - outputs: {{ posted: $.posted }}\n",
        base = mock.base
    ))
}

#[tokio::test]
async fn a_202_parks_the_room_and_the_callback_resumes_it() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("tool.sqlite"), &mock.base, 0).await;

    let (status, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": render_then_journal(&mock), "owner_id": "alice" }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::ACCEPTED, "{created}");
    let room_id = created["room_id"].as_str().unwrap().to_string();

    // The step parks on the job. No worker is held: the room is released, not blocked.
    htn_server::room_worker::drain_once(&server.state, "worker-a", &worker_config())
        .await;
    let parked = get_json(&server.base_url(), &format!("/api/rooms/{room_id}")).await;
    assert_eq!(parked["room_status"], json!("WAITING_TOOL_JOB"), "{parked}");
    assert_eq!(parked["pause"]["kind"], json!("tool_job"));
    assert_eq!(parked["pause"]["coord"], json!("1"));
    assert_eq!(parked["pause"]["job_id"], json!("job-42"));
    assert_eq!(parked["steps"][0]["status"], json!("SUSPENDED"));
    assert_eq!(mock.renders.load(Ordering::SeqCst), 1);

    // The product's bridge reports the render.
    let (status, answered) = post_json(
        &server.base_url(),
        &format!("/api/rooms/{room_id}/tool-callback"),
        json!({
            "coord": "1",
            "job_id": "job-42",
            "status": "done",
            "output": { "video_url": "https://cdn.example/v.mp4" },
            "artifacts": [ { "kind": "mp4", "bb": "bb:sha256/abc" } ],
        }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::OK, "{answered}");
    assert_eq!(answered["duplicate"], json!(false));

    htn_server::room_worker::drain_once(&server.state, "worker-a", &worker_config())
        .await;
    let room = wait_room(&server.base_url(), &room_id, "VERIFIED", Duration::from_secs(10)).await;
    assert_eq!(room["fields"]["video"]["value"], json!("https://cdn.example/v.mp4"));
    assert_eq!(
        room["fields"]["video"]["value"],
        json!("https://cdn.example/v.mp4"),
        "the callback's output is the step's output: {room}"
    );
    assert_eq!(mock.journal.load(Ordering::SeqCst), 1, "the run advanced to step 2");
}

#[tokio::test]
async fn a_duplicate_callback_is_a_200_that_changes_nothing() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("dup.sqlite"), &mock.base, 0).await;
    let (_, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": render_then_journal(&mock), "owner_id": "alice" }),
    )
    .await;
    let room_id = created["room_id"].as_str().unwrap().to_string();
    htn_server::room_worker::drain_once(&server.state, "worker-a", &worker_config())
        .await;

    let callback = json!({
        "coord": "1",
        "job_id": "job-42",
        "status": "done",
        "output": { "video_url": "https://cdn.example/v.mp4" },
    });
    let (first, _) = post_json(
        &server.base_url(),
        &format!("/api/rooms/{room_id}/tool-callback"),
        callback.clone(),
    )
    .await;
    let (second, body) = post_json(
        &server.base_url(),
        &format!("/api/rooms/{room_id}/tool-callback"),
        callback,
    )
    .await;
    assert_eq!(first, reqwest::StatusCode::OK);
    assert_eq!(second, reqwest::StatusCode::OK, "a replay is not an error: {body}");
    assert_eq!(body["duplicate"], json!(true));

    // Applying it once is what makes the duplicate harmless: the step completes once and the run
    // advances once.
    htn_server::room_worker::drain_once(&server.state, "worker-a", &worker_config())
        .await;
    wait_room(&server.base_url(), &room_id, "VERIFIED", Duration::from_secs(10)).await;
    assert_eq!(mock.journal.load(Ordering::SeqCst), 1);
}

#[tokio::test]
async fn an_expired_tool_job_rolls_the_run_back_and_refunds_it() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("timeout.sqlite"), &mock.base, 0).await;
    let (_, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": render_then_journal(&mock), "owner_id": "alice" }),
    )
    .await;
    let room_id = created["room_id"].as_str().unwrap().to_string();
    let run_id = created["run_id"].as_str().unwrap().to_string();
    htn_server::room_worker::drain_once(&server.state, "worker-a", &worker_config())
        .await;

    // Move the job's deadline into the past, which is what the clock does after `timeout_sec`.
    sqlx::query("UPDATE room_callbacks SET expires_at_ms = ?2 WHERE run_id = ?1")
        .bind(&run_id)
        .bind(server.state.now() as i64 - 1_000)
        .execute(server.state.db.pool())
        .await
        .expect("the test can age the job");

    htn_server::room_worker::drain_once(&server.state, "worker-a", &worker_config())
        .await;
    let room = wait_room(&server.base_url(), &room_id, "ROLLED_BACK", Duration::from_secs(10)).await;
    let step = room["steps"]
        .as_array()
        .unwrap()
        .iter()
        .find(|step| step["coord"] == "1")
        .expect("step 1");
    assert_eq!(
        step["detail"]["error_code"], json!("TOOL_JOB_TIMEOUT"),
        "a timed-out job fails the step: {step}"
    );
    let locked = room["escrow"]["locked_inr"].as_f64().unwrap_or(0.0);
    let settled = room["escrow"]["settled_inr"].as_f64().unwrap_or(0.0);
    let refunded = room["escrow"]["refunded_inr"].as_f64().unwrap_or(0.0);
    assert!(
        (refunded - (locked - settled)).abs() < 0.01,
        "the buyer is not charged for a render that never happened: {}",
        room["escrow"]
    );
    assert_eq!(mock.journal.load(Ordering::SeqCst), 0, "step 2 never ran");
}

#[tokio::test]
async fn the_callback_route_is_gated_on_the_internal_token() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let mut config = htn_server::ServerConfig::new(dir.path().join("token.sqlite"));
    config.store = Some(Arc::new(FixtureStore::new()));
    config.tool_gateway = Some(mock.base.clone());
    config.internal_token = Some("s3cret".to_string());
    config.workers = worker_config();
    let server = htn_server::Server::start(config).await.expect("the server starts");

    let created: Value = client()
        .post(format!("{}/api/rooms", server.base_url()))
        .header("x-htn-internal-token", "s3cret")
        .json(&json!({ "procedure": render_then_journal(&mock), "owner_id": "alice" }))
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    let room_id = created["room_id"].as_str().unwrap().to_string();
    htn_server::room_worker::drain_once(&server.state, "worker-a", &worker_config()).await;

    let callback = json!({
        "coord": "1",
        "job_id": "job-42",
        "status": "done",
        "output": { "video_url": "https://cdn.example/v.mp4" },
    });
    let without: reqwest::StatusCode = client()
        .post(format!("{}/api/rooms/{room_id}/tool-callback", server.base_url()))
        .json(&callback)
        .send()
        .await
        .unwrap()
        .status();
    assert_eq!(
        without,
        reqwest::StatusCode::UNAUTHORIZED,
        "a stranger who can reach the port must not answer a job"
    );

    let with: reqwest::StatusCode = client()
        .post(format!("{}/api/rooms/{room_id}/tool-callback", server.base_url()))
        .header("x-htn-internal-token", "s3cret")
        .json(&callback)
        .send()
        .await
        .unwrap()
        .status();
    assert_eq!(with, reqwest::StatusCode::OK);
}

#[tokio::test]
async fn initial_fields_and_auto_complete_intake_skip_the_pause() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("intake.sqlite"), &mock.base, 1).await;
    let document = procedure(&format!(
        "1. [Your goal](human:self)\n   - trust: SessionSandbox\n   - max_cost_inr: 0\n   \
         - inputs: {{ goal: $.goal, level: $.level }}\n   \
         - outputs: {{ goal: $.goal, level: $.level }}\n\n\
         2. [Journal]({base}/journal)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - inputs: {{ goal: $.goal }}\n   - outputs: {{ posted: $.posted }}\n",
        base = mock.base
    ));

    let (status, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({
            "procedure": document,
            "owner_id": "alice",
            "initial_fields": { "goal": "pass JEE Advanced", "level": "beginner" },
            "auto_complete_intake": true,
        }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::ACCEPTED, "{created}");
    let room_id = created["room_id"].as_str().unwrap().to_string();

    // The intake step is already done when the room is created: the buyer is never asked for what
    // they just typed into the purchase form.
    let immediate = get_json(&server.base_url(), &format!("/api/rooms/{room_id}")).await;
    assert_eq!(immediate["steps"][0]["status"], json!("DONE"), "{immediate}");
    assert_eq!(immediate["pause"], Value::Null);

    let room = wait_room(&server.base_url(), &room_id, "VERIFIED", Duration::from_secs(10)).await;
    assert_eq!(room["fields"]["goal"]["value"], json!("pass JEE Advanced"));
    assert_eq!(room["fields"]["level"]["value"], json!("beginner"));
    assert_eq!(mock.journal.load(Ordering::SeqCst), 1);
}

#[tokio::test]
async fn without_auto_complete_the_intake_step_still_pauses() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("intake-pause.sqlite"), &mock.base, 1).await;
    let document = procedure(&format!(
        "1. [Your goal](human:self)\n   - trust: SessionSandbox\n   - max_cost_inr: 0\n   \
         - inputs: {{ goal: $.goal }}\n   - outputs: {{ goal: $.goal }}\n\n\
         2. [Journal]({base}/journal)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: {{ posted: $.posted }}\n",
        base = mock.base
    ));
    let (_, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({
            "procedure": document,
            "owner_id": "alice",
            "initial_fields": { "goal": "pass JEE Advanced" },
        }),
    )
    .await;
    let room_id = created["room_id"].as_str().unwrap().to_string();
    let room = wait_room(&server.base_url(), &room_id, "SUSPENDED", Duration::from_secs(10)).await;
    assert_eq!(room["pause"]["kind"], json!("human"));
    assert_eq!(room["steps"][0]["status"], json!("SUSPENDED"));
    assert_eq!(mock.journal.load(Ordering::SeqCst), 0);
}
