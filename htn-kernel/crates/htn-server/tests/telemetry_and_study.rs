//! Trace propagation, the no-collector no-op, and the S09 study-step contract.
//!
//! Three things are pinned here: the `traceparent` a gateway sends is re-emitted on the kernel's
//! outbound calls; a configured-but-unreachable collector never fails a run; and a buyer-answered
//! `human:` step parks in the canvas without enqueueing a paid reviewer.

use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use axum::routing::{get, post};
use axum::{Json, Router};
use htn_server::repo::FixtureStore;
use htn_server::room_worker::WorkerConfig;
use serde_json::{json, Value};

/// One request's `(traceparent, x-request-id)`, as the mock saw them.
type SeenHeaders = (Option<String>, Option<String>);

#[derive(Clone, Default)]
struct Seen {
    /// `(traceparent, x-request-id)` per request, in order.
    headers: Arc<Mutex<Vec<SeenHeaders>>>,
    /// The JSON body of the last model call.
    bodies: Arc<Mutex<Vec<Value>>>,
}

async fn start_mock() -> (String, Seen) {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    let seen = Seen::default();
    let router = Router::new()
        .route("/extract", post(extract))
        .route("/model", post(model))
        .route("/child.procedure.md", get(child_document))
        .with_state((base.clone(), seen.clone()));
    tokio::spawn(async move {
        let _ = axum::serve(listener, router).await;
    });
    (base, seen)
}

type MockState = (String, Seen);

async fn record(state: &MockState, headers: &axum::http::HeaderMap) {
    let (_, seen) = state;
    seen.headers.lock().unwrap().push((
        headers
            .get("traceparent")
            .and_then(|v| v.to_str().ok())
            .map(str::to_string),
        headers
            .get("x-request-id")
            .and_then(|v| v.to_str().ok())
            .map(str::to_string),
    ));
}

async fn extract(
    axum::extract::State(state): axum::extract::State<MockState>,
    headers: axum::http::HeaderMap,
) -> Json<Value> {
    record(&state, &headers).await;
    Json(json!({ "total": 1000.0 }))
}

async fn model(
    axum::extract::State(state): axum::extract::State<MockState>,
    headers: axum::http::HeaderMap,
    Json(body): Json<Value>,
) -> Json<Value> {
    record(&state, &headers).await;
    state.1.bodies.lock().unwrap().push(body);
    Json(json!({ "choices": [{ "message": { "content": "a summary" } }], "text": "a summary" }))
}

async fn child_document(axum::extract::State(state): axum::extract::State<MockState>) -> String {
    format!(
        "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 10\n---\n\
         # Child\n\n## Steps\n\n\
         1. [Work]({base}/extract)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: {{ total: $.total }}\n",
        base = state.0
    )
}

fn client() -> reqwest::Client {
    reqwest::Client::new()
}

async fn start_server(database: &std::path::Path) -> htn_server::Server {
    let mut config = htn_server::ServerConfig::new(database);
    config.store = Some(Arc::new(FixtureStore::new()));
    config.trust_subject_header = true;
    config.workers = WorkerConfig {
        workers: 2,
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

async fn wait_room(base: &str, room_id: &str, status: &str, timeout: Duration) -> Value {
    let started = Instant::now();
    loop {
        let room: Value = client()
            .get(format!("{base}/api/rooms/{room_id}"))
            .send()
            .await
            .unwrap()
            .json()
            .await
            .unwrap();
        if room["room_status"] == status {
            return room;
        }
        if started.elapsed() > timeout {
            panic!("timed out waiting for {status}; last: {room}");
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
}

fn procedure(steps: &str) -> String {
    format!(
        "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 20\n---\n\
         # Trace\n\n## Steps\n\n{steps}"
    )
}

#[tokio::test]
async fn the_gateways_traceparent_is_reemitted_on_outbound_calls() {
    let (base, seen) = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("trace.sqlite")).await;

    let document = procedure(&format!(
        "1. [Extract]({base}/extract)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: {{ total: $.total }}\n",
        base = base
    ));
    let response = client()
        .post(format!("{}/api/rooms", server.base_url()))
        .header("traceparent", "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01")
        .header("x-request-id", "req-abc")
        .json(&json!({ "procedure": document, "owner_id": "alice" }))
        .send()
        .await
        .unwrap();
    assert_eq!(response.status(), reqwest::StatusCode::ACCEPTED);
    let created: Value = response.json().await.unwrap();
    let room_id = created["room_id"].as_str().unwrap().to_string();

    wait_room(&server.base_url(), &room_id, "VERIFIED", Duration::from_secs(20)).await;

    let headers = seen.headers.lock().unwrap().clone();
    assert_eq!(headers.len(), 1, "the step made one outbound call");
    let (traceparent, request_id) = &headers[0];
    let traceparent = traceparent.as_deref().expect("the trace followed the run");
    assert!(
        traceparent.starts_with("00-4bf92f3577b34da6a3ce929d0e0e4736-"),
        "the caller's trace id is preserved: {traceparent}"
    );
    assert_eq!(request_id.as_deref(), Some("req-abc"));
}

#[tokio::test]
async fn an_unreachable_collector_never_fails_a_run() {
    // `OTEL_EXPORTER_OTLP_ENDPOINT` points at a port nothing listens on. The run must complete and
    // the export must be invisible: observability is not allowed to be a failure mode.
    std::env::set_var("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:1");
    let (base, _seen) = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("otlp.sqlite")).await;
    assert!(
        server.state.telemetry.is_some(),
        "the endpoint configured an exporter"
    );

    let document = procedure(&format!(
        "1. [Extract]({base}/extract)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: {{ total: $.total }}\n",
        base = base
    ));
    let created: Value = client()
        .post(format!("{}/api/rooms", server.base_url()))
        .json(&json!({ "procedure": document, "owner_id": "alice" }))
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    let room_id = created["room_id"].as_str().unwrap().to_string();
    let room = wait_room(&server.base_url(), &room_id, "VERIFIED", Duration::from_secs(20)).await;
    assert_eq!(room["room_status"], "VERIFIED");
    std::env::remove_var("OTEL_EXPORTER_OTLP_ENDPOINT");
}

#[tokio::test]
async fn a_buyer_assigned_step_parks_without_a_paid_reviewer() {
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("buyer.sqlite")).await;

    // `human:self` is the URL spelling; `- assignee: buyer` is the attribute spelling. Both mean the
    // person who paid answers it in the canvas.
    let document = procedure(
        "1. [Quiz](human:self)\n   - trust: SessionSandbox\n   - max_cost_inr: 1\n   \
         - assignee: buyer\n   - outputs: { answer: $.answer }\n",
    );
    let created: Value = client()
        .post(format!("{}/api/rooms", server.base_url()))
        .json(&json!({ "procedure": document, "owner_id": "alice" }))
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    let room_id = created["room_id"].as_str().unwrap().to_string();

    let room = wait_room(&server.base_url(), &room_id, "SUSPENDED", Duration::from_secs(20)).await;
    assert_eq!(room["suspended"].as_array().unwrap().len(), 1);

    // The standalone store has no review queue, so the skip itself is proven on the predicate that
    // guards `open_human_job` — every spelling of "the buyer answers this" is recognised, and an
    // external review is not.
    let workflow = htn_core::parse_procedure(&document).expect("parses");
    let (engine, _doc) =
        htn_core::Engine::init(&workflow, None, Default::default(), "run-x", 1).expect("init");
    let coord = htn_core::StepCoord::parse("1").unwrap();
    assert!(
        htn_server::room_worker::buyer_answered(&engine, &coord),
        "`assignee: buyer` + `human:self` is the buyer's step"
    );

    for url in ["human:quiz", "human:practice", "htn://human/self"] {
        let doc = procedure(&format!(
            "1. [Study]({url})\n   - trust: SessionSandbox\n   - max_cost_inr: 1\n"
        ));
        let workflow = htn_core::parse_procedure(&doc).expect("parses");
        let (engine, _doc) =
            htn_core::Engine::init(&workflow, None, Default::default(), "run-y", 1).expect("init");
        assert!(
            htn_server::room_worker::buyer_answered(&engine, &coord),
            "{url} is the buyer's step"
        );
    }

    // An external reviewer is not the buyer.
    let review = procedure(
        "1. [Approve](htn://human/approve)\n   - trust: SessionSandbox\n   - max_cost_inr: 1\n",
    );
    let workflow = htn_core::parse_procedure(&review).expect("parses");
    let (engine, _doc) =
        htn_core::Engine::init(&workflow, None, Default::default(), "run-z", 1).expect("init");
    assert!(
        !htn_server::room_worker::buyer_answered(&engine, &coord),
        "an approval step belongs in the review queue"
    );
}

#[tokio::test]
async fn a_model_step_without_a_prompt_uses_its_goal_and_carries_its_locator() {
    let (base, seen) = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("study.sqlite")).await;

    let document = procedure(&format!(
        "1. [Summarise the invoice][model][{base}/model]\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - locator: bb:sha256/abc123\n   - outputs: {{ answer: $.text }}\n",
        base = base
    ));
    let created: Value = client()
        .post(format!("{}/api/rooms", server.base_url()))
        .json(&json!({ "procedure": document, "owner_id": "alice" }))
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    let room_id = created["room_id"].as_str().unwrap().to_string();
    wait_room(&server.base_url(), &room_id, "VERIFIED", Duration::from_secs(20)).await;

    let bodies = seen.bodies.lock().unwrap().clone();
    assert_eq!(bodies.len(), 1, "one model call");
    let body = &bodies[0];
    assert_eq!(
        body["locator"], "bb:sha256/abc123",
        "the step's resource rides with the request: {body}"
    );
    assert_eq!(
        body["messages"][0]["content"], "Summarise the invoice",
        "no `prompt:` means the step's goal is the instruction: {body}"
    );
}
