"""Slice 29 tests: Unified Semantic Composition & Bandit Recommendation Engine."""
from __future__ import annotations

import asyncio
from collections import Counter

from app.services import recommendations as rec
from app.submissions import step_library as sl


def test_bm25_rewards_rare_domain_terms():
    docs = [
        Counter(["security", "audit", "ssrf", "idor", "github"]),
        Counter(["security", "report", "pdf", "summary"]),
        Counter(["competitor", "pricing", "report", "pdf"]),
    ]
    q = Counter(["ssrf", "idor"])
    scores = sl._bm25_scores(q, docs)
    assert scores[0] > 0.5
    assert scores[1] == 0.0
    assert scores[2] == 0.0


def test_dense_score_rescues_paraphrase_and_emits_proc_urls():
    candidates = [
        {
            "procedure_row_id": "11111111-1111-1111-1111-111111111111",
            "submission_id": "sub-sec-1",
            "creator_user_id": "creator-a",
            "title": "Offensive vulnerability scan of repository",
            "normalized_title": "offensive vulnerability scan of repository",
            "approval_status": "approved",
            "input_types": ["github_url"],
            "output_types": ["json", "pdf"],
            "input_keys": ["repo_url"],
            "output_keys": ["findings_json"],
            "tool_handles": [],
            "locator_digests": [],
            "step_count": 3,
            "pass_rate": 0.95,
            "verified_runs": 12,
            "summary_text": "Static and dynamic pentest of code",
            "yanked_at": None,
            "dense_score": 0.89,
        }
    ]
    hits = sl._score_candidate_list(
        query_title="Audit codebase for SSRF and auth bypass",
        query_text="Check web endpoints for header spoofing",
        query_in_types=["github_url"],
        query_out_types=["json"],
        query_tools=[],
        query_locators=[],
        available_inputs=["repo_url"],
        step_outputs=["findings_json"],
        candidates=candidates,
        limit=2,
    )
    assert len(hits) == 1
    assert hits[0]["way_url"] == "https://kell.org.in/proc/sub-sec-1"
    assert hits[0]["pinned_way_url"] == "https://kell.org.in/proc/sub-sec-1@11111111"
    assert hits[0]["score"] >= 0.72


def test_skillops_health_gate_filters_degraded_procedure():
    candidates = [
        {
            "procedure_row_id": "22222222-2222-2222-2222-222222222222",
            "submission_id": "sub-bad",
            "title": "Exact same title",
            "normalized_title": "exact same title",
            "approval_status": "approved",
            "input_types": ["text"],
            "output_types": ["text"],
            "input_keys": [],
            "output_keys": [],
            "tool_handles": [],
            "locator_digests": [],
            "step_count": 1,
            "pass_rate": 0.60,
            "verified_runs": 10,
            "summary_text": "Exact same title",
            "yanked_at": None,
        }
    ]
    hits = sl._score_candidate_list(
        query_title="Exact same title",
        query_text="Exact same title",
        query_in_types=["text"],
        query_out_types=["text"],
        query_tools=[],
        query_locators=[],
        available_inputs=[],
        step_outputs=[],
        candidates=candidates,
    )
    assert hits == []


def test_thompson_sampling_rank_preserves_exploration_and_diversity():
    candidates = [
        {"id": "p1", "creator_user_id": "c1", "verified": True, "shown": 100, "started": 45, "pass_rate": 0.95},
        {"id": "p2", "creator_user_id": "c1", "verified": True, "shown": 100, "started": 40, "pass_rate": 0.90},
        {"id": "p3", "creator_user_id": "c2", "verified": True, "shown": 80, "started": 30, "pass_rate": 0.90},
        {"id": "p_cold", "creator_user_id": "c3", "verified": True, "shown": 0, "started": 0, "pass_rate": 0.0},
    ]
    ranked = rec.rank(candidates, limit=3, exploration=1, use_thompson=True, seed=42)
    ids = [r["id"] for r in ranked]
    assert len(ranked) == 3
    assert "p_cold" in ids
    cold_item = next(r for r in ranked if r["id"] == "p_cold")
    assert cold_item["exploration_slot"] is True
    # Per-creator diversity: c1 appears at most once.
    creators = [r["creator_user_id"] for r in ranked]
    assert creators.count("c1") == 1


def test_skillops_audit_duplicates_clusters_near_clones():
    class _FakePool:
        async def fetch(self, _sql):
            return [
                {
                    "id": "a1",
                    "submission_id": "s1",
                    "title": "Stripe ARR Cohort Verifier",
                    "normalized_title": "stripe arr cohort verifier",
                    "input_types": ["csv"],
                    "output_types": ["json"],
                    "pass_rate": 0.96,
                    "verified_runs": 25,
                    "summary_text": "Computes NRR GRR churn from Stripe CSV",
                },
                {
                    "id": "a2",
                    "submission_id": "s2",
                    "title": "Stripe ARR Cohort Verifier",
                    "normalized_title": "stripe arr cohort verifier",
                    "input_types": ["csv"],
                    "output_types": ["json"],
                    "pass_rate": 0.90,
                    "verified_runs": 2,
                    "summary_text": "Computes NRR GRR churn from Stripe CSV",
                },
            ]

    clusters = asyncio.run(sl.audit_duplicates(_FakePool()))
    assert len(clusters) == 1
    assert clusters[0]["canonical_id"] == "a1"
    assert clusters[0]["duplicate_id"] == "a2"
