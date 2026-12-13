//! Slice 22 Acceptance Tests (all 7 criteria from docs/blinkit/slice22spec.md):
//! 1. CQRS & schema_version upcasting + out-of-line 25+ revisions + lease_epoch fencing
//! 2. Claim-Check auto-spill (> 16 KiB) + compress-then-encrypt + mark-and-sweep GC
//! 3. Sub-step durable journal (room_step_journal) crash recovery + zombie fencing + idempotency
//! 4. Merkle scoped_tree_hash (domain-separated) + Op::Promote / Op::Discard oplog
//! 5. Progressive Disclosure Level-0 commit log & IFC-scoped workspace files
//! 6. 3-way merge (disjoint paths, identical SHAs, recursive JSON merge, Histogram diff3, conflicts)
//! 7. IFC 2-zone checkout isolation (Private excluded from public_only scoped_tree_hash)

use std::collections::{BTreeMap, HashMap};

use htn_core::blackboard::{
    claim_check_uri, upcast_blackboard, BlackboardDoc, FieldEntry, WorkspaceBlobRef,
    WorkspaceCommitDiff, WorkspaceOp, CURRENT_SCHEMA_VERSION,
};
use htn_core::merge::three_way_merge_trees;
use htn_core::Sensitivity;
use htn_server::blobs;
use htn_server::db::{Db, StepJournalEntry};
use serde_json::json;

#[tokio::test]
async fn acceptance_1_cqrs_upcasting_25_revisions_and_lease_epoch_fencing() {
    let dir = tempfile::tempdir().unwrap();
    let db = Db::open(&dir.path().join("s22_1.sqlite")).await.unwrap();

    // v1 JSON (no schema_version, no workspace_tree, no workspace_oplog) upcasts cleanly to v2.
    let v1_json = json!({
        "run_id": "run-s22-1",
        "title": "Legacy Parked Run",
        "procedure_ref": "proc-1",
        "goal_ref": null,
        "revision": 1,
        "status": "SUSPENDED",
        "steps": {},
        "fields": {
            "topic": {
                "value": "durable execution",
                "label": "Topic",
                "section": "Inputs",
                "sensitivity": "PUBLIC",
                "author": "user",
                "pinned": false
            }
        },
        "notes_html": {},
        "pending_commits": [],
        "escrow_events": [],
        "revisions": []
    });
    let mut doc = upcast_blackboard(v1_json).expect("v1 -> v2 upcast");
    assert_eq!(doc.schema_version, CURRENT_SCHEMA_VERSION);
    assert!(doc.workspace_tree.is_empty());

    // Save 25 out-of-line revisions while keeping room_state compact (< 50 KiB).
    for rev in 1u32..=25 {
        doc.revision = rev;
        doc.fields.insert(
            format!("step_{rev}"),
            FieldEntry {
                value: json!(format!("output-{rev}")),
                label: format!("Step {rev}"),
                section: "Outputs".into(),
                sensitivity: Sensitivity::Public,
                integrity: htn_core::Integrity::Trusted,
                author: format!("step:{rev}"),
                pinned: false,
            },
        );
        doc.push_snapshot(format!("step {rev} done"), rev as u64 * 1000);
        let ok = db
            .save_cqrs_state(&doc, Some(&rev.to_string()), Some(0), "step_completed", rev as i64 * 1000)
            .await
            .unwrap();
        assert!(ok);
    }
    assert_eq!(db.count_revisions("run-s22-1").await.unwrap(), 25);

    // Full rollback to rev 1 works from out-of-line room_revisions even though inline cap is 12!
    let rev1 = db.load_revision("run-s22-1", 1).await.unwrap().expect("rev 1 exists");
    assert_eq!(rev1.revision, 1);
    assert_eq!(rev1.fields.len(), 2); // topic + step_1

    // Bump lease_epoch -> stale zombie worker with epoch=0 is fenced out!
    let new_epoch = db.bump_cqrs_lease_epoch("run-s22-1").await.unwrap();
    assert_eq!(new_epoch, 1);
    doc.revision = 26;
    let zombie_write = db
        .save_cqrs_state(&doc, Some("26"), Some(0), "zombie_write", 26_000)
        .await
        .unwrap();
    assert!(!zombie_write, "zombie worker with stale lease_epoch must be rejected");
    let valid_write = db
        .save_cqrs_state(&doc, Some("26"), Some(new_epoch), "valid_write", 26_000)
        .await
        .unwrap();
    assert!(valid_write);

    let reloaded = db.load_cqrs_state("run-s22-1").await.unwrap().expect("loaded");
    assert_eq!(reloaded.revision, 26);
    assert_eq!(reloaded.schema_version, CURRENT_SCHEMA_VERSION);
}

#[tokio::test]
async fn acceptance_2_claim_check_compress_encrypt_and_gc() {
    let dir = tempfile::tempdir().unwrap();
    let db = Db::open(&dir.path().join("s22_2.sqlite")).await.unwrap();
    let key = blobs::key_from_secret(b"slice22-test-key");

    // 120 KiB LaTeX payload compresses tightly before encryption and round-trips losslessly.
    let big_latex = "\\section{Proof}\n".repeat(8000);
    assert!(big_latex.len() > 100_000);
    let sealed = blobs::encrypt_for_mime(&key, big_latex.as_bytes(), "application/x-tex").unwrap();
    assert!(
        sealed.len() < big_latex.len() / 5,
        "compress-then-encrypt should shrink repetitive LaTeX drastically (got {} vs {})",
        sealed.len(),
        big_latex.len()
    );
    let opened = blobs::decrypt(&key, &sealed).unwrap();
    assert_eq!(opened, big_latex.as_bytes());

    let live_digest = blobs::digest_of(big_latex.as_bytes());
    let live_uri = blobs::uri_for(big_latex.as_bytes());
    let orphan_bytes = b"discarded draft blob";
    let orphan_digest = blobs::digest_of(orphan_bytes);
    let orphan_sealed = blobs::encrypt(&key, orphan_bytes).unwrap();

    db.put_blob(&live_digest, "run-cc", &sealed, "application/x-tex", 100).await.unwrap();
    db.put_blob(&orphan_digest, "run-cc", &orphan_sealed, "text/plain", 100).await.unwrap();

    let mut doc = BlackboardDoc::new("run-cc", "LaTeX Run", "p", None);
    let claim = htn_core::make_claim_check(&live_uri, big_latex.len(), "application/x-tex", &big_latex);
    assert_eq!(claim_check_uri(&claim), Some(live_uri.as_str()));
    doc.fields.insert(
        "exam_guide_tex".into(),
        FieldEntry {
            value: claim,
            label: "Exam Guide".into(),
            section: "Outputs".into(),
            sensitivity: Sensitivity::Public,
            integrity: htn_core::Integrity::Trusted,
            author: "step:2".into(),
            pinned: false,
        },
    );
    db.save_cqrs_state(&doc, Some("2"), Some(0), "step_completed", 200).await.unwrap();

    // Mark-and-sweep GC deletes ONLY the unreferenced orphan blob and keeps the live Claim-Check blob.
    let deleted = db.gc_unreferenced_blobs(500).await.unwrap();
    assert_eq!(deleted, 1);
    assert!(db.get_blob(&live_digest, "run-cc").await.unwrap().is_some());
    assert!(db.get_blob(&orphan_digest, "run-cc").await.unwrap().is_none());
}

#[tokio::test]
async fn acceptance_3_substep_journal_crash_resume_and_zombie_fencing() {
    let dir = tempfile::tempdir().unwrap();
    let db = Db::open(&dir.path().join("s22_3.sqlite")).await.unwrap();
    let doc = BlackboardDoc::new("run-j", "Sweep Run", "p", None);
    db.save_cqrs_state(&doc, None, Some(0), "started", 100).await.unwrap();

    // Commit sweep items 0..18 (19 items) before simulated crash.
    for i in 0u32..19 {
        let ok = db
            .record_step_journal(&StepJournalEntry {
                run_id: "run-j".into(),
                step_coord: "2".into(),
                attempt: 1,
                sub_seq: i,
                lease_epoch: 0,
                kind: "sweep_item".into(),
                idempotency_key: format!("run-j:2:item:{i}"),
                input_digest: "abc".into(),
                tree_hash: "t1".into(),
                payload_uri: format!("bb:sha256/{:064x}", i),
                payload_json: json!({"idx": i, "ok": true}),
                cost_inr: 0.2,
                status: "committed".into(),
                created_at_ms: 1000 + i as i64,
            })
            .await
            .unwrap();
        assert!(ok);
    }

    // Duplicate idempotency_key is ignored cleanly.
    let dup = db
        .record_step_journal(&StepJournalEntry {
            run_id: "run-j".into(),
            step_coord: "2".into(),
            attempt: 1,
            sub_seq: 99,
            lease_epoch: 0,
            kind: "sweep_item".into(),
            idempotency_key: "run-j:2:item:0".into(),
            input_digest: "abc".into(),
            tree_hash: "t1".into(),
            payload_uri: format!("bb:sha256/{:064x}", 0),
            payload_json: json!({"idx": 0}),
            cost_inr: 0.2,
            status: "committed".into(),
            created_at_ms: 2000,
        })
        .await
        .unwrap();
    assert!(!dup);

    // Resumed worker claims new lease_epoch=1 -> loads 19 completed items, skips 0..18, runs only item 19!
    let epoch = db.bump_cqrs_lease_epoch("run-j").await.unwrap();
    assert_eq!(epoch, 1);
    let done = db.load_step_journal("run-j", "2", 1).await.unwrap();
    assert_eq!(done.len(), 19);

    // Zombie worker with lease_epoch=0 is rejected on journal insert!
    let zombie = db
        .record_step_journal(&StepJournalEntry {
            run_id: "run-j".into(),
            step_coord: "2".into(),
            attempt: 1,
            sub_seq: 19,
            lease_epoch: 0,
            kind: "sweep_item".into(),
            idempotency_key: "run-j:2:item:19".into(),
            input_digest: "abc".into(),
            tree_hash: "t1".into(),
            payload_uri: format!("bb:sha256/{:064x}", 19),
            payload_json: json!({"idx": 19}),
            cost_inr: 0.2,
            status: "committed".into(),
            created_at_ms: 3000,
        })
        .await
        .unwrap();
    assert!(!zombie);
}

#[test]
fn acceptance_4_5_6_7_merkle_ifc_isolation_and_3way_merge() {
    fn put(store: &mut HashMap<String, Vec<u8>>, bytes: &[u8]) -> String {
        let uri = blobs::uri_for(bytes);
        store.insert(uri.clone(), bytes.to_vec());
        uri
    }
    let mut store: HashMap<String, Vec<u8>> = HashMap::new();

    // Acceptance 7: IFC 2-zone isolation — Private file excluded from public_only scoped_tree_hash.
    let pub_uri = put(&mut store, b"# Public Brief\n");
    let priv_uri = put(&mut store, b"acct,balance\n123,99999\n");
    let mut doc = BlackboardDoc::new("run-ifc", "IFC Test", "p", None);
    doc.workspace_tree.insert(
        "public/brief.md".into(),
        WorkspaceBlobRef {
            uri: pub_uri.clone(),
            size_bytes: 15,
            mime: "text/markdown".into(),
            sensitivity: Sensitivity::Public,
            author_step: "step:1".into(),
            updated_at_ms: 10,
        },
    );
    let hash_before_priv = doc.scoped_tree_hash(Sensitivity::Internal);
    doc.workspace_tree.insert(
        "private/bank.csv".into(),
        WorkspaceBlobRef {
            uri: priv_uri.clone(),
            size_bytes: 23,
            mime: "text/csv".into(),
            sensitivity: Sensitivity::Private,
            author_step: "step:1".into(),
            updated_at_ms: 10,
        },
    );
    // Adding a Private file MUST NOT change the public_only/Internal scoped_tree_hash!
    assert_eq!(doc.scoped_tree_hash(Sensitivity::Internal), hash_before_priv);
    assert_ne!(doc.scoped_tree_hash(Sensitivity::Private), hash_before_priv);

    // Record oplog & commit diff (Acceptance 4 & 5).
    doc.push_oplog(WorkspaceOp::Promote {
        rev: 2,
        step_coord: "2".into(),
        tree_hash: doc.scoped_tree_hash(Sensitivity::Private),
        at_ms: 20,
    });
    doc.push_snapshot_with_diff(
        "step 2",
        20,
        Some(WorkspaceCommitDiff {
            step_coord: "2".into(),
            base_tree_hash: hash_before_priv.clone(),
            new_tree_hash: doc.scoped_tree_hash(Sensitivity::Private),
            added: vec!["public/brief.md".into()],
            ..Default::default()
        }),
    );
    assert_eq!(doc.recent_commit_log(5).len(), 1);

    // Acceptance 6: 3-way merge of disjoint files + recursive JSON keys + Histogram text hunks + conflict!
    let base_json_uri = put(&mut store, br#"{"config":{"a":1},"scores":[1,2]}"#);
    let base_txt_uri = put(&mut store, b"h1\nbody1\nbody2\nbody3\nh2\n");
    let mut base = BTreeMap::new();
    base.insert(
        "state.json".into(),
        WorkspaceBlobRef {
            uri: base_json_uri,
            size_bytes: 33,
            mime: "application/json".into(),
            sensitivity: Sensitivity::Public,
            author_step: "step:1".into(),
            updated_at_ms: 10,
        },
    );
    base.insert(
        "notes.md".into(),
        WorkspaceBlobRef {
            uri: base_txt_uri,
            size_bytes: 24,
            mime: "text/markdown".into(),
            sensitivity: Sensitivity::Public,
            author_step: "step:1".into(),
            updated_at_ms: 10,
        },
    );

    let mut br_a = base.clone();
    let a_json_uri = put(&mut store, br#"{"config":{"a":1,"b":2},"scores":[1,2]}"#);
    let a_txt_uri = put(&mut store, b"h1-edited\nbody1\nbody2\nbody3\nh2\n");
    br_a.get_mut("state.json").unwrap().uri = a_json_uri;
    br_a.get_mut("notes.md").unwrap().uri = a_txt_uri;

    let mut br_b = base.clone();
    let b_json_uri = put(&mut store, br#"{"config":{"a":1,"c":3},"scores":[1,2]}"#);
    let b_txt_uri = put(&mut store, b"h1\nbody1\nbody2\nbody3\nh2-edited\n");
    br_b.get_mut("state.json").unwrap().uri = b_json_uri;
    br_b.get_mut("notes.md").unwrap().uri = b_txt_uri;

    let store_ro = store.clone();
    let mut new_blobs: HashMap<String, Vec<u8>> = HashMap::new();
    let merged = three_way_merge_trees(
        &base,
        &[("2a".into(), br_a.clone()), ("2b".into(), br_b)],
        |uri| store_ro.get(uri).cloned(),
        |bytes, _mime| {
            let u = blobs::uri_for(bytes);
            new_blobs.insert(u.clone(), bytes.to_vec());
            u
        },
        30,
    )
    .expect("disjoint JSON keys & disjoint text hunks merge cleanly");

    let merged_json: serde_json::Value =
        serde_json::from_slice(&new_blobs[&merged["state.json"].uri]).unwrap();
    assert_eq!(merged_json, json!({"config":{"a":1,"b":2,"c":3},"scores":[1,2]}));
    let merged_txt = String::from_utf8(new_blobs[&merged["notes.md"].uri].clone()).unwrap();
    assert_eq!(merged_txt, "h1-edited\nbody1\nbody2\nbody3\nh2-edited\n");

    // Overlapping JSON key conflict -> deterministic WorkspaceConflict!
    let mut br_conflict = base.clone();
    let c_json_uri = put(&mut store, br#"{"config":{"a":1,"b":999},"scores":[1,2]}"#);
    br_conflict.get_mut("state.json").unwrap().uri = c_json_uri;
    let store_ro2 = store.clone();
    let err = three_way_merge_trees(
        &base,
        &[("2a".into(), br_a), ("2b".into(), br_conflict)],
        |uri| store_ro2.get(uri).cloned(),
        |bytes, _| blobs::uri_for(bytes),
        40,
    )
    .unwrap_err();
    assert_eq!(err.path, "state.json");
}
