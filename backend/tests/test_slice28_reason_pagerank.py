"""Slice 28 Acceptance Test #6 (Optional Reason-Weighted PageRank per docs/pagerank.tex §2.1–2.2)."""
import math

from app.services.reason_pagerank import (
    CallEdge,
    filter_and_cap_edges,
    reason_pagerank_enabled,
    run_five_way_ablation,
    run_reason_weighted_pagerank,
)


def _sample_edges() -> list[CallEdge]:
    return [
        # Parent P1 calls C_eval (evaluation protocol) and C_bg (background summary)
        CallEdge("P1", "C_eval", "confirmed_used", "adopted evaluation protocol and benchmark harness", (0.95, 0.10, 0.05), "fam-1"),
        CallEdge("P1", "C_bg", "confirmed_used", "general background overview citation", (0.10, 0.95, 0.05), "fam-1"),
        # Parent P2 calls C_eval and C_data
        CallEdge("P2", "C_eval", "executed", "reused evaluation scoring rubric before release", (0.92, 0.12, 0.08), "fam-2"),
        CallEdge("P2", "C_data", "confirmed_used", "fetched normalized cohort dataset", (0.10, 0.15, 0.95), "fam-2"),
        # Single-edge parent P3 -> C_eval (dangling child C_eval retains mass via D_0 self-loop)
        CallEdge("P3", "C_eval", "confirmed_used", "verified citations via evaluation checker", (0.90, 0.05, 0.10), "fam-3"),
        # Declared-only / unknown-purpose edges must be filtered out
        CallEdge("P4", "C_bg", "declared", "unused link", (0.10, 0.90, 0.10), "fam-4"),
        CallEdge("P5", "C_bg", "confirmed_used", "   ", (0.10, 0.90, 0.10), "fam-5"),
    ]


def test_reason_pagerank_disabled_by_default(monkeypatch):
    monkeypatch.delenv("FEATURE_REASON_PAGERANK", raising=False)
    assert reason_pagerank_enabled() is False


def test_reason_pagerank_invariants_dangling_single_edge_and_high_temp_limit():
    raw_edges = _sample_edges()
    eligible = filter_and_cap_edges(raw_edges)
    # Declared-only and empty-purpose edges excluded
    assert len(eligible) == 5

    q_eval = (0.96, 0.08, 0.06)
    res = run_reason_weighted_pagerank(eligible, q_eval, tau=0.05, sigma_q=0.15, lam=0.15)
    assert res["fallback"] is False
    diag = res["diagnostics"]

    # Table 1 C1–C3 checks from docs/pagerank.tex
    assert diag["max_row_stochasticity_err"] < 1e-12
    assert abs(diag["mass"] - 1.0) < 1e-10
    assert diag["residual"] < 1e-12
    assert diag["dangling_count"] >= 3  # C_eval, C_bg, C_data have no outgoing edges
    assert diag["single_edge_rows"] == 1  # P3 has 1 outgoing edge
    assert all(v >= 0.0 for v in res["scores"].values())

    # Evaluation-aligned child C_eval must outrank background C_bg on q_eval
    assert res["scores"]["C_eval"] > res["scores"]["C_bg"]

    # High-temperature limit (tau -> inf) with fixed v_q matches explicit uniform_transitions=True
    res_high_tau = run_reason_weighted_pagerank(eligible, q_eval, tau=1e10, sigma_q=0.15, lam=0.15)
    res_uniform = run_reason_weighted_pagerank(eligible, q_eval, uniform_transitions=True, sigma_q=0.15, lam=0.15)
    for node, val in res_uniform["scores"].items():
        assert math.isclose(res_high_tau["scores"][node], val, rel_tol=1e-6, abs_tol=1e-9)


def test_reason_pagerank_safe_fallbacks():
    assert run_reason_weighted_pagerank([], (1.0, 0.0))["fallback"] is True
    assert run_reason_weighted_pagerank(_sample_edges(), (0.0, 0.0, 0.0))["fallback"] is True


def test_five_way_ablation_harness():
    eligible = filter_and_cap_edges(_sample_edges())
    out = run_five_way_ablation(
        train_edges=eligible,
        holdout_parent_targets={"P_holdout": {"C_eval"}},
        query_text="evaluation protocol benchmark verification",
        query_embedding=(0.95, 0.08, 0.06),
        node_descriptions={
            "C_eval": "General research helper utility",
            "C_bg": "Background overview generator",
            "C_data": "Cohort dataset loader",
        },
        k=1,
    )
    assert set(out["methods"].keys()) == {
        "direct_semantic",
        "bm25_reasons",
        "dense_reasons_only",
        "uniform_walk_fixed_vq",
        "reason_weighted_pagerank",
    }
    assert out["methods"]["reason_weighted_pagerank"]["recall_at_k"] == 1.0
