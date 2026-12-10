//! The kernel's trust gate (docs/blinkit/slice01spec.md §4 contract 4, §7).
//!
//! `X-HTN-Subject` is a claim, not a fact. With `HTN_INTERNAL_TOKEN` set the kernel checks it; with NO token the old
//! behaviour treated an anonymous caller as the OWNER, which is the wrong default for anything reachable. These pin the
//! closed default and the explicit, single-process opt-in that restores the old posture.
//!
//! Each test creates a REAL room first: the room routes load the row before they authorise, so a missing room is a 404
//! whatever the caller says, and that would make these tests pass for the wrong reason.

use std::time::Duration;

use axum::http::StatusCode;
use htn_server::room_worker::WorkerConfig;
use serde_json::{json, Value};

fn config(database: &std::path::Path, trust: bool) -> htn_server::ServerConfig {
    let mut config = htn_server::ServerConfig::new(database);
    config.trust_subject_header = trust;
    config.workers = WorkerConfig {
        workers: 0,                    // nothing runs: these tests are about the gate, not about execution
        lease_ms: 5_000,
        poll_ms: 10,
        poll_backoff_ms: 20,
        max_transitions: 64,
        max_claim_attempts: 8,
    };
    config
}

async fn get(base: &str, path: &str, headers: &[(&str, &str)]) -> (StatusCode, Value) {
    let client = reqwest::Client::new();
    let mut request = client.get(format!("{base}{path}"));
    for (name, value) in headers {
        request = request.header(*name, *value);
    }
    let res = request
        .timeout(Duration::from_secs(20))
        .send()
        .await
        .expect("the request goes out");
    let status = res.status();
    let body = res.json::<Value>().await.unwrap_or(Value::Null);
    (status, body)
}

/// A real room in the kernel's own database, owned by whoever the CREATE said (the create path is not gated: it is how
/// the gateway makes one).
async fn make_room(server: &htn_server::Server) -> String {
    let client = reqwest::Client::new();
    let res = client
        .post(format!("{}/api/rooms", server.base_url()))
        .json(&json!({
            "procedure": "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 100\n---\n\
                          # Gate test\n\n## Steps\n\n1. [Say hello][http][https://example.test/hello.sh]\n   \
                          - outputs: { said: $.said }\n",
            "procedure_path": "gate-test.proce",
            "owner_id": "owner-1",
            "tenant_id": "tenant-a",
        }))
        .send()
        .await
        .expect("the create request goes out");
    let status = res.status();
    let text = res.text().await.unwrap_or_default();
    let body: Value = serde_json::from_str(&text).unwrap_or(Value::String(text));
    body["room_id"]
        .as_str()
        .unwrap_or_else(|| panic!("the room was created ({status}): {body}"))
        .to_string()
}

#[tokio::test]
async fn with_no_token_the_kernel_refuses_a_room_request_and_does_not_treat_it_as_the_owner() {
    let dir = tempfile::tempdir().unwrap();
    let server = htn_server::Server::start(config(&dir.path().join("gate.sqlite"), false))
        .await
        .expect("the server starts");
    let room = make_room(&server).await;
    let (status, _) = get(&server.base_url(), &format!("/api/rooms/{room}"), &[]).await;
    // The gate is the status: without a token the request never reaches the room, so an anonymous caller is not the
    // owner. (The body is whatever axum renders for a tuple error and is not part of the contract.)
    assert_eq!(status, StatusCode::UNAUTHORIZED);
}

#[tokio::test]
async fn a_subject_header_alone_is_not_enough_without_the_token() {
    let dir = tempfile::tempdir().unwrap();
    let server = htn_server::Server::start(config(&dir.path().join("gate2.sqlite"), false))
        .await
        .expect("the server starts");
    let room = make_room(&server).await;
    // The pre-S01 attack: name the owner (or nobody) and be believed. It is now refused before the header is read.
    let (status, _) = get(&server.base_url(), &format!("/api/rooms/{room}"),
                          &[("x-htn-subject", "owner-1")]).await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
}

#[tokio::test]
async fn a_single_process_may_opt_in_and_is_then_trusted_as_before() {
    let dir = tempfile::tempdir().unwrap();
    let server = htn_server::Server::start(config(&dir.path().join("gate3.sqlite"), true))
        .await
        .expect("the server starts");
    let room = make_room(&server).await;
    let (status, body) = get(&server.base_url(), &format!("/api/rooms/{room}"),
                             &[("x-htn-subject", "owner-1")]).await;
    assert_eq!(status, StatusCode::OK, "the owner may read their own room: {body}");
}

#[tokio::test]
async fn a_token_is_required_when_one_is_configured() {
    let dir = tempfile::tempdir().unwrap();
    let mut cfg = config(&dir.path().join("gate4.sqlite"), true);      // trusting the header is NOT enough
    cfg.internal_token = Some("the-shared-secret".to_string());
    let server = htn_server::Server::start(cfg).await.expect("the server starts");
    let room = make_room(&server).await;
    let path = format!("/api/rooms/{room}");
    let (status, _) = get(&server.base_url(), &path, &[("x-htn-subject", "owner-1")]).await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
    let (status, _) = get(&server.base_url(), &path,
                          &[("x-htn-subject", "owner-1"), ("x-htn-internal-token", "wrong")]).await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
    let (status, body) = get(&server.base_url(), &path,
                             &[("x-htn-subject", "owner-1"), ("x-htn-internal-token", "the-shared-secret")]).await;
    assert_eq!(status, StatusCode::OK, "the right token gets past the gate: {body}");
}

#[tokio::test]
async fn behind_a_token_a_missing_subject_is_a_refusal_not_the_owner() {
    let dir = tempfile::tempdir().unwrap();
    let mut cfg = config(&dir.path().join("gate5.sqlite"), true);
    cfg.internal_token = Some("the-shared-secret".to_string());
    let server = htn_server::Server::start(cfg).await.expect("the server starts");
    let room = make_room(&server).await;
    let (status, _) = get(&server.base_url(), &format!("/api/rooms/{room}"),
                          &[("x-htn-internal-token", "the-shared-secret")]).await;
    // The gateway proved it IS the gateway, then said nobody: "no subject" must not mean "the owner".
    assert_eq!(status, StatusCode::UNAUTHORIZED);
}

// ---------------------------------------------------------------- signed subject tokens (§4.4)

const SIGNING_KEY: &str = "the-gateway-signing-key";

fn signed_config(database: &std::path::Path) -> htn_server::ServerConfig {
    let mut cfg = config(database, false);
    cfg.internal_token = Some("the-shared-secret".to_string());
    cfg.subject_signing_key = Some(SIGNING_KEY.to_string());
    cfg
}

fn now_s() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

fn token(subject: &str) -> String {
    htn_server::identity::mint(SIGNING_KEY, subject, Some("tenant-a"), now_s(), 60)
}

fn b64(bytes: &[u8]) -> String {
    use base64::Engine as _;
    base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(bytes)
}

fn sign(key: &str, bytes: &[u8]) -> String {
    use hmac::{Hmac, Mac};
    let mut mac = Hmac::<sha2::Sha256>::new_from_slice(key.as_bytes()).expect("HMAC takes any key");
    mac.update(bytes);
    use base64::Engine as _;
    base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(mac.finalize().into_bytes())
}

#[tokio::test]
async fn behind_a_signing_key_a_signed_subject_is_believed() {
    let dir = tempfile::tempdir().unwrap();
    let server = htn_server::Server::start(signed_config(&dir.path().join("gate6.sqlite")))
        .await
        .expect("the server starts");
    let room = make_room(&server).await;
    let signed = token("owner-1");
    let (status, body) = get(
        &server.base_url(),
        &format!("/api/rooms/{room}"),
        &[
            ("x-htn-internal-token", "the-shared-secret"),
            ("x-htn-subject-token", &signed),
        ],
    )
    .await;
    assert_eq!(status, StatusCode::OK, "the signed subject is the owner: {body}");
}

#[tokio::test]
async fn behind_a_signing_key_a_bare_subject_header_is_not_enough() {
    let dir = tempfile::tempdir().unwrap();
    let server = htn_server::Server::start(signed_config(&dir.path().join("gate7.sqlite")))
        .await
        .expect("the server starts");
    let room = make_room(&server).await;
    let (status, _) = get(
        &server.base_url(),
        &format!("/api/rooms/{room}"),
        &[
            ("x-htn-internal-token", "the-shared-secret"),
            ("x-htn-subject", "owner-1"),
        ],
    )
    .await;
    // The token proves the caller; the signature proves WHO. With signing on, a bare header is a claim again.
    assert_eq!(status, StatusCode::UNAUTHORIZED);
}

#[tokio::test]
async fn a_token_signed_for_another_audience_is_refused() {
    let dir = tempfile::tempdir().unwrap();
    let server = htn_server::Server::start(signed_config(&dir.path().join("gate8.sqlite")))
        .await
        .expect("the server starts");
    let room = make_room(&server).await;
    // Signed with the same key, but minted for another service: a leaked gateway token must not open
    // every service that shares the key.
    let payload = format!(
        r#"{{"sub":"owner-1","aud":"kell-mcp","iat":{},"exp":{}}}"#,
        now_s(),
        now_s() + 60
    );
    let inner = format!("{}.{}", b64(br#"{"alg":"HS256","typ":"JWT"}"#), b64(payload.as_bytes()));
    let signed = format!("{inner}.{}", sign(SIGNING_KEY, inner.as_bytes()));
    let (status, _) = get(
        &server.base_url(),
        &format!("/api/rooms/{room}"),
        &[
            ("x-htn-internal-token", "the-shared-secret"),
            ("x-htn-subject-token", &signed),
        ],
    )
    .await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
}

#[tokio::test]
async fn a_header_that_disagrees_with_the_signed_subject_is_refused() {
    let dir = tempfile::tempdir().unwrap();
    let server = htn_server::Server::start(signed_config(&dir.path().join("gate9.sqlite")))
        .await
        .expect("the server starts");
    let room = make_room(&server).await;
    let signed = token("owner-1");
    let (status, _) = get(
        &server.base_url(),
        &format!("/api/rooms/{room}"),
        &[
            ("x-htn-internal-token", "the-shared-secret"),
            ("x-htn-subject-token", &signed),
            ("x-htn-subject", "somebody-else"),
        ],
    )
    .await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
}

#[tokio::test]
async fn a_token_past_its_expiry_is_refused() {
    let dir = tempfile::tempdir().unwrap();
    let server = htn_server::Server::start(signed_config(&dir.path().join("gate10.sqlite")))
        .await
        .expect("the server starts");
    let room = make_room(&server).await;
    // Minted an hour ago with a 60s life: the signature is genuine, the token is not.
    let stale = htn_server::identity::mint(SIGNING_KEY, "owner-1", Some("tenant-a"), now_s() - 3_600, 60);
    let (status, _) = get(
        &server.base_url(),
        &format!("/api/rooms/{room}"),
        &[
            ("x-htn-internal-token", "the-shared-secret"),
            ("x-htn-subject-token", &stale),
        ],
    )
    .await;
    assert_eq!(status, StatusCode::UNAUTHORIZED);
}
