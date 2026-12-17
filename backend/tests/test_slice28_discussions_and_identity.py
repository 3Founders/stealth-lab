"""Slice 28 Acceptance Tests #1, #2, and #6 (Identity, Discriminated Discussions, Backfill/Rollback)."""
import pytest

from app.services.discussions import DiscussionError, InMemoryDiscussionStore


def _build_fixture() -> InMemoryDiscussionStore:
    store = InMemoryDiscussionStore()
    store.register_subject("post", "post-1", owner_id="alice")
    store.register_subject("post", "post-2", owner_id="bob")
    store.register_subject("procedure", "proc-A", owner_id="creator-a", current_version_id="ver-A2")
    store.register_subject("procedure", "proc-B", owner_id="creator-b", current_version_id="ver-B1")
    store.register_subject("goal", "goal-1", owner_id="admin")
    store.register_subject("procedure", "proc-private", visibility="private", owner_id="creator-a")
    return store


def test_acceptance_1_strict_thread_isolation_across_posts_procedures_and_goal():
    """Two posts link to proc A; proc B solves the same goal. All 5 threads stay independent;
    a comment on proc A from its Goal row appears identically on Solution A; counts/notifications/ratings never cross."""
    store = _build_fixture()

    store.create_comment(subject_type="post", subject_id="post-1", author_user_id="u1", body="Post 1 commentary")
    store.create_comment(subject_type="post", subject_id="post-2", author_user_id="u2", body="Post 2 commentary")
    # Comment opened from Goal row for proc-A uses subject_type='procedure', subject_id='proc-A'
    c_proc_a = store.create_comment(
        subject_type="procedure",
        subject_id="proc-A",
        author_user_id="u3",
        body="Repro error on step 3 traceback attached",
    )
    store.create_comment(subject_type="procedure", subject_id="proc-B", author_user_id="u4", body="Proc B note")
    store.create_comment(
        subject_type="goal",
        subject_id="goal-1",
        author_user_id="u5",
        body="Benchmark comparison requirement across procedures",
    )

    # Identical view on Solution A for procedure A
    sol_a = store.list_roots(subject_type="procedure", subject_id="proc-A")
    assert sol_a["visible_count"] == 1
    assert [c["id"] for c in sol_a["items"]] == [c_proc_a["id"]]

    # None of the other 4 threads contain proc-A's comment
    for st, sid in [("post", "post-1"), ("post", "post-2"), ("procedure", "proc-B"), ("goal", "goal-1")]:
        res = store.list_roots(subject_type=st, subject_id=sid)
        assert res["visible_count"] == 1
        assert all(c["id"] != c_proc_a["id"] for c in res["items"])

    # Star ratings stay strictly separate from comment helpfulness; edits replace existing rating
    store.upsert_procedure_rating(procedure_id="proc-A", version_id="ver-A2", reviewer_user_id="u3", rating=4)
    store.upsert_procedure_rating(procedure_id="proc-A", version_id="ver-A2", reviewer_user_id="u3", rating=2)
    assert len(store.ratings) == 1
    assert store.ratings[("proc-A", "ver-A2", "u3")]["rating"] == 2
    assert store.list_roots(subject_type="procedure", subject_id="proc-A")["items"][0]["helpful_votes"] == 0

    # Notifications stay strictly scoped to their subject
    proc_a_notifs = [n for n in store.notifications if n["subject_type"] == "procedure" and n["subject_id"] == "proc-A"]
    assert len(proc_a_notifs) == 1
    assert proc_a_notifs[0]["recipient_user_id"] == "creator-a"


def test_acceptance_2_cross_thread_auth_tombstones_blocks_idempotency_and_concurrent_pagination():
    store = _build_fixture()

    # Cross-thread reply rejected
    c_post1 = store.create_comment(subject_type="post", subject_id="post-1", author_user_id="u1", body="Root on post 1")
    with pytest.raises(DiscussionError) as exc:
        store.create_comment(
            subject_type="post",
            subject_id="post-2",
            author_user_id="u2",
            body="Cross-thread hijack attempt",
            parent_id=c_post1["id"],
        )
    assert exc.value.code == "CROSS_THREAD_PARENT"

    # Unauthorized private access rejected
    with pytest.raises(DiscussionError) as exc_auth:
        store.list_roots(subject_type="procedure", subject_id="proc-private", viewer_id="stranger")
    assert exc_auth.value.status == 403

    # Idempotent comment creation
    c_idem_1 = store.create_comment(
        subject_type="goal",
        subject_id="goal-1",
        author_user_id="u1",
        body="First write",
        idempotency_key="idem-1",
    )
    c_idem_2 = store.create_comment(
        subject_type="goal",
        subject_id="goal-1",
        author_user_id="u1",
        body="Duplicate delivery",
        idempotency_key="idem-1",
    )
    assert c_idem_1["id"] == c_idem_2["id"]

    # Self-vote rejected; report never demotes or hides
    with pytest.raises(DiscussionError) as exc_sv:
        store.toggle_helpful_vote(c_post1["id"], "u1")
    assert exc_sv.value.code == "SELF_VOTE_FORBIDDEN"

    store.report_comment(c_post1["id"], "u2", "disagree")
    assert store.comments[c_post1["id"]]["moderation_state"] == "active"

    # Deleted parent with accessible descendant becomes tombstone; child stays accessible
    child = store.create_comment(
        subject_type="post",
        subject_id="post-1",
        author_user_id="u2",
        body="Helpful child reply",
        parent_id=c_post1["id"],
    )
    deleted = store.delete_comment(c_post1["id"], actor_user_id="u1")
    assert deleted["moderation_state"] == "tombstoned"
    assert deleted["body"] is None
    replies = store.list_children(subject_type="post", subject_id="post-1", root_id=c_post1["id"])
    assert [r["id"] for r in replies["items"]] == [child["id"]]

    # Blocked author never leaks through counts or roots
    store.block_user("viewer-1", "u2")
    assert store.visible_count("post", "post-1", viewer_id="viewer-1") == 0
    assert store.visible_count("post", "post-1", viewer_id="viewer-2") == 1

    # Snapshot pagination stability under concurrent writes
    base_ts = 1_700_000_000.0
    for i in range(5):
        store.create_comment(
            subject_type="procedure",
            subject_id="proc-B",
            author_user_id=f"user-{i}",
            body=f"Comment {i}",
            created_ts=base_ts + i,
        )
    p1 = store.list_roots(subject_type="procedure", subject_id="proc-B", sort="newest", limit=2)
    # Concurrent new write arrives after p1 snapshot
    store.create_comment(
        subject_type="procedure",
        subject_id="proc-B",
        author_user_id="late-user",
        body="Concurrent new comment",
        created_ts=base_ts + 99999.0,
    )
    p2 = store.list_roots(
        subject_type="procedure",
        subject_id="proc-B",
        sort="newest",
        limit=2,
        cursor=p1["next_cursor"],
    )
    ids_p1 = {c["id"] for c in p1["items"]}
    ids_p2 = {c["id"] for c in p2["items"]}
    assert ids_p1.isdisjoint(ids_p2)
    assert len(ids_p1) == 2 and len(ids_p2) == 2


def test_acceptance_6_legacy_migration_replay_and_rollback():
    store = _build_fixture()
    store.legacy_way_comments["lc-rated"] = {
        "id": "lc-rated",
        "submission_id": "sub-A",
        "author_user_id": "u1",
        "author_name": "Alice",
        "body": "Great procedure, 5 stars",
        "rating": 5,
        "created_ts": 1_700_000_000.0,
    }
    store.legacy_way_comments["lc-ambiguous"] = {
        "id": "lc-ambiguous",
        "submission_id": "sub-A",
        "author_user_id": "u2",
        "author_name": "Bob",
        "body": "Nice post or solution?",
        "rating": None,
        "created_ts": 1_700_000_010.0,
    }

    r1 = store.migrate_legacy_way_comments({"sub-A": "proc-A"})
    assert r1 == {"migrated": 1, "quarantined": 1, "already_migrated": 0}
    # Replay is idempotent (zero duplicates)
    r2 = store.migrate_legacy_way_comments({"sub-A": "proc-A"})
    assert r2 == {"migrated": 0, "quarantined": 1, "already_migrated": 1}
    assert store.visible_count("procedure", "proc-A", viewer_id="u1") == 1
    # Ambiguous comment stays in read-only legacy quarantine view
    quarantined = store.list_quarantined_legacy("sub-A")
    assert len(quarantined) == 1 and quarantined[0]["id"] == "lc-ambiguous"

    # Rollback cleanly removes migrated rows
    rolled = store.rollback_legacy_migration()
    assert rolled == 1
    assert store.visible_count("procedure", "proc-A", viewer_id="u1") == 0
