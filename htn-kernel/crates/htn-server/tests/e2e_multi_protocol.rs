//! Milestone 3: every protocol, end to end, against local mock workers.
//!
//! The mocks are real axum servers on `127.0.0.1:0`; the workflows are real `.procedure.md` text
//! parsed by the real kernel; the `.wasm` modules are real modules assembled from WAT. Nothing is
//! stubbed except the far side of the network, which is what a test is for.

use std::collections::BTreeMap;
use std::path::Path;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use axum::extract::State;
use axum::http::{header, HeaderMap, StatusCode};
use axum::response::IntoResponse;
use axum::routing::{get, post};
use axum::{Json, Router};
use ed25519_dalek::SigningKey;
use htn_core::escrow;
use htn_core::parser::{parse_procedure, StepCoord};
use htn_core::{Engine, ParentLink, StepInvocation, TrustLevel};
use htn_runtime_native::adapters::mcp_stdio::StdioServer;
use htn_runtime_native::{manifest, AdapterOutcome, HalError, NativeHal};
use serde_json::{json, Value};

// ------------------------------------------------------------------ the mock

#[derive(Clone)]
struct Mock {
    base: String,
    rest: Arc<AtomicU64>,
    slow: Arc<AtomicU64>,
    langserve: Arc<AtomicU64>,
    mcp: Arc<AtomicU64>,
    fallback: Arc<AtomicU64>,
    release: Arc<AtomicBool>,
    jws: Arc<String>,
    wasm: Arc<Vec<u8>>,
    child: Arc<String>,
}

async fn start_mock(wasm: Vec<u8>, jws_for: impl FnOnce(&str) -> String) -> Mock {
    start_mock_with_child(wasm, |_| String::new(), jws_for).await
}

async fn start_mock_with_child(
    wasm: Vec<u8>,
    child_for: impl FnOnce(&str) -> String,
    jws_for: impl FnOnce(&str) -> String,
) -> Mock {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    let jws = jws_for(&base);
    let child = child_for(&base);
    let mock = Mock {
        base: base.clone(),
        rest: Arc::new(AtomicU64::new(0)),
        slow: Arc::new(AtomicU64::new(0)),
        langserve: Arc::new(AtomicU64::new(0)),
        mcp: Arc::new(AtomicU64::new(0)),
        fallback: Arc::new(AtomicU64::new(0)),
        release: Arc::new(AtomicBool::new(false)),
        jws: Arc::new(jws),
        wasm: Arc::new(wasm),
        child: Arc::new(child),
    };

    let router = Router::new()
        .route("/rest", post(rest))
        .route("/slow", post(slow))
        .route("/poll/{id}", get(poll))
        .route("/invoke", post(langserve))
        .route("/mcp", post(mcp_call))
        .route("/.well-known/agent.json", get(agent_card))
        .route("/a2a", post(a2a_send))
        .route("/.well-known/htn.json", get(manifest_json))
        .route("/mod.wasm", get(mod_wasm))
        .route("/bad.wasm", get(bad_wasm))
        .route("/child.procedure.md", get(child_text))
        .route("/fallback", post(fallback))
        .route("/check", post(check))
        .with_state(mock.clone());

    tokio::spawn(async move {
        let _ = axum::serve(listener, router).await;
    });
    mock
}

async fn rest(
    State(mock): State<Mock>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Json<Value> {
    mock.rest.fetch_add(1, Ordering::SeqCst);
    Json(json!({
        "ok": true,
        "section": "194C",
        "seen_authorization": headers.get(header::AUTHORIZATION).and_then(|v| v.to_str().ok()),
        "received": body,
    }))
}

async fn slow(State(mock): State<Mock>) -> impl IntoResponse {
    mock.slow.fetch_add(1, Ordering::SeqCst);
    (
        StatusCode::ACCEPTED,
        Json(json!({ "task_id": "t-1", "poll_url": format!("{}/poll/t-1", mock.base) })),
    )
}

async fn poll(State(mock): State<Mock>) -> impl IntoResponse {
    if mock.release.load(Ordering::SeqCst) {
        (StatusCode::OK, Json(json!({ "ok": true, "released": true })))
    } else {
        (StatusCode::ACCEPTED, Json(json!({ "pending": true })))
    }
}

async fn langserve(State(mock): State<Mock>, Json(body): Json<Value>) -> Json<Value> {
    mock.langserve.fetch_add(1, Ordering::SeqCst);
    Json(json!({
        "output": { "verdict": "pass", "seen": body.get("input").cloned().unwrap_or(Value::Null) },
        "metadata": { "run_id": "judge-1" }
    }))
}

async fn mcp_call(State(mock): State<Mock>, Json(body): Json<Value>) -> Json<Value> {
    mock.mcp.fetch_add(1, Ordering::SeqCst);
    Json(json!({
        "jsonrpc": "2.0",
        "id": body.get("id").cloned().unwrap_or(json!(1)),
        "result": {
            "structuredContent": {
                "echoed": body.pointer("/params/arguments").cloned().unwrap_or(Value::Null)
            }
        }
    }))
}

async fn agent_card(State(mock): State<Mock>) -> Json<Value> {
    Json(json!({
        "name": "mock-agent",
        "version": "1.0",
        "url": format!("{}/a2a", mock.base),
        "capabilities": { "streaming": false }
    }))
}

async fn a2a_send(Json(body): Json<Value>) -> Json<Value> {
    Json(json!({
        "jsonrpc": "2.0",
        "id": body.get("id").cloned().unwrap_or(json!(1)),
        "result": {
            "id": "task-a2a-1",
            "status": { "state": "completed" },
            "artifacts": [ { "parts": [ { "kind": "data", "data": { "translated": "bonjour" } } ] } ]
        }
    }))
}

async fn manifest_json(State(mock): State<Mock>) -> Json<Value> {
    Json(json!({ "jws": mock.jws.as_str() }))
}

async fn mod_wasm(State(mock): State<Mock>) -> impl IntoResponse {
    (
        [(header::CONTENT_TYPE, "application/wasm")],
        mock.wasm.as_ref().clone(),
    )
}

async fn bad_wasm(State(mock): State<Mock>) -> impl IntoResponse {
    (
        [(header::CONTENT_TYPE, "application/wasm")],
        mock.wasm.as_ref().clone(),
    )
}

async fn child_text(State(mock): State<Mock>) -> impl IntoResponse {
    (
        [(header::CONTENT_TYPE, "text/markdown")],
        mock.child.as_ref().clone(),
    )
}

async fn fallback(State(mock): State<Mock>) -> Json<Value> {
    mock.fallback.fetch_add(1, Ordering::SeqCst);
    Json(json!({ "fell_back": true }))
}

async fn check() -> Json<Value> {
    Json(json!({ "checked": true }))
}

// ----------------------------------------------------------------- helpers

fn wasm_returning(text: &str) -> Vec<u8> {
    let pointer = 1024u64;
    let packed = (pointer << 32) | text.len() as u64;
    let escaped = text.replace('\\', "\\\\").replace('"', "\\\"");
    let wat = format!(
        r#"(module
             (memory (export "memory") 1)
             (data (i32.const {pointer}) "{escaped}")
             (func (export "alloc") (param i32) (result i32) (i32.const 2048))
             (func (export "run") (param i32 i32) (result i64) (i64.const {packed})))"#
    );
    wat::parse_str(&wat).expect("the test wasm assembles")
}

fn invocation(url: &str, inputs: Value, trust: TrustLevel, max_cost_inr: f64) -> StepInvocation {
    StepInvocation {
        coord: StepCoord::parse("1").unwrap(),
        url: url.to_string(),
        executor: htn_core::Executor::infer(url),
        trust,
        inputs,
        max_cost_inr,
    }
}

async fn start_server(database: &Path, human_ttl_ms: u64) -> htn_server::Server {
    let mut config = htn_server::ServerConfig::new(database);
    config.human_ttl_ms = human_ttl_ms;
    // These tests ARE the gateway: they speak to the room endpoints with no `HTN_INTERNAL_TOKEN`, which the kernel
    // now refuses by default (slice01spec §7). Opting in here is the same explicit choice a single-process deployment
    // makes with HTN_TRUST_SUBJECT_HEADER=1, and it keeps the test's subject header trusted as before.
    config.trust_subject_header = true;
    htn_server::Server::start(config).await.expect("the server starts")
}

fn client() -> reqwest::Client {
    reqwest::Client::new()
}

async fn post_json(base: &str, path: &str, body: Value) -> Value {
    client()
        .post(format!("{base}{path}"))
        .json(&body)
        .send()
        .await
        .expect("the request goes out")
        .json()
        .await
        .expect("the response is JSON")
}

async fn patch_json(base: &str, path: &str, body: Value) -> Value {
    client()
        .patch(format!("{base}{path}"))
        .json(&body)
        .send()
        .await
        .expect("the request goes out")
        .json()
        .await
        .expect("the response is JSON")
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

async fn wait_until(
    base: &str,
    run_id: &str,
    predicate: impl Fn(&Value) -> bool,
    timeout: Duration,
) -> Value {
    let started = Instant::now();
    loop {
        let state = get_json(base, &format!("/api/runs/{run_id}/state")).await;
        if predicate(&state) {
            return state;
        }
        if started.elapsed() > timeout {
            panic!("timed out waiting for the run; last state: {state}");
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
}

fn step_status(state: &Value, coord: &str) -> String {
    state["steps"]
        .as_array()
        .and_then(|steps| {
            steps
                .iter()
                .find(|step| step["coord"] == coord)
                .map(|step| step["status"].as_str().unwrap_or("").to_string())
        })
        .unwrap_or_default()
}

fn workflow(steps: &str) -> String {
    workflow_with_budget(steps, 100.0)
}

fn workflow_with_budget(steps: &str, budget: f64) -> String {
    format!(
        "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: {budget}\n---\n# Test\n\n## Steps\n\n{steps}\n"
    )
}

// ===================================================== 1. manifest and digest

#[tokio::test]
async fn manifest_ed25519_jws_and_sha256_verification() {
    let wasm = wasm_returning(r#"{"verified":true}"#);
    let key = SigningKey::from_bytes(&[7u8; 32]);
    let public_key = manifest::public_key_b64(&key);

    let mock = start_mock(wasm.clone(), |base| {
        let mut assets = BTreeMap::new();
        assets.insert(
            format!("{base}/mod.wasm"),
            htn_runtime_native::WasmSandbox::digest(&wasm),
        );
        // The tampered entry: the bytes are the same, the manifest says otherwise.
        assets.insert(format!("{base}/bad.wasm"), "00".repeat(32));
        let manifest = htn_runtime_native::HtnManifest {
            issuer: "mock".to_string(),
            issued_at_ms: 1,
            assets,
        };
        manifest::sign_jws(&manifest, &key).unwrap()
    })
    .await;

    let hal = NativeHal::new().unwrap();
    hal.pin_manifest_key(&mock.base, &public_key);

    let good = hal
        .dispatch(
            &invocation(
                &format!("{}/mod.wasm", mock.base),
                json!({}),
                TrustLevel::PinnedDomain,
                1.0,
            ),
            "run-manifest",
            0,
        )
        .await
        .expect("a signed module runs");
    match good {
        AdapterOutcome::Completed { output, .. } => assert_eq!(output["verified"], json!(true)),
        other => panic!("expected Completed, got {other:?}"),
    }

    match hal
        .dispatch(
            &invocation(
                &format!("{}/bad.wasm", mock.base),
                json!({}),
                TrustLevel::PinnedDomain,
                1.0,
            ),
            "run-manifest",
            0,
        )
        .await
    {
        Err(HalError::DigestMismatch { expected, .. }) => {
            assert_eq!(expected, "00".repeat(32), "the pinned digest is what is enforced");
        }
        other => panic!("expected DigestMismatch, got {other:?}"),
    }
}

// ================================================ 2. the credential broker

#[tokio::test]
async fn rest_credential_broker_injects_only_for_pinned_domain() {
    let mock = start_mock(Vec::new(), |_| String::new()).await;
    let url = format!("{}/rest", mock.base);

    let hal = NativeHal::new().unwrap();
    hal.set_secret("127.0.0.1", "s3cret");

    let pinned = hal
        .dispatch(
            &invocation(&url, json!({ "a": 1 }), TrustLevel::PinnedDomain, 1.0),
            "run-broker",
            0,
        )
        .await
        .unwrap();
    match pinned {
        AdapterOutcome::Completed { output, .. } => {
            assert_eq!(output["seen_authorization"], json!("Bearer s3cret"));
            assert_eq!(output["received"], json!({ "a": 1 }));
        }
        other => panic!("expected Completed, got {other:?}"),
    }

    let sandbox = hal
        .dispatch(
            &invocation(&url, json!({}), TrustLevel::SessionSandbox, 1.0),
            "run-broker",
            0,
        )
        .await
        .unwrap();
    match sandbox {
        AdapterOutcome::Completed { output, .. } => {
            assert!(
                output["seen_authorization"].is_null(),
                "a sandbox step must never see a pinned secret: {output}"
            );
        }
        other => panic!("expected Completed, got {other:?}"),
    }

    // A host with no secret registered sends nothing, even at PinnedDomain.
    let bare = NativeHal::new().unwrap();
    let unpinned = bare
        .dispatch(
            &invocation(&url, json!({}), TrustLevel::PinnedDomain, 1.0),
            "run-broker",
            0,
        )
        .await
        .unwrap();
    match unpinned {
        AdapterOutcome::Completed { output, .. } => {
            assert!(output["seen_authorization"].is_null());
        }
        other => panic!("expected Completed, got {other:?}"),
    }
}

// ============================================ 3. async 202 and a restart

#[tokio::test]
async fn async_202_modal_and_a2a_polling_survives_server_restart() {
    let mock = start_mock(Vec::new(), |_| String::new()).await;
    let dir = tempfile::tempdir().unwrap();
    let database = dir.path().join("runs.sqlite");

    let procedure = workflow(&format!(
        "1. [Slow job]({}/slow)\n   - trust: PinnedDomain\n   - max_cost_inr: 2\n   - outputs: {{ ok: $.ok }}\n",
        mock.base
    ));

    let server = start_server(&database, 3_600_000).await;
    let created = post_json(
        &server.base_url(),
        "/api/runs",
        json!({ "procedure": procedure }),
    )
    .await;
    let run_id = created["run_id"].as_str().unwrap().to_string();

    wait_until(&server.base_url(), &run_id, |state| {
        step_status(state, "1") == "RUNNING"
    }, Duration::from_secs(10))
    .await;

    // The worker accepted the work once. A restart must not send it again.
    assert_eq!(mock.slow.load(Ordering::SeqCst), 1);
    server.stop().await;

    let resumed = start_server(&database, 3_600_000).await;
    mock.release.store(true, Ordering::SeqCst);

    wait_until(&resumed.base_url(), &run_id, |state| {
        state["status"] == "VERIFIED"
    }, Duration::from_secs(15))
    .await;

    assert_eq!(
        mock.slow.load(Ordering::SeqCst),
        1,
        "the restart polled; it did not re-send message/send"
    );

    // The A2A adapter, directly: card, message/send, and a completed task.
    let hal = NativeHal::new().unwrap();
    let a2a = hal
        .dispatch(
            &invocation(
                &format!("a2a+{}", mock.base),
                json!({ "text": "hello" }),
                TrustLevel::PinnedDomain,
                1.0,
            ),
            "run-a2a",
            0,
        )
        .await
        .expect("the A2A agent answers");
    match a2a {
        AdapterOutcome::Completed { output, .. } => {
            assert_eq!(output["translated"], json!("bonjour"));
        }
        other => panic!("expected Completed, got {other:?}"),
    }
}

// ================================== 4. LangServe judge and a 72h window

#[tokio::test]
async fn langserve_llm_verifier_and_boolean_assert_in_goal_verify() {
    let mock = start_mock(Vec::new(), |_| String::new()).await;

    let procedure = workflow(&format!(
        "1. [Extract]({}/rest)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - outputs: {{ section: $.section }}\n",
        mock.base
    ));
    let goal = format!(
        "---\nhtn_type: goal\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 100\n---\n# Verified\n\n## Verify\n\n\
         1. [LLM judge](langserve+{}/invoke)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - assert: $.verdict == \"pass\"\n\n\
         2. [Inline assert]({}/check)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - assert: $.checked == true\n",
        mock.base, mock.base
    );

    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("runs.sqlite"), 3_600_000).await;

    let created = post_json(
        &server.base_url(),
        "/api/runs",
        json!({ "procedure": procedure, "goal": goal }),
    )
    .await;
    let run_id = created["run_id"].as_str().unwrap().to_string();

    let state = wait_until(&server.base_url(), &run_id, |state| {
        state["status"] == "VERIFIED"
    }, Duration::from_secs(15))
    .await;
    assert_eq!(step_status(&state, "verify.1"), "DONE");
    assert_eq!(step_status(&state, "verify.2"), "DONE");
    assert_eq!(mock.langserve.load(Ordering::SeqCst), 1);

    let escrow = get_json(&server.base_url(), &format!("/api/runs/{run_id}/escrow")).await;
    assert_eq!(
        escrow["dispute_window_hours"],
        json!(72),
        "a model judged this run, so it stays disputable for 72 hours"
    );
}

// ======================================= 5. Streamable HTTP MCP and stdio

#[tokio::test]
async fn a_document_cannot_dial_an_mcp_host_and_a_local_stdio_server_still_runs() {
    // S04 §3.6 changed this contract on purpose. Before it, a `mcp+http(s)://…` step made the kernel POST to whatever
    // host the document named — a published `.procedure.md` was a way to make the kernel dial a stranger with the
    // kernel's own network position. A tool step now names a registered handle (`tool://<registration>/<tool>`), and
    // the bridge dials. The local stdio server is unaffected: it is named by an id the host registered, never by a
    // command or a URL from the document.
    let mock = start_mock(Vec::new(), |_| String::new()).await;

    let dir = tempfile::tempdir().unwrap();
    let script = dir.path().join("tool.py");
    std::fs::write(
        &script,
        r#"import json, sys
line = sys.stdin.readline()
request = json.loads(line)
arguments = request.get("params", {}).get("arguments", {})
print(json.dumps({"jsonrpc": "2.0", "id": request.get("id", 1), "result": {"echoed": arguments, "via": "stdio"}}), flush=True)
"#,
    )
    .unwrap();

    let server = start_server(&dir.path().join("runs.sqlite"), 3_600_000).await;
    server
        .state
        .hal
        .register_stdio("local", StdioServer::new("python", &[script.to_str().unwrap()]));

    // ---- a raw MCP URL is refused, and the host is never contacted ----
    let refused = workflow(&format!(
        "1. [HTTP MCP](mcp+{}/mcp#echo)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - outputs: {{ http_echo: $.echoed }}\n",
        mock.base
    ));
    let created = post_json(
        &server.base_url(),
        "/api/runs",
        json!({ "procedure": refused, "inputs": { "x": 1 } }),
    )
    .await;
    let run_id = created["run_id"].as_str().unwrap().to_string();
    let state = wait_until(&server.base_url(), &run_id, |state| {
        state["status"] == "ROLLED_BACK"
    }, Duration::from_secs(20))
    .await;
    assert_eq!(step_status(&state, "1"), "FAILED");
    // The run JSON carries statuses; the reason is on the room's step record.
    let room: serde_json::Value = client()
        .get(format!("{}/api/rooms/{run_id}", server.base_url()))
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert!(
        serde_json::to_string(&room).unwrap_or_default().contains("TOOL_UNREGISTERED"),
        "the refusal names why: {room}"
    );
    assert_eq!(
        mock.mcp.load(Ordering::SeqCst),
        0,
        "the kernel must not dial a host a document named"
    );

    // ---- the registered stdio server still runs ----
    let stdio = workflow(
        "1. [Stdio MCP](mcp+stdio://local#echo)\n   - trust: SessionSandbox\n   - max_cost_inr: 1\n   \
         - outputs: { stdio_echo: $.echoed }\n",
    );
    let created = post_json(
        &server.base_url(),
        "/api/runs",
        json!({ "procedure": stdio, "inputs": { "x": 1 } }),
    )
    .await;
    let run_id = created["run_id"].as_str().unwrap().to_string();
    let state = wait_until(&server.base_url(), &run_id, |state| {
        state["status"] == "VERIFIED"
    }, Duration::from_secs(20))
    .await;
    assert_eq!(step_status(&state, "1"), "DONE");

    // The child process really ran: its own `via` marker is in the document.
    let canvas = client()
        .get(format!("{}/runs/{run_id}", server.base_url()))
        .send()
        .await
        .unwrap()
        .text()
        .await
        .unwrap();
    assert!(canvas.contains("data-key=\"stdio_echo\""));
}

// ====================================== 6. inline edit re-runs downstream only

#[tokio::test]
async fn cloud_canvas_inline_human_edit_pins_and_reruns_downstream_only() {
    let mock = start_mock(Vec::new(), |_| String::new()).await;
    let check_wasm = wasm_returning(r#"{"checked":true}"#);

    let procedure = workflow(&format!(
        "1. [OCR]({}/rest)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - outputs: {{ tds_section: $.section }}\n\n\
         2. [Check](https://sandbox.local/check.wasm)\n   - trust: SessionSandbox\n   - max_cost_inr: 1\n   - inputs: {{ tds_section: $.tds_section }}\n   - outputs: {{ checked: $.checked }}\n",
        mock.base
    ));

    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("runs.sqlite"), 3_600_000).await;
    server
        .state
        .hal
        .register_wasm("https://sandbox.local/check.wasm", check_wasm);

    let created = post_json(
        &server.base_url(),
        "/api/runs",
        json!({ "procedure": procedure }),
    )
    .await;
    let run_id = created["run_id"].as_str().unwrap().to_string();

    let before = wait_until(&server.base_url(), &run_id, |state| {
        state["status"] == "VERIFIED"
    }, Duration::from_secs(15))
    .await;
    let revision_before = before["revision"].as_u64().unwrap();
    assert_eq!(mock.rest.load(Ordering::SeqCst), 1);

    let patched = patch_json(
        &server.base_url(),
        &format!("/api/runs/{run_id}/fields"),
        json!({ "key": "tds_section", "value": "194J", "editor": "human:founder" }),
    )
    .await;
    assert!(patched["revision"].as_u64().unwrap() > revision_before);

    let after = wait_until(&server.base_url(), &run_id, |state| {
        state["status"] == "VERIFIED"
            && state["revision"].as_u64().unwrap() > revision_before
            && step_status(state, "2") == "DONE"
    }, Duration::from_secs(15))
    .await;
    assert!(after["revision"].as_u64().unwrap() > revision_before);

    assert_eq!(
        mock.rest.load(Ordering::SeqCst),
        1,
        "the upstream OCR step must not run again"
    );

    let canvas = client()
        .get(format!("{}/runs/{run_id}", server.base_url()))
        .send()
        .await
        .unwrap()
        .text()
        .await
        .unwrap();
    assert!(
        canvas.contains("data-pinned=\"true\""),
        "the edited field is pinned in the document"
    );
    assert!(canvas.contains("EventSource"), "the canvas subscribes to events");
}

// ================================== 7. human callback and SLA fallback

#[tokio::test]
async fn human_202_callback_and_sla_timeout_fallback() {
    let mock = start_mock(Vec::new(), |_| String::new()).await;
    let dir = tempfile::tempdir().unwrap();

    // (a) a real callback resumes the run
    let procedure = workflow(
        "1. [Approve](htn://human/approve)\n   - trust: SessionSandbox\n   - max_cost_inr: 1\n   - outputs: { approved: $.approved }\n",
    );
    let server = start_server(&dir.path().join("callback.sqlite"), 3_600_000).await;
    let created = post_json(
        &server.base_url(),
        "/api/runs",
        json!({ "procedure": procedure }),
    )
    .await;
    let run_id = created["run_id"].as_str().unwrap().to_string();

    let suspended = wait_until(&server.base_url(), &run_id, |state| {
        state["suspended"].as_array().map(|a| !a.is_empty()).unwrap_or(false)
    }, Duration::from_secs(10))
    .await;
    let token = suspended["suspended"][0]["callback_id"]
        .as_str()
        .unwrap()
        .to_string();

    let rejected = client()
        .post(format!(
            "{}/api/runs/{run_id}/steps/1/human-callback",
            server.base_url()
        ))
        .json(&json!({ "callback_id": "not-the-token", "payload": {} }))
        .send()
        .await
        .unwrap();
    assert_eq!(rejected.status(), StatusCode::UNAUTHORIZED);

    post_json(
        &server.base_url(),
        &format!("/api/runs/{run_id}/steps/1/human-callback"),
        json!({ "callback_id": token, "payload": { "approved": true } }),
    )
    .await;

    wait_until(&server.base_url(), &run_id, |state| {
        state["status"] == "VERIFIED"
    }, Duration::from_secs(10))
    .await;

    // (b) nobody answers: the fallback runs
    let procedure = workflow(&format!(
        "1. [Approve](htn://human/approve)\n   - trust: SessionSandbox\n   - max_cost_inr: 1\n   - fallback: {}/fallback\n   - outputs: {{ fell_back: $.fell_back }}\n",
        mock.base
    ));
    let server = start_server(&dir.path().join("sla.sqlite"), 250).await;
    let created = post_json(
        &server.base_url(),
        "/api/runs",
        json!({ "procedure": procedure }),
    )
    .await;
    let run_id = created["run_id"].as_str().unwrap().to_string();

    wait_until(&server.base_url(), &run_id, |state| {
        state["status"] == "VERIFIED"
    }, Duration::from_secs(15))
    .await;
    assert_eq!(
        mock.fallback.load(Ordering::SeqCst),
        1,
        "the SLA expired and the fallback ran"
    );
}

// ============================================= 8. hybrid device delegation

#[tokio::test]
async fn hybrid_mode_delegates_local_stdio_step_and_resumes_cloud_canvas() {
    let dir = tempfile::tempdir().unwrap();
    let procedure = workflow(
        "1. [Local tool](mcp+stdio://local#echo)\n   - trust: SessionSandbox\n   - max_cost_inr: 1\n   - outputs: { echoed: $.echoed }\n",
    );

    let server = start_server(&dir.path().join("hybrid.sqlite"), 3_600_000).await;
    let created = post_json(
        &server.base_url(),
        "/api/runs",
        json!({ "procedure": procedure, "hybrid": true }),
    )
    .await;
    let run_id = created["run_id"].as_str().unwrap().to_string();

    let suspended = wait_until(&server.base_url(), &run_id, |state| {
        state["hybrid_tasks"]
            .as_array()
            .map(|a| !a.is_empty())
            .unwrap_or(false)
            && step_status(state, "1") == "SUSPENDED"
    }, Duration::from_secs(10))
    .await;
    assert_eq!(suspended["hybrid_tasks"].as_array().unwrap().len(), 1);
    assert_eq!(step_status(&suspended, "1"), "SUSPENDED");

    let tasks = get_json(
        &server.base_url(),
        &format!("/api/runs/{run_id}/hybrid-tasks"),
    )
    .await;
    assert_eq!(tasks.as_array().unwrap()[0]["payload"]["kind"], json!("stdio"));

    post_json(
        &server.base_url(),
        &format!("/api/runs/{run_id}/steps/1/hybrid-result"),
        json!({ "output": { "echoed": "from the laptop" } }),
    )
    .await;

    wait_until(&server.base_url(), &run_id, |state| {
        state["status"] == "VERIFIED"
    }, Duration::from_secs(10))
    .await;

    let canvas = client()
        .get(format!("{}/runs/{run_id}", server.base_url()))
        .send()
        .await
        .unwrap()
        .text()
        .await
        .unwrap();
    assert!(canvas.contains("from the laptop"));
}

// ============================ 9. recursion and the causal royalty tree

#[tokio::test]
async fn recursive_sub_procedure_and_causal_dag_royalty_splits() {
    let mock = start_mock_with_child(
        Vec::new(),
        |base| {
            workflow(&format!(
                "1. [Child step]({base}/rest)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - outputs: {{ child_value: $.ok }}\n"
            ))
        },
        |_| String::new(),
    )
    .await;

    let parent = workflow(&format!(
        "1. [Run the child]({}/child.procedure.md)\n   - trust: PinnedDomain\n   - max_cost_inr: 5\n   - outputs: {{ child_value: $.child_value }}\n",
        mock.base
    ));

    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("recursive.sqlite"), 3_600_000).await;
    let created = post_json(
        &server.base_url(),
        "/api/runs",
        json!({ "procedure": parent }),
    )
    .await;
    let run_id = created["run_id"].as_str().unwrap().to_string();

    let state = wait_until(
        &server.base_url(),
        &run_id,
        |state| state["status"] == "VERIFIED",
        Duration::from_secs(20),
    )
    .await;
    assert_eq!(step_status(&state, "1"), "DONE");
    assert!(
        mock.rest.load(Ordering::SeqCst) >= 1,
        "the child workflow ran its own step"
    );

    // --- the settlement math, on documents produced by real engines ---
    let root = parse_procedure(&workflow(
        "1. [Root step](https://sandbox.local/root)\n   - trust: SessionSandbox\n   - max_cost_inr: 100\n   - outputs: { root_value: $.v }\n",
    ))
    .unwrap();
    let child = parse_procedure(&workflow_with_budget(
        "1. [Child step](https://sandbox.local/child)\n   - trust: SessionSandbox\n   - max_cost_inr: 20\n   - outputs: { child_value: $.v }\n",
        20.0,
    ))
    .unwrap();

    let (_, mut root_doc) = Engine::init(&root, None, Default::default(), "run-root", 0).unwrap();
    let root_step = StepCoord::parse("1").unwrap();
    escrow::reserve_step(&mut root_doc, "0", &root_step, 10.0).unwrap();
    escrow::settle_step(&mut root_doc, "0", &root_step, 10.0, "step:1").unwrap();
    escrow::slice_sub_budget(&mut root_doc, "0", "1", 20.0).unwrap();

    let (_, mut child_doc) = Engine::init_child(
        &child,
        None,
        Default::default(),
        "run-child",
        ParentLink {
            run_id: "run-root".to_string(),
            budget_frame: "1".to_string(),
        },
        1,
        0,
    )
    .unwrap();
    let child_step = StepCoord::parse("1").unwrap();
    escrow::reserve_step(&mut child_doc, "0", &child_step, 5.0).unwrap();
    escrow::settle_step(&mut child_doc, "0", &child_step, 5.0, "step:1").unwrap();

    let nodes = htn_server::settlement::tree(&[root_doc.clone(), child_doc.clone()]);
    assert_eq!(nodes.len(), 2);
    let root_node = nodes.iter().find(|n| n.run_id == "run-root").unwrap();
    let child_node = nodes.iter().find(|n| n.run_id == "run-child").unwrap();

    assert_eq!(root_node.margin_inr, 70.0, "100 locked - 10 spent - 20 sliced");
    assert_eq!(child_node.margin_inr, 15.0, "20 locked - 5 spent");
    assert_eq!(child_node.depth, 1);
    assert_eq!(child_node.parent_run_id.as_deref(), Some("run-root"));
    assert_eq!(child_node.parent_budget_frame.as_deref(), Some("1"));

    let mut weights = std::collections::HashMap::new();
    weights.insert("run-root".to_string(), vec![("alice".to_string(), 1.0)]);
    weights.insert("run-child".to_string(), vec![("bob".to_string(), 1.0)]);
    let shares = htn_server::settlement::royalties(&nodes, &weights);
    let alice = shares.iter().find(|s| s.author == "alice").unwrap();
    let bob = shares.iter().find(|s| s.author == "bob").unwrap();
    assert_eq!(alice.amount_inr, 70.0);
    assert_eq!(bob.amount_inr, 15.0);
}

// ======================= 10. the canvas and the blackboard are one state

#[tokio::test]
async fn canvas_and_blackboard_share_one_revisioned_state() {
    let mock = start_mock(Vec::new(), |_| String::new()).await;

    let procedure = workflow(&format!(
        "1. [Extract]({}/rest)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - outputs: {{ section: $.section }}\n",
        mock.base
    ));

    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("connected.sqlite"), 3_600_000).await;
    let created = post_json(
        &server.base_url(),
        "/api/runs",
        json!({ "procedure": procedure }),
    )
    .await;
    let run_id = created["run_id"].as_str().unwrap().to_string();

    wait_until(&server.base_url(), &run_id, |state| state["status"] == "VERIFIED", Duration::from_secs(15)).await;

    // The document endpoint and the HTML are the same blackboard, and they agree.
    let document = get_json(&server.base_url(), &format!("/api/runs/{run_id}/document")).await;
    let revision = document["revision"].as_u64().unwrap();
    assert_eq!(document["fields"]["section"]["value"], json!("194C"));
    assert_eq!(document["steps"][0]["status"], json!("DONE"));
    assert_eq!(document["escrow"]["locked_inr"], json!(100.0));

    let raw = client()
        .get(format!("{}/api/runs/{run_id}/workspace.html", server.base_url()))
        .send()
        .await
        .unwrap()
        .text()
        .await
        .unwrap();
    assert!(raw.contains(&format!("htn-revision\" content=\"{revision}\"")));
    assert!(raw.contains("data-key=\"section\""));

    // An edit made against a revision the run has left is refused, not applied.
    let stale = client()
        .patch(format!("{}/api/runs/{run_id}/fields", server.base_url()))
        .json(&json!({
            "key": "section",
            "value": "194J",
            "editor": "human:founder",
            "base_revision": revision - 1
        }))
        .send()
        .await
        .unwrap();
    assert_eq!(stale.status(), StatusCode::CONFLICT);
    let body: Value = stale.json().await.unwrap();
    assert_eq!(body["revision"], json!(revision));

    // The same edit against the current revision lands, and bumps the document.
    let patched = patch_json(
        &server.base_url(),
        &format!("/api/runs/{run_id}/fields"),
        json!({
            "key": "section",
            "value": "194J",
            "editor": "human:founder",
            "base_revision": revision
        }),
    )
    .await;
    assert_eq!(patched["revision"], json!(revision + 1));

    let after = get_json(&server.base_url(), &format!("/api/runs/{run_id}/document")).await;
    assert_eq!(after["fields"]["section"]["value"], json!("194J"));
    assert_eq!(after["fields"]["section"]["pinned"], json!(true));
    assert_eq!(after["fields"]["section"]["author"], json!("human:founder"));

    // A whole edited workspace.html goes through the same door, and an old one is still refused.
    let current = client()
        .get(format!("{}/api/runs/{run_id}/workspace.html", server.base_url()))
        .send()
        .await
        .unwrap()
        .text()
        .await
        .unwrap();
    let edited = current.replacen("value=\"194J\"", "value=\"194H\"", 1);
    assert_ne!(edited, current);

    let stale_put = client()
        .put(format!("{}/api/runs/{run_id}/workspace.html", server.base_url()))
        .body(raw.clone())
        .send()
        .await
        .unwrap();
    assert_eq!(
        stale_put.status(),
        StatusCode::CONFLICT,
        "a document from an earlier revision is history, not an edit"
    );

    // Re-opening a finished run bumps the revision again, so a client re-reads and retries — which
    // is exactly what the canvas does when it gets a 409.
    let mut put_body = Value::Null;
    let mut status = StatusCode::CONFLICT;
    for _ in 0..5 {
        let latest = client()
            .get(format!("{}/api/runs/{run_id}/workspace.html", server.base_url()))
            .send()
            .await
            .unwrap()
            .text()
            .await
            .unwrap();
        let edited = latest.replacen("value=\"194J\"", "value=\"194H\"", 1);
        let put = client()
            .put(format!("{}/api/runs/{run_id}/workspace.html", server.base_url()))
            .body(edited)
            .send()
            .await
            .unwrap();
        status = put.status();
        if status == StatusCode::OK {
            put_body = put.json().await.unwrap();
            break;
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    assert_eq!(status, StatusCode::OK);
    assert_eq!(put_body["fields"], json!(["section"]));

    let final_document = get_json(&server.base_url(), &format!("/api/runs/{run_id}/document")).await;
    assert_eq!(final_document["fields"]["section"]["value"], json!("194H"));

    // The canvas patches itself from /document instead of reloading the page.
    let canvas = client()
        .get(format!("{}/runs/{run_id}", server.base_url()))
        .send()
        .await
        .unwrap()
        .text()
        .await
        .unwrap();
    assert!(canvas.contains("/document"), "the canvas reads the blackboard");
    assert!(canvas.contains("base_revision"), "an edit names its revision");
    assert!(
        !canvas.contains("addEventListener(name, reload)"),
        "an event patches the DOM; it does not reload the page"
    );
}
