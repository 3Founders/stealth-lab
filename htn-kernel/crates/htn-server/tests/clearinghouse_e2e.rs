//! Milestone 4: discovery, the four-stage canary cascade, and `TaskRank`.
//!
//! The registry is exercised over HTTP, the way an operator uses it. The only things simulated are
//! the far sides of the network — a publisher's static host and the challenger's endpoints — which
//! is what a mock server is for. The shadow replay itself runs the real kernel against real
//! documents, and the circuit breaker is driven by real outcome records.

use std::collections::BTreeMap;
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use axum::extract::State;
use axum::response::IntoResponse;
use axum::routing::{get, post};
use axum::{Json, Router};
use ed25519_dalek::SigningKey;
use htn_runtime_native::manifest;
use serde_json::{json, Value};

// ------------------------------------------------------------------ the mock

#[derive(Clone)]
struct Mock {
    base: String,
    jws: Arc<String>,
    fast: Arc<String>,
    goal: Arc<String>,
    extract: Arc<AtomicU64>,
}

async fn start_mock() -> Mock {
    start_mock_with_assets(&[
        "vendor-invoice-fast.proce",
        "vendor-invoice-thorough.procedure.md",
        "procedure.md",
        "vendor-invoice-payout.goal",
        "vendor-invoice-payout.goal.md",
        "goal.md",
        "verifiers/tds-gst-math-lint.wasm",
    ])
    .await
}

async fn start_mock_with_assets(paths: &[&str]) -> Mock {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());

    let key = SigningKey::from_bytes(&[9u8; 32]);
    let mut assets = BTreeMap::new();
    for path in paths {
        assets.insert(format!("{base}/{path}"), "00".repeat(32));
    }
    let jws = manifest::sign_jws(
        &manifest::HtnManifest {
            issuer: "mock.example".to_string(),
            issued_at_ms: 1,
            assets,
        },
        &key,
    )
    .unwrap();

    let goal = format!(
        "---\nhtn_type: goal\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 20\n---\n\
         # Payout\n\n## Verify\n\n\
         1. [Arithmetic]({base}/check)\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - assert: $.passed == true\n"
    );

    let fast = format!(
        "---\nhtn_type: procedure\nimplements: {base}/vendor-invoice-payout.goal\n\
         trust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 20\n---\n\
         # Fast\n\n## Steps\n\n\
         1. [Extract]({base}/extract)\n   - trust: PinnedDomain\n   - max_cost_inr: 2\n   \
         - outputs: {{ taxable_inr: $.taxable_inr }}\n\n\
         2. [Post]({base}/post)\n   - trust: PinnedDomain\n   - max_cost_inr: 2\n   \
         - commit: true\n   - inputs: {{ taxable_inr: $.taxable_inr }}\n   \
         - outputs: {{ posted: $.posted }}\n"
    );

    let mock = Mock {
        base: base.clone(),
        jws: Arc::new(jws),
        fast: Arc::new(fast),
        goal: Arc::new(goal),
        extract: Arc::new(AtomicU64::new(0)),
    };

    let router = Router::new()
        .route("/.well-known/htn.json", get(manifest_json))
        .route("/vendor-invoice-fast.proce", get(fast_text))
        .route("/vendor-invoice-payout.goal", get(goal_text))
        .route("/vendor-invoice-payout.goal.md", get(goal_text))
        .route("/extract", post(extract))
        .route("/post", post(post_journal))
        .route("/check", post(check))
        .with_state(mock.clone());

    tokio::spawn(async move {
        let _ = axum::serve(listener, router).await;
    });
    mock
}

async fn manifest_json(State(mock): State<Mock>) -> Json<Value> {
    Json(json!({ "jws": mock.jws.as_str() }))
}

async fn fast_text(State(mock): State<Mock>) -> impl IntoResponse {
    ([(axum::http::header::CONTENT_TYPE, "text/markdown")], mock.fast.as_ref().clone())
}

async fn goal_text(State(mock): State<Mock>) -> impl IntoResponse {
    ([(axum::http::header::CONTENT_TYPE, "text/markdown")], mock.goal.as_ref().clone())
}

async fn extract(State(mock): State<Mock>) -> Json<Value> {
    mock.extract.fetch_add(1, Ordering::SeqCst);
    Json(json!({ "taxable_inr": 1000.0, "gst_inr": 180.0 }))
}

async fn post_journal() -> Json<Value> {
    Json(json!({ "posted": true }))
}

async fn check() -> Json<Value> {
    Json(json!({ "passed": true }))
}

// ----------------------------------------------------------------- helpers

fn client() -> reqwest::Client {
    reqwest::Client::new()
}

async fn post_json(base: &str, path: &str, body: Value) -> (reqwest::StatusCode, Value) {
    let response = client()
        .post(format!("{base}{path}"))
        .json(&body)
        .send()
        .await
        .expect("the request goes out");
    let status = response.status();
    let value = response.json().await.unwrap_or(Value::Null);
    (status, value)
}

async fn get_json(base: &str, path: &str) -> Value {
    client()
        .get(format!("{base}{path}"))
        .send()
        .await
        .expect("the request goes out")
        .json()
        .await
        .expect("the response is JSON")
}

async fn start_server(database: &Path) -> htn_server::Server {
    htn_server::Server::start(htn_server::ServerConfig::new(database))
        .await
        .expect("the server starts")
}

async fn wait_until(
    base: &str,
    run_id: &str,
    predicate: impl Fn(&Value) -> bool,
    timeout: Duration,
) -> Value {
    let started = Instant::now();
    loop {
        let state = get_json(base, &format!("/api/runs/{run_id}/state")).await;
        if predicate(&state) {
            return state;
        }
        if started.elapsed() > timeout {
            panic!("timed out waiting for the run; last state: {state}");
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
}

fn incumbent_procedure(mock: &Mock) -> String {
    // The incumbent is the same shape as the challenger but its own URLs, so the two are distinct
    // implementations of one goal.
    format!(
        "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 20\n---\n\
         # Incumbent\n\n## Steps\n\n\
         1. [Extract]({base}/extract)\n   - trust: PinnedDomain\n   - max_cost_inr: 2\n   \
         - outputs: {{ taxable_inr: $.taxable_inr }}\n\n\
         2. [Post]({base}/post)\n   - trust: PinnedDomain\n   - max_cost_inr: 2\n   \
         - outputs: {{ posted: $.posted }}\n",
        base = mock.base
    )
}

// ============================ 1. stage 0, the micro-canary and the breaker

#[tokio::test]
async fn canary_cascade_stage0_shadow_replay_and_circuit_breaker() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("cascade.sqlite")).await;

    // The challenger replays against *recorded* responses; a replay never calls the live network.
    server
        .state
        .hal
        .script_url(&format!("{}/extract", mock.base), json!({ "taxable_inr": 1000.0 }));
    server
        .state
        .hal
        .script_url(&format!("{}/post", mock.base), json!({ "posted": true }));
    server
        .state
        .hal
        .script_url(&format!("{}/check", mock.base), json!({ "passed": true }));

    // Three historical verified runs, which are the corpus Stage 0 replays.
    for _ in 0..3 {
        let (status, created) = post_json(
            &server.base_url(),
            "/api/runs",
            json!({ "procedure": incumbent_procedure(&mock) }),
        )
        .await;
        assert_eq!(status, reqwest::StatusCode::OK, "{created}");
        let run_id = created["run_id"].as_str().unwrap().to_string();
        wait_until(&server.base_url(), &run_id, |state| state["status"] == "VERIFIED", Duration::from_secs(15)).await;
    }

    // Register the challenger. It starts in shadow-replay, with no traffic.
    let (status, registered) = post_json(
        &server.base_url(),
        "/api/registry/procedures",
        json!({
            "procedure_id": "vendor-invoice-fast",
            "goal_uri": format!("{}/vendor-invoice-payout.goal", mock.base),
            "url": format!("{}/vendor-invoice-fast.proce", mock.base),
        }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::OK, "{registered}");
    assert_eq!(registered["stage"], json!("shadow_replay"));
    assert_eq!(registered["share"], json!(0.0));

    // Stage 0: replay the challenger against the three verified documents.
    let (status, replay) = post_json(
        &server.base_url(),
        "/api/registry/procedures/vendor-invoice-fast/shadow-replay",
        json!({ "goal_text": mock.goal.as_ref() }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::OK, "{replay}");
    let report = &replay["report"];
    assert_eq!(report["snapshots"], json!(3), "the server's own verified runs are the corpus");
    assert_eq!(report["passed"], json!(3), "{replay}");
    assert_eq!(report["pass_rate"], json!(1.0));
    assert_eq!(report["cost_inr"], json!(0.0), "a recorded replay spends nothing");
    assert_eq!(
        replay["stage"],
        json!("micro_canary"),
        "a challenger that matches the incumbent takes 5% of traffic"
    );
    assert_eq!(replay["share"], json!(0.05));

    // The challenger is live: 5% of buckets go to it, and a run id is stable.
    let chosen: Vec<String> = (0..2_000)
        .map(|index| format!("run-{index}"))
        .filter(|run_id| {
            server
                .state
                .clearinghouse
                .select(&format!("{}/vendor-invoice-payout.goal", mock.base), run_id)
                .as_deref()
                == Some("vendor-invoice-fast")
        })
        .collect();
    assert!(
        (60..=140).contains(&chosen.len()),
        "5% of 2,000 runs should be about 100, was {}",
        chosen.len()
    );

    // A forced route really executes the challenger's text.
    let (status, routed) = post_json(
        &server.base_url(),
        "/api/runs",
        json!({
            "procedure": incumbent_procedure(&mock),
            "goal_uri": format!("{}/vendor-invoice-payout.goal", mock.base),
            "route": "challenger:vendor-invoice-fast"
        }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::OK, "{routed}");
    assert_eq!(routed["route"], json!("challenger"));
    assert_eq!(routed["procedure_id"], json!("vendor-invoice-fast"));
    let run_id = routed["run_id"].as_str().unwrap().to_string();
    let state = wait_until(&server.base_url(), &run_id, |state| {
        state["status"] == "VERIFIED"
    }, Duration::from_secs(15))
    .await;
    assert_eq!(state["status"], json!("VERIFIED"));

    // Eight clean runs and two failures: 20% is over the 5% breaker.
    for index in 0..10 {
        let outcome = if index < 2 { "failed" } else { "verified" };
        let (status, body) = post_json(
            &server.base_url(),
            "/api/registry/procedures/vendor-invoice-fast/outcome",
            json!({ "outcome": outcome, "cost_inr": 1.5 }),
        )
        .await;
        assert_eq!(status, reqwest::StatusCode::OK, "{body}");
    }

    let ranked = get_json(
        &server.base_url(),
        "/api/registry/goals/vendor-invoice-payout.goal/procedures",
    )
    .await;
    let row = &ranked["procedures"][0];
    assert_eq!(
        row["stage"],
        json!("quarantined"),
        "the breaker demotes a challenger that fails one run in five"
    );
    assert!(
        row["quarantined_reason"]
            .as_str()
            .unwrap_or_default()
            .contains("circuit breaker"),
        "the reason names the breaker: {row}"
    );
    assert_eq!(row["runs"], json!(11), "one routed run plus ten recorded outcomes");
}

// ============================================ 2. TaskRank and the anti-Sybil cap

#[tokio::test]
async fn task_rank_anti_sybil_caps_single_buyer_wash_trading() {
    use htn_server::clearinghouse::{task_rank, RankInput};

    // One buyer, nearly as much money as the other procedure's ten buyers together.
    let wash = RankInput {
        buyer_fee_volume_inr: vec![("wash-trader".to_string(), 99_000.0)],
        human_override_rate: 0.0,
        rollback_rate: 0.0,
        availability: 1.0,
    };
    let real = RankInput {
        buyer_fee_volume_inr: (0..10)
            .map(|index| (format!("buyer-{index}"), 10_000.0))
            .collect(),
        human_override_rate: 0.0,
        rollback_rate: 0.0,
        availability: 1.0,
    };
    let wash_rank = task_rank(&wash);
    let real_rank = task_rank(&real);
    assert!(
        real_rank > wash_rank,
        "ten buyers at 100,000 total must outrank one buyer at 99,000: {real_rank} vs {wash_rank}"
    );

    // The cap is exactly 20%: only a fifth of a single buyer's volume is counted.
    let capped = task_rank(&RankInput {
        buyer_fee_volume_inr: vec![("wash-trader".to_string(), 100_000.0)],
        availability: 1.0,
        ..Default::default()
    });
    let expected = (100_000.0f64 * 0.20).ln_1p();
    assert!((capped - expected).abs() < 1e-9, "{capped} vs {expected}");

    // A rollback or an override discounts the rank rather than being ignored.
    let discounted = task_rank(&RankInput {
        buyer_fee_volume_inr: real.buyer_fee_volume_inr.clone(),
        human_override_rate: 0.5,
        rollback_rate: 0.5,
        availability: 1.0,
    });
    assert!(discounted < real_rank);
    assert!((discounted - real_rank * 0.25).abs() < 1e-6);

    // --- and the endpoint wires those inputs from real settled fees ---------------------------
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("rank.sqlite")).await;
    for (id, url) in [
        ("wash", "https://wash.example/fast.proce"),
        ("real", "https://real.example/thorough.procedure.md"),
    ] {
        let (status, body) = post_json(
            &server.base_url(),
            "/api/registry/procedures",
            json!({ "procedure_id": id, "goal_uri": "vendor-invoice-payout.goal", "url": url }),
        )
        .await;
        assert_eq!(status, reqwest::StatusCode::OK, "{body}");
    }
    for (procedure, buyer, amount) in [("wash", "wash-trader", 99_000.0)] {
        let (status, body) = post_json(
            &server.base_url(),
            "/api/registry/settlements",
            json!({ "procedure_id": procedure, "buyer_id": buyer, "amount_inr": amount }),
        )
        .await;
        assert_eq!(status, reqwest::StatusCode::OK, "{body}");
    }
    for index in 0..10 {
        let (status, body) = post_json(
            &server.base_url(),
            "/api/registry/settlements",
            json!({
                "procedure_id": "real",
                "buyer_id": format!("buyer-{index}"),
                "amount_inr": 10_000.0
            }),
        )
        .await;
        assert_eq!(status, reqwest::StatusCode::OK, "{body}");
    }

    let ranked = get_json(
        &server.base_url(),
        "/api/registry/goals/vendor-invoice-payout.goal/procedures",
    )
    .await;
    let rows = ranked["procedures"].as_array().unwrap();
    assert_eq!(rows.len(), 2);
    assert_eq!(rows[0]["procedure_id"], json!("real"), "{ranked}");
    assert_eq!(rows[1]["procedure_id"], json!("wash"), "{ranked}");
    assert!(rows[0]["task_rank"].as_f64().unwrap() > rows[1]["task_rank"].as_f64().unwrap());
    assert_eq!(rows[0]["buyer_fee_volume_inr"].as_array().unwrap().len(), 10);
}

// ================================= 3. discovery indexes every spelling

#[tokio::test]
async fn manifest_registry_indexes_every_hypertext_extension() {
    let mock = start_mock().await;
    let key = SigningKey::from_bytes(&[9u8; 32]);
    let public_key = manifest::public_key_b64(&key);

    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("registry.sqlite")).await;

    let (status, registered) = post_json(
        &server.base_url(),
        "/api/registry/manifests",
        json!({
            "manifest_url": format!("{}/.well-known/htn.json", mock.base),
            "public_key": public_key,
        }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::OK, "{registered}");
    assert_eq!(registered["issuer"], json!("mock.example"));
    assert_eq!(
        registered["assets"],
        json!(7),
        "three procedure spellings, three goal spellings and one module"
    );
    let kinds = registered["kinds"].as_array().unwrap();
    assert_eq!(kinds.iter().filter(|kind| *kind == "procedure").count(), 3);
    assert_eq!(kinds.iter().filter(|kind| *kind == "goal").count(), 3);
    assert_eq!(kinds.iter().filter(|kind| *kind == "wasm").count(), 1);

    let listed = get_json(&server.base_url(), "/api/registry/manifests").await;
    assert_eq!(listed[0]["assets"], json!(7));

    // A manifest that pins something that is not a runnable asset is refused, not indexed.
    let bad = start_mock_with_assets(&["notes.txt"]).await;
    let (status, _body) = post_json(
        &server.base_url(),
        "/api/registry/manifests",
        json!({
            "manifest_url": format!("{}/.well-known/htn.json", bad.base),
            "public_key": public_key,
        }),
    )
    .await;
    assert_eq!(
        status,
        reqwest::StatusCode::BAD_REQUEST,
        "a .txt asset is not a procedure, a goal or a module"
    );

    // An unsigned manifest is refused too.
    let (status, _) = post_json(
        &server.base_url(),
        "/api/registry/manifests",
        json!({
            "manifest_url": format!("{}/.well-known/htn.json", mock.base),
            "public_key": manifest::public_key_b64(&SigningKey::from_bytes(&[1u8; 32])),
        }),
    )
    .await;
    assert_eq!(status, reqwest::StatusCode::BAD_REQUEST);
}

// ============================================= 4. liveness quarantines a dead endpoint

#[tokio::test]
async fn liveness_probe_quarantines_an_endpoint_that_stops_answering() {
    let mock = start_mock().await;
    let dir = tempfile::tempdir().unwrap();
    let server = start_server(&dir.path().join("liveness.sqlite")).await;

    post_json(
        &server.base_url(),
        "/api/registry/procedures",
        json!({
            "procedure_id": "flaky",
            "goal_uri": "vendor-invoice-payout.goal",
            "url": format!("{}/vendor-invoice-fast.proce", mock.base),
        }),
    )
    .await;

    // A live endpoint answers, and the probe measures it.
    let (answered, latency) =
        htn_server::clearinghouse::probe(server.state.hal.client(), &format!("{}/vendor-invoice-fast.proce", mock.base)).await;
    assert!(answered, "the mock serves the procedure");
    assert!(latency < 10_000);
    server.state.clearinghouse.observe_probe("flaky", answered, latency);
    let challenger = server.state.clearinghouse.challenger("flaky").unwrap();
    assert!(challenger.availability > 0.9);
    assert!(challenger.p95_latency_ms < 10_000);

    // Put it on traffic, then stop it answering.
    server
        .state
        .clearinghouse
        .apply_shadow_report(
            "flaky",
            htn_server::clearinghouse::ShadowReport {
                snapshots: 1,
                passed: 1,
                pass_rate: 1.0,
                cost_inr: 0.0,
                ceiling_inr: 20.0,
                failures: Vec::new(),
            },
        )
        .unwrap();
    assert_eq!(server.state.clearinghouse.stage("flaky"), Some(htn_server::clearinghouse::Stage::MicroCanary));

    for _ in 0..3 {
        server.state.clearinghouse.observe_probe("flaky", false, 0);
    }
    let challenger = server.state.clearinghouse.challenger("flaky").unwrap();
    assert_eq!(challenger.stage, htn_server::clearinghouse::Stage::Quarantined);
    assert!(challenger
        .quarantined_reason
        .unwrap_or_default()
        .contains("did not answer"));
}
