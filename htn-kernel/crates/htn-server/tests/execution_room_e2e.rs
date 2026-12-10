//! Execution rooms, end to end: enqueue, lease, background execution, recovery and the canvas.
//!
//! The product's tables are represented by [`FixtureStore`] — the same `HypertextStore` trait the
//! Postgres implementation satisfies, so these tests exercise the code path that reads
//! `procedures`/`goals` without needing a database server. Everything else is real: the kernel, the
//! worker pool, the HTTP surface and the persisted `workspace.html`.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use axum::routing::post;
use axum::{Json, Router};
use htn_runtime_native::adapters::db::DbKind;
use htn_server::repo::FixtureStore;
use htn_server::room_worker::WorkerConfig;
use serde_json::{json, Value};

// ------------------------------------------------------------------ the mock

#[derive(Clone)]
struct Mock {
    base: String,
    extract: Arc<AtomicU64>,
    journal: Arc<AtomicU64>,
    commits: Arc<AtomicU64>,
    /// Calls to `/once`: the first answers 200, every later one 500.
    once: Arc<AtomicU64>,
}

async fn start_mock() -> Mock {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    let mock = Mock {
        base,
        extract: Arc::new(AtomicU64::new(0)),
        journal: Arc::new(AtomicU64::new(0)),
        commits: Arc::new(AtomicU64::new(0)),
        once: Arc::new(AtomicU64::new(0)),
    };
    let router = Router::new()
        .route("/extract", post(extract))
        .route("/journal", post(journal))
        .route("/verify", post(verify))
        .route("/commit", post(commit))
        .route("/once", post(once))
        .route("/level1.proce", axum::routing::get(level1))
        .route("/level2.proce", axum::routing::get(level2))
        .route("/level3.proce", axum::routing::get(level3))
        .route("/self.proce", axum::routing::get(calls_itself))
        .with_state(mock.clone());
    tokio::spawn(async move {
        let _ = axum::serve(listener, router).await;
    });
    mock
}

async fn commit(
    axum::extract::State(mock): axum::extract::State<Mock>,
    headers: axum::http::HeaderMap,
) -> Json<Value> {
    mock.commits.fetch_add(1, Ordering::SeqCst);
    Json(json!({
        "committed": true,
        "idempotency_key": headers.get("idempotency-key").and_then(|v| v.to_str().ok()),
    }))
}

/// The step's own call is the first request and succeeds; its commit is the second and fails.
async fn once(
    axum::extract::State(mock): axum::extract::State<Mock>,
) -> axum::response::Response {
    use axum::response::IntoResponse;
    let call = mock.once.fetch_add(1, Ordering::SeqCst);
    if call == 0 {
        (axum::http::StatusCode::OK, Json(json!({ "total": 7 }))).into_response()
    } else {
        (axum::http::StatusCode::INTERNAL_SERVER_ERROR, "no").into_response()
    }
}

async fn extract(
    axum::extract::State(mock): axum::extract::State<Mock>,
    Json(body): Json<Value>,
) -> Json<Value> {
    mock.extract.fetch_add(1, Ordering::SeqCst);
    let bump = body.get("total").and_then(Value::as_f64).unwrap_or(0.0);
    Json(json!({ "total": 1000.0 + bump, "extracted": true }))
}

async fn verify() -> Json<Value> {
    Json(json!({ "ok": true }))
}

async fn journal(
    axum::extract::State(mock): axum::extract::State<Mock>,
    Json(body): Json<Value>,
) -> Json<Value> {
    mock.journal.fetch_add(1, Ordering::SeqCst);
    Json(json!({ "posted": true, "received": body }))
}

/// A child document with no `htn_type:` in its frontmatter — the `.proce` filename is what says it
/// is a procedure, which is the spelling this test exists to exercise.
fn child_doc(base: &str, title: &str, next: &str) -> String {
    format!(
        "---\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 10\n---\n\
         # {title}\n\n## Steps\n\n\
         1. [{title} step]({base}{next})\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: {{ total: $.total }}\n"
    )
}

async fn level1(axum::extract::State(mock): axum::extract::State<Mock>) -> String {
    child_doc(&mock.base, "Level one", "/level2.proce")
}

async fn level2(axum::extract::State(mock): axum::extract::State<Mock>) -> String {
    child_doc(&mock.base, "Level two", "/level3.proce")
}

async fn level3(axum::extract::State(mock): axum::extract::State<Mock>) -> String {
    format!(
        "---\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 10\n---\n\
         # Level three\n\n## Steps\n\n\
         1. [Extract]({base}/extract)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: {{ total: $.total }}\n",
        base = mock.base
    )
}

async fn calls_itself(axum::extract::State(mock): axum::extract::State<Mock>) -> String {
    child_doc(&mock.base, "Calls itself", "/self.proce")
}

// ----------------------------------------------------------------- helpers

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

/// A refusal is `(StatusCode, String)`, so it is text rather than JSON. This is how a test reads
/// the message a caller would actually see.
async fn post_text(base: &str, path: &str, body: Value) -> (reqwest::StatusCode, String) {
    let response = client()
        .post(format!("{base}{path}"))
        .json(&body)
        .send()
        .await
        .expect("the request goes out");
    let status = response.status();
    (status, response.text().await.unwrap_or_default())
}

async fn get_json(base: &str, path: &str) -> Value {    client()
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
) -> htn_server::Server {
    let mut config = htn_server::ServerConfig::new(database);
    config.store = Some(Arc::new(store));
    // The test is the gateway: it calls the room endpoints directly, with no HTN_INTERNAL_TOKEN, which the kernel now
    // refuses by default (slice01spec §7). This is the same explicit opt-in a single-process deployment makes.
    config.trust_subject_header = true;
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
        "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 100\n---\n\
         # Room test\n\n## Steps\n\n{steps}"
    )
}

// ============================ 1. stored procedure + goal, 202, background

#[tokio::test]
async fn a_stored_procedure_and_goal_run_in_the_background_and_sync_back() {
    let mock = start_mock().await;

    let stored_procedure = procedure(
        &format!(
            "1. [Extract]({base}/extract)\n   - trust: PinnedDomain\n   - max_cost_inr: 2\n   \
             - outputs: {{ total: $.total }}\n",
            base = mock.base
        ),
    );
    let stored_goal = format!(
        "---\nhtn_type: goal\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 100\n---\n\
         # Verified\n\n## Verify\n\n\
         1. [Arithmetic]({base}/verify)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - assert: $.total > 0\n",
        base = mock.base
    );

    let store = FixtureStore::new()
        .add(
            DbKind::Procedure,
            "invoice-fast",
            "alice",
            "public",
            stored_procedure.clone(),
        )
        .add(
            DbKind::Goal,
            "payout",
            "alice",
            "public",
            stored_goal.clone(),
        );

    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("rooms.sqlite"), store, 2).await;

    assert!(
        server.state.hal.has_store(),
        "the host was given the product's tables"
    );

    let (status, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({
            "procedure": stored_procedure,
            "procedure_path": "invoice-fast.proce",
            "goal": stored_goal,
            "goal_path": "payout.goal",
            "owner_id": "alice",
            "tenant_id": "tenant-a",
            "webhook_url": "http://127.0.0.1:1/never",
        }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::ACCEPTED, "{created}");
    assert_eq!(created["status"], json!("QUEUED"));
    let room_id = created["room_id"].as_str().unwrap().to_string();
    assert_eq!(
        created["room_url"],
        json!(format!("/rooms/{room_id}")),
        "the caller is told where to watch"
    );

    let room = wait_room(&server.base_url(), &room_id, "VERIFIED", Duration::from_secs(20)).await;
    assert_eq!(room["status"], json!("VERIFIED"));
    assert_eq!(room["fields"]["total"]["value"], json!(1000.0));
    assert_eq!(
        room["outputs_json"]["total"],
        json!(1000.0),
        "non-private outputs are written back to the room row"
    );
    assert_eq!(mock.extract.load(Ordering::SeqCst), 1);

    // The row itself carries the revision, the spend and the lease state.
    let mut row = server
        .state
        .db
        .load(&room_id)
        .await
        .unwrap()
        .expect("the room row exists");
    assert_eq!(row.status, "VERIFIED");
    assert!(row.current_revision > 1);
    // `persist` writes VERIFIED and `park` then releases the lease, so a read can land between the two writes.
    // Wait for the release instead of assuming both were observed together; the assertion is unchanged.
    for _ in 0..200 {
        if row.lease_owner.is_none() {
            break;
        }
        tokio::time::sleep(Duration::from_millis(10)).await;
        row = server
            .state
            .db
            .load(&room_id)
            .await
            .unwrap()
            .expect("the room row exists");
    }
    assert_eq!(row.lease_owner, None, "a finished room holds no lease");
    assert!(row.escrow_spent_inr.unwrap_or(0.0) >= 0.0);
    // `attempt_count` counts claims that produced nothing: the checkpoint this run wrote resets it.
    // The poison-pill cap reads the same counter, so a room that keeps finishing is never mistaken
    // for one that keeps crashing.
    assert_eq!(row.attempt_count, 0, "progress resets the poison-pill counter");
}

// ================================== 2. db:// recursion and tenant isolation

#[tokio::test]
async fn a_db_step_recurses_into_a_stored_procedure_and_cannot_cross_a_tenant() {
    let mock = start_mock().await;

    let child = procedure(
        &format!(
            "1. [Child extract]({base}/extract)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
             - outputs: {{ child_total: $.total }}\n",
            base = mock.base
        ),
    );
    let secret = procedure(
        &format!(
            "1. [Secret]({base}/extract)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
             - outputs: {{ leaked: $.total }}\n",
            base = mock.base
        ),
    );

    let store = FixtureStore::new()
        .add(DbKind::Procedure, "child", "alice", "public", child)
        .add(DbKind::Procedure, "alice-secret", "alice", "private", secret);

    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("recursion.sqlite"), store, 2).await;

    // (a) alice's room may recurse into her own stored procedure.
    let parent = procedure(
        "1. [Run the stored child](db://procedures/child)\n   - trust: PinnedDomain\n   \
         - max_cost_inr: 5\n   - outputs: { child_total: $.child_total }\n",
    );
    let (status, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": parent, "owner_id": "alice", "tenant_id": "tenant-a" }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::ACCEPTED, "{created}");
    let room_id = created["room_id"].as_str().unwrap().to_string();
    let room = wait_room(&server.base_url(), &room_id, "VERIFIED", Duration::from_secs(20)).await;
    assert_eq!(room["fields"]["child_total"]["value"], json!(1000.0));
    assert_eq!(mock.extract.load(Ordering::SeqCst), 1);

    // The child's spend is charged to the parent step, so the parent's ledger is not free.
    let row = server.state.db.load(&room_id).await.unwrap().unwrap();
    assert!(
        row.escrow_spent_inr.unwrap_or(0.0) > 0.0,
        "the parent settled what the child spent: {row:?}"
    );

    // (b) bob may not read alice's private procedure — and the refusal does not say it exists.
    let snoop = procedure(
        "1. [Try it](db://procedures/alice-secret)\n   - trust: PinnedDomain\n   - max_cost_inr: 5\n",
    );
    let (status, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": snoop, "owner_id": "bob", "tenant_id": "tenant-b" }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::ACCEPTED, "{created}");
    let room_id = created["room_id"].as_str().unwrap().to_string();

    let room = wait_room(&server.base_url(), &room_id, "ROLLED_BACK", Duration::from_secs(20)).await;
    let error = room["last_error"].as_str().unwrap_or_default().to_string();
    assert!(
        error.contains("not available"),
        "the refusal is indistinguishable from a missing row: {error}"
    );
    assert!(
        !error.contains("forbidden") && !error.contains("private"),
        "a step must not learn that the row exists: {error}"
    );
    assert_eq!(mock.extract.load(Ordering::SeqCst), 1, "nothing ran for bob");
}

// ======================= 3. concurrency: a parked room blocks nothing

#[tokio::test]
async fn a_room_waiting_on_a_person_does_not_block_another_room() {
    let mock = start_mock().await;

    let waiting = procedure(
        "1. [Approve](htn://human/approve)\n   - trust: SessionSandbox\n   - max_cost_inr: 1\n   \
         - outputs: { approved: $.approved }\n",
    );
    let quick = procedure(
        &format!(
            "1. [Extract]({base}/extract)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
             - outputs: {{ total: $.total }}\n",
            base = mock.base
        ),
    );

    let dir = tempfile::tempdir().unwrap();
    // One worker is enough to prove the point: if a parked room held the worker, the second room
    // could never finish.
    let server = start_server(&dir.path().join("concurrency.sqlite"), FixtureStore::new(), 1).await;

    let (_, waiting_room) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": waiting, "owner_id": "alice" }),
    )
    .await;
    let waiting_id = waiting_room["room_id"].as_str().unwrap().to_string();

    let (_, quick_room) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": quick, "owner_id": "alice" }),
    )
    .await;
    let quick_id = quick_room["room_id"].as_str().unwrap().to_string();

    // The parked room reaches SUSPENDED and stays there.
    let suspended =
        wait_room(&server.base_url(), &waiting_id, "SUSPENDED", Duration::from_secs(20)).await;
    assert_eq!(suspended["status"], json!("RUNNING"));

    // The second room still finishes, on the same single worker.
    wait_room(&server.base_url(), &quick_id, "VERIFIED", Duration::from_secs(20)).await;
    let still_waiting = get_json(&server.base_url(), &format!("/api/rooms/{waiting_id}")).await;
    assert_eq!(still_waiting["room_status"], json!("SUSPENDED"));
}

// ========================= 4. crash recovery from the persisted document

#[tokio::test]
async fn an_expired_lease_is_reclaimed_and_the_run_resumes_without_rebilling() {
    let mock = start_mock().await;

    let procedure_text = procedure(
        &format!(
            "1. [Extract]({base}/extract)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
             - outputs: {{ total: $.total }}\n\n\
             2. [Journal]({base}/journal)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
             - inputs: {{ total: $.total }}\n   - outputs: {{ posted: $.posted }}\n",
            base = mock.base
        ),
    );

    let dir = tempfile::tempdir().unwrap();
    // Zero workers: nothing claims the room, so the test can simulate a crash precisely.
    let server = start_server(&dir.path().join("crash.sqlite"), FixtureStore::new(), 0).await;

    let (_, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": procedure_text, "owner_id": "alice" }),
    )
    .await;
    let room_id = created["room_id"].as_str().unwrap().to_string();

    // A worker claimed it, ran step 1, and died without clearing its lease.
    let now = server.state.now() as i64;
    sqlx::query(
        "UPDATE runs SET lease_owner = 'dead-worker', lease_expires_at_ms = ?2,
                         status = 'RUNNING', attempt_count = 1
          WHERE run_id = ?1",
    )
    .bind(&room_id)
    .bind(now - 1)
    .execute(server.state.db.pool())
    .await
    .unwrap();

    // The document from before the crash is what the next worker resumes from.
    let resumed = htn_server::room_worker::drain_once(
        &server.state,
        "worker-recovery",
        &WorkerConfig {
            workers: 1,
            lease_ms: 5_000,
            poll_ms: 10,
            poll_backoff_ms: 20,
            max_transitions: 256,
            max_claim_attempts: 8,
        },
    )
    .await;
    assert!(resumed.is_some(), "the expired lease was claimable");

    let room = wait_room(&server.base_url(), &room_id, "VERIFIED", Duration::from_secs(20)).await;
    assert_eq!(room["fields"]["posted"]["value"], json!(true));

    let row = server.state.db.load(&room_id).await.unwrap().unwrap();
    // One claim died and one finished, and the finishing one wrote a checkpoint — which is what
    // resets the counter. The crash is still visible in the document and in `current_revision`; the
    // counter exists to catch a room that never gets that far (see the poison-pill test).
    assert_eq!(row.attempt_count, 0, "the resumed claim made progress");
    assert_eq!(row.lease_owner, None);
    assert!(row.current_revision >= 1);
}

// ============ 5. human approval, an inline edit, and the stale re-run

#[tokio::test]
async fn a_person_approves_and_an_edit_wakes_the_worker_to_rerun_downstream() {
    let mock = start_mock().await;

    let procedure_text = procedure(
        &format!(
            "1. [Extract]({base}/extract)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
             - outputs: {{ total: $.total }}\n\n\
             2. [Approve](htn://human/approve)\n   - trust: SessionSandbox\n   - max_cost_inr: 1\n   \
             - outputs: {{ approved: $.approved }}\n\n\
             3. [Journal]({base}/journal)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
             - inputs: {{ total: $.total, approved: $.approved }}\n   - outputs: {{ posted: $.posted }}\n",
            base = mock.base
        ),
    );

    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("human.sqlite"), FixtureStore::new(), 2).await;

    let (_, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": procedure_text, "owner_id": "alice", "tenant_id": "tenant-a" }),
    )
    .await;
    let room_id = created["room_id"].as_str().unwrap().to_string();

    // The room parks on the person, and names the callback they must present.
    let suspended =
        wait_room(&server.base_url(), &room_id, "SUSPENDED", Duration::from_secs(20)).await;
    let token = suspended["suspended"][0]["callback_id"]
        .as_str()
        .expect("a suspended step names its callback")
        .to_string();
    assert_eq!(mock.journal.load(Ordering::SeqCst), 0, "step 3 has not run");

    // A wrong token is refused.
    let wrong = client()
        .post(format!(
            "{}/api/rooms/{room_id}/steps/2/human-callback",
            server.base_url()
        ))
        .json(&json!({ "callback_id": "not-the-token", "payload": {} }))
        .send()
        .await
        .unwrap();
    assert_eq!(wrong.status(), reqwest::StatusCode::UNAUTHORIZED);

    let approved = client()
        .post(format!(
            "{}/api/rooms/{room_id}/steps/2/human-callback",
            server.base_url()
        ))
        .json(&json!({ "callback_id": token, "payload": { "approved": true } }))
        .send()
        .await
        .unwrap();
    assert_eq!(approved.status(), reqwest::StatusCode::OK);

    let room = wait_room(&server.base_url(), &room_id, "VERIFIED", Duration::from_secs(20)).await;
    assert_eq!(room["fields"]["approved"]["value"], json!(true));
    assert_eq!(room["fields"]["posted"]["value"], json!(true));
    assert_eq!(mock.journal.load(Ordering::SeqCst), 1);
    assert_eq!(
        room["outputs_json"]["posted"],
        json!(true),
        "the terminal sync wrote the outputs back"
    );

    // --- a person edits a field a downstream step read ---------------------------------------
    let revision = room["revision"].as_u64().unwrap();
    // The route refuses an edit while a worker holds the lease, and the run can be between steps at the instant this
    // line runs. Wait for it to be waiting rather than racing it: the contract is "edit it when it is waiting".
    let mut status = reqwest::StatusCode::CONFLICT;
    let mut edited = Value::Null;
    for _ in 0..80 {
        let response = client()
            .patch(format!("{}/api/rooms/{room_id}/fields", server.base_url()))
            .json(&json!({
                "key": "total",
                "value": 2500.0,
                "editor": "human:alice",
                "base_revision": revision
            }))
            .send()
            .await
            .unwrap();
        status = response.status();
        edited = response.json::<Value>().await.unwrap_or(Value::Null);
        if status != reqwest::StatusCode::CONFLICT {
            break;
        }
        tokio::time::sleep(Duration::from_millis(25)).await;
    }
    assert_eq!(status, reqwest::StatusCode::OK, "{edited}");

    // Step 3 read `total`, so it re-runs; step 1 is untouched because the edit pinned its output.
    let after = wait_room(&server.base_url(), &room_id, "VERIFIED", Duration::from_secs(20)).await;
    assert_eq!(after["fields"]["total"]["value"], json!(2500.0));
    assert_eq!(after["fields"]["total"]["pinned"], json!(true));
    assert_eq!(
        mock.extract.load(Ordering::SeqCst),
        1,
        "the upstream extraction did not run again"
    );
    assert_eq!(
        mock.journal.load(Ordering::SeqCst),
        2,
        "the downstream journal step re-ran from the edited value"
    );
    assert_eq!(after["outputs_json"]["total"], json!(2500.0));

    // A second edit that still names the old revision is refused with the current one.
    let stale = client()
        .patch(format!("{}/api/rooms/{room_id}/fields", server.base_url()))
        .json(&json!({
            "key": "total",
            "value": 1.0,
            "base_revision": revision
        }))
        .send()
        .await
        .unwrap();
    assert_eq!(stale.status(), reqwest::StatusCode::CONFLICT);
}

// ================================ 6. blobs and the ACL that guards them

#[tokio::test]
async fn a_blob_is_sealed_at_rest_and_only_the_room_can_read_it() {
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("blobs.sqlite"), FixtureStore::new(), 1).await;

    let procedure_text = procedure(
        "1. [Approve](htn://human/approve)\n   - trust: SessionSandbox\n   - max_cost_inr: 1\n",
    );
    let (_, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": procedure_text, "owner_id": "alice", "tenant_id": "tenant-a" }),
    )
    .await;
    let room_id = created["room_id"].as_str().unwrap().to_string();

    let bytes = b"%PDF-1.7 vendor invoice, bank account 50100293847123";
    let uploaded = client()
        .post(format!("{}/api/rooms/{room_id}/blobs", server.base_url()))
        .header("content-type", "application/pdf")
        .header("x-htn-subject", "alice")
        .body(bytes.to_vec())
        .send()
        .await
        .unwrap();
    assert_eq!(uploaded.status(), reqwest::StatusCode::CREATED);
    let body: Value = uploaded.json().await.unwrap();
    let uri = body["uri"].as_str().unwrap().to_string();
    assert!(uri.starts_with("bb://sha256/"), "{uri}");
    let digest = body["digest"].as_str().unwrap().to_string();

    // The row holds ciphertext, not the bytes.
    let (sealed, _) = server
        .state
        .db
        .get_blob(&digest, &room_id)
        .await
        .unwrap()
        .expect("the blob is stored");
    assert!(
        !sealed.windows(bytes.len()).any(|window| window == bytes),
        "the plaintext must not be in the row"
    );

    // The owner reads it back byte for byte.
    let downloaded = client()
        .get(format!("{}/api/rooms/{room_id}/blobs/{digest}", server.base_url()))
        .header("x-htn-subject", "alice")
        .send()
        .await
        .unwrap();
    assert_eq!(downloaded.status(), reqwest::StatusCode::OK);
    assert_eq!(downloaded.bytes().await.unwrap().as_ref(), bytes);

    // Another tenant cannot read the room at all.
    let other_tenant = client()
        .get(format!("{}/api/rooms/{room_id}", server.base_url()))
        .header("x-htn-subject", "mallory")
        .header("x-htn-tenant", "tenant-b")
        .send()
        .await
        .unwrap();
    assert_eq!(other_tenant.status(), reqwest::StatusCode::FORBIDDEN);

    // A viewer may read the room but not upload into it.
    server
        .state
        .db
        .grant(&room_id, "bob", htn_server::db::RoomRole::Viewer)
        .await
        .unwrap();
    let viewer_upload = client()
        .post(format!("{}/api/rooms/{room_id}/blobs", server.base_url()))
        .header("x-htn-subject", "bob")
        .body(b"nope".to_vec())
        .send()
        .await
        .unwrap();
    assert_eq!(viewer_upload.status(), reqwest::StatusCode::FORBIDDEN);
}

// ============================ 7. nesting: a .proce inside a .proce inside a .proce

#[tokio::test]
async fn a_procedure_nested_three_deep_runs_to_completion() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("rooms.sqlite"), FixtureStore::new(), 2).await;

    let parent = procedure(&format!(
        "1. [Level one]({base}/level1.proce)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: {{ total: $.total }}\n",
        base = mock.base
    ));

    let (status, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({
            "procedure": parent,
            "procedure_path": "parent.procedure.md",
            "owner_id": "alice",
        }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::ACCEPTED, "{created}");
    let room_id = created["room_id"].as_str().unwrap().to_string();

    let room = wait_room(&server.base_url(), &room_id, "VERIFIED", Duration::from_secs(30)).await;
    assert_eq!(
        room["fields"]["total"]["value"],
        json!(1000.0),
        "the third level's field came back up through two parents: {room}"
    );
    assert_eq!(room["outputs_json"]["total"], json!(1000.0));
    assert_eq!(
        mock.extract.load(Ordering::SeqCst),
        1,
        "the deepest step ran exactly once, not once per level"
    );
}

#[tokio::test]
async fn a_procedure_that_calls_itself_stops_at_the_depth_cap() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("rooms.sqlite"), FixtureStore::new(), 1).await;

    let parent = procedure(&format!(
        "1. [Itself]({base}/self.proce)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: {{ total: $.total }}\n",
        base = mock.base
    ));

    let (status, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({
            "procedure": parent,
            "procedure_path": "parent.procedure.md",
            "owner_id": "alice",
        }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::ACCEPTED, "{created}");
    let room_id = created["room_id"].as_str().unwrap().to_string();

    let room = wait_room(
        &server.base_url(),
        &room_id,
        "ROLLED_BACK",
        Duration::from_secs(60),
    )
    .await;
    let error = room["last_error"].as_str().unwrap_or_default();
    // Either refusal is correct and they are different guards: a self-reference is caught as a
    // cycle (`RECURSION_CYCLE`) before the depth cap can be reached, and a cycle that is not a
    // self-reference — A names B names A — is caught at the cap. What must not happen is running
    // forever, and the room is terminal with its budget refunded.
    assert!(
        error.contains("is already running") || error.contains("recursion depth"),
        "a cycle must stop at a guard, not run forever: {error}"
    );
    assert_eq!(
        room["escrow"]["refunded_inr"], room["escrow"]["locked_inr"],
        "a refused cycle refunds the run: {}",
        room["escrow"]
    );
}

#[tokio::test]
async fn a_document_that_is_not_a_document_is_a_422() {
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("rooms.sqlite"), FixtureStore::new(), 0).await;

    // A URL where the document belongs.
    let (status, body) = post_text(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": "http://example.test/child.proce", "procedure_path": "child.proce" }),
    )
    .await;
    assert_eq!(
        status,
        reqwest::StatusCode::UNPROCESSABLE_ENTITY,
        "a bad document is the caller's mistake, not a server fault: {body}"
    );
    assert!(body.contains("## Steps"), "{body}");

    // A filename that contradicts the document's own `htn_type:`.
    let (status, body) = post_text(
        &server.base_url(),
        "/api/rooms",
        json!({
            "procedure": "---\nhtn_type: goal\n---\n# x\n\n## Steps\n\n1. [x](http://example.test/a)\n",
            "procedure_path": "contradiction.proce",
        }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::UNPROCESSABLE_ENTITY, "{body}");
    assert!(body.contains("contradiction.proce"), "{body}");
}

// ============ 7. a pause past its TTL is failed through the engine, not the row

#[tokio::test]
async fn a_human_pause_past_its_ttl_fails_the_step_and_refunds_the_run() {
    let dir = tempfile::tempdir().unwrap();
    let mut config = htn_server::ServerConfig::new(&dir.path().join("ttl.sqlite"));
    config.store = Some(Arc::new(FixtureStore::new()));
    config.trust_subject_header = true;
    // The person has a tenth of a second. The pause is over almost immediately.
    config.human_ttl_ms = 100;
    config.workers = WorkerConfig {
        workers: 1,
        lease_ms: 5_000,
        poll_ms: 10,
        poll_backoff_ms: 20,
        max_transitions: 256,
        max_claim_attempts: 8,
    };
    let server = htn_server::Server::start(config)
        .await
        .expect("the server starts");

    let procedure_text = procedure(
        "1. [Approve](htn://human/approve)\n   - trust: SessionSandbox\n   - max_cost_inr: 5\n   \
         - outputs: { approved: $.approved }\n",
    );
    let (_, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": procedure_text, "owner_id": "alice", "tenant_id": "tenant-a" }),
    )
    .await;
    let room_id = created["room_id"].as_str().unwrap().to_string();

    // Nobody answers. The room must not sit suspended forever: `claim_due` queues it when the
    // callback's TTL passes, and the worker fails the step through the engine, which releases the
    // hold, refunds, and records why.
    let room = wait_room(&server.base_url(), &room_id, "ROLLED_BACK", Duration::from_secs(20)).await;
    assert_eq!(
        room["status"], "ROLLED_BACK",
        "the document agrees with the row, so a rollback cannot happen twice"
    );

    let step = room["steps"]
        .as_array()
        .unwrap()
        .iter()
        .find(|step| step["coord"] == "1")
        .expect("step 1 is in the document");
    assert_eq!(step["status"], "FAILED", "{step}");
    let detail = step["detail"]["message"].as_str().unwrap_or_default();
    assert!(
        detail.contains("deadline"),
        "the step says why it failed: {step}"
    );

    assert_eq!(
        room["escrow"]["settled_inr"], 0.0,
        "a failed step charged nothing"
    );
    assert_eq!(
        room["escrow"]["refunded_inr"], room["escrow"]["locked_inr"],
        "the whole lock went back, exactly once: {}",
        room["escrow"]
    );

    // It stays terminal: a TTL reroute must not re-suspend or re-fail on every claim.
    tokio::time::sleep(Duration::from_millis(250)).await;
    let after = get_json(&server.base_url(), &format!("/api/rooms/{room_id}")).await;
    assert_eq!(after["room_status"], "ROLLED_BACK", "{after}");
    assert_eq!(after["suspended"], json!([]), "no pause is left open");
}

// ============ 8. a room that never reaches a checkpoint is quarantined

#[tokio::test]
async fn a_room_that_never_reaches_a_checkpoint_is_quarantined_instead_of_crashing_forever() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    // Zero workers: the test claims by hand, which is how it controls the attempt count.
    let server = start_server(&dir.path().join("poison.sqlite"), FixtureStore::new(), 0).await;

    let procedure_text = procedure(&format!(
        "1. [Extract]({base}/extract)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: {{ total: $.total }}\n",
        base = mock.base
    ));
    let (_, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": procedure_text, "owner_id": "alice" }),
    )
    .await;
    let room_id = created["room_id"].as_str().unwrap().to_string();

    // A worker was claimed, died before writing anything, and its lease expired. Three claims, no
    // checkpoint: `attempt_count` is what says so, because `save_room_state` resets it.
    let now = server.state.now() as i64;
    sqlx::query(
        "UPDATE runs SET lease_owner = 'dead-worker', lease_expires_at_ms = ?2,
                         status = 'RUNNING', attempt_count = 3
          WHERE run_id = ?1",
    )
    .bind(&room_id)
    .bind(now - 1)
    .execute(server.state.db.pool())
    .await
    .unwrap();

    let outcome = htn_server::room_worker::drain_once(
        &server.state,
        "worker-poison",
        &WorkerConfig {
            workers: 1,
            lease_ms: 5_000,
            poll_ms: 10,
            poll_backoff_ms: 20,
            max_transitions: 256,
            max_claim_attempts: 2,
        },
    )
    .await;

    match outcome {
        Some(htn_server::room_worker::RoomOutcome::Failed(message)) => {
            assert!(message.contains("POISON_PILL"), "{message}");
        }
        other => panic!("expected the room to be quarantined, got {other:?}"),
    }

    let row = server.state.db.load(&room_id).await.unwrap().unwrap();
    assert_eq!(row.status, "FAILED");
    assert!(
        row.last_error.unwrap_or_default().contains("POISON_PILL"),
        "the reason is on the row, not only in a log"
    );
    assert_eq!(
        mock.extract.load(Ordering::SeqCst),
        0,
        "the poisoned room never ran a step"
    );
    assert_eq!(row.lease_owner, None, "a terminal room holds no lease");
}

// ============ 9. a parallel batch keeps the branches that completed

#[tokio::test]
async fn a_parallel_batch_keeps_the_branches_that_completed() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("parallel.sqlite"), FixtureStore::new(), 1).await;

    // Two independent steps, so the engine runs them as one batch. The second one 404s.
    let procedure_text = procedure(&format!(
        "1. [Extract]({base}/extract)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: {{ total: $.total }}\n\n\
         2. [Broken]({base}/missing)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: {{ missing: $.x }}\n",
        base = mock.base
    ));
    let (_, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": procedure_text, "owner_id": "alice" }),
    )
    .await;
    let room_id = created["room_id"].as_str().unwrap().to_string();

    let room = wait_room(&server.base_url(), &room_id, "ROLLED_BACK", Duration::from_secs(20)).await;
    assert_eq!(
        room["fields"]["total"]["value"],
        json!(1000.0),
        "the branch that completed kept its output through the rollback: {room}"
    );
    assert_eq!(
        mock.extract.load(Ordering::SeqCst),
        1,
        "the completed branch ran once; the failed one did not re-run it"
    );
    assert_eq!(
        room["escrow"]["settled_inr"],
        json!(1.0),
        "the completed branch's spend is accounted for, not discarded: {}",
        room["escrow"]
    );
}

// ============ 10. a `commit: true` step is delivered before the run is paid

#[tokio::test]
async fn a_commit_step_is_delivered_once_before_the_run_is_verified() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("commit.sqlite"), FixtureStore::new(), 1).await;

    // The step's URL is where its commit goes: one request to run the step, one to deliver it.
    let procedure_text = procedure(&format!(
        "1. [Extract]({base}/commit)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - commit: true\n   - outputs: {{ committed: $.committed }}\n",
        base = mock.base
    ));
    let (_, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": procedure_text, "owner_id": "alice" }),
    )
    .await;
    let room_id = created["room_id"].as_str().unwrap().to_string();

    let room = wait_room(&server.base_url(), &room_id, "VERIFIED", Duration::from_secs(20)).await;
    assert_eq!(room["room_status"], "VERIFIED");
    assert_eq!(
        mock.commits.load(Ordering::SeqCst),
        2,
        "the step ran once and its queued commit was delivered once"
    );
    assert_eq!(
        room["escrow"]["refunded_inr"],
        json!(0.0),
        "a committed run releases, it does not refund: {}",
        room["escrow"]
    );
}

#[tokio::test]
async fn a_commit_that_cannot_be_delivered_rolls_the_run_back() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("commit-fail.sqlite"), FixtureStore::new(), 1).await;

    // The step's own call is the first request and succeeds; the commit is the second and fails.
    // That is the case two-phase exists for: the work happened, the side effect did not.
    let procedure_text = procedure(&format!(
        "1. [Extract]({base}/once)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - commit: true\n   - outputs: {{ total: $.total }}\n",
        base = mock.base
    ));
    let (_, created) = post_json(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": procedure_text, "owner_id": "alice" }),
    )
    .await;
    let room_id = created["room_id"].as_str().unwrap().to_string();

    let room = wait_room(&server.base_url(), &room_id, "ROLLED_BACK", Duration::from_secs(20)).await;
    let step = room["steps"]
        .as_array()
        .unwrap()
        .iter()
        .find(|step| step["coord"] == "1")
        .expect("step 1");
    assert_eq!(
        step["detail"]["error_code"], json!("COMMIT_FAILED"),
        "the step says the commit is what failed: {step}"
    );
    // The step's own cost is real money already spent; what a failed commit must not do is *release*
    // the run to its creator. The refund is the unspent part, and no `RunReleased` happened.
    let locked = room["escrow"]["locked_inr"].as_f64().unwrap_or(0.0);
    let settled = room["escrow"]["settled_inr"].as_f64().unwrap_or(0.0);
    let refunded = room["escrow"]["refunded_inr"].as_f64().unwrap_or(0.0);
    assert!(
        (refunded - (locked - settled)).abs() < 0.01,
        "the unspent budget went back and nothing was released: {}",
        room["escrow"]
    );
}