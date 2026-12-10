//! `bb://` blobs are scoped: a room's bytes are readable by its tenant, and a knowledge blob belongs
//! to one tenant rather than to everyone.
//!
//! The row's primary key is the *plaintext* digest, so two rooms that hold the same file share one
//! row. These tests pin what that means: a collision is a miss for the other room, never a read of
//! bytes it did not upload, and a `knowledge:` blob is keyed by tenant.

use std::sync::Arc;

use htn_server::repo::FixtureStore;
use htn_server::room_worker::WorkerConfig;
use serde_json::json;

async fn start_server(database: &std::path::Path) -> htn_server::Server {
    let mut config = htn_server::ServerConfig::new(database);
    config.store = Some(Arc::new(FixtureStore::new()));
    config.trust_subject_header = true;
    // Nothing runs: these tests are about the store, not about execution.
    config.workers = WorkerConfig {
        workers: 0,
        lease_ms: 5_000,
        poll_ms: 10,
        poll_backoff_ms: 20,
        max_transitions: 64,
        max_claim_attempts: 8,
    };
    htn_server::Server::start(config)
        .await
        .expect("the server starts")
}

async fn room(server: &htn_server::Server, tenant: &str) -> String {
    let procedure = "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 10\n---\n\
                    # Blob test\n\n## Steps\n\n\
                    1. [Post](https://api.example.invalid/x)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n";
    let response = reqwest::Client::new()
        .post(format!("{}/api/rooms", server.base_url()))
        .json(&json!({
            "procedure": procedure,
            "owner_id": "alice",
            "tenant_id": tenant,
        }))
        .send()
        .await
        .expect("the request goes out");
    let body: serde_json::Value = response.json().await.expect("the response is JSON");
    body["room_id"]
        .as_str()
        .unwrap_or_else(|| panic!("no room_id in {body}"))
        .to_string()
}

#[tokio::test]
async fn a_room_blob_is_readable_by_its_tenant_and_by_no_other() {
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("blobs.sqlite")).await;

    let alice_room = room(&server, "tenant-a").await;
    let mallory_room = room(&server, "tenant-b").await;

    let uri = server
        .state
        .store_blob(&alice_room, b"tenant a's invoice", "application/pdf")
        .await
        .expect("the blob is stored");

    let (bytes, content_type) = server
        .state
        .read_blob("tenant-a", &uri)
        .await
        .expect("the store answers")
        .expect("tenant a may read its own blob");
    assert_eq!(bytes, b"tenant a's invoice");
    assert_eq!(content_type, "application/pdf");

    assert!(
        server
            .state
            .read_blob("tenant-b", &uri)
            .await
            .expect("the store answers")
            .is_none(),
        "a digest is not a capability: another tenant cannot read these bytes"
    );

    // Tenant B uploads the *same* bytes. The digest collides, and the conflict action is DO NOTHING,
    // so the first writer's row survives and tenant B still reads nothing — a miss, not a leak.
    let same = server
        .state
        .store_blob(&mallory_room, b"tenant a's invoice", "application/pdf")
        .await
        .expect("the second upload is accepted");
    assert_eq!(same, uri, "the digest is over the plaintext");
    assert!(
        server
            .state
            .read_blob("tenant-b", &same)
            .await
            .expect("the store answers")
            .is_none(),
        "a colliding upload must not hand tenant b the first room's bytes"
    );
    assert_eq!(
        server
            .state
            .read_blob("tenant-a", &uri)
            .await
            .expect("the store answers")
            .expect("still readable")
            .0,
        b"tenant a's invoice",
        "the first writer's bytes are untouched"
    );
}

#[tokio::test]
async fn a_knowledge_blob_belongs_to_one_tenant() {
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("knowledge.sqlite")).await;

    let uri = server
        .state
        .store_knowledge_blob("tenant-a", b"## Rules\n\nTDS is deducted.", "text/markdown")
        .await
        .expect("the blob is stored");

    assert_eq!(
        server
            .state
            .read_blob("tenant-a", &uri)
            .await
            .expect("the store answers")
            .expect("tenant a may read its own knowledge")
            .0,
        b"## Rules\n\nTDS is deducted."
    );
    assert!(
        server
            .state
            .read_blob("tenant-b", &uri)
            .await
            .expect("the store answers")
            .is_none(),
        "a shared `knowledge` key with no owner was readable by every tenant"
    );
}
