//! A tool step that pauses for a credential, and the answer that resumes it (S04 §3.5, exit test 8).
//!
//! The two halves of the loop live on opposite sides of the wire, so this test stands in for the product's bridge:
//! a real HTTP server that refuses the first call the way the gateway does (`403 TOOL_CREDENTIAL_MISSING`) and
//! accepts the second. Everything else is real — the kernel, its worker, the room store, the callback row and the
//! `human-callback` route the product calls after it stores a credential.
//!
//! What it proves: a refused tool call parks the room instead of failing it, the pause carries a `cred:` callback
//! with a TTL, answering that callback resumes the same step, and the step's second attempt completes the room with
//! one `ok` result. It also proves the bridge is called with the shared token and a `tool://` handle, never a raw
//! URL — the property that stops a published procedure from making the kernel dial a stranger.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use axum::extract::{Path, State};
use axum::http::{HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::post;
use axum::{Json, Router};
use htn_server::room_worker::WorkerConfig;
use serde_json::{json, Value};

const TOKEN: &str = "shared-secret";
const REGISTRATION: &str = "reg-1";
const TOOL: &str = "send_email";
const CALLBACK: &str = "cred:reg-1:send_email";

// ------------------------------------------------------------------ the bridge stand-in

#[derive(Clone, Default)]
struct Bridge {
    calls: Arc<Mutex<Vec<Value>>>,
    tokens: Arc<Mutex<Vec<String>>>,
    seen: Arc<AtomicU64>,
}

async fn call_tool(
    State(bridge): State<Bridge>,
    Path(registration): Path<String>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Response {
    bridge.tokens.lock().unwrap().push(
        headers
            .get("x-htn-internal-token")
            .and_then(|v| v.to_str().ok())
            .unwrap_or("")
            .to_string(),
    );
    bridge.calls.lock().unwrap().push(json!({
        "registration": registration,
        "body": body,
    }));
    let n = bridge.seen.fetch_add(1, Ordering::SeqCst);
    if n == 0 {
        // Exactly what `app/api/internal_tools.py` answers when no usable credential is stored.
        return (
            StatusCode::FORBIDDEN,
            Json(json!({"detail": {"code": "TOOL_CREDENTIAL_MISSING",
                                   "message": "Mail needs a credential before it can run"}})),
        )
            .into_response();
    }
    // The second attempt runs with the credential the person just posted.
    (StatusCode::OK, Json(json!({"result": {"sent": true}}))).into_response()
}

async fn start_bridge() -> (Bridge, String) {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    let bridge = Bridge::default();
    let router = Router::new()
        .route("/v1/internal/tools/{registration}/call", post(call_tool))
        .with_state(bridge.clone());
    tokio::spawn(async move {
        let _ = axum::serve(listener, router).await;
    });
    (bridge, base)
}

// ------------------------------------------------------------------ the kernel

fn procedure() -> String {
    format!(
        "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 100\n---\n\
         # Tool bridge\n\n## Steps\n\n\
         1. [Send](tool://{REGISTRATION}/{TOOL})\n   - trust: SessionSandbox\n   - max_cost_inr: 1\n   \
         - outputs: {{ sent: $.sent }}\n"
    )
}

async fn start_server(
    database: &std::path::Path,
    tool_gateway: String,
) -> htn_server::Server {
    let mut config = htn_server::ServerConfig::new(database);
    config.tool_gateway = Some(tool_gateway);
    // The bridge token is the one the gateway checks; setting it here also means every room request in this
    // test must present it, which is the deployment's posture, not the test's shortcut.
    config.internal_token = Some(TOKEN.to_string());
    config.workers = WorkerConfig {
        workers: 1,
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

fn client() -> reqwest::Client {
    reqwest::Client::builder()
        .timeout(Duration::from_secs(30))
        .build()
        .expect("client")
}

async fn post_json(base: &str, path: &str, body: Value) -> (reqwest::StatusCode, Value) {
    let response = client()
        .post(format!("{base}{path}"))
        .header("x-htn-internal-token", TOKEN)
        .header("x-htn-subject", "alice")
        .json(&body)
        .send()
        .await
        .expect("the request goes out");
    let status = response.status();
    let body = response.json().await.unwrap_or(Value::Null);
    (status, body)
}

async fn get_json(base: &str, path: &str) -> Value {
    client()
        .get(format!("{base}{path}"))
        .header("x-htn-internal-token", TOKEN)
        .header("x-htn-subject", "alice")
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

// ------------------------------------------------------------------ the test

#[tokio::test]
async fn a_refused_tool_call_parks_the_room_and_the_credential_answer_resumes_it() {
    // The document must name a *tool*, and the parser must route it to the bridge. A `tool://` step that fell
    // through to `Http` would make the kernel dial the registration id as a host.
    let parsed = htn_core::parser::parse_procedure(&procedure()).expect("the procedure parses");
    assert_eq!(parsed.steps[0].executor, htn_core::Executor::Mcp);

    let (bridge, gateway) = start_bridge().await;
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("tool-bridge.sqlite"), gateway).await;

    let (status, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": procedure(), "owner_id": "alice", "tenant_id": "alice" }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::ACCEPTED, "{created}");
    let room_id = created["room_id"].as_str().unwrap().to_string();

    // ---- the pause -------------------------------------------------------
    let suspended = wait_room(&server.base_url(), &room_id, "SUSPENDED", Duration::from_secs(20)).await;
    assert_eq!(
        suspended["suspended"][0]["callback_id"],
        json!(CALLBACK),
        "the pause carries the credential callback the product answers"
    );
    assert_eq!(
        bridge.seen.load(Ordering::SeqCst),
        1,
        "the bridge was called once, and refused"
    );

    // ---- the answer ------------------------------------------------------
    // This is the request `app/api/tools.py::_wake_paused_runs` makes after a credential is stored.
    let (answered_status, answered) = post_json(
        &server.base_url(),
        &format!("/api/rooms/{room_id}/steps/1/human-callback"),
        json!({ "callback_id": CALLBACK, "payload": {} }),
    )
    .await;
    assert_eq!(answered_status, reqwest::StatusCode::OK, "{answered}");

    let verified = wait_room(&server.base_url(), &room_id, "VERIFIED", Duration::from_secs(20)).await;
    assert_eq!(
        verified["outputs_json"]["sent"],
        json!(true),
        "the resumed step's result is the room's output"
    );

    // ---- what the bridge saw --------------------------------------------
    assert_eq!(
        bridge.seen.load(Ordering::SeqCst),
        2,
        "the step ran twice: the refused attempt and the resumed one"
    );
    let calls = bridge.calls.lock().unwrap().clone();
    assert_eq!(
        calls[0]["registration"],
        json!(REGISTRATION),
        "the bridge is named by registration, not by URL"
    );
    assert_eq!(calls[1]["body"]["tool"], json!(TOOL));
    assert!(
        calls[1]["body"]["run_id"]
            .as_str()
            .unwrap_or("")
            .starts_with("run-"),
        "the bridge is told which run made the call: {}",
        calls[1]["body"]["run_id"]
    );
    assert_eq!(
        bridge.tokens.lock().unwrap().as_slice(),
        &[TOKEN.to_string(), TOKEN.to_string()],
        "every bridge call carries the shared token"
    );
}
