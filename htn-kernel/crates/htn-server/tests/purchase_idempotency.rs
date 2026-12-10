//! One room per purchase (S05 §3.3).
//!
//! A checkout can be retried: the browser reloads, the webhook and the redirect both fire, a person presses the
//! button twice. Every one of those must land on the room the purchase already opened. A second room would be a
//! second escrow, a second settlement and two places to look for one output.
//!
//! This runs against the SQLite store, which is the kernel's standalone shape; the Postgres store answers the same
//! way through the same conflict target (`ON CONFLICT (purchase_id)`), covered by `pg_rooms.rs` when a database is
//! available.

use std::time::Duration;

use htn_server::room_worker::WorkerConfig;
use serde_json::{json, Value};

const TOKEN: &str = "shared-secret";
const PURCHASE: &str = "11111111-2222-3333-4444-555555555555";

fn client() -> reqwest::Client {
    reqwest::Client::builder()
        .timeout(Duration::from_secs(30))
        .build()
        .expect("client")
}

async fn post(base: &str, path: &str, body: Value) -> (reqwest::StatusCode, Value) {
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

async fn start() -> (htn_server::Server, tempfile::TempDir) {
    let dir = tempfile::tempdir().unwrap();
    let mut config = htn_server::ServerConfig::new(dir.path().join("purchases.sqlite"));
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
     # A purchased Way\n\n## Steps\n\n\
     1. [Write](htn://human/write)\n   - trust: SessionSandbox\n   - max_cost_inr: 1\n"
        .to_string()
}

#[tokio::test]
async fn a_retried_start_finds_the_room_the_purchase_already_opened() {
    let (server, _dir) = start().await;
    let base = server.base_url();

    let body = json!({ "procedure": procedure(), "owner_id": "alice", "purchase_id": PURCHASE });
    let (first_status, first) = post(&base, "/api/rooms", body.clone()).await;
    assert_eq!(first_status, reqwest::StatusCode::ACCEPTED, "{first}");
    let room_id = first["room_id"].as_str().unwrap().to_string();

    // The reload, the second webhook, the double click: same answer, same room.
    let (second_status, second) = post(&base, "/api/rooms", body.clone()).await;
    assert_eq!(second_status, reqwest::StatusCode::OK, "{second}");
    assert_eq!(second["room_id"], json!(room_id), "a retry does not mint a second room");
    assert_eq!(second["idempotent"], json!(true));

    // And it really is one room, not two rows that happen to answer alike.
    let rooms = server.state.rooms.all().await.expect("the rooms are readable");
    let for_this_purchase: Vec<_> = rooms
        .iter()
        .filter(|room| room.purchase_id.as_deref() == Some(PURCHASE))
        .collect();
    assert_eq!(for_this_purchase.len(), 1, "one row per purchase");
}

#[tokio::test]
async fn two_starts_racing_still_produce_one_room() {
    let (server, _dir) = start().await;
    let base = server.base_url();
    let body = json!({ "procedure": procedure(), "owner_id": "alice", "purchase_id": PURCHASE });

    // Both requests are in flight before either answer is read: the insert is the arbiter, not the route.
    let (a, b) = tokio::join!(
        post(&base, "/api/rooms", body.clone()),
        post(&base, "/api/rooms", body.clone())
    );
    let statuses = [a.0, b.0];
    assert!(
        statuses.contains(&reqwest::StatusCode::ACCEPTED)
            && statuses.contains(&reqwest::StatusCode::OK),
        "exactly one creates and one joins: {statuses:?}"
    );
    assert_eq!(a.1["room_id"], b.1["room_id"], "both callers are sent to the same room");
}

#[tokio::test]
async fn a_room_without_a_purchase_is_never_a_conflict() {
    let (server, _dir) = start().await;
    let base = server.base_url();
    let body = json!({ "procedure": procedure(), "owner_id": "alice" });

    let (first_status, _) = post(&base, "/api/rooms", body.clone()).await;
    let (second_status, _) = post(&base, "/api/rooms", body.clone()).await;
    assert_eq!(first_status, reqwest::StatusCode::ACCEPTED);
    assert_eq!(second_status, reqwest::StatusCode::ACCEPTED, "an unpurchased room is not idempotent");
}

#[tokio::test]
async fn a_malformed_purchase_id_is_refused_before_a_room_is_built() {
    let (server, _dir) = start().await;
    let (status, body) = post(
        &server.base_url(),
        "/api/rooms",
        json!({ "procedure": procedure(), "owner_id": "alice", "purchase_id": "not-a-uuid" }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::UNPROCESSABLE_ENTITY, "{body}");
    assert!(server.state.rooms.all().await.expect("readable").is_empty());
}
