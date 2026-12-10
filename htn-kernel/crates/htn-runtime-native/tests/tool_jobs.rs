//! Async tool jobs (S10 §3.2): a `202 Accepted` from the product's bridge becomes a parked job, not
//! a `Completed` step with a job envelope as its output.
//!
//! The bridge is a real HTTP server on loopback: this crate has no axum dev-dependency, so the mock
//! is a minimal HTTP/1.1 responder — enough to prove what the adapter does with the answer.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

use htn_core::{Executor, StepCoord, StepInvocation, TrustLevel};
use htn_runtime_native::{AdapterOutcome, NativeHal};
use serde_json::json;

/// Serve one fixed response and count the requests.
async fn serve(status: &'static str, body: String) -> (String, Arc<AtomicU64>) {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let port = listener.local_addr().unwrap().port();
    let seen = Arc::new(AtomicU64::new(0));
    let counter = Arc::clone(&seen);
    tokio::spawn(async move {
        loop {
            let Ok((mut socket, _)) = listener.accept().await else {
                return;
            };
            counter.fetch_add(1, Ordering::SeqCst);
            use tokio::io::{AsyncReadExt, AsyncWriteExt};
            let mut chunk = [0u8; 4096];
            let _ = socket.read(&mut chunk).await;
            let response = format!(
                "HTTP/1.1 {status}\r\ncontent-type: application/json\r\ncontent-length: {}\r\nconnection: close\r\n\r\n{body}",
                body.len()
            );
            let _ = socket.write_all(response.as_bytes()).await;
            let _ = socket.shutdown().await;
        }
    });
    (format!("http://127.0.0.1:{port}"), seen)
}

fn tool_invocation() -> StepInvocation {
    StepInvocation {
        coord: StepCoord::parse("1").unwrap(),
        url: "tool://explee/render".to_string(),
        executor: Executor::infer("tool://explee/render"),
        trust: TrustLevel::PinnedDomain,
        inputs: json!({ "prompt": "explain quantum tunnelling" }),
        max_cost_inr: 5.0,
    }
}

#[tokio::test]
async fn a_202_from_the_bridge_is_a_parked_job_not_a_completed_step() {
    let (base, seen) = serve(
        "202 Accepted",
        json!({ "job_id": "job-42", "poll_after_sec": 3, "timeout_sec": 120 }).to_string(),
    )
    .await;
    let hal = NativeHal::new().unwrap().with_tool_gateway(base, Some("tok".into()));

    let outcome = hal.dispatch(&tool_invocation(), "run-1", 0).await.expect("dispatched");
    match outcome {
        AdapterOutcome::ToolJobPending {
            job_id,
            poll_after_sec,
            expires_at_ms,
        } => {
            assert_eq!(job_id, "job-42");
            assert_eq!(poll_after_sec, 3);
            assert!(
                expires_at_ms > 1_000,
                "the deadline is an absolute epoch time, got {expires_at_ms}"
            );
        }
        other => panic!("expected a parked tool job, got {other:?}"),
    }
    assert_eq!(seen.load(Ordering::SeqCst), 1);
}

#[tokio::test]
async fn a_202_without_a_job_id_is_refused() {
    let (base, _seen) = serve("202 Accepted", json!({ "poll_after_sec": 3 }).to_string()).await;
    let hal = NativeHal::new().unwrap().with_tool_gateway(base, None);
    let error = hal
        .dispatch(&tool_invocation(), "run-1", 0)
        .await
        .expect_err("a job the kernel cannot name is not parkable");
    assert!(error.to_string().contains("TOOL_JOB_UNNAMED"), "{error}");
}

#[tokio::test]
async fn a_synchronous_200_is_still_a_completed_step() {
    let (base, _seen) = serve(
        "200 OK",
        json!({ "result": { "video_url": "https://cdn.example/v.mp4" } }).to_string(),
    )
    .await;
    let hal = NativeHal::new().unwrap().with_tool_gateway(base, None);
    match hal.dispatch(&tool_invocation(), "run-1", 0).await.expect("dispatched") {
        AdapterOutcome::Completed { output, .. } => {
            assert_eq!(output["video_url"], json!("https://cdn.example/v.mp4"));
        }
        other => panic!("expected Completed, got {other:?}"),
    }
}
