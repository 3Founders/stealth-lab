//! Slice 20 Acceptance Tests — HTML5 RAWTEXT `#htn-ledger` JSON Codec, Self-Closing `<data />`,
//! and Bounded Revision History.

use htn_core::blackboard::{BlackboardDoc, FieldEntry, MAX_INLINE_REVISIONS};
use htn_core::parser::Sensitivity;
use serde_json::{json, Value};

#[test]
fn ledger_script_is_valid_raw_html5_json_and_escapes_script_breakout() {
    let mut doc = BlackboardDoc::new("run-html5", "HTML5 Test", "proc", None);
    doc.notes_html.insert(
        "note".to_string(),
        "</script><script>alert(1)</script> & <!-- comment -->".to_string(),
    );
    doc.push_snapshot("init", 1_000);

    let html = doc.to_html();
    let start_tag = "<script type=\"application/json\" id=\"htn-ledger\">";
    let start = html.find(start_tag).expect("ledger tag present") + start_tag.len();
    let end = html[start..].find("</script>").expect("closing script tag");
    let raw_ledger = &html[start..start + end];

    // 1. Must NOT contain XML-escaped `&quot;` (invalid in HTML5 RAWTEXT <script>)
    assert!(!raw_ledger.contains("&quot;"), "ledger must not XML-escape quotes");
    // 2. Must NOT contain raw `</script>` breakout
    assert!(!raw_ledger.to_ascii_lowercase().contains("</script>"));
    // 3. Must parse directly as valid JSON (as a browser's JSON.parse(el.textContent) would)
    let parsed: Value = serde_json::from_str(raw_ledger).expect("raw ledger must be valid JSON");
    assert_eq!(
        parsed["notes_html"]["note"].as_str(),
        Some("</script><script>alert(1)</script> & <!-- comment -->")
    );

    // 4. Full round-trip through `from_html` preserves exact data
    let reloaded = BlackboardDoc::from_html(&html).expect("from_html");
    assert_eq!(reloaded.notes_html.get("note"), doc.notes_html.get("note"));
}

#[test]
fn self_closing_data_element_is_not_dropped() {
    let html = r#"<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="htn-run-id" content="run-empty-data" />
<meta name="htn-procedure" content="proc" />
<meta name="htn-title" content="Empty Data" />
<meta name="htn-revision" content="1" />
<meta name="htn-status" content="RUNNING" />
</head>
<body>
<main id="workspace">
<section id="blackboard-fields">
<dl>
<dt>flag</dt><dd><data data-key="flag" data-type="string" data-sensitivity="PUBLIC" value="ok" /></dd>
</dl>
</section>
<script type="application/json" id="htn-ledger">{"pending_commits":[],"escrow_events":[],"revisions":[],"notes_html":{}}</script>
</main>
</body>
</html>"#;

    let doc = BlackboardDoc::from_html(html).expect("parses self-closing data");
    assert!(doc.fields.contains_key("flag"), "self-closing <data /> must not be dropped");
    assert_eq!(doc.fields["flag"].value, json!("ok"));
}

#[test]
fn bounded_revisions_prevent_quadratic_bloat_while_keeping_current_fields_lossless() {
    let mut doc = BlackboardDoc::new("run-big", "Big", "proc", None);
    let big_payload = "Z".repeat(100_000);
    for i in 1..=20u32 {
        doc.revision = i;
        doc.fields.insert(
            format!("step_{i}"),
            FieldEntry {
                value: Value::String(big_payload.clone()),
                sensitivity: Sensitivity::Public,
                integrity: htn_core::Integrity::Trusted,
                label: format!("step_{i}"),
                section: String::new(),
                author: String::new(),
                pinned: false,
                media_type: None,
                origin: None,
                partial: false,
                output_hash: None,
            },
        );
        doc.push_snapshot(format!("step {i} done"), i as u64 * 1000);
    }

    assert_eq!(doc.revisions.len(), MAX_INLINE_REVISIONS);
    // Current fields remain 100% lossless (every field still has full 100,000 bytes).
    assert_eq!(doc.fields["step_20"].value.as_str().unwrap().len(), 100_000);
    // Total serialized HTML is linear in current fields + bounded snapshots (far smaller than 20*20*100KB = 40 MB).
    let html = doc.to_html();
    assert!(
        html.len() < 8_000_000,
        "expected bounded HTML size (<8 MB), got {} bytes",
        html.len()
    );
}
