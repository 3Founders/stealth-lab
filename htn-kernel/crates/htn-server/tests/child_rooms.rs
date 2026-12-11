//! Child rooms: a `[procedure]` step becomes a room of its own (S07 §3.1–§3.3).
//!
//! A child has its own `way_runs` row, its own document, its own lease and its own budget; the
//! parent parks in `WAITING_CHILD` and is woken by the child's finish. These tests run the real
//! worker pool against the SQLite store, with real HTTP mocks for the documents.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use axum::routing::{get, post};
use axum::{Json, Router};
use htn_server::repo::FixtureStore;
use htn_server::room_worker::WorkerConfig;
use htn_runtime_native::adapters::db::DbKind;
use serde_json::{json, Value};

#[derive(Clone)]
struct Mock {
    base: String,
    work: Arc<AtomicU64>,
    verify: Arc<AtomicU64>,
}

async fn start_mock() -> Mock {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    let mock = Mock {
        base,
        work: Arc::new(AtomicU64::new(0)),
        verify: Arc::new(AtomicU64::new(0)),
    };
    let router = Router::new()
        .route("/child.procedure.md", get(child_document))
        .route("/loop.procedure.md", get(loop_document))
        .route("/work", post(work))
        .route("/verify", post(verify))
        .with_state(mock.clone());
    tokio::spawn(async move {
        let _ = axum::serve(listener, router).await;
    });
    mock
}

async fn work(axum::extract::State(mock): axum::extract::State<Mock>) -> Json<Value> {
    mock.work.fetch_add(1, Ordering::SeqCst);
    Json(json!({ "total": 42 }))
}

async fn verify(axum::extract::State(mock): axum::extract::State<Mock>) -> Json<Value> {
    mock.verify.fetch_add(1, Ordering::SeqCst);
    Json(json!({ "ok": true }))
}

/// A procedure that a parent step can name by URL.
async fn child_document(axum::extract::State(mock): axum::extract::State<Mock>) -> String {
    format!(
        "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 10\n---\n\
         # Child\n\n## Steps\n\n\
         1. [Work]({base}/work)\n   - trust: PinnedDomain\n   - max_cost_inr: 2\n   \
         - outputs: {{ child_total: $.total }}\n",
        base = mock.base
    )
}

/// The parent's own document, served at a URL the parent then names: a one-step cycle.
async fn loop_document(axum::extract::State(mock): axum::extract::State<Mock>) -> String {
    format!(
        "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 10\n---\n\
         # Loop\n\n## Steps\n\n\
         1. [Again]({base}/loop.procedure.md)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: {{ again: $.child_total }}\n",
        base = mock.base
    )
}

fn client() -> reqwest::Client {
    reqwest::Client::new()
}

async fn post_json(base: &str, path: &str, body: Value) -> (reqwest::StatusCode, Value) {
    let response = client()
        .post(format!("{base}{path}"))
        .json(&body)
        .send()
        .await
        .expect("the request goes out");
    let status = response.status();
    let value = response.json().await.unwrap_or(Value::Null);
    (status, value)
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

async fn start_server(
    database: &std::path::Path,
    store: FixtureStore,
    workers: usize,
    child_rooms: bool,
) -> htn_server::Server {
    let mut config = htn_server::ServerConfig::new(database);
    config.store = Some(Arc::new(store));
    config.trust_subject_header = true;
    config.child_rooms = child_rooms;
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

fn procedure(steps: &str) -> String {
    format!(
        "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 20\n---\n\
         # Parent\n\n## Steps\n\n{steps}"
    )
}

#[tokio::test]
async fn a_procedure_step_becomes_a_child_room_and_the_parent_resumes() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("child.sqlite"), FixtureStore::new(), 3, true).await;

    let parent = procedure(&format!(
        "1. [Child]({base}/child.procedure.md)\n   - trust: PinnedDomain\n   - max_cost_inr: 3\n   \
         - outputs: {{ child_total: $.child_total }}\n\n\
         2. [Verify]({base}/verify)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: {{ ok: $.ok }}\n",
        base = mock.base
    ));
    let (status, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": parent, "owner_id": "alice", "tenant_id": "tenant-a" }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::ACCEPTED, "{created}");
    let room_id = created["room_id"].as_str().unwrap().to_string();

    let room = wait_room(&server.base_url(), &room_id, "VERIFIED", Duration::from_secs(20)).await;
    assert_eq!(
        room["fields"]["child_total"]["value"],
        json!(42),
        "the parent read the child's output: {room}"
    );
    assert_eq!(room["fields"]["ok"]["value"], json!(true), "step 2 ran after the child");

    // The child is a room: its own row, its own document, its own budget.
    let children = get_json(&server.base_url(), &format!("/api/rooms/{room_id}/children")).await;
    let children = children["children"].as_array().expect("a list of children");
    assert_eq!(children.len(), 1, "{children:?}");
    let child = &children[0];
    assert_eq!(child["parent_coord"], json!("1"));
    assert_eq!(child["status"], json!("VERIFIED"), "{child}");
    assert_eq!(
        child["locked_inr"], json!(3.0),
        "the child's root frame is the slice the parent paid"
    );
    assert_eq!(mock.work.load(Ordering::SeqCst), 1, "the child ran once");

    // The parent paid the slice and nothing else: a delegated step settles no money of its own, so
    // the only settled money here is step 2's.
    assert_eq!(
        room["escrow"]["settled_inr"],
        json!(1.0),
        "only the parent's own step settles: {room}"
    );
    assert_eq!(
        mock.verify.load(Ordering::SeqCst),
        1,
        "the parent's own step still runs"
    );
}

#[tokio::test]
async fn a_procedure_that_names_itself_is_refused_as_a_cycle() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("loop.sqlite"), FixtureStore::new(), 2, true).await;

    // The parent *is* the document it names, so the spawn would be the same procedure running
    // inside itself.
    let parent = format!(
        "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 10\n---\n\
         # Loop\n\n## Steps\n\n\
         1. [Again]({base}/loop.procedure.md)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: {{ again: $.child_total }}\n",
        base = mock.base
    );
    let (_, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": parent, "owner_id": "alice" }),
    )
    .await;
    let room_id = created["room_id"].as_str().unwrap().to_string();

    let room = wait_room(&server.base_url(), &room_id, "ROLLED_BACK", Duration::from_secs(20)).await;
    let step = room["steps"]
        .as_array()
        .unwrap()
        .iter()
        .find(|step| step["coord"] == "1")
        .expect("step 1 is in the document");
    assert_eq!(step["status"], "FAILED");
    let detail = step["detail"].to_string();
    assert!(
        detail.contains("RECURSION_CYCLE"),
        "the step names the refusal: {step}"
    );
    assert_eq!(
        room["escrow"]["refunded_inr"], room["escrow"]["locked_inr"],
        "a refused spawn refunds the run: {}",
        room["escrow"]
    );
    let children = get_json(&server.base_url(), &format!("/api/rooms/{room_id}/children")).await;
    assert_eq!(children["children"].as_array().unwrap().len(), 0);
}

#[tokio::test]
async fn a_child_inherits_the_taint_of_what_its_parent_step_read() {
    // The child's document is fresh, so its inputs would be `INTERNAL` by default. The rule that
    // stops a `PRIVATE` value being laundered across the room boundary is this inherited level,
    // applied to every child input at spawn time. It is asserted directly because the static IFC
    // pass already refuses the *external* case a room-level test would need to build.
    let parent = "---\nhtn_type: procedure\ntrust_ceiling: SESSION_SANDBOX\nmax_cost_inr: 20\n---\n\
                  # Taint\n\n## Inputs\n\n- `invoice`: text (sensitivity: PRIVATE)\n\n## Steps\n\n\
                  1. [Child](db://procedures/child)\n   - trust: SessionSandbox\n   - max_cost_inr: 3\n   \
                  - inputs: { invoice: $.invoice }\n";
    let workflow = htn_core::parse_procedure(parent).expect("parses");
    let (_, doc) = htn_core::Engine::init(
        &workflow,
        None,
        [("invoice".to_string(), json!("PAN AABCS1429B"))]
            .into_iter()
            .collect(),
        "run-taint",
        1,
    )
    .expect("init");
    let coord = htn_core::StepCoord::parse("1").unwrap();
    assert_eq!(
        htn_server::room_worker::inherited_sensitivity(&doc, &coord),
        htn_core::Sensitivity::Private,
        "a child of a step that read PRIVATE is PRIVATE"
    );

    let public = parent.replace(" (sensitivity: PRIVATE)", "");
    let workflow = htn_core::parse_procedure(&public).expect("parses");
    let (_, doc) = htn_core::Engine::init(&workflow, None, Default::default(), "run-public", 1)
        .expect("init");
    assert_eq!(
        htn_server::room_worker::inherited_sensitivity(&doc, &coord),
        htn_core::Sensitivity::Internal,
        "a declared input defaults to INTERNAL; nothing private was read, so nothing is raised"
    );
}

#[tokio::test]
async fn the_kill_switch_runs_the_child_inline_and_creates_no_room() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    // Child rooms off: the step still runs, inside the parent's worker, as it did before S07.
    let server = start_server(&dir.path().join("inline.sqlite"), FixtureStore::new(), 2, false).await;

    let parent = procedure(&format!(
        "1. [Child]({base}/child.procedure.md)\n   - trust: PinnedDomain\n   - max_cost_inr: 3\n   \
         - outputs: {{ child_total: $.child_total }}\n",
        base = mock.base
    ));
    let (_, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": parent, "owner_id": "alice" }),
    )
    .await;
    let room_id = created["room_id"].as_str().unwrap().to_string();

    let room = wait_room(&server.base_url(), &room_id, "VERIFIED", Duration::from_secs(20)).await;
    assert_eq!(room["fields"]["child_total"]["value"], json!(42));
    let children = get_json(&server.base_url(), &format!("/api/rooms/{room_id}/children")).await;
    assert_eq!(
        children["children"].as_array().unwrap().len(),
        0,
        "the kill switch creates no child room"
    );
}

#[tokio::test]
async fn a_goal_step_resolves_a_stored_goal_as_a_child_room() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let goal = format!(
        "---\nhtn_type: goal\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 5\n---\n\
         # Checked\n\n## Verify\n\n\
         1. [Check]({base}/verify)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - assert: $.ok == true\n   - outputs: {{ checked: $.ok }}\n",
        base = mock.base
    );
    let store = FixtureStore::new().add(DbKind::Goal, "goal-42", "alice", "public", goal);
    let server = start_server(&dir.path().join("goal.sqlite"), store, 3, true).await;

    let parent = procedure(
        "1. [Checked](goal://goal-42)\n   - trust: PinnedDomain\n   - max_cost_inr: 4\n   \
         - outputs: { checked: $.checked }\n",
    );
    let (status, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": parent, "owner_id": "alice" }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::ACCEPTED, "{created}");
    let room_id = created["room_id"].as_str().unwrap().to_string();

    let room = wait_room(&server.base_url(), &room_id, "VERIFIED", Duration::from_secs(20)).await;
    assert_eq!(
        room["fields"]["checked"]["value"],
        json!(true),
        "the parent read the child goal's output: {room}"
    );
    let children = get_json(&server.base_url(), &format!("/api/rooms/{room_id}/children")).await;
    let children = children["children"].as_array().unwrap();
    assert_eq!(children.len(), 1);
    assert_eq!(children[0]["status"], json!("VERIFIED"));
    assert_eq!(children[0]["locked_inr"], json!(4.0));
}

/// S10 §3.10 / Exit Test #8: a step that names a stored Way by `db://procedures/<id>`.
///
/// The child Way is a buyer intake followed by work. Its intake must not pause a second time — the
/// parent already collected the answer and forwarded it — and the child's outputs must come back to
/// the parent under the step's key.
#[tokio::test]
async fn a_stored_way_runs_as_a_child_room_and_its_intake_does_not_pause_again() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let inner = format!(
        "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 10\n---\n\
         # Inner Way\n\n## Steps\n\n\
         1. [Your goal](human:self)\n   - trust: SessionSandbox\n   - max_cost_inr: 0\n   \
         - assignee: buyer\n   - inputs: {{ topic: $.topic }}\n   - outputs: {{ topic: $.topic }}\n\n\
         2. [Work]({base}/work)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - inputs: {{ topic: $.topic }}\n   - outputs: {{ child_total: $.total }}\n",
        base = mock.base
    );
    let store = FixtureStore::new().add(DbKind::Procedure, "inner-way", "alice", "public", inner);
    let server = start_server(&dir.path().join("stored-way.sqlite"), store, 3, true).await;

    let parent = procedure(
        "1. [Run the approved Way][procedure][db://procedures/inner-way]\n   - trust: PinnedDomain\n   \
         - max_cost_inr: 4\n   - inputs: { topic: $.topic }\n   - outputs: { inner: $ }\n",
    );
    let (status, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": parent, "owner_id": "alice", "inputs": { "topic": "climate risk" } }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::ACCEPTED, "{created}");
    let room_id = created["room_id"].as_str().unwrap().to_string();

    let room = wait_room(&server.base_url(), &room_id, "VERIFIED", Duration::from_secs(20)).await;
    // The child's whole output object is the step's output, so the parent reads `child_total` under it.
    assert_eq!(
        room["fields"]["inner"]["value"]["child_total"],
        json!(42),
        "the parent read the child's outputs: {room}"
    );

    let children = get_json(&server.base_url(), &format!("/api/rooms/{room_id}/children")).await;
    let children = children["children"].as_array().expect("a list of children");
    assert_eq!(children.len(), 1, "{children:?}");
    let child_room = children[0]["room_id"].as_str().expect("the child names its room").to_string();
    assert_eq!(children[0]["status"], json!("VERIFIED"), "{children:?}");

    let child = get_json(&server.base_url(), &format!("/api/rooms/{child_room}")).await;
    assert_eq!(
        child["steps"][0]["status"],
        json!("DONE"),
        "the child's intake was completed from the forwarded answer, not paused again: {child}"
    );
    assert_eq!(child["fields"]["topic"]["value"], json!("climate risk"));
    assert_eq!(mock.work.load(Ordering::SeqCst), 1, "the child's work ran once");
}
