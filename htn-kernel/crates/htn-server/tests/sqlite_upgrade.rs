//! An existing kernel volume must open after an upgrade (production incident, 2026-12-10).
//!
//! `SCHEMA` is one script run against whatever tables the volume already holds: `CREATE TABLE IF NOT EXISTS` is a
//! no-op there, so any `CREATE INDEX` in that script over a column a newer version added fails with
//! `no such column` — and `Db::open` returns the error, `Server::start` panics, and the volume can never be
//! upgraded. That is exactly what happened when `registry_settlements.room_id` arrived: the deployed kernel
//! crash-looped on its own data directory. The rule is therefore: alter first, index after.

use sqlx::sqlite::{SqliteConnectOptions, SqlitePoolOptions};

/// The `runs` table as it shipped before the room columns.
const OLD_RUNS: &str = "CREATE TABLE runs (
    run_id          TEXT PRIMARY KEY,
    procedure_text  TEXT NOT NULL,
    goal_text       TEXT,
    workspace_html  TEXT NOT NULL,
    status          TEXT NOT NULL,
    hybrid          INTEGER NOT NULL DEFAULT 0,
    procedure_id    TEXT,
    goal_uri        TEXT,
    created_at_ms   INTEGER NOT NULL,
    updated_at_ms   INTEGER NOT NULL
)";

/// `registry_settlements` before S05 tied a settlement to the room it was derived from.
const OLD_SETTLEMENTS: &str = "CREATE TABLE registry_settlements (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    procedure_id    TEXT NOT NULL,
    buyer_id        TEXT NOT NULL,
    amount_inr      REAL NOT NULL,
    settled_at_ms   INTEGER NOT NULL
)";

#[tokio::test]
async fn an_old_volume_opens_and_gains_the_columns_its_indexes_need() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("old.sqlite");
    {
        let pool = SqlitePoolOptions::new()
            .max_connections(1)
            .connect_with(
                SqliteConnectOptions::new()
                    .filename(&path)
                    .create_if_missing(true),
            )
            .await
            .unwrap();
        sqlx::query(OLD_RUNS).execute(&pool).await.unwrap();
        sqlx::query(OLD_SETTLEMENTS).execute(&pool).await.unwrap();
        pool.close().await;
    }

    let db = htn_server::db::Db::open(&path)
        .await
        .expect("an old volume opens instead of panicking");

    for (table, column) in [
        ("runs", "room_id"),
        ("runs", "lease_epoch"),
        ("runs", "next_wake_at_ms"),
        ("registry_settlements", "room_id"),
    ] {
        let found: Vec<(String,)> = sqlx::query_as(&format!(
            "SELECT name FROM pragma_table_info('{table}') WHERE name = ?1"
        ))
        .bind(column)
        .fetch_all(db.pool())
        .await
        .unwrap();
        assert_eq!(found.len(), 1, "{table}.{column} was not added");
    }

    // The index the failure was about exists now, and it does what it is for: one settlement per room.
    sqlx::query(
        "INSERT INTO registry_settlements (procedure_id, buyer_id, amount_inr, settled_at_ms, room_id)
         VALUES ('p', 'b', 1.0, 1, 'room-1')",
    )
    .execute(db.pool())
    .await
    .expect("the first settlement is written");
    let duplicate = sqlx::query(
        "INSERT INTO registry_settlements (procedure_id, buyer_id, amount_inr, settled_at_ms, room_id)
         VALUES ('p', 'b', 1.0, 2, 'room-1')",
    )
    .execute(db.pool())
    .await;
    assert!(duplicate.is_err(), "a retried settlement is a no-op, not a second row");
}
