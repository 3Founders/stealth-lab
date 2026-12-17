//! Tests for Google Drive locator rewriting, confirmation interstitial parsing,
//! Content-Disposition filename extraction, HTML fail-closed detection, and strict `- check:` evaluation.

use htn_core::parser::parse_document;
use htn_core::{Engine, KernelAction};
use htn_runtime_native::adapters::http::{
    extract_content_disposition_filename, extract_google_drive_file_id, guarded_fetch_locator,
    is_html_payload, parse_gdrive_confirm_url, rewrite_google_drive_url,
};
use serde_json::json;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

#[test]
fn gdrive_share_urls_rewrite_to_direct_download() {
    let cases = [
        "https://drive.google.com/file/d/1PYP-5v3laeCRcOW1ioLpQX6mhZnaW071/view?usp=sharing",
        "https://drive.google.com/open?id=1PYP-5v3laeCRcOW1ioLpQX6mhZnaW071",
        "https://drive.google.com/uc?id=1PYP-5v3laeCRcOW1ioLpQX6mhZnaW071&export=download",
    ];
    for url in cases {
        assert_eq!(
            extract_google_drive_file_id(url).as_deref(),
            Some("1PYP-5v3laeCRcOW1ioLpQX6mhZnaW071")
        );
        let (rewritten, is_gdrive) = rewrite_google_drive_url(url);
        assert!(is_gdrive);
        assert_eq!(
            rewritten,
            "https://drive.google.com/uc?export=download&id=1PYP-5v3laeCRcOW1ioLpQX6mhZnaW071"
        );
    }
    let (plain, is_gdrive) = rewrite_google_drive_url("https://example.com/scripts/rev_index.py");
    assert!(!is_gdrive);
    assert_eq!(plain, "https://example.com/scripts/rev_index.py");
}

#[test]
fn gdrive_confirm_interstitial_parses_form_and_legacy_confirm() {
    let modern_html = r#"<!DOCTYPE html><html><body>
      <form id="download-form" action="https://drive.usercontent.google.com/download" method="get">
        <input type="hidden" name="id" value="1PYP-5v3laeCRcOW1ioLpQX6mhZnaW071">
        <input type="hidden" name="export" value="download">
        <input type="hidden" name="confirm" value="t">
        <input type="hidden" name="uuid" value="abc-123-uuid">
      </form></body></html>"#;
    let resolved = parse_gdrive_confirm_url(
        modern_html,
        "https://drive.google.com/uc?export=download&id=1PYP-5v3laeCRcOW1ioLpQX6mhZnaW071",
    )
    .expect("should parse Drive confirmation form");
    assert!(resolved.starts_with("https://drive.usercontent.google.com/download?"));
    assert!(resolved.contains("confirm=t"));
    assert!(resolved.contains("uuid=abc-123-uuid"));
    assert!(resolved.contains("id=1PYP-5v3laeCRcOW1ioLpQX6mhZnaW071"));

    let legacy_html = r#"<html><a href="/uc?export=download&amp;confirm=9xYz_1&amp;id=1PYP">Download</a></html>"#;
    let resolved_legacy = parse_gdrive_confirm_url(
        legacy_html,
        "https://drive.google.com/uc?export=download&id=1PYP-5v3laeCRcOW1ioLpQX6mhZnaW071",
    )
    .expect("should parse legacy confirm token");
    assert!(resolved_legacy.contains("confirm=9xYz_1"));
}

#[test]
fn content_disposition_and_html_detection_work() {
    assert_eq!(
        extract_content_disposition_filename(r#"attachment; filename="rev_verify_and_package.py""#).as_deref(),
        Some("rev_verify_and_package.py")
    );
    assert_eq!(
        extract_content_disposition_filename("attachment; filename*=UTF-8''rev%20index.py").as_deref(),
        Some("rev_index.py")
    );
    assert_eq!(
        extract_content_disposition_filename(r#"attachment; filename="../../etc/passwd""#).as_deref(),
        Some("passwd")
    );
    assert!(is_html_payload(b"  \n<!DOCTYPE html><html><body>Login</body></html>"));
    assert!(is_html_payload(b"<html><body>Drive</body></html>"));
    assert!(!is_html_payload(b"#!/usr/bin/env python3\nprint('ok')\n"));
}

#[tokio::test]
async fn locator_fetch_follows_redirect_extracts_filename_and_fails_closed_on_html() {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();

    let server = tokio::spawn(async move {
        for _ in 0..3 {
            let Ok((mut sock, _)) = listener.accept().await else {
                break;
            };
            let mut buf = [0u8; 2048];
            let n = sock.read(&mut buf).await.unwrap_or(0);
            let req = String::from_utf8_lossy(&buf[..n]);
            let resp = if req.starts_with("GET /redirect ") {
                format!(
                    "HTTP/1.1 303 See Other\r\nLocation: http://{addr}/download\r\nContent-Length: 0\r\n\r\n"
                )
            } else if req.starts_with("GET /download ") {
                let body = "#!/usr/bin/env python3\nprint('hello')\n";
                format!(
                    "HTTP/1.1 200 OK\r\nContent-Type: text/x-python\r\nContent-Disposition: attachment; filename=\"rev_index_graph.py\"\r\nContent-Length: {}\r\n\r\n{}",
                    body.len(),
                    body
                )
            } else {
                let body = "<!DOCTYPE html><html><body>Google Sign-In</body></html>";
                format!(
                    "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: {}\r\n\r\n{}",
                    body.len(),
                    body
                )
            };
            let _ = sock.write_all(resp.as_bytes()).await;
        }
    });

    let client = reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .unwrap();

    // 1. Redirect + Content-Disposition filename extraction
    let fetched = guarded_fetch_locator(&client, &format!("http://{addr}/redirect"), false, true)
        .await
        .expect("redirected python locator should succeed");
    assert_eq!(fetched.filename, "rev_index_graph.py");
    assert!(String::from_utf8_lossy(&fetched.bytes).starts_with("#!/usr/bin/env python3"));

    // 2. HTML masquerading as .py script fails closed
    let err = guarded_fetch_locator(&client, &format!("http://{addr}/fake.py"), false, true)
        .await
        .expect_err("HTML payload for .py locator must fail closed");
    assert!(
        err.to_string().contains("LOCATOR_HTML_PAYLOAD"),
        "unexpected error: {err}"
    );

    server.abort();
}

#[test]
fn strict_check_expr_fails_step_and_rolls_back_when_false_or_missing_field() {
    let md = r#"---
name: check-honesty-test
htn_type: procedure
max_cost_inr: 20
---
# Check Honesty

## Steps

1. [Package bundle][model][https://mcp.kell.org.in/v1/chat/completions]
   - inputs: {}
   - outputs: { bundle_bytes: $.bundle_bytes }
   - assert: $.bundle_bytes > 0
"#;
    let wf = parse_document(md).expect("valid procedure");
    let (mut engine, mut doc) = Engine::init_at_with_budget(
        &wf,
        None,
        Default::default(),
        "run-check-1",
        0,
        "0",
        1000,
        None,
    )
    .unwrap();
    let step_coord = wf.steps[0].coord.clone();
    let _ = engine.step(&mut doc, 1000).unwrap();

    // Case A: bundle_bytes == 0 -> check evaluates false -> RollbackAndFail
    let act_false = engine
        .complete_step(
            &mut doc,
            &step_coord,
            json!({"text": "{\"bundle_bytes\": 0}"}),
            10.0,
            1001,
        )
        .unwrap();
    assert!(matches!(act_false, Some(KernelAction::RollbackAndFail { .. })));

    // Case B: missing bundle_bytes (prose-only output after tool-budget exhaustion) -> RollbackAndFail
    let (mut engine2, mut doc2) = Engine::init_at_with_budget(
        &wf,
        None,
        Default::default(),
        "run-check-2",
        0,
        "0",
        1000,
        None,
    )
    .unwrap();
    let _ = engine2.step(&mut doc2, 1000).unwrap();
    let act_missing = engine2
        .complete_step(
            &mut doc2,
            &step_coord,
            json!({"text": "Honest status: PARTIALLY EXECUTED. /out/ is empty."}),
            10.0,
            1001,
        )
        .unwrap();
    assert!(matches!(act_missing, Some(KernelAction::RollbackAndFail { .. })));
}
