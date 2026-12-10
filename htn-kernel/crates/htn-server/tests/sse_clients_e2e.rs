//! Ten clients on one room stream, each dropping and resuming (S02 exit test 7).
//!
//! The exit test asks for ten `curl -N` clients that disconnect and come back with `Last-Event-ID`. What that is
//! really asking: does one person's flaky laptop affect another's, and does a reconnect get the events it missed
//! rather than a gap, a duplicate or silence. The ring's own tests cover the window; this one covers ten sockets
//! on the real route at once — the broadcast fan-out, the per-client cursor, and the terminal `done`.
//!
//! The room is parked on a human step while the clients connect, so the resumes happen against a LIVE stream. A
//! reconnect after the run finished would only prove the terminal preface.

use std::time::Duration;

use axum::routing::post;
use axum::{Json, Router};
use htn_server::room_worker::WorkerConfig;
use serde_json::{json, Value};

// ------------------------------------------------------------------ a trivial step

async fn echo(Json(body): Json<Value>) -> Json<Value> {
    Json(json!({ "echoed": body.get("x").cloned().unwrap_or(Value::Null) }))
}

async fn start_mock() -> String {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    let router = Router::new().route("/echo", post(echo));
    tokio::spawn(async move {
        let _ = axum::serve(listener, router).await;
    });
    base
}

// ------------------------------------------------------------------ the kernel

const TOKEN: &str = "shared-secret";

fn client() -> reqwest::Client {
    reqwest::Client::builder()
        .timeout(Duration::from_secs(30))
        .build()
        .expect("client")
}

/// A client for a stream: no total timeout, because an idle SSE connection is the normal state between events.
fn stream_client() -> reqwest::Client {
    reqwest::Client::builder()
        .connect_timeout(Duration::from_secs(5))
        .build()
        .expect("stream client")
}

async fn post_json(base: &str, path: &str, body: Value) -> (reqwest::StatusCode, Value) {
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

async fn get_json(base: &str, path: &str) -> Value {
    client()
        .get(format!("{base}{path}"))
        .header("x-htn-internal-token", TOKEN)
        .header("x-htn-subject", "alice")
        .send()
        .await
        .expect("the request goes out")
        .json()
        .await
        .expect("the response is JSON")
}

async fn wait_status(base: &str, room_id: &str, status: &str) -> Value {
    for _ in 0..1_000 {
        let room = get_json(base, &format!("/api/rooms/{room_id}")).await;
        if room["room_status"] == status {
            return room;
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    panic!("the room never reached {status}");
}

// ------------------------------------------------------------------ one SSE client

#[derive(Debug)]
struct Frame {
    id: Option<u32>,
    event: String,
}

struct Sse {
    response: reqwest::Response,
    buffer: String,
}

impl Sse {
    async fn connect(base: &str, room_id: &str, after: Option<u32>) -> Self {
        let mut request = stream_client()
            .get(format!("{base}/rooms/{room_id}/events"))
            .header("x-htn-internal-token", TOKEN)
            .header("x-htn-subject", "alice")
            .header("accept", "text/event-stream");
        if let Some(after) = after {
            request = request.header("last-event-id", after.to_string());
        }
        let response = request.send().await.expect("the stream opens");
        assert_eq!(response.status(), reqwest::StatusCode::OK);
        Self { response, buffer: String::new() }
    }

    /// The next frame, or `None` when the stream ends without one.
    async fn next(&mut self) -> Option<Frame> {
        loop {
            if let Some(end) = self.buffer.find("\n\n") {
                let raw = self.buffer[..end].to_string();
                self.buffer.drain(..end + 2);
                if let Some(frame) = parse(&raw) {
                    return Some(frame);
                }
                continue;
            }
            match self.response.chunk().await {
                Ok(Some(bytes)) => {
                    // SSE line endings are `\n`; normalise so a proxy that rewrites to `\r\n` still parses.
                    self.buffer.push_str(&String::from_utf8_lossy(&bytes).replace("\r\n", "\n"));
                }
                _ => return None,
            }
        }
    }
}

fn parse(raw: &str) -> Option<Frame> {
    let mut id = None;
    let mut event = None;
    for line in raw.lines() {
        if let Some(value) = line.strip_prefix("id: ") {
            id = value.trim().parse::<u32>().ok();
        } else if let Some(value) = line.strip_prefix("event: ") {
            event = Some(value.trim().to_string());
        }
    }
    Some(Frame { id, event: event? })
}

// ------------------------------------------------------------------ the test

#[tokio::test]
async fn ten_clients_drop_and_resume_one_live_room_stream() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let mut config = htn_server::ServerConfig::new(dir.path().join("sse.sqlite"));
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
    let base = server.base_url();

    let procedure = format!(
        "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 100\n---\n\
         # Stream test\n\n## Steps\n\n\
         1. [First]({mock}/echo)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - outputs: {{ a: $.echoed }}\n\n\
         2. [Approve](htn://human/approve)\n   - trust: SessionSandbox\n   - max_cost_inr: 1\n   - outputs: {{ ok: $.ok }}\n\n\
         3. [Last]({mock}/echo)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   - outputs: {{ b: $.echoed }}\n"
    );
    let (_, created) = post_json(&base, "/api/rooms",
        json!({ "procedure": procedure, "owner_id": "alice", "tenant_id": "alice" })).await;
    let room_id = created["room_id"].as_str().unwrap().to_string();
    wait_status(&base, &room_id, "SUSPENDED").await;

    // ---- ten clients connect, take the snapshot, and drop ------------------
    let mut handles = Vec::new();
    for _ in 0..10 {
        let base = base.clone();
        let room_id = room_id.clone();
        handles.push(tokio::spawn(async move {
            let mut sse = Sse::connect(&base, &room_id, None).await;
            let frame = sse.next().await.expect("a snapshot frame");
            assert_eq!(frame.event, "snapshot");
            frame.id.expect("the snapshot carries the room's revision as its id")
        }));
    }
    let mut cursors = Vec::new();
    for handle in handles {
        cursors.push(handle.await.expect("a client finished"));
    }
    assert_eq!(
        cursors.iter().collect::<std::collections::HashSet<_>>().len(),
        1,
        "ten clients see one revision, not ten: {cursors:?}"
    );
    let cursor = cursors[0];

    // ---- ten clients come back from that cursor ---------------------------
    let mut handles = Vec::new();
    for _ in 0..10 {
        let base = base.clone();
        let room_id = room_id.clone();
        handles.push(tokio::spawn(async move {
            let mut sse = Sse::connect(&base, &room_id, Some(cursor)).await;
            let mut ids: Vec<u32> = Vec::new();
            loop {
                match sse.next().await {
                    Some(frame) => {
                        if let Some(id) = frame.id {
                            ids.push(id);
                        }
                        // A live stream ends with the worker's terminal event; a fresh connection to a finished
                        // room ends with `done`. Either way the client is told to stop, and the terminal frame's
                        // id is the revision it learned about.
                        if frame.event == "done"
                            || frame.event == "room_verified"
                            || frame.event == "room_failed"
                        {
                            break;
                        }
                    }
                    None => panic!("the stream ended without a terminal event"),
                }
            }
            ids
        }));
    }
    // Let every resumed socket subscribe before the run moves on: the broadcast only reaches live subscribers,
    // and the replay already happened at connect time.
    tokio::time::sleep(Duration::from_millis(300)).await;

    let (status, answered) = post_json(
        &base,
        &format!("/api/rooms/{room_id}/steps/2/human-callback"),
        json!({ "callback_id": suspended_token(&base, &room_id).await, "payload": { "ok": true } }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::OK, "{answered}");
    wait_status(&base, &room_id, "VERIFIED").await;

    let mut per_client = Vec::new();
    for handle in handles {
        per_client.push(handle.await.expect("a resumed client finished"));
    }
    for ids in &per_client {
        assert!(!ids.is_empty(), "a resumed client saw nothing after its cursor");
        assert!(
            ids.windows(2).all(|pair| pair[0] < pair[1]),
            "ids are strictly increasing and never repeated: {ids:?}"
        );
        assert!(
            ids.iter().all(|id| *id > cursor),
            "a resume never re-sends what the client already had: {ids:?} vs {cursor}"
        );
    }
    // Every client saw the same events: the fan-out does not drop a slow reader or duplicate for a fast one.
    let first = per_client[0].clone();
    assert!(
        per_client.iter().all(|ids| *ids == first),
        "clients disagreed: {per_client:?}"
    );
}

/// The token the suspended step is waiting for, read from the room the way a client would.
async fn suspended_token(base: &str, room_id: &str) -> String {
    let room = get_json(base, &format!("/api/rooms/{room_id}")).await;
    room["suspended"][0]["callback_id"]
        .as_str()
        .expect("the room is suspended on a token")
        .to_string()
}
