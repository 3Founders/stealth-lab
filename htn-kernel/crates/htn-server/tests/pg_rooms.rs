//! `PgRooms` against a real Postgres.
//!
//! Ignored by default: a machine without Postgres must still be able to run the suite, and this
//! test writes rows. Run it deliberately, against a database that has `240_kernel_rooms.sql`:
//!
//! ```text
//! HTN_TEST_DATABASE_URL=postgres://... cargo test -p htn-server --test pg_rooms -- --ignored
//! ```
//!
//! What it proves, in order: a room round-trips through `way_runs` (including the run-id/room-id
//! dual lookup), the lease hands a due room to exactly one worker, a lost lease is detectable, the
//! document and the escrow persist, a parked room is not claimable until it is due, a person's
//! answer and a sealed blob survive while the room is parked, and the ACL and the terminal-state
//! queries read what was written.
//!
//! It refuses to run when the room table is not idle, because a test that races a live worker is
//! not a test.

use std::time::{SystemTime, UNIX_EPOCH};

use htn_server::db::{RoomRole, RoomRow, RoomStore};
use htn_server::pg_rooms::PgRooms;

fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

/// Connect, or explain exactly what is missing.
async fn connect() -> PgRooms {
    let url = match std::env::var("HTN_TEST_DATABASE_URL") {
        Ok(url) if !url.trim().is_empty() => url,
        _ => {
            panic!(
                "HTN_TEST_DATABASE_URL is not set. This test is `#[ignore]`d; running it means you \
                 want it to check a database, and there is none to check."
            );
        }
    };
    match PgRooms::connect(&url).await {
        Ok(rooms) => rooms,
        Err(error) => panic!("could not connect to HTN_TEST_DATABASE_URL: {error}"),
    }
}

/// True when some other kernel room is queued or running. Claiming is global, so a test cannot
/// safely assert "I got my row" while a live worker is also claiming.
async fn table_is_busy(rooms: &PgRooms) -> bool {
    let row: (i64,) = sqlx::query_as(
        "SELECT count(*) FROM way_runs
          WHERE room_key IS NOT NULL AND status IN ('queued', 'running')",
    )
    .fetch_one(rooms.pool())
    .await
    .expect("counting queued rooms");
    row.0 > 0
}

/// Remove everything an interrupted earlier run of this file left behind. Each run generates fresh
/// uuids, so a failed run's rows are not reachable by the next run's fixture — but they are by their
/// owner prefix, and a leftover queued row would make the next run's `claim_due` return the wrong
/// room (and leave it queued).
async fn sweep(rooms: &PgRooms) {
    for sql in [
        "DELETE FROM way_run_callbacks WHERE run_id IN
            (SELECT 'run-' || id::text FROM way_runs WHERE owner_id LIKE 'kernel-%test-%')",
        "DELETE FROM way_run_blobs WHERE room_key IN
            (SELECT room_key FROM way_runs WHERE owner_id LIKE 'kernel-%test-%')",
        "DELETE FROM way_run_acl WHERE room_key IN
            (SELECT room_key FROM way_runs WHERE owner_id LIKE 'kernel-%test-%')",
        "DELETE FROM way_runs WHERE owner_id LIKE 'kernel-%test-%'",
    ] {
        let _ = sqlx::query(sql).execute(rooms.pool()).await;
    }
}

struct Fixture {
    run_id: String,
    room_key: String,
    owner: String,
}

impl Fixture {
    fn new(tag: &str) -> Self {
        let id = uuid::Uuid::new_v4();
        Self {
            run_id: format!("run-{id}"),
            room_key: format!("{tag}-{id}"),
            owner: format!("kernel-room-test-{id}"),
        }
    }

    fn row(&self) -> RoomRow {
        let now = now_ms();
        RoomRow {
            run_id: self.run_id.clone(),
            procedure_text: "---\nhtn_type: procedure\n---\n# Test\n\n## Steps\n\n1. [Say hello][http][https://example.test/hello]\n   - inputs: { who: $.who }\n   - outputs: { said: $.said }\n".to_string(),
            goal_text: Some("# Test goal\n\n## Verification\n\n- said == \"hello\"\n".to_string()),
            workspace_html: "<html><body>initial</body></html>".to_string(),
            status: htn_server::db::QUEUED.to_string(),
            hybrid: false,
            procedure_id: Some("proc-test-1".to_string()),
            goal_uri: Some("goal://test/hello".to_string()),
            created_at_ms: now,
            updated_at_ms: now,
            room_id: Some(self.room_key.clone()),
            current_revision: 0,
            inputs_json: Some("{\"who\":\"nock\"}".to_string()),
            outputs_json: None,
            escrow_locked_inr: Some(5.0),
            escrow_spent_inr: Some(0.0),
            lease_owner: None,
            lease_expires_at_ms: None,
            next_wake_at_ms: Some(now),
            attempt_count: 0,
            last_error: None,
            webhook_url: None,
            owner_id: Some(self.owner.clone()),
            tenant_id: Some(self.owner.clone()),
            parent_room_id: None,
            goal_id: None,
        }
    }

    /// Remove every row this test wrote. Called at the end of the test body and again at the start
    /// of the next run, so an interrupted run does not leave litter behind.
    async fn cleanup(&self, rooms: &PgRooms) {
        let _ = sqlx::query("DELETE FROM way_run_callbacks WHERE run_id = $1")
            .bind(&self.run_id)
            .execute(rooms.pool())
            .await;
        let _ = sqlx::query("DELETE FROM way_run_blobs WHERE room_key = $1")
            .bind(&self.room_key)
            .execute(rooms.pool())
            .await;
        let _ = sqlx::query("DELETE FROM way_run_acl WHERE room_key = $1")
            .bind(&self.room_key)
            .execute(rooms.pool())
            .await;
        let _ = sqlx::query("DELETE FROM way_runs WHERE owner_id = $1")
            .bind(&self.owner)
            .execute(rooms.pool())
            .await;
    }
}

#[tokio::test]
#[ignore = "writes to a real Postgres; run with --ignored and HTN_TEST_DATABASE_URL"]
async fn a_room_lives_in_way_runs() {
    let rooms = connect().await;
    sweep(&rooms).await;
    if table_is_busy(&rooms).await {
        eprintln!("skipping: another kernel room is queued or running in this database");
        return;
    }

    let fixture = Fixture::new("kernel-room-test");
    fixture.cleanup(&rooms).await;
    let row = fixture.row();

    // ---- insert, and the two ways a caller names a room -------------------
    rooms.insert(&row).await.expect("insert");

    let by_run = rooms
        .load(&fixture.run_id)
        .await
        .expect("load by run id")
        .expect("the row exists");
    assert_eq!(by_run.run_id, fixture.run_id);
    assert_eq!(by_run.status, "QUEUED");
    assert_eq!(by_run.procedure_text, row.procedure_text);
    assert_eq!(by_run.goal_text, row.goal_text);
    assert_eq!(by_run.room_id(), fixture.room_key);
    assert_eq!(by_run.procedure_id.as_deref(), Some("proc-test-1"));
    assert_eq!(by_run.goal_uri.as_deref(), Some("goal://test/hello"));
    assert_eq!(by_run.owner_id.as_deref(), Some(fixture.owner.as_str()));
    assert_eq!(by_run.tenant_id.as_deref(), Some(fixture.owner.as_str()));
    assert_eq!(by_run.escrow_locked_inr, Some(5.0));
    assert!(
        (by_run.created_at_ms - row.created_at_ms).abs() < 1000,
        "timestamps survive the timestamptz round trip"
    );

    // A person's URL carries the room id, not the run id.
    let by_room = rooms
        .load(&fixture.room_key)
        .await
        .expect("load by room id")
        .expect("the row exists");
    assert_eq!(by_room.run_id, fixture.run_id);

    assert!(rooms
        .load(&format!("run-{}", uuid::Uuid::new_v4()))
        .await
        .expect("load of a missing room")
        .is_none());

    // ---- the lease -------------------------------------------------------
    let claimed = rooms
        .claim_due("worker-a", now_ms(), 30_000)
        .await
        .expect("claim")
        .expect("our room is due");
    assert_eq!(claimed.run_id, fixture.run_id);
    assert_eq!(claimed.status, "RUNNING");
    assert_eq!(claimed.lease_owner.as_deref(), Some("worker-a"));
    assert_eq!(claimed.attempt_count, 1);

    // The lease is held, so nobody else may take it.
    assert!(rooms
        .claim_due("worker-b", now_ms(), 30_000)
        .await
        .expect("second claim")
        .is_none());

    assert!(rooms
        .renew_lease(&fixture.run_id, "worker-a", now_ms(), 30_000)
        .await
        .expect("renew"));
    assert!(
        !rooms
            .renew_lease(&fixture.run_id, "worker-b", now_ms(), 30_000)
            .await
            .expect("renew by a stranger"),
        "a worker that does not hold the lease cannot extend it"
    );

    // ---- the document, the escrow, the error ----------------------------
    rooms
        .save_room_state(
            &fixture.run_id,
            "<html><body>after step 1</body></html>",
            htn_server::db::RUNNING,
            4,
            Some("{\"said\":\"hello\"}"),
            5.0,
            1.5,
            Some("a note"),
            now_ms(),
        )
        .await
        .expect("save_room_state");
    let saved = rooms
        .load(&fixture.run_id)
        .await
        .expect("load")
        .expect("exists");
    assert_eq!(saved.workspace_html, "<html><body>after step 1</body></html>");
    assert_eq!(saved.current_revision, 4);
    // `jsonb` is not byte-preserving: it normalises whitespace and key order. Compare values.
    let outputs: serde_json::Value =
        serde_json::from_str(saved.outputs_json.as_deref().expect("outputs were written"))
            .expect("outputs are JSON");
    assert_eq!(outputs, serde_json::json!({"said": "hello"}));
    assert_eq!(saved.escrow_spent_inr, Some(1.5));
    assert_eq!(saved.last_error.as_deref(), Some("a note"));

    // ---- a parked room is not claimable until it is due ------------------
    let far = now_ms() + 60_000;
    rooms
        .park(&fixture.run_id, htn_server::db::SUSPENDED, Some(far), now_ms())
        .await
        .expect("park");
    let parked = rooms
        .load(&fixture.run_id)
        .await
        .expect("load")
        .expect("exists");
    assert_eq!(parked.status, "SUSPENDED");
    assert_eq!(parked.lease_owner, None, "parking drops the lease");
    assert_eq!(parked.next_wake_at_ms, Some(far));
    assert!(
        rooms
            .claim_due("worker-b", now_ms(), 30_000)
            .await
            .expect("claim")
            .is_none(),
        "a room parked in the future is not due"
    );

    // ---- an answer and a blob survive while it is parked ----------------
    rooms
        .put_callback(&fixture.run_id, "1", "{\"approved\":true}", now_ms())
        .await
        .expect("put_callback");
    assert_eq!(
        rooms
            .pending_callbacks(&fixture.run_id)
            .await
            .expect("pending"),
        vec![("1".to_string(), "{\"approved\":true}".to_string())]
    );
    rooms
        .clear_callback(&fixture.run_id, "1")
        .await
        .expect("clear");
    assert!(rooms
        .pending_callbacks(&fixture.run_id)
        .await
        .expect("pending")
        .is_empty());

    let digest = "d".repeat(64);
    let ciphertext = vec![0u8, 1, 2, 3, 254, 255];
    rooms
        .put_blob(&digest, &fixture.room_key, &ciphertext, "text/plain", now_ms())
        .await
        .expect("put_blob");
    let (read_back, content_type) = rooms
        .get_blob(&digest, &fixture.room_key)
        .await
        .expect("get_blob")
        .expect("the blob exists");
    assert_eq!(read_back, ciphertext);
    assert_eq!(content_type, "text/plain");
    // Tenant-scoped read: the room's owner is the tenant here.
    assert!(rooms
        .get_blob_for_tenant(&digest, &fixture.owner)
        .await
        .expect("tenant read")
        .is_some());
    assert!(rooms
        .get_blob_for_tenant(&digest, "someone-else")
        .await
        .expect("tenant read")
        .is_none());

    // ---- the ACL ---------------------------------------------------------
    rooms
        .grant(&fixture.room_key, &fixture.owner, RoomRole::Owner)
        .await
        .expect("grant");
    rooms
        .grant(&fixture.room_key, "reviewer-1", RoomRole::Reviewer)
        .await
        .expect("grant");
    assert_eq!(
        rooms
            .role_for(&fixture.room_key, &fixture.owner)
            .await
            .expect("role_for"),
        Some(RoomRole::Owner)
    );
    assert_eq!(
        rooms
            .role_for(&fixture.room_key, "reviewer-1")
            .await
            .expect("role_for"),
        Some(RoomRole::Reviewer)
    );
    assert_eq!(
        rooms
            .role_for(&fixture.room_key, "nobody")
            .await
            .expect("role_for"),
        None
    );

    // ---- wake brings it back --------------------------------------------
    rooms
        .wake(&fixture.run_id, now_ms())
        .await
        .expect("wake");
    let woken = rooms
        .load(&fixture.run_id)
        .await
        .expect("load")
        .expect("exists");
    assert_eq!(woken.status, "QUEUED", "a suspended room is requeued by a wake");
    assert!(
        rooms
            .claim_due("worker-b", now_ms(), 30_000)
            .await
            .expect("claim")
            .is_some(),
        "a woken room is due"
    );

    // ---- terminal state, and the queries that read it -------------------
    rooms
        .park(&fixture.run_id, htn_server::db::VERIFIED, None, now_ms())
        .await
        .expect("park verified");
    let verified = rooms
        .verified_workspaces(50)
        .await
        .expect("verified_workspaces");
    assert!(
        verified.iter().any(|row| row.run_id == fixture.run_id),
        "a verified room is in the shadow-replay snapshot"
    );
    let all = rooms.all().await.expect("all");
    assert!(all.iter().any(|row| row.run_id == fixture.run_id));
    let unfinished = rooms.unfinished().await.expect("unfinished");
    assert!(
        !unfinished.iter().any(|row| row.run_id == fixture.run_id),
        "a verified room is finished"
    );

    fixture.cleanup(&rooms).await;
}

#[tokio::test]
#[ignore = "writes to a real Postgres; run with --ignored and HTN_TEST_DATABASE_URL"]
async fn two_workers_never_claim_the_same_room() {
    let rooms = connect().await;
    sweep(&rooms).await;
    if table_is_busy(&rooms).await {
        eprintln!("skipping: another kernel room is queued or running in this database");
        return;
    }

    let fixture = Fixture::new("kernel-race-test");
    fixture.cleanup(&rooms).await;
    rooms.insert(&fixture.row()).await.expect("insert");

    let (a, b) = tokio::join!(
        rooms.claim_due("worker-a", now_ms(), 30_000),
        rooms.claim_due("worker-b", now_ms(), 30_000),
    );
    let a = a.expect("claim a");
    let b = b.expect("claim b");
    let winners = [a.as_ref(), b.as_ref()]
        .iter()
        .filter(|claimed| claimed.as_ref().map(|row| row.run_id == fixture.run_id).unwrap_or(false))
        .count();
    assert_eq!(
        winners, 1,
        "`FOR UPDATE SKIP LOCKED` must hand the room to exactly one worker, got {winners}"
    );

    fixture.cleanup(&rooms).await;
}
