//! E2E stress tests for:
//! 1. 5-layer nested Way composition (`L1 -> L2 -> L3 -> L4 -> L5 -> leaf`) carrying a 200 KB payload
//!    all the way down and bubbling the result all the way back up.
//! 2. Transient HTTP 429/503 retry recovery in `adapters::http::post_json_with_timeout`.

use std::collections::HashMap;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::Duration;

use htn_core::engine::{Engine, KernelAction, StepInvocation};
use htn_core::parser::{parse_procedure, TrustLevel};
use htn_core::Executor;
use htn_runtime_native::adapters::http;
use htn_runtime_native::native_hal::NativeHal;
use htn_runtime_native::AdapterOutcome;
use indexmap::IndexMap;
use serde_json::{json, Value};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

async fn read_http_request(stream: &mut tokio::net::TcpStream) -> (String, Vec<u8>) {
    let mut buf = Vec::with_capacity(4096);
    let mut tmp = [0u8; 4096];
    let mut header_end = None;
    let mut content_len = 0usize;

    loop {
        let n = stream.read(&mut tmp).await.unwrap_or(0);
        if n == 0 {
            break;
        }
        buf.extend_from_slice(&tmp[..n]);
        if header_end.is_none() {
            if let Some(pos) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
                let end = pos + 4;
                header_end = Some(end);
                let hdr = String::from_utf8_lossy(&buf[..pos]);
                for line in hdr.lines() {
                    if let Some((k, v)) = line.split_once(':') {
                        if k.eq_ignore_ascii_case("content-length") {
                            content_len = v.trim().parse().unwrap_or(0);
                        }
                    }
                }
            }
        }
        if let Some(end) = header_end {
            if buf.len() >= end + content_len {
                break;
            }
        }
    }

    let end = header_end.unwrap_or(buf.len());
    let first_line = String::from_utf8_lossy(&buf[..end])
        .lines()
        .next()
        .unwrap_or("")
        .to_string();
    let path = first_line
        .split_whitespace()
        .nth(1)
        .unwrap_or("/")
        .to_string();
    let body = if end < buf.len() {
        buf[end..].to_vec()
    } else {
        Vec::new()
    };
    (path, body)
}

async fn write_http_response(
    stream: &mut tokio::net::TcpStream,
    status: u16,
    content_type: &str,
    extra_headers: &str,
    body: &[u8],
) {
    let reason = match status {
        200 => "OK",
        429 => "Too Many Requests",
        503 => "Service Unavailable",
        _ => "Error",
    };
    let head = format!(
        "HTTP/1.1 {status} {reason}\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\n{extra_headers}Connection: close\r\n\r\n",
        body.len()
    );
    let _ = stream.write_all(head.as_bytes()).await;
    let _ = stream.write_all(body).await;
    let _ = stream.shutdown().await;
}

#[tokio::test]
async fn five_layer_nested_way_carries_200kb_payload_end_to_end() {
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().unwrap();
    let base = format!("http://{addr}");

    let mut routes: HashMap<String, String> = HashMap::new();
    for layer in 2..=5 {
        let next_url = if layer < 5 {
            format!("{base}/l{}.procedure.md", layer + 1)
        } else {
            format!("{base}/leaf")
        };
        let proc_md = format!(
            r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 50
---
# Layer {layer}

## Steps

1. [Invoke next layer]({next_url})
   - max_cost_inr: 10
   - inputs: {{ blob: $.blob, depth: {layer} }}
   - outputs: {{ result_len: $.result_len, deepest_layer: $.deepest_layer, echo_tail: $.echo_tail }}
"#
        );
        routes.insert(format!("/l{layer}.procedure.md"), proc_md);
    }

    let routes = Arc::new(routes);
    let server_routes = Arc::clone(&routes);
    tokio::spawn(async move {
        while let Ok((mut stream, _)) = listener.accept().await {
            let r = Arc::clone(&server_routes);
            tokio::spawn(async move {
                let (path, body) = read_http_request(&mut stream).await;
                if let Some(doc) = r.get(&path) {
                    write_http_response(&mut stream, 200, "text/markdown; charset=utf-8", "", doc.as_bytes()).await;
                } else if path == "/leaf" {
                    let parsed: Value = serde_json::from_slice(&body).unwrap_or(json!({}));
                    let blob = parsed.get("blob").and_then(Value::as_str).unwrap_or("");
                    let tail = &blob[blob.len().saturating_sub(8)..];
                    let out = serde_json::to_vec(&json!({
                        "result_len": blob.len(),
                        "deepest_layer": 5,
                        "echo_tail": tail,
                    }))
                    .unwrap();
                    write_http_response(&mut stream, 200, "application/json", "", &out).await;
                } else {
                    write_http_response(&mut stream, 404, "text/plain", "", b"not found").await;
                }
            });
        }
    });

    // Root L1 procedure invokes L2 -> L3 -> L4 -> L5 -> /leaf with a 200 KB payload.
    let l1 = parse_procedure(&format!(
        r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 100
---
# Layer 1 Root

## Steps

1. [Run 5-layer chain]({base}/l2.procedure.md)
   - max_cost_inr: 40
   - inputs: {{ blob: $.blob }}
   - outputs: {{ result_len: $.result_len, deepest_layer: $.deepest_layer, echo_tail: $.echo_tail }}
"#
    ))
    .expect("parse L1");

    let big_blob = format!("{}END_200K", "X".repeat(200_000));
    let mut initial = IndexMap::new();
    initial.insert("blob".to_string(), json!(big_blob));

    let (mut engine, mut doc) = Engine::init(&l1, None, initial, "run-5layer", 1_000).expect("init");
    let hal = NativeHal::new().expect("hal");

    let mut steps_executed = 0;
    let mut now = 1_000u64;
    let mut step_output = Value::Null;
    loop {
        now += 1;
        match engine.step(&mut doc, now).expect("step") {
            KernelAction::InvokeStep(inv) => {
                steps_executed += 1;
                let outcome = hal
                    .dispatch(&inv, "run-5layer", 0)
                    .await
                    .expect("5-layer dispatch must succeed");
                match outcome {
                    AdapterOutcome::Completed { output, meter } => {
                        step_output = output.clone();
                        engine
                            .complete_step(&mut doc, &inv.coord, output, meter.cost_inr, now)
                            .expect("complete");
                    }
                    other => panic!("unexpected adapter outcome: {other:?}"),
                }
            }
            KernelAction::SpawnSubWorkflow { coord, url, inputs, .. } => {
                steps_executed += 1;
                let inv = StepInvocation {
                    coord: coord.clone(),
                    url,
                    executor: engine
                        .step_def(&coord)
                        .map(|step| step.executor)
                        .unwrap_or(Executor::Http),
                    trust: TrustLevel::SessionSandbox,
                    inputs,
                    max_cost_inr: 40.0,
                };
                let outcome = hal
                    .dispatch(&inv, "run-5layer", 0)
                    .await
                    .expect("5-layer nested dispatch must succeed");
                match outcome {
                    AdapterOutcome::Completed { output, meter } => {
                        step_output = output.clone();
                        engine
                            .complete_step(&mut doc, &coord, output, meter.cost_inr, now)
                            .expect("complete");
                    }
                    other => panic!("unexpected adapter outcome: {other:?}"),
                }
            }
            KernelAction::FlushCommitsAndFinish { .. } => {
                let _ = engine.release_after_commit(&mut doc, now);
                break;
            }
            KernelAction::Idle => break,
            other => panic!("unexpected action: {other:?}"),
        }
    }

    assert_eq!(steps_executed, 1);
    assert_eq!(step_output.get("result_len").and_then(Value::as_u64), Some(200_008));
    assert_eq!(step_output.get("deepest_layer").and_then(Value::as_u64), Some(5));
    assert_eq!(step_output.get("echo_tail").and_then(Value::as_str), Some("END_200K"));
}

#[tokio::test]
async fn post_json_retries_transient_503_and_429_before_succeeding() {
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().unwrap();
    let attempts = Arc::new(AtomicUsize::new(0));
    let server_attempts = Arc::clone(&attempts);

    tokio::spawn(async move {
        while let Ok((mut stream, _)) = listener.accept().await {
            let a = Arc::clone(&server_attempts);
            tokio::spawn(async move {
                let _ = read_http_request(&mut stream).await;
                let n = a.fetch_add(1, Ordering::SeqCst);
                if n == 0 {
                    write_http_response(&mut stream, 503, "application/json", "", br#"{"error":"warming"}"#).await;
                } else if n == 1 {
                    write_http_response(&mut stream, 429, "application/json", "Retry-After: 1\r\n", br#"{"error":"rate_limit"}"#).await;
                } else {
                    write_http_response(&mut stream, 200, "application/json", "", br#"{"ok":true}"#).await;
                }
            });
        }
    });

    let client = http::client().expect("client");
    let outcome = http::post_json_with_timeout(
        &client,
        &format!("http://{addr}/retry"),
        &json!({"ping": 1}),
        &[],
        Duration::from_secs(15),
    )
    .await
    .expect("should succeed on 3rd attempt");

    assert_eq!(outcome.status, 200);
    assert_eq!(outcome.body.get("ok").and_then(Value::as_bool), Some(true));
    assert_eq!(attempts.load(Ordering::SeqCst), 3);
}

#[tokio::test]
async fn model_auto_continues_once_when_finish_reason_is_length() {
    let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().unwrap();
    let calls = Arc::new(AtomicUsize::new(0));
    let server_calls = Arc::clone(&calls);

    tokio::spawn(async move {
        while let Ok((mut stream, _)) = listener.accept().await {
            let c = Arc::clone(&server_calls);
            tokio::spawn(async move {
                let _ = read_http_request(&mut stream).await;
                let n = c.fetch_add(1, Ordering::SeqCst);
                let resp = if n == 0 {
                    json!({
                        "choices": [{
                            "message": { "role": "assistant", "content": "\\begin{document}\nPart 1 " },
                            "finish_reason": "length"
                        }]
                    })
                } else {
                    json!({
                        "choices": [{
                            "message": { "role": "assistant", "content": "Part 2\n\\end{document}" },
                            "finish_reason": "stop"
                        }]
                    })
                };
                let bytes = serde_json::to_vec(&resp).unwrap();
                write_http_response(&mut stream, 200, "application/json", "", &bytes).await;
            });
        }
    });

    let endpoint = format!("http://{addr}/v1/chat/completions");
    let hal = NativeHal::new()
        .expect("hal")
        .with_model_endpoint(&endpoint, None);
    let inv = StepInvocation {
        coord: htn_core::StepCoord::parse("1").unwrap(),
        url: endpoint,
        executor: Executor::Model,
        trust: TrustLevel::SessionSandbox,
        inputs: json!({
            "model": "auto",
            "messages": [{"role": "user", "content": "Write a LaTeX doc"}]
        }),
        max_cost_inr: 10.0,
    };

    let outcome = hal.dispatch(&inv, "run-trunc", 0).await.expect("model dispatch");
    match outcome {
        AdapterOutcome::Completed { output, .. } => {
            assert_eq!(
                output.get("text").and_then(Value::as_str),
                Some("\\begin{document}\nPart 1 Part 2\n\\end{document}")
            );
            assert_eq!(output.get("continuations").and_then(Value::as_u64), Some(1));
            assert!(output.get("truncated").is_none());
        }
        other => panic!("unexpected outcome: {other:?}"),
    }
    assert_eq!(calls.load(Ordering::SeqCst), 2);
}
