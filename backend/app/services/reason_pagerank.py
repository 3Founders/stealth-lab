"""Slice 28 Optional Experiment — Reason-Weighted PageRank (docs/pagerank.tex, §2.1–2.2).

Gated behind `FEATURE_REASON_PAGERANK=0` (disabled by default). Never applied to reply trees.

Implements the exact mass-conserving operator from `docs/pagerank.tex`:
- Spherical centring with frozen corpus mean `mu`: Pi(x) = (x - mu) / ||x - mu||_2.
- Transition kernel A^(q)(u, v) = softmax(<q_hat, e_hat_{uv}> / tau) over eligible out-edges,
  with a priori normalized-entropy temperature calibration and A^(q)(u, .) = 0 for dangling nodes.
- Query-conditioned restart v_q(i) proportional to exp(max_{u:(u,i) in E} <e_{ui}, q> / sigma_q)
  with sigma_q = 0.15 over raw incoming cosine similarity.
- Self-loop dangling handling D_0: pi = lambda * v_q + (1 - lambda) * (A^(q)^T pi + D_0 pi),
  iterated to L1 residual < 1e-12 with nonnegativity and unit-mass verification.
- Pure Python / standard-library math (zero GPU, <15 ms on CPU for typical procedure graphs).
"""
from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass
from typing import Any, Literal, Optional

from app.services.ranking_index import lexical_bm25_score

CallState = Literal["declared", "executed", "confirmed_used"]


def reason_pagerank_enabled() -> bool:
    """Disabled by default until offline 5-way ablation justifies enabling."""
    return os.environ.get("FEATURE_REASON_PAGERANK", "0").strip().lower() in ("1", "true", "yes")


@dataclass(frozen=True)
class CallEdge:
    parent_id: str
    child_id: str
    call_state: CallState
    purpose_text: str
    embedding: tuple[float, ...]
    creator_family_id: str = ""
    run_count: int = 1


def _dot(a: tuple[float, ...] | list[float], b: tuple[float, ...] | list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _norm(v: tuple[float, ...] | list[float]) -> float:
    return math.sqrt(sum(x * x for x in v))


def _cosine(a: tuple[float, ...] | list[float], b: tuple[float, ...] | list[float]) -> float:
    na, nb = _norm(a), _norm(b)
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return _dot(a, b) / (na * nb)


def compute_corpus_mean(edges: list[CallEdge]) -> list[float]:
    if not edges:
        return []
    dim = len(edges[0].embedding)
    acc = [0.0] * dim
    for e in edges:
        for i, val in enumerate(e.embedding):
            acc[i] += val
    n = float(len(edges))
    return [v / n for v in acc]


def spherical_center(vec: tuple[float, ...] | list[float], mu: list[float]) -> Optional[list[float]]:
    """Pi(x) = (x - mu) / ||x - mu||_2. Returns None on zero norm so caller falls back safely."""
    if len(vec) != len(mu) or not mu:
        return None
    diff = [v - m for v, m in zip(vec, mu)]
    n = _norm(diff)
    if n <= 1e-12:
        return None
    return [d / n for d in diff]


def _stable_softmax(logits: list[float]) -> list[float]:
    if not logits:
        return []
    m = max(logits)
    exps = [math.exp(max(-700.0, min(700.0, x - m))) for x in logits]
    s = sum(exps)
    if s <= 0.0:
        return [1.0 / len(logits)] * len(logits)
    return [e / s for e in exps]


def calibrate_tau_for_normalized_entropy(
    scores: list[float],
    target_norm_entropy: float = 0.5,
) -> float:
    """A priori calibration of softmax temperature tau to target H / log(|E|) = 0.5 (pagerank.tex §2.2)."""
    n = len(scores)
    if n <= 1:
        return 0.05
    log_n = math.log(n)
    lo, hi = 1e-4, 50.0
    for _ in range(40):
        mid = 0.5 * (lo + hi)
        probs = _stable_softmax([s / mid for s in scores])
        h = -sum(p * math.log(p) for p in probs if p > 1e-15)
        norm_h = h / log_n
        if norm_h < target_norm_entropy:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def filter_and_cap_edges(
    edges: list[CallEdge],
    *,
    allowed_states: tuple[CallState, ...] = ("executed", "confirmed_used"),
    max_per_creator_child: int = 3,
) -> list[CallEdge]:
    """Filter eligible edges, abstain when purpose is unknown, and cap correlated creator/fork edges."""
    out: list[CallEdge] = []
    creator_child_counts: dict[tuple[str, str], int] = {}
    seen_pairs: set[tuple[str, str]] = set()
    for e in edges:
        if e.call_state not in allowed_states:
            continue
        if not (e.purpose_text or "").strip() or not e.embedding or _norm(e.embedding) <= 1e-12:
            continue
        if (e.parent_id, e.child_id) in seen_pairs:
            continue
        if e.creator_family_id:
            ck = (e.creator_family_id, e.child_id)
            if creator_child_counts.get(ck, 0) >= max_per_creator_child:
                continue
            creator_child_counts[ck] = creator_child_counts.get(ck, 0) + 1
        seen_pairs.add((e.parent_id, e.child_id))
        out.append(e)
    return out


def run_reason_weighted_pagerank(
    edges: list[CallEdge],
    query_embedding: tuple[float, ...] | list[float],
    *,
    corpus_mean: Optional[list[float]] = None,
    tau: Optional[float] = None,
    sigma_q: float = 0.15,
    lam: float = 0.15,
    tol: float = 1e-12,
    max_iter: int = 200,
    timeout_ms: float = 250.0,
    uniform_transitions: bool = False,
) -> dict[str, Any]:
    """Compute stationary paper/procedure scores pi^(q) on the call graph.

    Falls back cleanly (`fallback=True`) on empty graphs, zero norms, or timeout.
    When `uniform_transitions=True` (or tau -> inf), A^(q) is uniform 1/d^+(u) while v_q stays fixed.
    """
    t0 = time.perf_counter()
    if not edges or not query_embedding or _norm(query_embedding) <= 1e-12:
        return {"fallback": True, "reason": "empty_graph_or_zero_query", "scores": {}, "diagnostics": {}}

    mu = corpus_mean if corpus_mean is not None else compute_corpus_mean(edges)
    q_hat = spherical_center(query_embedding, mu)
    if q_hat is None:
        return {"fallback": True, "reason": "zero_centered_query_norm", "scores": {}, "diagnostics": {}}

    # Collect nodes and outgoing adjacency lists
    nodes_set: set[str] = set()
    out_edges: dict[str, list[tuple[str, float, float]]] = {}  # parent -> [(child, centered_dot, raw_cos)]
    in_max_raw: dict[str, float] = {}
    pooled_centered: list[float] = []

    for e in edges:
        e_hat = spherical_center(e.embedding, mu)
        if e_hat is None:
            continue
        c_dot = _dot(q_hat, e_hat)
        r_cos = _cosine(e.embedding, query_embedding)
        nodes_set.add(e.parent_id)
        nodes_set.add(e.child_id)
        out_edges.setdefault(e.parent_id, []).append((e.child_id, c_dot, r_cos))
        pooled_centered.append(c_dot)
        if e.child_id not in in_max_raw or r_cos > in_max_raw[e.child_id]:
            in_max_raw[e.child_id] = r_cos

    nodes = sorted(nodes_set)
    n = len(nodes)
    if n == 0 or not in_max_raw:
        return {"fallback": True, "reason": "no_valid_reasoned_edges", "scores": {}, "diagnostics": {}}

    idx = {u: i for i, u in enumerate(nodes)}
    eff_tau = tau if (tau is not None and tau > 0.0) else calibrate_tau_for_normalized_entropy(pooled_centered, 0.5)

    # 1. Build row-stochastic A^(q) on non-dangling rows + identify dangling nodes D_0
    adj: list[list[tuple[int, float]]] = [[] for _ in range(n)]
    dangling: list[bool] = [False] * n
    max_row_err = 0.0
    single_edge_rows = 0

    for u_i, u in enumerate(nodes):
        outs = out_edges.get(u)
        if not outs:
            dangling[u_i] = True
            continue
        if len(outs) == 1:
            single_edge_rows += 1
        if uniform_transitions or eff_tau >= 1e9:
            weights = [1.0 / len(outs)] * len(outs)
        else:
            weights = _stable_softmax([c_dot / eff_tau for _, c_dot, _ in outs])
        row_sum = sum(weights)
        max_row_err = max(max_row_err, abs(row_sum - 1.0))
        adj[u_i] = [(idx[v], w) for (v, _, _), w in zip(outs, weights)]

    # 2. Query-conditioned restart v_q over nodes with incoming reasoned edges (Eq. 2)
    inc_nodes = sorted(in_max_raw.keys())
    inc_probs = _stable_softmax([in_max_raw[v] / sigma_q for v in inc_nodes])
    vq = [0.0] * n
    for v, p in zip(inc_nodes, inc_probs):
        vq[idx[v]] = p

    # 3. Power iteration: pi^(t+1) = lam * v_q + (1 - lam) * (A^(q)^T pi^(t) + D_0 pi^(t)) (Eq. 3)
    pi = list(vq)
    residual = 1.0
    iters = 0
    timed_out = False
    for it in range(1, max_iter + 1):
        iters = it
        nxt = [lam * vq[i] for i in range(n)]
        one_minus_lam = 1.0 - lam
        for u_i in range(n):
            pu = pi[u_i]
            if pu == 0.0:
                continue
            if dangling[u_i]:
                nxt[u_i] += one_minus_lam * pu
            else:
                for v_i, w in adj[u_i]:
                    nxt[v_i] += one_minus_lam * pu * w
        residual = sum(abs(nxt[i] - pi[i]) for i in range(n))
        pi = nxt
        if residual < tol:
            break
        if (time.perf_counter() - t0) * 1000.0 > timeout_ms:
            timed_out = True
            break

    if timed_out:
        return {"fallback": True, "reason": "timeout", "scores": {}, "diagnostics": {"iters": iters}}

    mass = sum(pi)
    min_val = min(pi)
    assert min_val >= -1e-15, f"negative stationary probability: {min_val}"
    assert abs(mass - 1.0) < 1e-9, f"mass conservation violated: {mass}"

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return {
        "fallback": False,
        "scores": {nodes[i]: pi[i] for i in range(n)},
        "diagnostics": {
            "node_count": n,
            "edge_count": len(pooled_centered),
            "dangling_count": sum(1 for d in dangling if d),
            "single_edge_rows": single_edge_rows,
            "tau": eff_tau,
            "max_row_stochasticity_err": max_row_err,
            "mass": mass,
            "residual": residual,
            "iters": iters,
            "elapsed_ms": round(elapsed_ms, 3),
        },
    }


def run_five_way_ablation(
    *,
    train_edges: list[CallEdge],
    holdout_parent_targets: dict[str, set[str]],
    query_text: str,
    query_embedding: tuple[float, ...] | list[float],
    node_descriptions: dict[str, str],
    k: int = 5,
) -> dict[str, Any]:
    """Offline 5-way ablation harness comparing:
    1. direct_semantic (lexical/description match on child nodes)
    2. bm25_reasons (BM25 over incoming call purpose_text)
    3. dense_reasons_only (max incoming raw cosine, no walk)
    4. uniform_walk_fixed_vq (uniform transitions with identical v_q)
    5. reason_weighted_pagerank (full walk)
    """
    candidates = sorted(node_descriptions.keys())

    # 1. Direct semantic/lexical on node description
    s_direct = {c: lexical_bm25_score(query_text, node_descriptions.get(c, "")) for c in candidates}

    # 2. BM25 over incoming reason texts
    reasons_by_child: dict[str, list[str]] = {}
    for e in train_edges:
        reasons_by_child.setdefault(e.child_id, []).append(e.purpose_text)
    s_bm25 = {
        c: lexical_bm25_score(query_text, " ".join(reasons_by_child.get(c, [])))
        for c in candidates
    }

    # 3. Dense reasons only (max incoming raw cosine)
    s_dense: dict[str, float] = {c: 0.0 for c in candidates}
    for e in train_edges:
        rc = _cosine(e.embedding, query_embedding)
        if rc > s_dense.get(e.child_id, -1.0):
            s_dense[e.child_id] = rc

    # 4. Uniform transitions with fixed v_q
    res_unif = run_reason_weighted_pagerank(train_edges, query_embedding, uniform_transitions=True)
    s_unif = {c: res_unif["scores"].get(c, 0.0) for c in candidates}

    # 5. Full Reason-Weighted PageRank
    res_rwpr = run_reason_weighted_pagerank(train_edges, query_embedding, uniform_transitions=False)
    s_rwpr = {c: res_rwpr["scores"].get(c, 0.0) for c in candidates}

    def _recall_at_k(score_map: dict[str, float]) -> float:
        ranked = sorted(candidates, key=lambda c: (-score_map.get(c, 0.0), c))[:k]
        top_set = set(ranked)
        if not holdout_parent_targets:
            return 0.0
        recalls = []
        for _parent, targets in holdout_parent_targets.items():
            if targets:
                recalls.append(len(top_set & targets) / len(targets))
        return sum(recalls) / max(1, len(recalls))

    return {
        "k": k,
        "methods": {
            "direct_semantic": {"recall_at_k": round(_recall_at_k(s_direct), 4)},
            "bm25_reasons": {"recall_at_k": round(_recall_at_k(s_bm25), 4)},
            "dense_reasons_only": {"recall_at_k": round(_recall_at_k(s_dense), 4)},
            "uniform_walk_fixed_vq": {
                "recall_at_k": round(_recall_at_k(s_unif), 4),
                "elapsed_ms": res_unif["diagnostics"].get("elapsed_ms"),
            },
            "reason_weighted_pagerank": {
                "recall_at_k": round(_recall_at_k(s_rwpr), 4),
                "elapsed_ms": res_rwpr["diagnostics"].get("elapsed_ms"),
            },
        },
        "should_enable_graph_flag": (
            _recall_at_k(s_rwpr) > max(_recall_at_k(s_bm25), _recall_at_k(s_dense))
        ),
    }
