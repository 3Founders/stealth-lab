//! The kernel's SSRF guard, held to the same corpus as the Python guard (S04 §3.2, exit test 1).
//!
//! `backend/tests/fixtures/ssrf_vectors.json` is the contract. It is embedded with `include_str!`, so the test
//! binary carries the bytes and a vector added to the file is a failing test here until the guard refuses it.
//! The Python suite reads the same file; neither guard may drift.

use htn_runtime_native::native_hal::{check_endpoint, tool_handle, validate_url_shape};

const CORPUS: &str = include_str!("../../../../backend/tests/fixtures/ssrf_vectors.json");

#[tokio::test]
async fn every_vector_in_the_shared_corpus_is_refused() {
    let vectors: Vec<serde_json::Value> = serde_json::from_str(CORPUS).expect("the corpus parses");
    assert!(
        vectors.len() >= 10,
        "an empty corpus would pass this test while proving nothing"
    );
    for vector in &vectors {
        let url = vector["url"].as_str().expect("every vector has a url");
        let why = vector["why"].as_str().expect("every vector has a reason");
        let refused = match validate_url_shape(url) {
            Err(_) => true,
            Ok(_) => check_endpoint(url).await.is_err(),
        };
        assert!(refused, "{why} was allowed: {url}");
    }
}

#[test]
fn a_normal_https_endpoint_is_still_allowed() {
    // The corpus is a blocklist test; it must not have been "passed" by refusing everything.
    assert!(validate_url_shape("https://api.example.com/v1/tools").is_ok());
}

#[test]
fn credentials_in_the_url_are_refused() {
    assert!(validate_url_shape("https://user:pass@api.example.com/").is_err());
}

#[test]
fn a_tool_step_may_only_name_a_registered_tool() {
    // Exit test 7: a document cannot make the kernel dial a host. Only the handle shape is accepted, and the
    // registration id inside it is what the bridge uses; the URL in the document is never a destination.
    assert_eq!(
        tool_handle("tool://reg-1/send_email").expect("a tool handle parses"),
        ("reg-1".to_string(), "send_email".to_string())
    );
    // The single-colon spelling a published document stores means the same handle.
    assert_eq!(
        tool_handle("tool:reg-1/send_email").expect("the modern spelling parses"),
        ("reg-1".to_string(), "send_email".to_string())
    );
    assert!(tool_handle("https://evil.example.com/mcp").is_err());
    assert!(tool_handle("mcp+https://evil.example.com#tool").is_err());
    assert!(tool_handle("tool://reg-1/").is_err());
}
