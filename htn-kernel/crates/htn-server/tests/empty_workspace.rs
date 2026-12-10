//! A room that has no `workspace.html` still opens (docs/blinkit/slice02spec.md §3.1).
//!
//! Every run stored before the kernel owned room creation — which is every existing production run — has an empty
//! `room_workspace_html`: the Python run worker never wrote one. Loading such a room through the kernel used to be a
//! 500 (`from_html` needs a `<meta name="htn-run-id">`), so the gateway showed an error instead of the room. The row
//! itself still names the run, the procedure and the goal, which is enough to show an empty board.
//!
//! The second half is the part that must NOT change: HTML that is present but unparseable is a broken invariant, and it
//! still reports as an error rather than quietly rendering as "no steps happened".

use std::time::Duration;

use axum::http::StatusCode;
use htn_server::db::{Db, RoomRow};
use htn_server::room_worker::WorkerConfig;
use serde_json::Value;

fn config(database: &std::path::Path) -> htn_server::ServerConfig {
    let mut config = htn_server::ServerConfig::new(database);
    // These tests are about reading a stored room, not about the gate or execution.
    config.trust_subject_header = true;
    config.workers = WorkerConfig {
        workers: 0,
        lease_ms: 5_000,
        poll_ms: 10,
        poll_backoff_ms: 20,
        max_transitions: 64,
        max_claim_attempts: 8,
    };
    config
}

fn row(run_id: &str, workspace_html: &str) -> RoomRow {
    RoomRow {
        run_id: run_id.to_string(),
        procedure_text: "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 100\n---\n\
                         # Kitchen receipt\n\n## Steps\n\n1. [Say hello][http][https://example.test/hello]\n"
            .to_string(),
        goal_text: None,
        workspace_html: workspace_html.to_string(),
        status: "done".to_string(),
        hybrid: false,
        procedure_id: None,
        goal_uri: None,
        created_at_ms: 1,
        updated_at_ms: 1,
        room_id: None,
        current_revision: 1,
        inputs_json: None,
        outputs_json: None,
        escrow_locked_inr: Some(0.0),
        escrow_spent_inr: Some(0.0),
        lease_owner: None,
        lease_epoch: 0,
        lease_expires_at_ms: None,
        next_wake_at_ms: None,
        attempt_count: 0,
        last_error: None,
        webhook_url: None,
        owner_id: Some("owner-1".to_string()),
        tenant_id: None,
        parent_room_id: None,
        parent_coord: None,
        goal_id: None,
        purchase_id: None,
    }
}

async fn get(base: &str, path: &str) -> (StatusCode, Value) {
    let client = reqwest::Client::new();
    let res = client
        .get(format!("{base}{path}"))
        .header("x-htn-subject", "owner-1")
        .timeout(Duration::from_secs(20))
        .send()
        .await
        .expect("the request goes out");
    let status = res.status();
    let body = res.json::<Value>().await.unwrap_or(Value::Null);
    (status, body)
}

/// The kernel writes the database on start, so seed a stopped file and then serve it.
async fn seed_and_serve(seed: RoomRow) -> (htn_server::Server, tempfile::TempDir, String) {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("rooms.sqlite");
    {
        let db = Db::open(&path).await.expect("the database opens");
        db.insert(&seed).await.expect("the row inserts");
    }
    let server = htn_server::Server::start(config(&path))
        .await
        .expect("the server starts");
    let room = seed.run_id.clone();
    (server, dir, room)
}

#[tokio::test]
async fn a_room_with_no_workspace_reads_as_an_empty_board() {
    let (server, _dir, room) = seed_and_serve(row("run-empty-workspace", "")).await;

    let (status, body) = get(&server.base_url(), &format!("/api/rooms/{room}")).await;
    assert_eq!(status, StatusCode::OK, "{body}");
    assert_eq!(body["room_id"], "run-empty-workspace");
    assert_eq!(
        body["steps"].as_array().map(Vec::len).unwrap_or(0),
        0,
        "an empty board has no steps: {body}"
    );

    // The page route renders the same board, so a person opening the room gets a page rather than a blank body.
    let page = reqwest::Client::new()
        .get(format!("{}/rooms/{room}", server.base_url()))
        .header("x-htn-subject", "owner-1")
        .send()
        .await
        .expect("the page request goes out");
    assert_eq!(page.status(), StatusCode::OK);
    let html = page.text().await.unwrap_or_default();
    assert!(
        html.contains("htn-run-id") && html.contains("</body>"),
        "the empty board renders as a real page: {html:.200}"
    );

    server.stop().await;
}

#[tokio::test]
async fn html_that_is_present_but_unparseable_is_still_an_error() {
    let (server, _dir, room) =
        seed_and_serve(row("run-broken-workspace", "<html><body>not a workspace</body></html>")).await;

    let (status, _) = get(&server.base_url(), &format!("/api/rooms/{room}")).await;
    assert_eq!(
        status,
        StatusCode::INTERNAL_SERVER_ERROR,
        "an unparseable stored document is a broken invariant, not an empty room"
    );

    server.stop().await;
}
