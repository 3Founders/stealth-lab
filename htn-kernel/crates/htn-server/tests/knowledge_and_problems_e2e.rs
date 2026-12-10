//! Milestone 7, end to end: a blob becomes chunks, a chunk becomes a problem, and an attempt is
//! graded by the contract that launched it.
//!
//! Everything here runs against the kernel's own SQLite and a real axum mock, so the only thing
//! simulated is the outside world a step calls. The embedder is the deterministic one, which is
//! what a keyless install gets — a test that needed an API key would be a test nobody runs.

use std::time::{Duration, Instant};

use axum::routing::post;
use axum::{Json, Router};
use htn_server::room_worker::WorkerConfig;
use htn_server::Server;
use serde_json::{json, Value};

const TENANT_A: &str = "tenant-a";
const TENANT_B: &str = "tenant-b";

// ------------------------------------------------------------------ the mock

async fn start_mock() -> String {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    let router = Router::new()
        .route("/extract", post(extract))
        .route("/verify", post(verify))
        .route("/author", post(author));
    tokio::spawn(async move {
        let _ = axum::serve(listener, router).await;
    });
    base
}

async fn extract() -> Json<Value> {
    Json(json!({ "total": 1000.0, "extracted": true }))
}

async fn verify() -> Json<Value> {
    Json(json!({ "ok": true }))
}

async fn author() -> Json<Value> {
    Json(json!({ "goal_md": "drafted", "inputs": { "total": 1000.0 } }))
}

// ----------------------------------------------------------------- helpers

fn client() -> reqwest::Client {
    reqwest::Client::new()
}

async fn start_server() -> (Server, tempfile::TempDir) {
    let dir = tempfile::tempdir().unwrap();
    let mut config = htn_server::ServerConfig::new(&dir.path().join("m7.sqlite"));
    // The test is the gateway, with no token: the same explicit opt-in slice01spec §7 requires of a private network.
    config.trust_subject_header = true;
    config.workers = WorkerConfig {
        workers: 2,
        lease_ms: 5_000,
        poll_ms: 10,
        poll_backoff_ms: 20,
        max_transitions: 256,
        max_claim_attempts: 8,
    };
    let server = Server::start(config).await.expect("the server starts");
    (server, dir)
}

async fn post_as(base: &str, path: &str, tenant: &str, body: Value) -> (reqwest::StatusCode, Value) {
    let response = client()
        .post(format!("{base}{path}"))
        .header("x-htn-tenant", tenant)
        .json(&body)
        .send()
        .await
        .expect("the request goes out");
    let status = response.status();
    let value = response.json().await.unwrap_or(Value::Null);
    (status, value)
}

async fn get_as(base: &str, path: &str, tenant: &str) -> Value {
    client()
        .get(format!("{base}{path}"))
        .header("x-htn-tenant", tenant)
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
        let room = get_as(base, &format!("/api/rooms/{room_id}"), TENANT_A).await;
        if room["room_status"] == status {
            return room;
        }
        if started.elapsed() > timeout {
            panic!("timed out waiting for {status}; last: {room}");
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
}

/// Wait for the scoreboard to move. The room's status is persisted before the worker records the
/// attempt, so a test that only waited for `VERIFIED` could read the problem one statement early.
async fn wait_attempt(base: &str, problem_id: &str, timeout: Duration) -> Value {
    let started = Instant::now();
    loop {
        let shown = get_as(base, &format!("/api/problems/{problem_id}"), TENANT_A).await;
        if shown["attempt_count"].as_i64().unwrap_or(0) >= 1 {
            return shown;
        }
        if started.elapsed() > timeout {
            panic!("no attempt was recorded; last: {shown}");
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
}

/// A PDF with two content streams, so the extractor has two pages to number.
fn two_page_pdf() -> Vec<u8> {
    let mut out = Vec::new();
    out.extend_from_slice(b"%PDF-1.4\n");
    let pages = [
        "BT /F1 12 Tf 72 720 Td (GST is charged on the taxable value of the supply) Tj ET",
        "BT /F1 12 Tf 72 720 Td (TDS is deducted on the taxable value excluding GST) Tj ET",
    ];
    for (index, page) in pages.iter().enumerate() {
        out.extend_from_slice(
            format!(
                "{} 0 obj\n<< /Length {} >>\nstream\n{}\nendstream\nendobj\n",
                index + 1,
                page.len(),
                page
            )
            .as_bytes(),
        );
    }
    out.extend_from_slice(b"%%EOF\n");
    out
}

fn valid_goal(base: &str) -> String {
    format!(
        "---\nhtn_type: goal\nversion: \"1.0\"\ntrust_ceiling: SESSION_SANDBOX\n\
         max_cost_inr: 10\n---\n# A contract\n\n## Verify\n\n\
         1. [Arithmetic]({base}/verify)\n   - trust: SessionSandbox\n   - max_cost_inr: 1\n   \
         - inputs: {{ total: $.total }}\n   - assert: $.total > 0\n"
    )
}

fn challenger(base: &str) -> String {
    format!(
        "---\nhtn_type: procedure\nversion: \"1.0\"\ntrust_ceiling: SESSION_SANDBOX\n\
         max_cost_inr: 10\n---\n# Challenger\n\n## Steps\n\n\
         1. [Extract]({base}/extract)\n   - trust: SessionSandbox\n   - max_cost_inr: 1\n   \
         - outputs: {{ total: $.total }}\n"
    )
}

// ============================================ 1. ingest a PDF, retrieve it over MCP

#[tokio::test]
async fn ingest_pdf_blob_chunks_embeds_and_retrieves_via_mcp_http() {
    let (server, _dir) = start_server().await;
    let base = server.base_url();

    let uri = server
        .state
        .store_knowledge_blob(TENANT_A, &two_page_pdf(), "application/pdf")
        .await
        .expect("the blob is stored");
    assert!(uri.starts_with("bb://sha256/"), "{uri}");

    let (status, ingested) = post_as(
        &base,
        "/api/knowledge/ingest",
        TENANT_A,
        json!({
            "source_bb_uri": uri,
            "title": "ai-expert.pdf",
            "mime_type": "application/pdf",
            "sensitivity": "INTERNAL",
        }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::OK, "{ingested}");
    assert_eq!(ingested["chunks"], json!(2));
    assert_eq!(ingested["source"]["sensitivity"], json!("INTERNAL"));

    let sources = get_as(&base, "/api/knowledge/sources", TENANT_A).await;
    assert_eq!(sources["sources"].as_array().unwrap().len(), 1);

    // The MCP call: no custom SDK, just JSON-RPC over the stateless transport.
    let response = client()
        .post(format!("{base}/api/mcp/knowledge"))
        .header("authorization", format!("Bearer htn_live_{TENANT_A}_abc123"))
        .header("mcp-protocol-version", "2026-07-28")
        .json(&json!({
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {
                "name": "search_knowledge",
                "arguments": { "query": "TDS on the taxable value", "top_k": 2 },
            },
        }))
        .send()
        .await
        .unwrap();
    let body: Value = response.json().await.unwrap();
    assert_eq!(body["id"], json!(7), "{body}");
    let matches = body["result"]["structuredContent"]["matches"]
        .as_array()
        .unwrap_or_else(|| panic!("no matches: {body}"));
    assert!(!matches.is_empty(), "{body}");
    assert_eq!(
        matches[0]["locator"],
        json!("page:2"),
        "the TDS page should win: {body}"
    );
    assert!(matches[0]["content_text"]
        .as_str()
        .unwrap()
        .contains("TDS"));

    // tools/list advertises both tools, which is what an MCP client discovers first.
    let listed: Value = client()
        .post(format!("{base}/api/mcp/knowledge"))
        .header("x-htn-tenant", TENANT_A)
        .header("mcp-protocol-version", "2026-07-28")
        .json(&json!({ "jsonrpc": "2.0", "id": 1, "method": "tools/list" }))
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    let names: Vec<&str> = listed["result"]["tools"]
        .as_array()
        .unwrap()
        .iter()
        .map(|tool| tool["name"].as_str().unwrap())
        .collect();
    assert_eq!(names, vec!["search_knowledge", "get_problem"]);
}

// ============================================ 2. PRIVATE is refused until sanitized

#[tokio::test]
async fn ifc_blocks_raw_private_blob_ingestion_until_sanitized() {
    use htn_runtime_native::{SandboxLimits, WasmSandbox};

    let (server, _dir) = start_server().await;
    let base = server.base_url();
    let raw = "Invoice from Sharma Logistics Pvt Ltd, PAN ABCDE1234F, Bank Acct 50100293847123, Email ops@sharma.example";

    let uri = server
        .state
        .store_knowledge_blob(TENANT_A, raw.as_bytes(), "text/plain")
        .await
        .unwrap();

    let response = client()
        .post(format!("{base}/api/knowledge/ingest"))
        .header("x-htn-tenant", TENANT_A)
        .json(&json!({ "source_bb_uri": uri, "sensitivity": "PRIVATE" }))
        .send()
        .await
        .unwrap();
    assert_eq!(response.status(), reqwest::StatusCode::FORBIDDEN);
    let refused = response.text().await.unwrap_or_default();
    assert!(refused.contains("PRIVACY_VIOLATION"), "{refused}");
    let sources = get_as(&base, "/api/knowledge/sources", TENANT_A).await;
    assert_eq!(
        sources["sources"].as_array().unwrap().len(),
        0,
        "a refused ingest must not leave a row behind"
    );

    // The sanitizer, run for real, and its output is what gets indexed.
    let sandbox = WasmSandbox::new(SandboxLimits::default()).unwrap();
    let bytes = htn_runtime_native::bundled_verifier("pii-tokenizer").expect("bundled");
    let scrubbed = sandbox
        .run(
            bytes,
            &json!({ "raw_text": raw }),
            Some(&WasmSandbox::digest(bytes)),
        )
        .expect("the sanitizer runs");
    let text = scrubbed["scrubbed_text"].as_str().expect("scrubbed text");
    assert!(!text.contains("50100293847123"), "{text}");

    let safe_uri = server
        .state
        .store_knowledge_blob(TENANT_A, text.as_bytes(), "text/plain")
        .await
        .unwrap();
    let (status, ingested) = post_as(
        &base,
        "/api/knowledge/ingest",
        TENANT_A,
        json!({ "source_bb_uri": safe_uri, "sensitivity": "INTERNAL", "mime_type": "text/plain" }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::OK, "{ingested}");
    assert_eq!(ingested["source"]["sensitivity"], json!("INTERNAL"));
}

// ============================================ 3. tenants cannot see each other's chunks

#[tokio::test]
async fn cross_tenant_knowledge_isolation_in_mcp_search() {
    let (server, _dir) = start_server().await;
    let base = server.base_url();

    let uri = server
        .state
        .store_knowledge_blob(TENANT_A, &two_page_pdf(), "application/pdf")
        .await
        .unwrap();
    let (status, _) = post_as(
        &base,
        "/api/knowledge/ingest",
        TENANT_A,
        json!({ "source_bb_uri": uri, "mime_type": "application/pdf" }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::OK);

    let mine = get_as(&base, "/api/knowledge/sources", TENANT_A).await;
    assert_eq!(mine["sources"].as_array().unwrap().len(), 1);

    let theirs = get_as(&base, "/api/knowledge/sources", TENANT_B).await;
    assert_eq!(
        theirs["sources"].as_array().unwrap().len(),
        0,
        "tenant B must see nothing of tenant A's"
    );

    let (status, searched) = post_as(
        &base,
        "/api/knowledge/search",
        TENANT_B,
        json!({ "query": "TDS on the taxable value", "top_k": 5 }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::OK);
    assert_eq!(
        searched["matches"].as_array().unwrap().len(),
        0,
        "a query from another tenant returns nothing: {searched}"
    );

    // And the same query from the owner finds it.
    let (_, found) = post_as(
        &base,
        "/api/knowledge/search",
        TENANT_A,
        json!({ "query": "TDS on the taxable value", "top_k": 5 }),
    )
    .await;
    assert!(!found["matches"].as_array().unwrap().is_empty(), "{found}");
}

// ============================================ 4. minting a problem

#[tokio::test]
async fn mint_problem_from_knowledge_validates_goal_and_stores_in_db() {
    let (server, _dir) = start_server().await;
    let base = server.base_url();
    let mock = start_mock().await;

    let uri = server
        .state
        .store_knowledge_blob(TENANT_A, b"## Rules\n\nTDS is deducted on the taxable value.\n", "text/markdown")
        .await
        .unwrap();
    let (status, ingested) = post_as(
        &base,
        "/api/knowledge/ingest",
        TENANT_A,
        json!({ "source_bb_uri": uri, "mime_type": "text/markdown", "title": "TDS rules" }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::OK, "{ingested}");
    let source_id = ingested["source"]["source_id"].as_str().unwrap().to_string();

    // A goal with no `## Verify` is refused: nothing could grade an attempt.
    let (status, refused) = post_as(
        &base,
        "/api/problems/mint-from-knowledge",
        TENANT_A,
        json!({ "source_id": source_id, "goal_md": "---\nhtn_type: goal\n---\n# Empty\n" }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::UNPROCESSABLE_ENTITY, "{refused}");

    let (status, created) = post_as(
        &base,
        "/api/problems/mint-from-knowledge",
        TENANT_A,
        json!({
            "source_id": source_id,
            "goal_md": valid_goal(&mock),
            "fixture_inputs": { "total": 1000.0 },
            "difficulty_tier": "EXPERT",
            "bounty_inr": 50.0,
        }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::CREATED, "{created}");
    assert_eq!(created["accepted"], json!(true));
    let problem_id = created["problem"]["problem_id"].as_str().unwrap().to_string();
    assert_eq!(created["problem"]["difficulty_tier"], json!("EXPERT"));
    assert_eq!(created["problem"]["source_bb_uri"], json!(uri));
    assert!(created["problem"]["fixture_workspace_bb_uri"].is_string());

    // It is in the existing `goals` table, not a problem-shaped copy of one.
    let goal_id = created["problem"]["goal_id"].as_str().unwrap();
    let goal = server
        .state
        .db
        .get_goal(goal_id)
        .await
        .unwrap()
        .expect("the goal row exists");
    assert!(goal.body_md.contains("## Verify"));

    let listed = get_as(&base, "/api/problems", TENANT_A).await;
    assert_eq!(listed["problems"].as_array().unwrap().len(), 1);
    assert_eq!(listed["problems"][0]["pass_rate"], Value::Null);

    let shown = get_as(&base, &format!("/api/problems/{problem_id}"), TENANT_A).await;
    assert_eq!(shown["bounty_inr"], json!(50.0));
    assert!(shown["goal_md"].as_str().unwrap().contains("assert"));

    // Another tenant cannot see it.
    let other = client()
        .get(format!("{base}/api/problems/{problem_id}"))
        .header("x-htn-tenant", TENANT_B)
        .send()
        .await
        .unwrap();
    assert_eq!(
        other.status(),
        reqwest::StatusCode::NOT_FOUND,
        "another tenant must not read the problem"
    );
}

// ============================================ 5. an agent attempt is graded by the goal

#[tokio::test]
async fn agent_procedure_attempt_on_problem_auto_grades_via_goal_verify() {
    let (server, _dir) = start_server().await;
    let base = server.base_url();
    let mock = start_mock().await;

    let uri = server
        .state
        .store_knowledge_blob(TENANT_A, b"## Rules\n\nTDS is deducted on the taxable value.\n", "text/markdown")
        .await
        .unwrap();
    let (_, ingested) = post_as(
        &base,
        "/api/knowledge/ingest",
        TENANT_A,
        json!({ "source_bb_uri": uri, "mime_type": "text/markdown" }),
    )
    .await;
    let source_id = ingested["source"]["source_id"].as_str().unwrap().to_string();

    let (status, created) = post_as(
        &base,
        "/api/problems/mint-from-knowledge",
        TENANT_A,
        json!({ "source_id": source_id, "goal_md": valid_goal(&mock), "difficulty_tier": "INTERMEDIATE" }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::CREATED, "{created}");
    let problem_id = created["problem"]["problem_id"].as_str().unwrap().to_string();

    let (status, attempt) = post_as(
        &base,
        &format!("/api/problems/{problem_id}/attempt"),
        TENANT_A,
        json!({ "mode": "procedure", "procedure_md": challenger(&mock) }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::ACCEPTED, "{attempt}");
    let room_id = attempt["room_id"].as_str().unwrap().to_string();

    let room = wait_room(&base, &room_id, "VERIFIED", Duration::from_secs(20)).await;
    assert_eq!(room["fields"]["total"]["value"], json!(1000.0));

    let shown = wait_attempt(&base, &problem_id, Duration::from_secs(20)).await;
    assert_eq!(shown["attempt_count"], json!(1), "{shown}");
    assert_eq!(shown["pass_count"], json!(1), "{shown}");
    assert_eq!(shown["pass_rate"], json!(1.0));
}

// ============================================ 6. a specialist attempt, graded the same way

#[tokio::test]
async fn specialist_human_attempt_solves_problem_and_passes_verify() {
    let (server, _dir) = start_server().await;
    let base = server.base_url();
    let mock = start_mock().await;

    let uri = server
        .state
        .store_knowledge_blob(TENANT_A, b"## Rules\n\nTDS is deducted on the taxable value.\n", "text/markdown")
        .await
        .unwrap();
    let (_, ingested) = post_as(
        &base,
        "/api/knowledge/ingest",
        TENANT_A,
        json!({ "source_bb_uri": uri, "mime_type": "text/markdown" }),
    )
    .await;
    let source_id = ingested["source"]["source_id"].as_str().unwrap().to_string();
    let (_, created) = post_as(
        &base,
        "/api/problems/mint-from-knowledge",
        TENANT_A,
        json!({ "source_id": source_id, "goal_md": valid_goal(&mock) }),
    )
    .await;
    let problem_id = created["problem"]["problem_id"].as_str().unwrap().to_string();

    let (status, attempt) = post_as(
        &base,
        &format!("/api/problems/{problem_id}/attempt"),
        TENANT_A,
        json!({ "mode": "specialist" }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::ACCEPTED, "{attempt}");
    let room_id = attempt["room_id"].as_str().unwrap().to_string();

    let parked = wait_room(&base, &room_id, "SUSPENDED", Duration::from_secs(20)).await;
    let token = parked["suspended"][0]["callback_id"]
        .as_str()
        .expect("the form is waiting on a person")
        .to_string();

    let response = client()
        .post(format!("{base}/api/rooms/{room_id}/steps/1/human-callback"))
        .header("x-htn-tenant", TENANT_A)
        .json(&json!({ "callback_id": token, "payload": { "total": 1000.0 } }))
        .send()
        .await
        .unwrap();
    assert!(response.status().is_success(), "{}", response.status());

    let room = wait_room(&base, &room_id, "VERIFIED", Duration::from_secs(20)).await;
    assert_eq!(room["fields"]["total"]["value"], json!(1000.0));

    let shown = wait_attempt(&base, &problem_id, Duration::from_secs(20)).await;
    assert_eq!(shown["attempt_count"], json!(1));
    assert_eq!(shown["pass_count"], json!(1), "{shown}");
}

// ============================================ 7. a correction becomes a regression problem

#[tokio::test]
async fn human_override_in_execution_room_auto_mines_redacted_regression_problem() {
    let (server, _dir) = start_server().await;
    let base = server.base_url();
    let mock = start_mock().await;

    let procedure = format!(
        "---\nhtn_type: procedure\nversion: \"1.0\"\ntrust_ceiling: SESSION_SANDBOX\n\
         max_cost_inr: 10\n---\n# Corrected run\n\n## Inputs\n\n\
         - `secret`: string (sensitivity: PRIVATE)\n\
         - `approved`: boolean (sensitivity: INTERNAL)\n\n## Steps\n\n\
         1. [Check]({mock}/verify)\n   - trust: SessionSandbox\n   - max_cost_inr: 1\n   \
         - inputs: {{ approved: $.approved }}\n   - assert: $.approved == true\n"
    );

    let (status, created) = post_as(
        &base,
        "/api/rooms",
        TENANT_A,
        json!({
            "procedure": procedure,
            "procedure_path": "corrected.procedure.md",
            "inputs": { "secret": "4111111111111111", "approved": true },
            "owner_id": "alice",
            "tenant_id": TENANT_A,
        }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::ACCEPTED, "{created}");
    let room_id = created["room_id"].as_str().unwrap().to_string();
    let first = wait_room(&base, &room_id, "VERIFIED", Duration::from_secs(20)).await;

    // Nothing pinned yet, so nothing is mined.
    let before = get_as(&base, "/api/problems?difficulty_tier=REGRESSION", TENANT_A).await;
    assert_eq!(before["problems"].as_array().unwrap().len(), 0);

    // A person pins the field. That is the correction the bank exists to keep.
    let revision = first["revision"].as_u64().unwrap();
    let patched = client()
        .patch(format!("{base}/api/rooms/{room_id}/fields"))
        .header("x-htn-tenant", TENANT_A)
        .json(&json!({ "key": "approved", "value": true, "base_revision": revision, "editor": "alice" }))
        .send()
        .await
        .unwrap();
    assert!(patched.status().is_success(), "{}", patched.status());

    // The edit re-opens the room; when it verifies again, the correction is mined.
    let mut mined = Value::Null;
    let started = Instant::now();
    while started.elapsed() < Duration::from_secs(20) {
        let listed = get_as(&base, "/api/problems?difficulty_tier=REGRESSION", TENANT_A).await;
        if let Some(first) = listed["problems"].as_array().and_then(|items| items.first()) {
            mined = first.clone();
            break;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    assert!(!mined.is_null(), "a pinned field must mint a regression problem");

    assert_eq!(mined["difficulty_tier"], json!("REGRESSION"));
    assert_eq!(mined["created_from_room_id"], json!(room_id));
    let fixture_uri = mined["fixture_workspace_bb_uri"]
        .as_str()
        .expect("the fixture is a bb:// URI");

    let (bytes, content_type) = server
        .state
        .read_blob(TENANT_A, fixture_uri)
        .await
        .unwrap()
        .expect("the fixture is readable");
    assert_eq!(content_type, "text/html");
    let html = String::from_utf8_lossy(&bytes);
    assert!(
        !html.contains("4111111111111111"),
        "a PRIVATE value must not survive into the fixture: {html}"
    );
    assert!(html.contains("REDACTED"), "{html}");

    // And the generated contract is a real goal with a machine-checkable gate.
    let goal_id = mined["goal_id"].as_str().unwrap();
    let goal = server.state.db.get_goal(goal_id).await.unwrap().unwrap();
    htn_core::parser::parse_for_path(&goal.body_md, "mined.goal.md")
        .expect("the mined goal parses");
    assert!(goal.body_md.contains("field-equality.wasm"));

    // The gate is real: the verifier imports nothing (the sandbox refuses a module that does) and
    // it grades a matching object as a pass and a wrong one as a failure.
    let sandbox = htn_runtime_native::WasmSandbox::new(
        htn_runtime_native::SandboxLimits::default(),
    )
    .unwrap();
    let bytes = htn_runtime_native::bundled_verifier("field-equality").expect("bundled");
    let digest = htn_runtime_native::WasmSandbox::digest(bytes);
    let passing = sandbox
        .run(
            bytes,
            &json!({ "expected": { "approved": true }, "actual": { "approved": true } }),
            Some(&digest),
        )
        .expect("the equality verifier runs");
    assert_eq!(passing["passed"], json!(true));
    let failing = sandbox
        .run(
            bytes,
            &json!({ "expected": { "approved": true }, "actual": { "approved": false } }),
            Some(&digest),
        )
        .expect("the equality verifier runs");
    assert_eq!(failing["passed"], json!(false));
}

// ============================================ 8. the seed hypertasks parse

#[tokio::test]
async fn seed_hypertasks_validate_cleanly() {
    let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../examples/knowledge-and-problems");
    for (name, kind) in [
        ("ingest-to-embeddings.proce", htn_core::HtnType::Procedure),
        ("mint-problems.goal", htn_core::HtnType::Goal),
        ("mint-problems.proce", htn_core::HtnType::Procedure),
    ] {
        let path = root.join(name);
        let text = std::fs::read_to_string(&path)
            .unwrap_or_else(|e| panic!("{}: {e}", path.display()));
        let workflow = htn_core::parser::parse_for_path(&text, name)
            .unwrap_or_else(|e| panic!("{name}: {e}"));
        assert_eq!(workflow.htn_type, kind, "{name}");
        assert!(!workflow.steps.is_empty(), "{name} has no steps");
        htn_core::ifc::validate(&workflow).unwrap_or_else(|e| panic!("{name}: {e}"));
    }
}
