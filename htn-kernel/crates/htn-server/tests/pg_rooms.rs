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
            lease_epoch: 0,
            lease_expires_at_ms: None,
            next_wake_at_ms: Some(now),
            attempt_count: 0,
            last_error: None,
            webhook_url: None,
            owner_id: Some(self.owner.clone()),
            tenant_id: Some(self.owner.clone()),
            parent_room_id: None,
            parent_coord: None,
            goal_id: None,
            purchase_id: None,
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
    let lease_a = htn_server::db::Lease::new("worker-a", claimed.lease_epoch);
    assert_eq!(claimed.lease_epoch, 1, "the first claim takes epoch 1");

    // The lease is held, so nobody else may take it.
    assert!(rooms
        .claim_due("worker-b", now_ms(), 30_000)
        .await
        .expect("second claim")
        .is_none());

    rooms
        .renew_lease(&fixture.run_id, &lease_a, now_ms(), 30_000)
        .await
        .expect("renew");
    let stranger = htn_server::db::Lease::new("worker-b", 1);
    assert!(
        rooms
            .renew_lease(&fixture.run_id, &stranger, now_ms(), 30_000)
            .await
            .is_err(),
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
            &lease_a,
        )
        .await
        .expect("save_room_state");
    let saved = rooms
        .load(&fixture.run_id)
        .await
        .expect("load")
        .expect("exists");
    assert_eq!(
        saved.workspace_html,
        "<html><body>after step 1</body></html>"
    );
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
        .park(
            &fixture.run_id,
            htn_server::db::SUSPENDED,
            Some(far),
            now_ms(),
            &lease_a,
        )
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
    // A suspended step writes a token and no payload; the answer fills the payload once; the
    // worker marks it consumed after it applies it. Three states, three assertions.
    rooms
        .open_callback(
            &fixture.run_id,
            "1",
            "tok-1",
            Some(now_ms() + 60_000),
            now_ms(),
        )
        .await
        .expect("open_callback");
    assert!(
        rooms
            .answered_callbacks(&fixture.run_id)
            .await
            .expect("answered")
            .is_empty(),
        "a step nobody has answered is not an answer"
    );
    assert!(
        rooms
            .answer_callback(
                &fixture.run_id,
                "1",
                "tok-1",
                "{\"approved\":true}",
                now_ms()
            )
            .await
            .expect("answer"),
        "the first answer is accepted"
    );
    assert!(
        !rooms
            .answer_callback(
                &fixture.run_id,
                "1",
                "tok-1",
                "{\"approved\":false}",
                now_ms()
            )
            .await
            .expect("second answer"),
        "a second answer for the same step is refused"
    );
    assert_eq!(
        rooms
            .answered_callbacks(&fixture.run_id)
            .await
            .expect("answered"),
        vec![(
            "1".to_string(),
            "tok-1".to_string(),
            "{\"approved\":true}".to_string()
        )]
    );
    rooms
        .consume_callback(&fixture.run_id, "1", now_ms())
        .await
        .expect("consume");
    assert!(rooms
        .answered_callbacks(&fixture.run_id)
        .await
        .expect("answered")
        .is_empty());

    let digest = "d".repeat(64);
    let ciphertext = vec![0u8, 1, 2, 3, 254, 255];
    rooms
        .put_blob(
            &digest,
            &fixture.room_key,
            &ciphertext,
            "text/plain",
            now_ms(),
        )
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
    rooms.wake(&fixture.run_id, now_ms()).await.expect("wake");
    let woken = rooms
        .load(&fixture.run_id)
        .await
        .expect("load")
        .expect("exists");
    assert_eq!(
        woken.status, "QUEUED",
        "a suspended room is requeued by a wake"
    );
    assert!(
        rooms
            .claim_due("worker-b", now_ms(), 30_000)
            .await
            .expect("claim")
            .is_some(),
        "a woken room is due"
    );

    // ---- terminal state, and the queries that read it -------------------
    // The wake made the room due and the claim above took it, which BUMPS the epoch: a lease from
    // before the wake is stale by design, and parking with it must be refused. The termination uses
    // the lease the new claim handed out. (Found 2026-12-09: this test parked with `lease_a` and
    // passed only because nobody had run the `#[ignore]`d set against a database since the epoch
    // landed — the refusal it got was correct, and the test was asserting the old behaviour.)
    assert!(
        rooms
            .park(
                &fixture.run_id,
                htn_server::db::VERIFIED,
                None,
                now_ms(),
                &lease_a,
            )
            .await
            .is_err(),
        "the pre-wake lease is fenced out: its epoch no longer matches the row"
    );
    let reclaimed = rooms
        .load(&fixture.run_id)
        .await
        .expect("load")
        .expect("exists");
    assert_eq!(
        reclaimed.lease_owner.as_deref(),
        Some("worker-b"),
        "the woken room is the claimant's"
    );
    let lease_b = htn_server::db::Lease::new("worker-b", reclaimed.lease_epoch);
    assert!(
        reclaimed.lease_epoch > lease_a.epoch,
        "the second claim carries a higher fencing token"
    );
    rooms
        .park(
            &fixture.run_id,
            htn_server::db::VERIFIED,
            None,
            now_ms(),
            &lease_b,
        )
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
        .filter(|claimed| {
            claimed
                .as_ref()
                .map(|row| row.run_id == fixture.run_id)
                .unwrap_or(false)
        })
        .count();
    assert_eq!(
        winners, 1,
        "`FOR UPDATE SKIP LOCKED` must hand the room to exactly one worker, got {winners}"
    );

    fixture.cleanup(&rooms).await;
}

/// S01, exit test 1 and 2: a worker that lost its lease writes **nothing**.
///
/// A claims at epoch 1. The lease is then expired out from under it (the only way to simulate a
/// GC pause, a hypervisor migration, or a `SIGSTOP` without actually pausing a process) and B
/// claims at epoch 2. Every write A attempts now must modify zero rows and return `LeaseLost` -
/// not a serialisation error, not a silent no-op, and above all not a successful write that would
/// overwrite B's document.
#[tokio::test]
#[ignore = "writes to a real Postgres; run with --ignored and HTN_TEST_DATABASE_URL"]
async fn a_stale_worker_writes_nothing() {
    let rooms = connect().await;
    sweep(&rooms).await;
    if table_is_busy(&rooms).await {
        eprintln!("skipping: another kernel room is queued or running in this database");
        return;
    }

    let fixture = Fixture::new("kernel-fence-test");
    fixture.cleanup(&rooms).await;
    rooms.insert(&fixture.row()).await.expect("insert");

    let first = rooms
        .claim_due("worker-a", now_ms(), 30_000)
        .await
        .expect("claim a")
        .expect("our room is due");
    assert_eq!(first.run_id, fixture.run_id);
    assert_eq!(first.lease_epoch, 1);
    let stale = htn_server::db::Lease::new("worker-a", first.lease_epoch);

    // Expire A's lease the way a crash would: the row says the lease is over.
    sqlx::query("UPDATE way_runs SET lease_expires_at_ms = 1 WHERE id = $1::uuid")
        .bind(fixture.run_id.trim_start_matches("run-"))
        .execute(rooms.pool())
        .await
        .expect("expire the lease");

    let second = rooms
        .claim_due("worker-b", now_ms(), 30_000)
        .await
        .expect("claim b")
        .expect("the room is due again");
    assert_eq!(second.run_id, fixture.run_id);
    assert_eq!(second.lease_epoch, 2, "a takeover takes the next epoch");

    // A wakes up and writes. Every one of these must be refused.
    let save = rooms
        .save_room_state(
            &fixture.run_id,
            "<html><body>stale worker</body></html>",
            htn_server::db::RUNNING,
            99,
            None,
            5.0,
            0.0,
            Some("stale"),
            now_ms(),
            &stale,
        )
        .await;
    assert!(
        matches!(save, Err(ref error) if error.is_lease_lost()),
        "a stale save must be LeaseLost, got {save:?}"
    );

    let park = rooms
        .park(
            &fixture.run_id,
            htn_server::db::SUSPENDED,
            None,
            now_ms(),
            &stale,
        )
        .await;
    assert!(
        matches!(park, Err(ref error) if error.is_lease_lost()),
        "a stale park must be LeaseLost, got {park:?}"
    );

    let renew = rooms
        .renew_lease(&fixture.run_id, &stale, now_ms(), 30_000)
        .await;
    assert!(
        matches!(renew, Err(ref error) if error.is_lease_lost()),
        "a stale renewal must be LeaseLost, got {renew:?}"
    );

    // And nothing A wrote landed: the row still holds B's claim and the original document.
    let after = rooms
        .load(&fixture.run_id)
        .await
        .expect("load")
        .expect("exists");
    assert_eq!(after.lease_owner.as_deref(), Some("worker-b"));
    assert_eq!(after.lease_epoch, 2);
    assert_ne!(
        after.workspace_html, "<html><body>stale worker</body></html>",
        "the stale worker's document must not have landed"
    );

    fixture.cleanup(&rooms).await;
}

/// S01, exit test 4 and 5: an answer survives a restart, and a second answer is refused.
///
/// "Restart" here is a second `PgRooms` over the same database - which is exactly what a restarted
/// kernel is, because the callback lives in a row and the process holds nothing. Before this slice
/// the token lived in `AppState.issued`, so the second instance could not tell a valid answer from
/// a forged one and answered `409` to the person it had just asked.
#[tokio::test]
#[ignore = "writes to a real Postgres; run with --ignored and HTN_TEST_DATABASE_URL"]
async fn an_answer_survives_a_restart() {
    let rooms = connect().await;
    sweep(&rooms).await;
    if table_is_busy(&rooms).await {
        eprintln!("skipping: another kernel room is queued or running in this database");
        return;
    }

    let fixture = Fixture::new("kernel-callback-test");
    fixture.cleanup(&rooms).await;
    rooms.insert(&fixture.row()).await.expect("insert");

    // The first process suspends a step: token, expiry, no payload.
    rooms
        .open_callback(
            &fixture.run_id,
            "2.1",
            "token-from-the-first-process",
            Some(now_ms() + 60_000),
            now_ms(),
        )
        .await
        .expect("open_callback");

    // It dies. A second process opens its own pool and sees only what is in the database.
    let restarted = PgRooms::connect(&std::env::var("HTN_TEST_DATABASE_URL").expect("url"))
        .await
        .expect("reconnect");
    assert!(
        restarted
            .answered_callbacks(&fixture.run_id)
            .await
            .expect("answered")
            .is_empty(),
        "nothing has been answered yet"
    );

    // The person answers against the restarted process, with the token the first one issued.
    assert!(
        restarted
            .answer_callback(
                &fixture.run_id,
                "2.1",
                "token-from-the-first-process",
                "{\"ok\":true}",
                now_ms()
            )
            .await
            .expect("answer"),
        "a token from a previous process is still valid"
    );

    // A replay is refused, whatever token it carries.
    assert!(
        !restarted
            .answer_callback(
                &fixture.run_id,
                "2.1",
                "token-from-the-first-process",
                "{\"ok\":false}",
                now_ms()
            )
            .await
            .expect("replay"),
        "one answer per step, ever"
    );

    // The worker applies it once and marks it consumed.
    let answered = restarted
        .answered_callbacks(&fixture.run_id)
        .await
        .expect("answered");
    assert_eq!(answered.len(), 1);
    assert_eq!(answered[0].0, "2.1");
    assert_eq!(answered[0].1, "token-from-the-first-process");
    restarted
        .consume_callback(&fixture.run_id, "2.1", now_ms())
        .await
        .expect("consume");
    assert!(restarted
        .answered_callbacks(&fixture.run_id)
        .await
        .expect("answered")
        .is_empty());

    fixture.cleanup(&rooms).await;
}

#[tokio::test]
#[ignore = "writes to a real Postgres; run with --ignored and HTN_TEST_DATABASE_URL"]
async fn a_step_suspended_a_second_time_gets_the_new_token_and_can_be_answered_again() {
    // The review's finding (2026-12-09): `open_callback` upserted with `WHERE consumed_at IS NULL`. A step can be
    // suspended more than once in its life — a person pins a field, the step re-runs, and it pauses again — and that
    // guard silently skipped the SECOND suspension, so the row kept the previous token while the person was handed a
    // fresh one. The room then showed "waiting on you" over a token nothing backed, and the answer 409'd forever.
    let rooms = connect().await;
    sweep(&rooms).await;
    if table_is_busy(&rooms).await {
        eprintln!("skipping: another kernel room is queued or running in this database");
        return;
    }
    let fixture = Fixture::new("kernel-resuspend-test");
    fixture.cleanup(&rooms).await;
    rooms.insert(&fixture.row()).await.expect("insert");

    // First suspension, answered and consumed (the step ran).
    rooms
        .open_callback(&fixture.run_id, "3.1", "token-first", Some(now_ms() + 60_000), now_ms())
        .await
        .expect("first open");
    assert!(rooms
        .answer_callback(&fixture.run_id, "3.1", "token-first", "{\"ok\":1}", now_ms())
        .await
        .expect("first answer"));
    rooms
        .consume_callback(&fixture.run_id, "3.1", now_ms())
        .await
        .expect("consume");

    // The step runs again and suspends afresh, with a NEW token.
    rooms
        .open_callback(&fixture.run_id, "3.1", "token-second", Some(now_ms() + 60_000), now_ms())
        .await
        .expect("second open");

    // The row is waiting again (not "answered" from the first time), and it holds the new token.
    assert!(
        rooms
            .answered_callbacks(&fixture.run_id)
            .await
            .expect("answered")
            .is_empty(),
        "a fresh suspension is not an answer"
    );
    assert!(
        rooms
            .answer_callback(&fixture.run_id, "3.1", "token-second", "{\"ok\":2}", now_ms())
            .await
            .expect("second answer"),
        "the new token is the live one"
    );
    // And the first token cannot be replayed now that the row has moved on.
    assert!(
        !rooms
            .answer_callback(&fixture.run_id, "3.1", "token-first", "{\"ok\":3}", now_ms())
            .await
            .expect("stale token"),
        "the token from the earlier suspension no longer answers this step"
    );

    fixture.cleanup(&rooms).await;
}

#[tokio::test]
#[ignore = "writes to a real Postgres; run with --ignored and HTN_TEST_DATABASE_URL"]
async fn one_room_per_purchase_in_postgres() {
    // S05 §3.3 against the real store: the partial unique index in `255` is the arbiter, not the route.
    let rooms = connect().await;
    sweep(&rooms).await;
    let purchase = uuid::Uuid::new_v4().to_string();

    let first = Fixture::new("kernel-purchase-test");
    first.cleanup(&rooms).await;
    let mut row = first.row();
    row.purchase_id = Some(purchase.clone());
    assert!(
        rooms.insert(&row).await.expect("first insert"),
        "the first room for a purchase is written"
    );

    let second = Fixture::new("kernel-purchase-test");
    second.cleanup(&rooms).await;
    let mut duplicate = second.row();
    duplicate.purchase_id = Some(purchase.clone());
    assert!(
        !rooms.insert(&duplicate).await.expect("second insert"),
        "a second room for the same purchase writes nothing"
    );

    let found = rooms
        .load_by_purchase(&purchase)
        .await
        .expect("load by purchase")
        .expect("the purchase has a room");
    assert_eq!(found.run_id, first.run_id, "the purchase keeps the room it opened");

    first.cleanup(&rooms).await;
    second.cleanup(&rooms).await;
}

#[tokio::test]
#[ignore = "writes to a real Postgres; run with --ignored and HTN_TEST_DATABASE_URL"]
async fn a_room_without_a_purchase_is_never_a_conflict() {
    // Two unpurchased rooms are two rooms: `purchase_id` is NULL and NULLs are distinct in the index.
    let rooms = connect().await;
    sweep(&rooms).await;
    for _ in 0..2 {
        let fixture = Fixture::new("kernel-nopurchase-test");
        fixture.cleanup(&rooms).await;
        assert!(rooms.insert(&fixture.row()).await.expect("insert"));
        fixture.cleanup(&rooms).await;
    }
}

#[tokio::test]
#[ignore = "writes to a real Postgres; run with --ignored and HTN_TEST_DATABASE_URL"]
async fn a_human_pause_opens_a_review_job_and_reports_its_claim() {
    // S06 §3.8: the kernel writes the product's queue row when it parks, so `/v1/review/jobs` has the job before
    // anybody opens the canvas. And the claim is what a callback checks, so a re-suspension must not rewrite the
    // token under a reviewer who already claimed it.
    let rooms = connect().await;
    sweep(&rooms).await;
    let fixture = Fixture::new("kernel-human-job-test");
    fixture.cleanup(&rooms).await;
    rooms.insert(&fixture.row()).await.expect("insert");
    let _ = sqlx::query("DELETE FROM human_jobs WHERE run_id = $1::uuid")
        .bind(fixture.run_id.strip_prefix("run-").unwrap_or(&fixture.run_id))
        .execute(rooms.pool())
        .await;

    rooms
        .open_human_job(&fixture.run_id, "2.1", "token-1", "Check the invoice", Some(now_ms() + 60_000))
        .await
        .expect("open the job");
    let (claimed_by, status) = rooms
        .human_job_claim(&fixture.run_id, "2.1")
        .await
        .expect("read the claim")
        .expect("the job exists");
    assert_eq!(status, "open");
    assert_eq!(claimed_by, None);

    // A second suspension of the same step refreshes the token rather than making a second job.
    rooms
        .open_human_job(&fixture.run_id, "2.1", "token-2", "Check the invoice", Some(now_ms() + 60_000))
        .await
        .expect("refresh the job");
    let count: (i64,) = sqlx::query_as("SELECT count(*) FROM human_jobs WHERE run_id = $1::uuid")
        .bind(fixture.run_id.strip_prefix("run-").unwrap_or(&fixture.run_id))
        .fetch_one(rooms.pool())
        .await
        .expect("count");
    assert_eq!(count.0, 1, "one job per (run, coord)");

    // A reviewer claims it.
    sqlx::query(
        "UPDATE human_jobs SET status = 'claimed', claimed_by = 'bob',
                claim_expires_at = now() + interval '20 minutes'
          WHERE run_id = $1::uuid AND coord = '2.1'",
    )
    .bind(fixture.run_id.strip_prefix("run-").unwrap_or(&fixture.run_id))
    .execute(rooms.pool())
    .await
    .expect("claim");
    let (claimed_by, status) = rooms
        .human_job_claim(&fixture.run_id, "2.1")
        .await
        .expect("read the claim")
        .expect("the job exists");
    assert_eq!(claimed_by.as_deref(), Some("bob"));
    assert_eq!(status, "claimed");

    // Re-suspending a claimed step leaves it alone: the token the reviewer was handed stays the live one.
    rooms
        .open_human_job(&fixture.run_id, "2.1", "token-3", "Check the invoice", Some(now_ms() + 60_000))
        .await
        .expect("re-open");
    let stored: (String,) = sqlx::query_as("SELECT callback_id FROM human_jobs WHERE run_id = $1::uuid AND coord = '2.1'")
        .bind(fixture.run_id.strip_prefix("run-").unwrap_or(&fixture.run_id))
        .fetch_one(rooms.pool())
        .await
        .expect("read the token");
    assert_eq!(stored.0, "token-2", "a claimed job keeps its token");

    // A step with no job is not a review step, and the ACL alone decides.
    assert!(rooms
        .human_job_claim(&fixture.run_id, "9.9")
        .await
        .expect("read")
        .is_none());

    let _ = sqlx::query("DELETE FROM human_jobs WHERE run_id = $1::uuid")
        .bind(fixture.run_id.strip_prefix("run-").unwrap_or(&fixture.run_id))
        .execute(rooms.pool())
        .await;
    fixture.cleanup(&rooms).await;
}

#[tokio::test]
#[ignore = "writes to a real Postgres; run with --ignored and HTN_TEST_DATABASE_URL"]
async fn an_expired_pause_is_queued_for_the_worker_rather_than_failed_by_the_row() {
    // A room suspended on a tool credential is parked with a `cred:` callback carrying a TTL. Nothing else moves
    // it: `claim_due` only picks `queued` and `running`, so without the sweep an unanswered pause would sit forever
    // holding no lease and doing nothing while the room still said "waiting on you".
    //
    // The sweep *queues* it. Failing it in the store (what it used to do) left the document suspended with a hold on
    // money and no step failure to explain it; only the engine can release the hold, refund, and honour
    // `on_error`/`fallback`.
    let rooms = connect().await;
    sweep(&rooms).await;
    if table_is_busy(&rooms).await {
        eprintln!("skipping: another kernel room is queued or running in this database");
        return;
    }
    let fixture = Fixture::new("kernel-credential-expiry-test");
    fixture.cleanup(&rooms).await;
    rooms.insert(&fixture.row()).await.expect("insert");

    let claimed = rooms
        .claim_due("worker-a", now_ms(), 30_000)
        .await
        .expect("claim")
        .expect("the fixture room is due");
    let lease = htn_server::db::Lease::new("worker-a", claimed.lease_epoch);
    // The pause the kernel writes for a refused tool call: `cred:<registration>:<tool>`, already past its TTL.
    rooms
        .open_callback(
            &fixture.run_id,
            "2.1",
            "cred:reg-1:send_email",
            Some(now_ms() - 1_000),
            now_ms(),
        )
        .await
        .expect("open credential callback");
    rooms
        .park(&fixture.run_id, htn_server::db::SUSPENDED, Some(now_ms() + 60_000), now_ms(), &lease)
        .await
        .expect("park");

    // The next claim runs the sweep. The room comes back to a worker with the marker, so the worker can fail the
    // step through the engine.
    let resumed = rooms
        .claim_due("worker-b", now_ms(), 30_000)
        .await
        .expect("claim")
        .expect("the expired pause is queued for a worker");
    assert_eq!(resumed.run_id, fixture.run_id);
    assert_eq!(resumed.status, "RUNNING");
    assert_eq!(
        resumed.last_error.as_deref(),
        Some("TTL_EXPIRED"),
        "the worker is told why the room woke"
    );

    let expired = rooms
        .expired_callbacks(&fixture.run_id, now_ms())
        .await
        .expect("list expired callbacks");
    assert_eq!(
        expired,
        vec![("2.1".to_string(), "cred:reg-1:send_email".to_string())],
        "the coord and the callback id are what the worker needs to fail the right step"
    );

    fixture.cleanup(&rooms).await;
}

#[tokio::test]
#[ignore = "writes to a real Postgres; run with --ignored and HTN_TEST_DATABASE_URL"]
async fn a_human_pause_is_swept_only_after_its_own_ttl() {
    // A human pause has its own TTL (`human_ttl_ms`). Inside it, the room stays suspended — a person is allowed to
    // take an hour. Past it, the room is queued like a credential pause, because an unanswered question must not
    // leave a run parked forever.
    let rooms = connect().await;
    sweep(&rooms).await;
    if table_is_busy(&rooms).await {
        eprintln!("skipping: another kernel room is queued or running in this database");
        return;
    }
    let fixture = Fixture::new("kernel-human-pause-test");
    fixture.cleanup(&rooms).await;
    rooms.insert(&fixture.row()).await.expect("insert");

    let claimed = rooms
        .claim_due("worker-a", now_ms(), 30_000)
        .await
        .expect("claim")
        .expect("the fixture room is due");
    let lease = htn_server::db::Lease::new("worker-a", claimed.lease_epoch);
    // Still inside its TTL.
    rooms
        .open_callback(&fixture.run_id, "2.1", "human-token", Some(now_ms() + 60_000), now_ms())
        .await
        .expect("open human callback");
    rooms
        .park(&fixture.run_id, htn_server::db::SUSPENDED, Some(now_ms() + 60_000), now_ms(), &lease)
        .await
        .expect("park");

    assert!(
        rooms
            .claim_due("worker-b", now_ms(), 30_000)
            .await
            .expect("claim")
            .is_none(),
        "a human pause inside its TTL is not claimable"
    );
    assert_eq!(
        rooms
            .load(&fixture.run_id)
            .await
            .expect("load")
            .expect("exists")
            .status,
        "SUSPENDED",
        "a person taking an hour is not a failure"
    );

    // The same pause, past its deadline, is queued for a worker.
    rooms
        .open_callback(&fixture.run_id, "2.1", "human-token", Some(now_ms() - 1_000), now_ms())
        .await
        .expect("re-open with a past TTL");
    let resumed = rooms
        .claim_due("worker-c", now_ms(), 30_000)
        .await
        .expect("claim")
        .expect("the expired human pause is queued");
    assert_eq!(resumed.last_error.as_deref(), Some("TTL_EXPIRED"));
    assert_eq!(
        rooms
            .expired_callbacks(&fixture.run_id, now_ms())
            .await
            .expect("list expired callbacks"),
        vec![("2.1".to_string(), "human-token".to_string())]
    );

    fixture.cleanup(&rooms).await;
}

#[tokio::test]
#[ignore = "writes to a real Postgres; run with --ignored and HTN_TEST_DATABASE_URL"]
async fn a_blob_is_readable_only_inside_its_tenant() {
    // The row is keyed by `(room_key, digest)` (db/264), so two rooms that hold the same file get
    // their own rows: each reads its own bytes and never the other's. A knowledge blob is keyed by
    // `knowledge:<tenant>`, not by a bare `knowledge` every tenant can reach.
    let rooms = connect().await;
    sweep(&rooms).await;
    if table_is_busy(&rooms).await {
        eprintln!("skipping: another kernel room is queued or running in this database");
        return;
    }
    let alice = Fixture::new("kernel-blob-a-test");
    let mallory = Fixture::new("kernel-blob-b-test");
    alice.cleanup(&rooms).await;
    mallory.cleanup(&rooms).await;
    rooms.insert(&alice.row()).await.expect("insert a");
    rooms.insert(&mallory.row()).await.expect("insert b");

    let digest = hex::encode(<sha2::Sha256 as sha2::Digest>::digest(b"the same invoice"));
    let now = now_ms();
    rooms
        .put_blob(&digest, &alice.room_key, b"sealed for a", "application/pdf", now)
        .await
        .expect("put");

    assert!(
        rooms
            .get_blob(&digest, &alice.room_key)
            .await
            .expect("get")
            .is_some(),
        "the room that uploaded it can read it"
    );
    assert!(
        rooms
            .get_blob(&digest, &mallory.room_key)
            .await
            .expect("get")
            .is_none(),
        "a digest alone is not a capability: the other room has no row"
    );
    assert!(
        rooms
            .get_blob_for_tenant(&digest, &alice.owner)
            .await
            .expect("get")
            .is_some()
    );
    assert!(
        rooms
            .get_blob_for_tenant(&digest, &mallory.owner)
            .await
            .expect("get")
            .is_none(),
        "another tenant cannot read these bytes"
    );

    // The same room uploading the same blob twice is idempotent: `ON CONFLICT (room_key, digest)`
    // keeps the first ciphertext, so a retried upload neither fails nor rewrites what the room reads.
    rooms
        .put_blob(&digest, &alice.room_key, b"sealed for a, retried", "application/pdf", now)
        .await
        .expect("a duplicate (room_key, digest) succeeds");
    assert_eq!(
        rooms
            .get_blob(&digest, &alice.room_key)
            .await
            .expect("get")
            .expect("still there")
            .0,
        b"sealed for a",
        "the first upload's ciphertext is kept"
    );

    // A second room uploading the same plaintext gets its own row: the two-column key is what makes
    // that possible, and neither room can read the other's ciphertext.
    rooms
        .put_blob(&digest, &mallory.room_key, b"sealed for b", "application/pdf", now)
        .await
        .expect("put");
    assert_eq!(
        rooms
            .get_blob(&digest, &alice.room_key)
            .await
            .expect("get")
            .expect("still there")
            .0,
        b"sealed for a",
        "the first writer's bytes are untouched"
    );
    assert_eq!(
        rooms
            .get_blob(&digest, &mallory.room_key)
            .await
            .expect("get")
            .expect("its own row")
            .0,
        b"sealed for b",
        "the second room stores the same plaintext under its own key"
    );
    assert_eq!(
        rooms
            .get_blob_for_tenant(&digest, &mallory.owner)
            .await
            .expect("get")
            .expect("its own row")
            .0,
        b"sealed for b",
        "and reads its own bytes, never alice's"
    );

    // A knowledge blob belongs to one tenant.
    let knowledge_key = format!("knowledge:{}", alice.owner);
    let knowledge_digest = hex::encode(<sha2::Sha256 as sha2::Digest>::digest(b"shared rules"));
    rooms
        .put_blob(&knowledge_digest, &knowledge_key, b"sealed rules", "text/markdown", now)
        .await
        .expect("put knowledge");
    assert!(
        rooms
            .get_blob_for_tenant(&knowledge_digest, &alice.owner)
            .await
            .expect("get")
            .is_some()
    );
    assert!(
        rooms
            .get_blob_for_tenant(&knowledge_digest, &mallory.owner)
            .await
            .expect("get")
            .is_none(),
        "a knowledge blob is not readable by every tenant"
    );

    let _ = sqlx::query("DELETE FROM way_run_blobs WHERE room_key = $1")
        .bind(&knowledge_key)
        .execute(rooms.pool())
        .await;
    alice.cleanup(&rooms).await;
    mallory.cleanup(&rooms).await;
}

#[tokio::test]
#[ignore = "writes to a real Postgres; run with --ignored and HTN_TEST_DATABASE_URL"]
async fn a_child_room_is_unique_per_parent_step() {
    // `uq_way_run_child` is what makes a retried spawn find the child instead of minting a second
    // one — and a second slice of the parent's budget.
    let rooms = connect().await;
    sweep(&rooms).await;
    if table_is_busy(&rooms).await {
        eprintln!("skipping: another kernel room is queued or running in this database");
        return;
    }
    let parent = Fixture::new("kernel-child-test");
    parent.cleanup(&rooms).await;
    rooms.insert(&parent.row()).await.expect("insert parent");

    let child_id = uuid::Uuid::new_v4();
    let mut child = parent.row();
    child.run_id = format!("run-{child_id}");
    child.room_id = Some(child_id.to_string());
    child.parent_room_id = Some(parent.room_key.clone());
    child.parent_coord = Some("1".to_string());
    child.status = htn_server::db::QUEUED.to_string();
    child.escrow_locked_inr = Some(2.0);
    child.escrow_spent_inr = Some(0.0);
    child.next_wake_at_ms = Some(now_ms());
    child.owner_id = Some(parent.owner.clone());
    child.tenant_id = Some(parent.owner.clone());

    let created = rooms.create_child(&child).await.expect("create child");
    assert_eq!(created.run_id, child.run_id);
    assert_eq!(created.parent_coord.as_deref(), Some("1"));
    assert_eq!(created.parent_room_id.as_deref(), Some(parent.room_key.as_str()));

    // A retried spawn answers with the row the first attempt created.
    let mut retried = child.clone();
    retried.run_id = format!("run-{}", uuid::Uuid::new_v4());
    retried.room_id = Some(uuid::Uuid::new_v4().to_string());
    let again = rooms.create_child(&retried).await.expect("retry");
    assert_eq!(
        again.run_id, created.run_id,
        "one child per (parent, coord), not one per attempt"
    );

    let children = rooms.children(&parent.room_key).await.expect("children");
    assert_eq!(children.len(), 1);
    assert_eq!(children[0].run_id, created.run_id);

    let _ = sqlx::query("DELETE FROM way_runs WHERE run_id = $1")
        .bind(&created.run_id)
        .execute(rooms.pool())
        .await;
    parent.cleanup(&rooms).await;
}

#[tokio::test]
#[ignore = "writes to a real Postgres; run with --ignored and HTN_TEST_DATABASE_URL"]
async fn a_problem_and_its_attempts_are_persisted_in_postgres() {
    // `db/258`'s `problem_bank`, so a container redeploy does not drop the fixture and the
    // scoreboard beside `procedures`/`goals`.
    let bank = htn_server::pg_bank::PgBank::connect(
        &std::env::var("HTN_TEST_DATABASE_URL").expect("a database url"),
    )
    .await
    .expect("connect");
    let id = format!("kernel-bank-test-{}", uuid::Uuid::new_v4());
    let row = htn_server::db::ProblemRow {
        problem_id: id.clone(),
        tenant_id: "kernel-bank-test".to_string(),
        // Not a uuid: `258`'s `goal_id` is a uuid with a foreign key, so the store writes NULL
        // rather than a guess that would be refused (or, worse, point at another goal).
        goal_id: "goal-not-a-uuid".to_string(),
        title: "A mined regression".to_string(),
        summary: "one field disagreed".to_string(),
        difficulty_tier: "REGRESSION".to_string(),
        source_bb_uri: None,
        fixture_workspace_bb_uri: None,
        created_from_room_id: Some("run-test".to_string()),
        reference_proce_id: None,
        bounty_inr: 0.0,
        attempt_count: 0,
        pass_count: 0,
        pinned_json: Some("{\"total\": 5}".to_string()),
        created_at_ms: now_ms(),
    };
    bank.upsert_problem(&row).await.expect("upsert");
    bank.record_attempt(&id, true).await.expect("pass");
    bank.record_attempt(&id, false).await.expect("fail");

    let stored = bank.problem(&id).await.expect("read").expect("the row");
    assert_eq!(stored.attempt_count, 2);
    assert_eq!(stored.pass_count, 1);
    assert_eq!(stored.pinned_json.as_deref(), Some("{\"total\": 5}"));
    assert_eq!(stored.goal_id, "");

    // A rollout is only written for a procedure whose id is a uuid: the foreign key would refuse
    // anything else, and pinning a rollout to a guess is worse than not pinning it.
    assert!(!bank
        .put_rollout("not-a-uuid", None, "micro_canary", 5, None)
        .await
        .expect("skip"));

    let _ = sqlx::query("DELETE FROM problem_bank WHERE problem_id = $1")
        .bind(&id)
        .execute(bank.pool())
        .await;
}

#[tokio::test]
#[ignore = "connects to a real Postgres; run with --ignored and HTN_TEST_DATABASE_URL"]
async fn the_pool_sets_a_statement_timeout_on_every_connection() {    // Eight connections and no ceiling is how one slow scan starves every room: the query keeps its slot long after
    // the caller has given up. The setting is on the startup packet, so it applies to each pooled connection.
    let rooms = connect().await;
    let (timeout,): (String,) = sqlx::query_as("SHOW statement_timeout")
        .fetch_one(rooms.pool())
        .await
        .expect("SHOW statement_timeout");
    assert_eq!(timeout, "30s");
}