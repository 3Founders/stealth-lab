//! The hybrid companion, end to end: a cloud run parks a local tool, this device claims it, runs it
//! through a real child process, and posts the result back.
//!
//! The desktop is not a second implementation of the runtime; it is the same `NativeHal` with a
//! different set of registered local servers. That is why this test can use a real `python` child
//! and a real `htn-server`, with nothing stubbed except the far side of the tool call.

use std::time::{Duration, Instant};

use htn_runtime_native::adapters::mcp_stdio::StdioServer;
use htn_tauri::{Companion, CompanionConfig};
use serde_json::Value;

async fn start_server(database: &std::path::Path) -> htn_server::Server {
    htn_server::Server::start(htn_server::ServerConfig::new(database))
        .await
        .expect("the server starts")
}

async fn get_json(base: &str, path: &str) -> Value {
    reqwest::Client::new()
        .get(format!("{base}{path}"))
        .send()
        .await
        .expect("the request goes out")
        .json()
        .await
        .expect("the response is JSON")
}

async fn wait_for(base: &str, run_id: &str, status: &str) -> Value {
    let started = Instant::now();
    loop {
        let state = get_json(base, &format!("/api/runs/{run_id}/state")).await;
        if state["status"] == status {
            return state;
        }
        if started.elapsed() > Duration::from_secs(20) {
            panic!("timed out waiting for {status}; last state: {state}");
        }
        tokio::time::sleep(Duration::from_millis(30)).await;
    }
}

async fn wait_for_parked_task(base: &str, run_id: &str) -> Value {
    let started = Instant::now();
    loop {
        let state = get_json(base, &format!("/api/runs/{run_id}/state")).await;
        let parked = state["hybrid_tasks"]
            .as_array()
            .map(|tasks| !tasks.is_empty())
            .unwrap_or(false);
        if parked {
            return state;
        }
        if started.elapsed() > Duration::from_secs(20) {
            panic!("timed out waiting for a parked hybrid task; last state: {state}");
        }
        tokio::time::sleep(Duration::from_millis(30)).await;
    }
}

#[tokio::test]
async fn companion_claims_a_stdio_task_and_posts_the_result() {
    let dir = tempfile::tempdir().unwrap();

    // A real local tool: a one-shot JSON-RPC server on the child's stdin/stdout.
    let script = dir.path().join("tally.py");
    std::fs::write(
        &script,
        r#"import json, sys
line = sys.stdin.readline()
request = json.loads(line)
arguments = request.get("params", {}).get("arguments", {})
print(json.dumps({
    "jsonrpc": "2.0",
    "id": request.get("id", 1),
    "result": {"voucher": "V-1042", "amount": arguments.get("amount_inr"), "via": "desktop"}
}), flush=True)
"#,
    )
    .unwrap();

    let procedure = "---\nhtn_type: procedure\ntrust_ceiling: SESSION_SANDBOX\nmax_cost_inr: 10\n---\n\
                     # Local ledger\n\n## Steps\n\n\
                     1. [Post to Tally](mcp+stdio://tally#create_voucher)\n   - trust: SessionSandbox\n   \
                     - max_cost_inr: 1\n   - inputs: { amount_inr: 1000 }\n   \
                     - outputs: { voucher: $.voucher, via: $.via }\n";

    let server = start_server(&dir.path().join("companion.sqlite")).await;
    let created: Value = reqwest::Client::new()
        .post(format!("{}/api/runs", server.base_url()))
        .json(&serde_json::json!({ "procedure": procedure, "hybrid": true }))
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    let run_id = created["run_id"].as_str().unwrap().to_string();

    // The cloud parks the step: it has no local Tally, and it must not pretend to.
    let parked = wait_for_parked_task(&server.base_url(), &run_id).await;
    assert_eq!(parked["hybrid_tasks"].as_array().unwrap().len(), 1);
    assert_eq!(parked["steps"][0]["status"], "SUSPENDED");

    // The desktop claims it, with the connector it was configured with.
    let companion = Companion::new(CompanionConfig {
        server_url: server.base_url(),
        session_token: Some("pairing-token".to_string()),
        device_id: "founder-laptop".to_string(),
    })
    .unwrap();
    companion
        .hal()
        .register_stdio("tally", StdioServer::new("python", &[script.to_str().unwrap()]));

    let done = companion.serve_once().await.expect("the companion runs");
    assert_eq!(done.len(), 1, "{done:?}");
    assert!(done[0].ok, "{done:?}");
    assert_eq!(done[0].coord, "1");
    assert_eq!(done[0].url, "mcp+stdio://tally#create_voucher");

    // The cloud run completes with the device's answer, and the document records it.
    let verified = wait_for(&server.base_url(), &run_id, "VERIFIED").await;
    assert_eq!(verified["steps"][0]["status"], "DONE");

    let document = get_json(&server.base_url(), &format!("/api/runs/{run_id}/document")).await;
    assert_eq!(document["fields"]["voucher"]["value"], "V-1042");
    assert_eq!(document["fields"]["via"]["value"], "desktop");

    // A second pass finds nothing left to do: a claimed task is not claimed twice.
    let again = companion.serve_once().await.unwrap();
    assert!(again.is_empty(), "{again:?}");
}
