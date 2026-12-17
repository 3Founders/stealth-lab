"""Slice 28 Acceptance Tests #3, #4, #5 + Telemetry (Ranking Surfaces, Sealing, Studio Composition)."""
from app.services.ranking_index import (
    extract_public_contract_features,
    parse_child_locator,
    serialize_child_locator,
)
from app.services.ranking_surfaces import (
    conservative_reliability_beta10,
    rank_goal_directory,
    rank_goal_procedures,
    rank_social_feed,
    suggest_studio_children,
)
from app.services.ranking_telemetry import InMemoryTelemetryStore


def test_acceptance_3_narrow_audit_cannot_outrank_full_dd_and_beyond_page_one_wins():
    """A narrow code audit cannot outrank a full due diligence dossier in the qualified list
    solely through overlap, popularity, or step count. A strong candidate beyond page 1 wins."""
    goal = {
        "goal_id": "goal-series-a-dd",
        "mandatory_outputs": ["ic_memo_pdf", "arr_cohorts_json", "security_audit_md"],
        "mandatory_assertions": ["verified_complete"],
    }
    candidates = [
        # Narrow code audit: 50 steps, 100 successes, cheap — but missing mandatory DD outputs!
        {
            "procedure_id": "proc-narrow-audit",
            "goal_id": "goal-series-a-dd",
            "title": "Series A Due Diligence Narrow Code Audit",
            "step_count": 50,
            "declared_outputs": ["security_audit_md"],
            "verified_assertions": ["verified_complete"],
            "prod_successes": 100,
            "prod_failures": 0,
            "buyer_price_paise": 0,
            "p50_duration_ms": 10_000,
        },
    ]
    # Add 25 mediocre qualified procedures first, then put the true best DD dossier at index 26 (beyond page 1!)
    for i in range(25):
        candidates.append({
            "procedure_id": f"proc-mediocre-{i:02d}",
            "goal_id": "goal-series-a-dd",
            "title": f"Basic DD {i}",
            "declared_outputs": ["ic_memo_pdf", "arr_cohorts_json", "security_audit_md"],
            "verified_assertions": ["verified_complete"],
            "prod_successes": 1,
            "prod_failures": 2,
            "independent_quality": 0.45,
            "buyer_price_paise": 500_00,
            "p50_duration_ms": 180_000,
        })
    candidates.append({
        "procedure_id": "proc-full-dd-winner",
        "goal_id": "goal-series-a-dd",
        "title": "Full Series A Due Diligence Dossier",
        "declared_outputs": ["ic_memo_pdf", "arr_cohorts_json", "security_audit_md"],
        "verified_assertions": ["verified_complete"],
        "prod_successes": 24,
        "prod_failures": 0,
        "independent_quality": 0.94,
        "buyer_price_paise": 150_00,
        "p50_duration_ms": 45_000,
    })

    res = rank_goal_procedures(goal, candidates, limit=10)
    assert res["qualified"][0]["procedure_id"] == "proc-full-dd-winner"
    assert all(p["procedure_id"] != "proc-narrow-audit" for p in res["qualified"])
    assert any(p["procedure_id"] == "proc-narrow-audit" for p in res["related"])

    # Solution sidebar uses identical ordering excluding the current procedure
    sidebar = rank_goal_procedures(goal, candidates, exclude_procedure_id="proc-full-dd-winner", limit=5)
    assert sidebar["surface"] == "solution_sidebar"
    assert all(p["procedure_id"] != "proc-full-dd-winner" for p in sidebar["qualified"])

    # Beta(1+s, 1+f) 10th percentile is strictly monotone and conservative for s=0, f=0
    assert conservative_reliability_beta10(0, 0) < 0.12
    assert conservative_reliability_beta10(20, 0) > 0.85


def test_acceptance_4_cold_start_incomplete_saves_withdrawn_and_empty_states():
    # Empty histories & sparse catalogue degrade safely
    empty_feed = rank_social_feed([])
    assert empty_feed["items"] == [] and empty_feed["next_cursor"] is None

    empty_dir = rank_goal_directory([])
    assert empty_dir["items"] == []

    # Incomplete save and withdrawn procedures never enter qualified list -> honest empty state
    goal = {"goal_id": "g1", "mandatory_outputs": ["out_json"]}
    bad_procs = [
        {
            "procedure_id": "p-incomplete",
            "goal_id": "g1",
            "completeness_state": "incomplete_save",
            "declared_outputs": ["out_json"],
        },
        {
            "procedure_id": "p-withdrawn",
            "goal_id": "g1",
            "status": "withdrawn",
            "declared_outputs": ["out_json"],
        },
    ]
    res = rank_goal_procedures(goal, bad_procs)
    assert res["qualified"] == []
    assert res["empty_qualified_state"] is True

    # Feed collapses ordinary reposts while preserving quote commentary
    posts = [
        {"id": "orig-1", "post_kind": "original", "author_user_id": "a1", "body": "Original post", "created_ts": 1000.0},
        {"id": "rp-1", "post_kind": "repost", "repost_of_post_id": "orig-1", "author_user_id": "a2", "body": None, "created_ts": 1001.0},
        {"id": "rp-2", "post_kind": "repost", "repost_of_post_id": "orig-1", "author_user_id": "a3", "body": None, "created_ts": 1002.0},
        {"id": "qt-1", "post_kind": "quote", "repost_of_post_id": "orig-1", "author_user_id": "a4", "body": "New commentary on orig-1", "created_ts": 1003.0},
    ]
    feed = rank_social_feed(posts, now_ts=2000.0)
    ids = [p["id"] for p in feed["items"]]
    assert "orig-1" in ids and "qt-1" in ids
    # Only one collapsed ordinary repost survives
    assert sum(1 for p in feed["items"] if p["post_kind"] == "repost") == 1


def test_acceptance_5_studio_composition_roundtrip_cycles_fanout_price_and_sealing():
    # 1. `/proc/` and `/way/` locator round-trip
    for scheme in ("proc", "way"):
        loc = serialize_child_locator("proc-1234", scheme=scheme)
        assert parse_child_locator(loc) == (scheme, "proc-1234")

    # 2. Sealed prompt & private draft never enter public index
    md = (
        "# Public Audit\n"
        "Public summary.\n"
        "Inputs: repo_url\n"
        "## Steps\n"
        "1. [Inspect][model][auto][pi]\n"
        "   - prompt: SUPER_SECRET_SEALED_INSTRUCTION_DO_NOT_LEAK\n"
        "   - outputs: audit_md\n"
    )
    pub_feat = extract_public_contract_features(
        procedure_id="p1",
        version_id="v1",
        goal_id="g1",
        markdown=md,
        visibility="public",
        persisted_inputs=[{"name": "repo_url"}],
    )
    assert pub_feat["completeness_state"] == "complete"
    assert "SUPER_SECRET_SEALED_INSTRUCTION" not in str(pub_feat)

    # Failed input persistence detected vs intentionally empty
    failed_save = extract_public_contract_features(
        procedure_id="p2",
        version_id="v1",
        goal_id="g1",
        markdown=md,
        visibility="public",
        persisted_inputs=[],
        inputs_declared_empty=False,
    )
    assert failed_save["completeness_state"] == "incomplete_save"

    priv_feat = extract_public_contract_features(
        procedure_id="p-priv",
        version_id="v1",
        goal_id="g1",
        markdown=md,
        visibility="private",
    )
    assert priv_feat["indexable_public"] is False
    assert priv_feat["lexical_text"] == ""

    # 3. Studio composition: cycle rejection, fanout limit, missing mapping disables auto-insert, expanded price
    candidates = [
        {
            "procedure_id": "child-cycle",
            "title": "Cyclic Child",
            "required_input_types": {"repo_url": "string"},
            "declared_outputs": ["audit_md"],
            "buyer_price_paise": 1000,
        },
        {
            "procedure_id": "child-huge-fanout",
            "title": "Huge Sweep Child",
            "required_input_types": {"repo_url": "string"},
            "declared_outputs": ["audit_md"],
            "max_sweep_bound": 50,
            "buyer_price_paise": 1000,
        },
        {
            "procedure_id": "child-missing-input",
            "title": "Needs Extra Input",
            "required_input_types": {"repo_url": "string", "missing_key": "string"},
            "declared_outputs": ["audit_md"],
            "buyer_price_paise": 2000,
        },
        {
            "procedure_id": "child-clean",
            "title": "Clean Security Sub-Procedure",
            "required_input_types": {"repo_url": "string"},
            "declared_outputs": ["audit_md"],
            "buyer_price_paise": 2500,
            "successful_parent_reuses": 10,
        },
    ]
    res = suggest_studio_children(
        parent_procedure_id="parent-1",
        draft_revision=3,
        step_intent="security audit",
        upstream_guaranteed_inputs={"repo_url": "string"},
        downstream_needed_outputs={"audit_md"},
        parent_price_paise=5000,
        sweep_fanout=3,
        max_allowed_fanout=20,
        candidates=candidates,
        dep_graph={"child-cycle": ["parent-1"]},
        locator_scheme="proc",
    )
    ids = [item["procedure_id"] for item in res["items"]]
    assert "child-cycle" not in ids
    assert "child-huge-fanout" not in ids
    clean = next(x for x in res["items"] if x["procedure_id"] == "child-clean")
    assert clean["auto_insert_allowed"] is True
    assert clean["locator"] == "/proc/child-clean"
    assert clean["expanded_price_paise"] == 5000 + 2500 * 3

    missing = next(x for x in res["items"] if x["procedure_id"] == "child-missing-input")
    assert missing["auto_insert_allowed"] is False
    assert missing["missing_mappings"] == ["missing_key"]


def test_telemetry_idempotency_and_single_outcome_attribution():
    tel = InMemoryTelemetryStore()
    r1 = tel.ingest(
        event_id="ev-1",
        request_id="req-1",
        surface="goal_procedures",
        subject_type="procedure",
        subject_id="proc-1",
        event_kind="impression",
        viewer_pseudo_id="v-hash-1",
        position=0,
        cohort="customer",
    )
    r2 = tel.ingest(
        event_id="ev-1",
        request_id="req-1",
        surface="goal_procedures",
        subject_type="procedure",
        subject_id="proc-1",
        event_kind="impression",
        viewer_pseudo_id="v-hash-1",
    )
    assert r1["duplicate"] is False and r2["duplicate"] is True

    o1 = tel.ingest(
        event_id="ev-out-1",
        request_id="req-1",
        surface="goal_procedures",
        subject_type="procedure",
        subject_id="proc-1",
        event_kind="verified_completion",
        viewer_pseudo_id="v-hash-1",
    )
    o2 = tel.ingest(
        event_id="ev-out-2",
        request_id="req-1",
        surface="goal_procedures",
        subject_type="procedure",
        subject_id="proc-1",
        event_kind="verified_completion",
        viewer_pseudo_id="v-hash-1",
    )
    assert o1["recorded"] is True and o2["duplicate_outcome"] is True
