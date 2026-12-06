//! The day-1 pack, executed: the published `.goal` and `.proce`, the real capability-zero
//! verifiers, and a mock vendor API.
//!
//! The documents are read from `examples/indian-sme-finance/` exactly as a publisher ships them;
//! only the CDN host is rewritten to the mock's address, which is the one thing a test must fake.

use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use axum::routing::post;
use axum::{Json, Router};
use htn_core::ifc;
use htn_core::parser::parse_for_path;
use serde_json::{json, Value};

fn examples() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..")
        .join("examples")
        .join("indian-sme-finance")
}

async fn start_mock() -> String {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    let router = Router::new()
        .route("/steps/extract-invoice", post(extract))
        .route("/steps/post-payment", post(payment))
        .route("/steps/extract-lines", post(extract))
        .route("/steps/normalise-hsn", post(normalise))
        .route("/steps/tds-classify", post(tds))
        .route("/steps/vendor-master", post(vendor))
        .route("/steps/bank-verify", post(bank))
        .route("/steps/reconcile", post(reconcile));
    tokio::spawn(async move {
        let _ = axum::serve(listener, router).await;
    });
    base
}

async fn extract() -> Json<Value> {
    Json(json!({
        "line_items": [
            { "description": "Freight, Pune to Nashik", "taxable_inr": 1000.0, "gst_rate_pct": 18, "gst_inr": 180.0 }
        ],
        "gross_inr": 1180.0,
        "tds_section": "194C",
        "tds_rate_pct": 2,
        "net_payable_inr": 1160.0
    }))
}

async fn normalise(Json(body): Json<Value>) -> Json<Value> {
    Json(json!({ "line_items": body.get("line_items").cloned().unwrap_or(json!([])) }))
}

async fn tds(Json(body): Json<Value>) -> Json<Value> {
    let gross = body.get("gross_inr").cloned().unwrap_or(json!(0));
    Json(json!({
        "section": "194C",
        "rate": 2,
        "net_payable_inr": gross.as_f64().unwrap_or(0.0) - 20.0
    }))
}

async fn vendor() -> Json<Value> {
    Json(json!({ "legal_name": "Sharma Logistics Pvt Ltd", "terms": 30 }))
}

async fn bank() -> Json<Value> {
    Json(json!({ "verified": true }))
}

async fn reconcile() -> Json<Value> {
    Json(json!({ "payable_inr": 1160.0 }))
}

async fn payment() -> Json<Value> {
    Json(json!({ "payment_ref": "PAY-2026-000118" }))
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

async fn wait_verified(base: &str, run_id: &str) -> Value {
    let started = Instant::now();
    loop {
        let state = get_json(base, &format!("/api/runs/{run_id}/state")).await;
        if state["status"] == "VERIFIED" {
            return state;
        }
        if started.elapsed() > Duration::from_secs(30) {
            panic!("timed out; last state: {state}");
        }
        tokio::time::sleep(Duration::from_millis(25)).await;
    }
}

fn step_status(state: &Value, coord: &str) -> String {
    state["steps"]
        .as_array()
        .and_then(|steps| {
            steps
                .iter()
                .find(|step| step["coord"] == coord)
                .map(|step| step["status"].as_str().unwrap_or("").to_string())
        })
        .unwrap_or_default()
}

#[tokio::test]
async fn day1_seed_pack_validates_and_runs_end_to_end() {
    let base = start_mock().await;
    let dir = tempfile::tempdir().unwrap();

    let goal_text = std::fs::read_to_string(examples().join("vendor-invoice-payout.goal")).unwrap();
    let fast_text = std::fs::read_to_string(examples().join("vendor-invoice-fast.proce")).unwrap();
    let thorough_text =
        std::fs::read_to_string(examples().join("vendor-invoice-thorough.procedure.md")).unwrap();

    // --- the documents as published are valid ------------------------------------------------
    let goal = parse_for_path(&goal_text, "vendor-invoice-payout.goal").unwrap();
    let fast = parse_for_path(&fast_text, "vendor-invoice-fast.proce").unwrap();
    let thorough = parse_for_path(&thorough_text, "vendor-invoice-thorough.procedure.md").unwrap();
    ifc::validate_workflow(&fast, Some(&goal)).expect("the fast path satisfies the goal");
    ifc::validate_workflow(&thorough, Some(&goal)).expect("the thorough path satisfies the goal");
    assert_eq!(fast.steps.len(), 3);
    assert_eq!(thorough.steps.len(), 8);
    // Both spellings name the same contract.
    assert_eq!(fast.implements.as_deref(), Some("vendor-invoice-payout.goal"));
    assert_eq!(
        thorough.implements.as_deref(),
        Some("vendor-invoice-payout.goal")
    );
    // The thorough path really has the fork-join shape the example claims.
    let branch = thorough
        .steps
        .iter()
        .find(|step| step.coord.raw_id == "3")
        .unwrap();
    let mut joins: Vec<&str> = branch.depends_on.iter().map(|c| c.raw_id.as_str()).collect();
    joins.sort();
    assert_eq!(joins, vec!["2a.2", "2b", "2c"]);

    // --- run it, with the CDN host pointed at the mock --------------------------------------
    let goal_text = goal_text.replace("https://cdn.polsia.example", &base);
    let fast_text = fast_text.replace("https://cdn.polsia.example", &base);

    let server =
        htn_server::Server::start(htn_server::ServerConfig::new(&dir.path().join("day1.sqlite")))
            .await
            .expect("the server starts");

    // The two verifiers are the real compiled modules, not stubs.
    for name in htn_runtime_native::BUNDLED_VERIFIERS {
        let url = format!("{base}/verifiers/{name}.wasm");
        let bytes = htn_runtime_native::bundled_verifier(name).expect("the verifier is bundled");
        server.state.hal.register_wasm(&url, bytes.to_vec());
    }

    let created: Value = reqwest::Client::new()
        .post(format!("{}/api/runs", server.base_url()))
        .json(&json!({
            "procedure": fast_text,
            "procedure_path": "vendor-invoice-fast.proce",
            "goal": goal_text,
            "goal_path": "vendor-invoice-payout.goal",
            "inputs": {
                "invoice_text": "Invoice from Sharma Logistics Pvt Ltd, GSTIN 27AABCS1429B1Z5, Bank Acct 50100293847123, Email billing@sharmalogistics.in",
                "vendor_gstin": "27AABCS1429B1Z5",
                "bank_account": "50100293847123"
            }
        }))
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(created["route"], json!("posted"), "{created}");
    let run_id = created["run_id"].as_str().unwrap().to_string();

    let state = wait_verified(&server.base_url(), &run_id).await;
    assert_eq!(step_status(&state, "1"), "DONE");
    assert_eq!(step_status(&state, "2"), "DONE");
    assert_eq!(step_status(&state, "3"), "DONE");
    assert_eq!(step_status(&state, "verify.1"), "DONE");
    assert_eq!(
        step_status(&state, "verify.2"),
        "SKIPPED",
        "₹1,180 is below the ₹25,000 sign-off threshold"
    );

    let document = get_json(&server.base_url(), &format!("/api/runs/{run_id}/document")).await;

    // The sanitizer ran: the email and account are tokens, the GSTIN is preserved on purpose.
    let scrubbed = document["fields"]["scrubbed_text"]["value"]
        .as_str()
        .unwrap_or_default()
        .to_string();
    assert!(!scrubbed.contains("billing@sharmalogistics.in"), "{scrubbed}");
    assert!(scrubbed.contains("[TOKEN_EMAIL_1]"), "{scrubbed}");
    assert!(scrubbed.contains("27AABCS1429B1Z5"), "{scrubbed}");
    assert_eq!(
        document["fields"]["vendor_gstin"]["value"],
        json!("27AABCS1429B1Z5")
    );

    // The arithmetic verifier agreed, and the payout was staged from its numbers.
    assert_eq!(document["fields"]["passed"]["value"], json!(true));
    assert_eq!(document["fields"]["tds_deducted_inr"]["value"], json!(20.0));
    assert_eq!(document["fields"]["net_payable_inr"]["value"], json!(1160.0));
    assert_eq!(
        document["fields"]["payment_ref"]["value"],
        json!("PAY-2026-000118")
    );

    // The private inputs stayed private, and the run settled inside its ceiling.
    assert_eq!(document["fields"]["invoice_text"]["sensitivity"], json!("PRIVATE"));
    assert_eq!(document["fields"]["bank_account"]["sensitivity"], json!("PRIVATE"));
    let escrow = get_json(&server.base_url(), &format!("/api/runs/{run_id}/escrow")).await;
    assert_eq!(escrow["locked_inr"], json!(35.0));
    assert!(
        escrow["settled_inr"].as_f64().unwrap() <= 35.0,
        "the run stayed inside the goal's ceiling: {escrow}"
    );
    assert_eq!(
        escrow["dispute_window_hours"],
        json!(72),
        "a run with a human sign-off step stays disputable for 72 hours"
    );

    // The fixture is a document this kernel can read, and it is the shape Stage 0 replays.
    let fixture = std::fs::read_to_string(
        examples().join("fixtures").join("sample-invoice-workspace.html"),
    )
    .unwrap();
    let snapshot = htn_core::BlackboardDoc::from_html(&fixture).unwrap();
    assert_eq!(snapshot.status, "VERIFIED");
    assert_eq!(snapshot.revision, 7);
    assert_eq!(
        snapshot.fields["invoice_text"].sensitivity,
        htn_core::Sensitivity::Private
    );
}
