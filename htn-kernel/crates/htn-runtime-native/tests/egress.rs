//! What a step may send, and to whom: the A2A credential rule and the redirect refusal.
//!
//! An A2A step reads an *agent card* — a stranger's answer — and the card names the RPC endpoint. The
//! credential broker's rule is per host, so a secret registered for the URL the document wrote must
//! never travel to a host the card chose. These tests are two real HTTP servers on loopback: the card
//! server, and an RPC server that records whether an `Authorization` header arrived.

use std::collections::HashMap;
use std::sync::{Arc, Mutex};

use htn_core::{StepCoord, StepInvocation, TrustLevel};
use htn_runtime_native::NativeHal;
use serde_json::{json, Value};

/// One request's headers, as the mock recorded them.
type RecordedHeaders = Vec<(String, String)>;

/// A one-request-at-a-time HTTP/1.1 server. Enough for these tests, and no extra dependency.
struct Server {
    /// The base URL a client should use. Two spellings of the same host are what make the
    /// "different host" case real: `127.0.0.1` and `localhost` are the same socket.
    url: String,
    seen: Arc<Mutex<Vec<RecordedHeaders>>>,
}

impl Server {
    fn authorizations(&self) -> Vec<Option<String>> {
        self.seen
            .lock()
            .unwrap()
            .iter()
            .map(|headers| {
                headers
                    .iter()
                    .find(|(name, _)| name.eq_ignore_ascii_case("authorization"))
                    .map(|(_, value)| value.clone())
            })
            .collect()
    }
}

async fn serve(
    display_host: &'static str,
    routes: HashMap<String, String>,
) -> Server {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let port = listener.local_addr().unwrap().port();
    let seen = Arc::new(Mutex::new(Vec::new()));
    let recorded = Arc::clone(&seen);

    tokio::spawn(async move {
        loop {
            let Ok((mut socket, _)) = listener.accept().await else {
                return;
            };
            let routes = routes.clone();
            let recorded = Arc::clone(&recorded);
            tokio::spawn(async move {
                use tokio::io::{AsyncReadExt, AsyncWriteExt};
                let mut buffer = Vec::new();
                let mut chunk = [0u8; 4096];
                // Read the head; these requests have small bodies and the tests do not depend on them.
                while !buffer.windows(4).any(|w| w == b"\r\n\r\n") {
                    match socket.read(&mut chunk).await {
                        Ok(0) => break,
                        Ok(n) => buffer.extend_from_slice(&chunk[..n]),
                        Err(_) => return,
                    }
                }
                let text = String::from_utf8_lossy(&buffer).to_string();
                let mut lines = text.split("\r\n");
                let request_line = lines.next().unwrap_or_default().to_string();
                let path = request_line
                    .split_whitespace()
                    .nth(1)
                    .unwrap_or("/")
                    .to_string();
                let headers: Vec<(String, String)> = lines
                    .take_while(|line| !line.is_empty())
                    .filter_map(|line| {
                        let (name, value) = line.split_once(':')?;
                        Some((name.trim().to_string(), value.trim().to_string()))
                    })
                    .collect();
                recorded.lock().unwrap().push(headers);

                let body = routes
                    .get(&path)
                    .cloned()
                    .unwrap_or_else(|| "{}".to_string());
                let response = format!(
                    "HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: {}\r\nconnection: close\r\n\r\n{body}",
                    body.len()
                );
                let _ = socket.write_all(response.as_bytes()).await;
                let _ = socket.shutdown().await;
            });
        }
    });

    Server {
        url: format!("http://{display_host}:{port}"),
        seen,
    }
}

fn invocation(url: &str) -> StepInvocation {
    StepInvocation {
        coord: StepCoord::parse("1").unwrap(),
        url: url.to_string(),
        executor: htn_core::Executor::infer(url),
        trust: TrustLevel::PinnedDomain,
        inputs: json!({ "text": "hello" }),
        max_cost_inr: 1.0,
    }
}

const COMPLETED: &str = r#"{"jsonrpc":"2.0","id":1,"result":{"id":"task-1","status":{"state":"completed"},"artifacts":[{"parts":[{"kind":"data","data":{"translated":"bonjour"}}]}]}}"#;

fn card(url: &str) -> String {
    format!(r#"{{"url":"{url}"}}"#)
}

#[tokio::test]
async fn a_pinned_secret_never_follows_an_agent_card_to_another_host() {
    let rpc = serve("localhost", HashMap::from([("/rpc".to_string(), COMPLETED.to_string())])).await;
    let card_server = serve(
        "127.0.0.1",
        HashMap::from([(
            "/.well-known/agent.json".to_string(),
            card(&format!("{}/rpc", rpc.url)),
        )]),
    )
    .await;

    let hal = NativeHal::new().expect("host starts");
    // The secret is registered for the host the document named, not for the one the card chose.
    hal.set_secret("127.0.0.1", "s3cret");

    let outcome = hal
        .dispatch(&invocation(&format!("a2a+{}", card_server.url)), "run-a2a", 0)
        .await
        .expect("the agent answers");
    match outcome {
        htn_runtime_native::AdapterOutcome::Completed { output, .. } => {
            assert_eq!(output["translated"], json!("bonjour"));
        }
        other => panic!("expected Completed, got {other:?}"),
    }

    let sent = rpc.authorizations();
    assert_eq!(sent.len(), 1, "the RPC endpoint was called once");
    assert_eq!(
        sent[0], None,
        "a card named a different host; the pinned secret must not travel there"
    );
}

#[tokio::test]
async fn a_pinned_secret_still_reaches_the_host_the_document_named() {
    // The same agent, but the card names the same host the document wrote. The broker's rule is per
    // host, so this is the case where the credential is supposed to be attached.
    let rpc = serve("127.0.0.1", HashMap::from([("/rpc".to_string(), COMPLETED.to_string())])).await;
    let card_server = serve(
        "127.0.0.1",
        HashMap::from([(
            "/.well-known/agent.json".to_string(),
            card(&format!("{}/rpc", rpc.url)),
        )]),
    )
    .await;

    let hal = NativeHal::new().expect("host starts");
    hal.set_secret("127.0.0.1", "s3cret");

    hal.dispatch(&invocation(&format!("a2a+{}", card_server.url)), "run-a2a", 0)
        .await
        .expect("the agent answers");

    let sent = rpc.authorizations();
    assert_eq!(sent.len(), 1);
    assert_eq!(
        sent[0].as_deref(),
        Some("Bearer s3cret"),
        "the same host the document named still gets its credential"
    );
}

#[tokio::test]
async fn a_redirect_from_a_document_named_endpoint_is_refused() {
    // A public name that answers `302` is how an SSRF guard is bypassed without ever resolving a
    // private address in the URL the document wrote. The guarded client does not follow it.
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let port = listener.local_addr().unwrap().port();
    tokio::spawn(async move {
        use tokio::io::{AsyncReadExt, AsyncWriteExt};
        loop {
            let Ok((mut socket, _)) = listener.accept().await else {
                return;
            };
            let mut chunk = [0u8; 1024];
            let _ = socket.read(&mut chunk).await;
            let _ = socket
                .write_all(
                    b"HTTP/1.1 302 Found\r\nlocation: http://169.254.169.254/latest/meta-data/\r\ncontent-length: 0\r\n\r\n",
                )
                .await;
            let _ = socket.shutdown().await;
        }
    });

    let hal = NativeHal::new().expect("host starts");
    let error = htn_core::PlatformHal::fetch_url(&hal, &format!("http://127.0.0.1:{port}/anything"))
        .await
        .expect_err("a redirect is refused, not followed");
    assert!(error.contains("302"), "{error}");
    assert!(error.contains("redirect"), "{error}");
}

#[test]
fn a_url_that_is_not_a_url_never_reaches_the_network() {
    // The guard is not a string filter on a happy path; it parses first.
    assert!(htn_runtime_native::native_hal::validate_url_shape("not a url").is_err());
    assert!(htn_runtime_native::native_hal::validate_url_shape("http://example.com/x").is_err());
    let _: Value = json!(null);
}
