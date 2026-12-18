//! Milestone 4: the six filenames, the two kinds, and the recursive link between them.
//!
//! These are kernel-level tests on purpose. A filename decides which list of steps a document must
//! have and whether a step is a child run or a REST call, and both decisions are made before any
//! host is involved — so they can be asserted without a network, a clock or a sandbox.

use htn_core::engine::MAX_DEPTH;
use htn_core::parser::{
    classify_path, near_miss, parse_for_path, parse_procedure, Executor, HypertextKind, Step,
    StepCoord, TrustLevel,
};
use htn_core::{Engine, HtnType, KernelAction, KernelError, ParentLink};

const PROCEDURE: &str = r#"---
htn_type: procedure
version: "1.0"
implements: vendor-invoice-payout.goal
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 10
---
# Vendor invoice

## Steps

1. [Extract the invoice](https://example.com/extract)
   - trust: PinnedDomain
   - max_cost_inr: 2
   - outputs: { gross_inr: $.gross_inr }

2. [Post the journal](https://example.com/post)
   - trust: PinnedDomain
   - max_cost_inr: 2
   - outputs: { posted: $.ok }
"#;

const GOAL: &str = r#"---
htn_type: goal
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 10
---
# Vendor invoice payout

## Verify

1. [GST and TDS arithmetic](https://example.com/tds-gst-math-lint.wasm)
   - trust: SessionSandbox
   - max_cost_inr: 1
   - assert: $.passed == true
"#;

/// The six spellings the spec names, three per kind.
const PROCEDURE_PATHS: [&str; 6] = [
    "https://cdn.example/audit.procedure.md",
    "https://cdn.example/procedure.md",
    "./vendor-invoice-fast.proce",
    "vendor-invoice.procedure.md",
    "procedure.md",
    "https://cdn.example/Audit.PROCE?v=3#frag",
];

const GOAL_PATHS: [&str; 6] = [
    "https://cdn.example/audit.goal.md",
    "https://cdn.example/goal.md",
    "./vendor-invoice-payout.goal",
    "vendor-invoice.goal.md",
    "goal.md",
    "https://cdn.example/Audit.GOAL#verify",
];

// ================================================ 1. the classifier itself

#[test]
fn classifier_ignores_query_fragment_case_and_only_reads_the_last_segment() {
    assert_eq!(
        classify_path("https://cdn.example/audit.procedure.md"),
        Some(HypertextKind::Procedure)
    );
    assert_eq!(
        classify_path("https://cdn.example/Audit.PROCE?v=3#frag"),
        Some(HypertextKind::Procedure)
    );
    assert_eq!(
        classify_path("vendor-invoice-payout.goal"),
        Some(HypertextKind::Goal)
    );
    assert_eq!(classify_path("goal.md"), Some(HypertextKind::Goal));

    // A workflow filename in the *query* is not a workflow path.
    assert_eq!(classify_path("https://example.com/api?next=procedure.md"), None);
    assert_eq!(classify_path("https://example.com/api#x.goal"), None);
    // Nor is a directory that merely contains one.
    assert_eq!(classify_path("https://example.com/goal.md/invoice.pdf"), None);
    // A stored document has no filename; its kind is the first path segment.
    assert_eq!(
        classify_path("db://procedures/8f2c41ab"),
        Some(HypertextKind::Procedure)
    );
    assert_eq!(
        classify_path("db://goals/vendor-invoice-payout.goal"),
        Some(HypertextKind::Goal)
    );
    assert_eq!(classify_path("db://agents/x"), None);
    assert_eq!(classify_path("htn://human"), None);
    assert_eq!(classify_path("mcp+stdio://local#tool"), None);
    assert_eq!(classify_path(""), None);
}

/// A near miss used to be silent: the step did not classify, so it fell through to the REST adapter
/// and the document was `POST`ed as an API. The run still reported VERIFIED and nothing said the
/// document was never run. It is now a parse error, and the message names the spelling that was
/// meant — the fix is always one of six.
#[test]
fn a_near_miss_filename_is_refused_rather_than_posted() {
    assert_eq!(
        near_miss("https://cdn.example/child.proc.md"),
        Some("`.procedure.md`")
    );
    assert_eq!(near_miss("child.proc"), Some("`.proce`"));
    assert_eq!(
        near_miss("child.procedure"),
        Some("`.procedure.md` (or `.proce`)")
    );
    assert_eq!(near_miss("child.gol"), Some("`.goal`"));
    assert_eq!(near_miss("child.goals.md"), Some("`.goal.md`"));

    // The six spellings are not near misses, and neither is an ordinary endpoint. This is a
    // spell-check, not a ban on file extensions.
    for path in PROCEDURE_PATHS.iter().chain(GOAL_PATHS.iter()) {
        assert_eq!(near_miss(path), None, "{path}");
    }
    assert_eq!(near_miss("https://api.example/notes.md"), None);
    assert_eq!(near_miss("https://api.example/process"), None);
    assert_eq!(near_miss("https://api.example/v1/goals"), None);
    assert_eq!(near_miss("https://example.com/extract"), None);

    // The refusal happens while parsing, so nothing reaches a host.
    let doc = PROCEDURE.replace(
        "https://example.com/extract",
        "https://cdn.example/child.proc.md",
    );
    match parse_for_path(&doc, "parent.procedure.md") {
        Err(KernelError::Parse(message)) => {
            assert!(message.contains("child.proc.md"), "{message}");
            assert!(message.contains(".procedure.md"), "{message}");
        }
        Ok(_) => panic!("a near-miss filename must not parse"),
        Err(other) => panic!("expected a parse error, got {other}"),
    }
}

// ============================================ 2. six spellings, two kinds

#[test]
fn hypertext_extensions_and_recursive_links_all_variants() {
    // --- every procedure spelling parses to the same workflow -------------------------------
    for path in PROCEDURE_PATHS {
        let workflow = parse_for_path(PROCEDURE, path).unwrap_or_else(|e| panic!("{path}: {e}"));
        assert_eq!(workflow.kind(), HypertextKind::Procedure, "{path}");
        assert_eq!(workflow.htn_type, HtnType::Procedure, "{path}");
        assert_eq!(workflow.title, "Vendor invoice", "{path}");
        assert_eq!(workflow.steps.len(), 2, "{path}");
        assert_eq!(
            workflow.implements.as_deref(),
            Some("vendor-invoice-payout.goal"),
            "{path}"
        );
        let second = StepCoord::parse("2").unwrap();
        assert_eq!(
            workflow.step(&second).unwrap().depends_on,
            vec![StepCoord::parse("1").unwrap()],
            "{path}: listing order still becomes the DAG"
        );
    }

    // --- every goal spelling parses to the same workflow ------------------------------------
    for path in GOAL_PATHS {
        let workflow = parse_for_path(GOAL, path).unwrap_or_else(|e| panic!("{path}: {e}"));
        assert_eq!(workflow.kind(), HypertextKind::Goal, "{path}");
        assert_eq!(workflow.htn_type, HtnType::Goal, "{path}");
        assert_eq!(workflow.steps.len(), 1, "{path}");
        assert!(
            workflow.steps[0].is_human() || workflow.steps[0].url.ends_with(".wasm"),
            "{path}: a goal's `## Verify` steps are ordinary steps"
        );
    }

    // --- a filename that contradicts the frontmatter is refused ------------------------------
    match parse_for_path(PROCEDURE, "vendor-invoice.goal") {
        Err(KernelError::Parse(message)) => {
            assert!(message.contains("goal path"), "unexpected message: {message}");
            assert!(message.contains("htn_type: procedure"), "unexpected message: {message}");
        }
        other => panic!("a `.goal` path holding a procedure must be refused, got {other:?}"),
    }
    match parse_for_path(GOAL, "vendor-invoice.proce") {
        Err(KernelError::Parse(message)) => {
            assert!(message.contains("procedure path"), "unexpected message: {message}");
        }
        other => panic!("a `.proce` path holding a goal must be refused, got {other:?}"),
    }

    // A path that names neither spelling still falls back to `htn_type:`.
    let by_frontmatter = parse_for_path(GOAL, "https://example.com/contract.txt").unwrap();
    assert_eq!(by_frontmatter.htn_type, HtnType::Goal);

    // --- and every one of the six links is a child run, not a REST call ---------------------
    for path in PROCEDURE_PATHS.iter().chain(GOAL_PATHS.iter()) {
        let parent_text = parent_calling(path);
        let parent = parse_for_path(&parent_text, "parent.procedure.md").unwrap();
        let (mut engine, mut doc) =
            Engine::init(&parent, None, Default::default(), "run-parent", 0).unwrap();

        match engine.step(&mut doc, 1).unwrap() {
            KernelAction::SpawnSubWorkflow { url, depth, .. } => {
                assert_eq!(&url, path, "the step's own URL is what the host fetches");
                assert_eq!(depth, 1);
            }
            other => panic!("{path} must spawn a child run, got {other:?}"),
        }
    }

    // --- a child run carries its lineage, whichever spelling named it ------------------------
    let child = parse_for_path(PROCEDURE, "vendor-invoice-fast.proce").unwrap();
    let (_, child_doc) = Engine::init_child(
        &child,
        None,
        Default::default(),
        "run-parent/1",
        ParentLink {
            run_id: "run-parent".to_string(),
            budget_frame: "1".to_string(),
        },
        1,
        0,
    )
    .unwrap();
    assert_eq!(child_doc.parent_run_id.as_deref(), Some("run-parent"));
    assert_eq!(child_doc.parent_budget_frame.as_deref(), Some("1"));

    // --- a goal named by a step runs its own verification steps -----------------------------
    let goal = parse_for_path(GOAL, "vendor-invoice-payout.goal").unwrap();
    let (mut goal_engine, mut goal_doc) =
        Engine::init(&goal, None, Default::default(), "run-goal", 0).unwrap();
    match goal_engine.step(&mut goal_doc, 1).unwrap() {
        KernelAction::InvokeStep(invocation) => {
            assert!(invocation.url.ends_with(".wasm"));
        }
        other => panic!("a goal child runs its verify step, got {other:?}"),
    }

    // --- and the depth cap is enforced at the same place for all six ------------------------
    let parent = parse_for_path(&parent_calling("child.proce"), "parent.procedure.md").unwrap();
    let (mut engine, mut doc) =
        Engine::init(&parent, None, Default::default(), "run-deep", 0).unwrap();
    engine.depth = MAX_DEPTH;
    match engine.step(&mut doc, 1) {
        Err(KernelError::RecursionDepth { depth, cap }) => {
            assert_eq!(depth, MAX_DEPTH + 1);
            assert_eq!(cap, MAX_DEPTH);
        }
        other => panic!("expected a recursion refusal, got {other:?}"),
    }
}

fn parent_calling(child_url: &str) -> String {
    format!(
        "---\nhtn_type: procedure\ntrust_ceiling: PINNED_DOMAIN\nmax_cost_inr: 10\n---\n\
         # Parent\n\n## Steps\n\n\
         1. [Run the child]({child_url})\n   - trust: PinnedDomain\n   - max_cost_inr: 1\n   \
         - outputs: {{ child_value: $.child_value }}\n"
    )
}

// ================================================ 3. step classification

#[test]
fn only_hypertext_paths_are_sub_workflows() {
    let step = |url: &str| Step {
        coord: StepCoord::parse("1").unwrap(),
        label: String::new(),
        url: url.to_string(),
        executor: htn_core::Executor::infer(url),
        trust: TrustLevel::SessionSandbox,
        max_cost_inr: 0.0,
        when: None,
        assert: None,
        commit: false,
        on_error: Default::default(),
        fallback: None,
        inputs: Default::default(),
        outputs: Default::default(),
        prompt: None,
        locator: None,
        assignee: None,
        system: None,
        model_name: None,
        context_group: None,
        sweep: None,
        after: Vec::new(),
        depends_on: Vec::new(),
        description: String::new(),
        harness: None,
        context_mode: Default::default(),
        max_input_kb: None,
        origin: String::new(),
        accepts: None,
        fallback_urls: Vec::new(),
        cache_policy: htn_core::CachePolicy::NoStore,
        env: None,
    };

    for path in PROCEDURE_PATHS.iter().chain(GOAL_PATHS.iter()) {
        assert!(step(path).is_sub_workflow(), "{path}");
    }
    assert!(step("db://procedures/abc").is_sub_workflow());
    assert!(step("db://goals/abc").is_sub_workflow());
    for url in [
        "https://example.com/api",
        "https://example.com/x.wasm",
        "mcp+https://example.com/mcp#tool",
        "htn://human/approve",
    ] {
        assert!(!step(url).is_sub_workflow(), "{url}");
    }
    assert_eq!(
        step("a.proce").sub_workflow_kind(),
        Some(HypertextKind::Procedure)
    );
    assert_eq!(step("a.goal").sub_workflow_kind(), Some(HypertextKind::Goal));
}

// ================================= 4. the blackboard is the document

#[test]
fn blackboard_and_workspace_html_are_one_state() {
    use serde_json::json;

    let procedure = parse_for_path(
        r#"---
htn_type: procedure
trust_ceiling: PINNED_DOMAIN
max_cost_inr: 10
---
# Connected

## Inputs

- `vendor_gstin`: string (sensitivity: INTERNAL)

## Steps

1. [Extract](https://example.com/extract)
   - trust: PinnedDomain
   - max_cost_inr: 1
   - outputs: { taxable_inr: $.taxable_inr }

2. [Post](https://example.com/post)
   - trust: PinnedDomain
   - max_cost_inr: 1
   - inputs: { gstin: $.vendor_gstin }
   - outputs: { posted: $.ok }
"#,
        "connected.proce",
    )
    .unwrap();

    let inputs = [("vendor_gstin".to_string(), json!("27AABCS1429B1Z5"))]
        .into_iter()
        .collect();
    let (mut engine, mut doc) = Engine::init(&procedure, None, inputs, "run-connected", 0).unwrap();

    let step_one = StepCoord::parse("1").unwrap();
    let step_two = StepCoord::parse("2").unwrap();
    engine
        .complete_step(&mut doc, &step_one, json!({ "taxable_inr": 1000.0 }), 0.1, 1)
        .unwrap();
    engine
        .complete_step(&mut doc, &step_two, json!({ "ok": true }), 0.1, 2)
        .unwrap();
    assert_eq!(doc.status, "RUNNING");

    // --- the document and the blackboard are the same state, and say so the same way --------
    let html = doc.to_html();
    let view = doc.snapshot_json();
    assert_eq!(view["revision"], json!(doc.revision));
    assert_eq!(view["fields"]["taxable_inr"]["value"], json!(1000.0));
    assert_eq!(view["fields"]["vendor_gstin"]["sensitivity"], json!("INTERNAL"));
    assert_eq!(view["steps"][1]["coord"], json!("2"));
    assert_eq!(view["steps"][1]["status"], json!("DONE"));
    assert!(html.contains(&format!("htn-revision\" content=\"{}\"", doc.revision)));

    // --- a person edits the document, and the edit lands on the blackboard ------------------
    let edited = html.replacen(
        "value=\"27AABCS1429B1Z5\"",
        "value=\"29AABCS1429B1Z9\"",
        1,
    );
    assert_ne!(edited, html, "the test edits a real attribute");
    let changed = doc.sync_from_workspace_html(&edited).unwrap();
    assert_eq!(changed, vec!["vendor_gstin".to_string()]);
    assert_eq!(doc.fields["vendor_gstin"].value, json!("29AABCS1429B1Z9"));
    assert!(doc.fields["vendor_gstin"].pinned);
    assert_eq!(doc.fields["vendor_gstin"].author, "human:html-edit");
    // The step that read it is stale; the step that did not is untouched.
    assert_eq!(doc.steps[&step_two].status.tag(), "STALE");
    assert_eq!(doc.steps[&step_one].status.tag(), "DONE");

    // --- and the document now renders the edit, so the canvas can show it -------------------
    let after = doc.to_html();
    assert!(after.contains("value=\"29AABCS1429B1Z9\""));
    assert!(after.contains("data-pinned=\"true\""));
    assert_eq!(
        doc.snapshot_json()["fields"]["vendor_gstin"]["value"],
        json!("29AABCS1429B1Z9")
    );

    // --- a document from a revision the run has left behind is history, not an edit --------
    match doc.sync_from_workspace_html(&html) {
        Err(KernelError::StaleEdit { expected, actual }) => {
            assert_eq!(actual, doc.revision - 1, "the edit was made one revision back");
            assert_eq!(expected, doc.revision);
        }
        other => panic!("a stale document must be refused, got {other:?}"),
    }

    // --- and a document from another run is not this blackboard at all ---------------------
    let mut other = doc.clone();
    other.run_id = "run-other".to_string();
    match doc.sync_from_workspace_html(&other.to_html()) {
        Err(KernelError::InvalidDocument(message)) => {
            assert!(message.contains("run-other"), "unexpected message: {message}")
        }
        other => panic!("another run's document must be refused, got {other:?}"),
    }
}

// ================================================ 5. repro redaction
#[test]
fn redacted_for_repro_drops_private_values_everywhere_they_are_copied() {
    use serde_json::json;

    let procedure = parse_for_path(
        r#"---
htn_type: procedure
trust_ceiling: SESSION_SANDBOX
max_cost_inr: 10
---
# Repro

## Inputs

- `invoice_text`: string (sensitivity: PRIVATE)
- `vendor_name`: string (sensitivity: PUBLIC)

## Steps

1. [Commit](https://example.com/post)
   - trust: SessionSandbox
   - max_cost_inr: 1
   - commit: true
   - inputs: { text: $.invoice_text }
   - outputs: { posted: $.ok, echoed: $.echo }
"#,
        "repro.proce",
    )
    .unwrap();

    let inputs = [
        ("invoice_text".to_string(), json!("GSTIN 27AABCS1429B1Z5 secret")),
        ("vendor_name".to_string(), json!("Sharma Logistics")),
    ]
    .into_iter()
    .collect();
    let (mut engine, mut doc) = Engine::init(&procedure, None, inputs, "run-repro", 0).unwrap();
    let coord = StepCoord::parse("1").unwrap();
    engine
        .complete_step(
            &mut doc,
            &coord,
            json!({ "ok": true, "echo": "GSTIN 27AABCS1429B1Z5 secret" }),
            0.0,
            1,
        )
        .unwrap();
    assert!(!doc.pending_commits.is_empty(), "there is a commit to redact");
    assert!(
        serde_json::to_string(&doc.pending_commits).unwrap().contains("27AABCS1429B1Z5"),
        "the commit payload is where a private value would otherwise escape"
    );

    let html = doc.to_html();
    assert!(html.contains("27AABCS1429B1Z5"));

    let redacted = doc.redacted_for_repro();
    let clean = redacted.to_html();
    assert!(
        !clean.contains("27AABCS1429B1Z5"),
        "the private value must not survive in the exported document"
    );
    assert!(clean.contains("Sharma Logistics"), "public values are kept");
    assert!(clean.contains("data-sensitivity=\"PRIVATE\""));

    // The export is still a document, not a fragment.
    let reparsed = htn_core::BlackboardDoc::from_html(&clean).unwrap();
    assert_eq!(reparsed.run_id, "run-repro");
    assert!(reparsed.pending_commits.is_empty());
}

// ================================================== 8. the declared executor

/// A procedure with exactly one step header, so a test can assert on that header alone.
fn one_step(header: &str) -> String {
    format!(
        "---\nhtn_type: procedure\ntrust_ceiling: SESSION_SANDBOX\nmax_cost_inr: 1\n---\n\
         # Executor\n\n## Steps\n\n{header}\n   - max_cost_inr: 0\n"
    )
}

#[test]
fn the_declared_executor_decides_what_runs() {
    for (header, want) in [
        ("1. [a][http][https://cdn/x.wasm]", Executor::Http),
        ("1. [a][wasm][https://cdn/x]", Executor::Wasm),
        ("1. [a][model][https://api/v1/chat/completions]", Executor::Model),
        ("1. [a][python][https://cdn/report.py]", Executor::Python),
        ("1. [a][mcp][https://host/mcp#search]", Executor::Mcp),
        ("1. [a][stdio][invoice-db#lookup]", Executor::Stdio),
        ("1. [a][a2a][https://agent.example/.well-known/agent.json]", Executor::A2a),
        ("1. [a][langserve][https://host/invoke]", Executor::Langserve),
        ("1. [a][webmcp][search]", Executor::Webmcp),
        ("1. [a][human][approve]", Executor::Human),
    ] {
        let workflow = parse_procedure(&one_step(header)).unwrap_or_else(|e| panic!("{header}: {e}"));
        assert_eq!(workflow.steps[0].executor, want, "{header}");
    }

    // The executor wins over the URL's shape in both directions: the same address is an HTTP call
    // under one executor and a sandboxed module under another.
    let http = parse_procedure(&one_step("1. [a][http][https://cdn/x.wasm]")).unwrap();
    assert!(!http.steps[0].is_sub_workflow());
    let wasm = parse_procedure(&one_step("1. [a][wasm][https://cdn/x.wasm]")).unwrap();
    assert_eq!(wasm.steps[0].executor, Executor::Wasm);

    // A child run is declared, and the URL still has to be a workflow document.
    let child = parse_procedure(&one_step("1. [a][procedure][https://cdn/x.proce]")).unwrap();
    assert!(child.steps[0].is_sub_workflow());
    assert_eq!(
        child.steps[0].sub_workflow_kind(),
        Some(HypertextKind::Procedure)
    );
    let stored = parse_procedure(&one_step("1. [a][db][db://goals/vendor.goal]")).unwrap();
    assert!(stored.steps[0].is_sub_workflow());
    assert_eq!(stored.steps[0].sub_workflow_kind(), Some(HypertextKind::Goal));
}

#[test]
fn an_executor_that_contradicts_its_url_is_refused() {
    for header in [
        "1. [a][procedure][https://cdn/x.wasm]",
        "1. [a][goal][https://cdn/x.proce]",
        "1. [a][db][https://cdn/x]",
    ] {
        match parse_procedure(&one_step(header)) {
            Err(KernelError::Parse(message)) => {
                assert!(message.contains("executor"), "{header}: {message}")
            }
            Ok(_) => panic!("{header} must not parse"),
            Err(other) => panic!("{header}: expected a parse error, got {other}"),
        }
    }
}

#[test]
fn an_unknown_executor_names_the_valid_ones() {
    match parse_procedure(&one_step("1. [a][bogus][https://cdn/x]")) {
        Err(KernelError::Parse(message)) => {
            assert!(message.contains("bogus"), "{message}");
            assert!(message.contains("wasm"), "the message must list the executors: {message}");
            assert!(message.contains("python"), "{message}");
        }
        Ok(_) => panic!("an unknown executor must not parse"),
        Err(other) => panic!("expected a parse error, got {other}"),
    }
}

#[test]
fn the_old_form_still_parses_by_inference() {
    for (header, want) in [
        ("1. [a](https://cdn/x.wasm)", Executor::Wasm),
        ("1. [a](htn://human/approve)", Executor::Human),
        ("1. [a](https://cdn/x.proce)", Executor::Procedure),
        ("1. [a](https://cdn/x.goal)", Executor::Goal),
        ("1. [a](https://api.example/extract)", Executor::Http),
        // A registered tool (S04 §3.6) is an MCP step: the bridge runs it, and the kernel never dials the host.
        ("1. [a](tool://reg-1/send_email)", Executor::Mcp),
        // The single-colon spellings a published document stores (S05 3.4). Both mean the same step.
        ("1. [a](tool:reg-1/send_email)", Executor::Mcp),
        ("1. [a](human:approve)", Executor::Human),
        ("1. [a](goal:goal-1)", Executor::Goal),
        ("1. [a](db:goals/goal-1)", Executor::Db),
        ("1. [a](webmcp:https://shop.example/cart)", Executor::Webmcp),
    ] {
        let workflow = parse_procedure(&one_step(header)).unwrap_or_else(|e| panic!("{header}: {e}"));
        assert_eq!(workflow.steps[0].executor, want, "{header}");
    }
}
#[test]
fn a_human_step_suspends_rather_than_calling_the_url() {
    let workflow = parse_procedure(&one_step("1. [a](htn://human/approve)")).unwrap();
    let (mut engine, mut doc) =
        Engine::init(&workflow, None, Default::default(), "run-1", 1).unwrap();
    match engine.step(&mut doc, 2).unwrap() {
        KernelAction::SuspendForHuman { coord, .. } => assert_eq!(coord.raw_id, "1"),
        other => panic!("expected a suspend, got {other:?}"),
    }
}