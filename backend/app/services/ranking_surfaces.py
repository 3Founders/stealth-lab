"""Slice 28 — Four interpretable V1 ranking surfaces (zero-GPU, zero-LLM request path).

1. Social Goal Feed (`rank_social_feed`)
2. Goal Directory (`rank_goal_directory`)
3. Procedures for a Goal + Solution Sidebar (`rank_goal_procedures`)
4. Creator Studio Composition (`suggest_studio_children`)
"""
from __future__ import annotations

import math
import time
import uuid
from typing import Any, Literal, Optional

from app.services.discussions import decode_cursor, encode_cursor
from app.services.ranking_index import lexical_bm25_score, parse_child_locator, serialize_child_locator

POLICY_VERSION = "slice28.v1"

# ---------------------------------------------------------------------------
# Exact Beta(a, b) Quantile in Pure Python (Zero SciPy / Zero GPU)
# ---------------------------------------------------------------------------


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for regularized incomplete beta (Lentz's algorithm)."""
    max_iter = 200
    eps = 3.0e-12
    fpmin = 1.0e-30
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def regularized_incomplete_beta(x: float, a: float, b: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def beta_quantile(p: float, alpha: float, beta: float) -> float:
    """Exact quantile of Beta(alpha, beta) via bisection to 1e-7 accuracy (<0.05 ms)."""
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(42):
        mid = 0.5 * (lo + hi)
        if regularized_incomplete_beta(mid, alpha, beta) < p:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def conservative_reliability_beta10(successes: int, failures: int) -> float:
    """Beta(1+s, 1+f) 10th percentile baseline for independent terminal eligible executions."""
    s = max(0, int(successes))
    f = max(0, int(failures))
    return beta_quantile(0.10, 1.0 + s, 1.0 + f)


# ---------------------------------------------------------------------------
# Surface 1: Social Goal Feed
# ---------------------------------------------------------------------------


def rank_social_feed(
    posts: list[dict[str, Any]],
    *,
    viewer_id: Optional[str] = None,
    followed_authors: Optional[set[str]] = None,
    session_query: str = "",
    interest_goals: Optional[set[str]] = None,
    blocked_authors: Optional[set[str]] = None,
    hidden_post_ids: Optional[set[str]] = None,
    limit: int = 20,
    cursor: Optional[str] = None,
    now_ts: Optional[float] = None,
) -> dict[str, Any]:
    """V1 Social Goal Feed: 30% topical, 20% author, 20% engagement, 15% freshness, 15% useful."""
    cur = decode_cursor(cursor)
    snapshot_ts = float(cur["ts"]) if cur else (now_ts if now_ts is not None else time.time())
    blocked = blocked_authors or set()
    hidden = hidden_post_ids or set()
    followed = followed_authors or set()
    interests = interest_goals or set()
    limit = max(1, min(int(limit), 50))

    # 1. Hard filters + collapse repeated ordinary reposts (preserve quote-posts!)
    eligible: list[dict[str, Any]] = []
    repost_groups: dict[str, dict[str, Any]] = {}
    for p in posts:
        if p.get("visibility", "public") != "public":
            continue
        if p.get("moderation_state", "active") != "active":
            continue
        if p.get("status", "active") == "withdrawn":
            continue
        if p.get("author_user_id") in blocked or p.get("id") in hidden:
            continue
        if float(p.get("created_ts") or 0.0) > snapshot_ts:
            continue
        if p.get("post_kind") == "repost" and p.get("repost_of_post_id"):
            orig_id = str(p["repost_of_post_id"])
            if orig_id in repost_groups:
                repost_groups[orig_id]["collapsed_repost_count"] += 1
                continue
            item = dict(p)
            item["collapsed_repost_count"] = 1
            repost_groups[orig_id] = item
            eligible.append(item)
        else:
            item = dict(p)
            item["collapsed_repost_count"] = 0
            eligible.append(item)

    # 2. Score all candidates before pagination
    scored: list[tuple[float, str, dict[str, Any], bool]] = []
    for p in eligible:
        reasons: list[str] = []
        text = f"{p.get('body') or ''} {p.get('goal_name') or ''}"
        has_topical_signal = bool(session_query.strip() or interests)
        topical = 0.0
        if session_query.strip():
            topical = max(topical, lexical_bm25_score(session_query, text))
        if p.get("goal_id") and p["goal_id"] in interests:
            topical = max(topical, 0.85)
        if topical > 0.2:
            reasons.append("topical_fit")

        author_aff = 1.0 if p.get("author_user_id") in followed else 0.0
        if author_aff > 0:
            reasons.append("followed_author")

        # Exposure-adjusted unique engagement (self-boosts excluded, replies distinct from likes)
        impressions = max(1, int(p.get("impressions") or 0))
        unique_likes = int(p.get("unique_likes") or 0)
        unique_saves = int(p.get("unique_saves") or 0)
        solution_opens = int(p.get("unique_solution_opens") or 0)
        engage = min(1.0, (unique_likes + 1.0) / (impressions + 20.0) * 4.0)
        useful = min(1.0, (2.0 * unique_saves + 1.5 * solution_opens + 0.5) / (impressions + 20.0) * 4.0)
        if unique_saves > 0 or solution_opens > 0:
            reasons.append("useful_actions")

        age_h = max(0.0, (snapshot_ts - float(p.get("created_ts") or snapshot_ts)) / 3600.0)
        freshness = 1.0 / (1.0 + age_h / 36.0)
        if age_h <= 24.0:
            reasons.append("fresh")

        # Renormalize missing optional topical/author signals cleanly
        weights = [
            (0.30, topical, has_topical_signal),
            (0.20, author_aff, bool(followed)),
            (0.20, engage, True),
            (0.15, freshness, True),
            (0.15, useful, True),
        ]
        active_w = sum(w for w, _, present in weights if present)
        score = sum(w * v for w, v, present in weights if present) / max(1e-9, active_w)

        is_discovery = (impressions < 100 and age_h <= 72.0 and author_aff == 0.0)
        out = dict(p)
        out["score"] = round(score, 6)
        out["reason_codes"] = reasons or ["recent_diverse"]
        out["eligibility"] = "eligible"
        out["evidence_level"] = "observed" if impressions >= 20 else "cold_start"
        scored.append((score, str(p["id"]), out, is_discovery))

    # 3. Diversify similar authors/goals + reserve up to 2 discovery slots per 20
    scored.sort(key=lambda t: (-t[0], t[1]))
    diversified: list[tuple[float, str, dict[str, Any]]] = []
    author_seen: dict[str, int] = {}
    goal_seen: dict[str, int] = {}
    discovery_pool = [t for t in scored if t[3]]
    used_ids: set[str] = set()

    for sc, pid, item, _ in scored:
        if pid in used_ids:
            continue
        a_cnt = author_seen.get(str(item.get("author_user_id") or ""), 0)
        g_cnt = goal_seen.get(str(item.get("goal_id") or ""), 0)
        adj = sc * (0.85 ** a_cnt) * (0.90 ** g_cnt)
        item["score"] = round(adj, 6)
        diversified.append((adj, pid, item))
        used_ids.add(pid)
        author_seen[str(item.get("author_user_id") or "")] = a_cnt + 1
        if item.get("goal_id"):
            goal_seen[str(item["goal_id"])] = g_cnt + 1

    diversified.sort(key=lambda t: (-t[0], t[1]))

    # Inject up to 2 discovery slots in top 20 when supply allows
    if len(diversified) >= 6 and discovery_pool:
        top_ids = {t[1] for t in diversified[:20]}
        extra_disc = [t for t in discovery_pool if t[1] not in top_ids][:2]
        for idx, (dsc, dpid, ditem, _) in enumerate(extra_disc):
            ditem["reason_codes"] = list(ditem.get("reason_codes") or []) + ["discovery_slot"]
            insert_at = min(len(diversified), 5 + idx * 7)
            diversified.insert(insert_at, (dsc, dpid, ditem))

    if cur:
        last_s, last_id = float(cur["s"]), str(cur["id"])
        diversified = [t for t in diversified if (-t[0], t[1]) > (-last_s, last_id)]

    page = diversified[:limit]
    next_cursor = encode_cursor(page[-1][0], page[-1][1], snapshot_ts) if len(diversified) > limit and page else None
    return {
        "request_id": str(uuid.uuid4()),
        "surface": "feed",
        "policy_version": POLICY_VERSION,
        "items": [t[2] for t in page],
        "next_cursor": next_cursor,
    }


# ---------------------------------------------------------------------------
# Surface 2: Goal Directory
# ---------------------------------------------------------------------------


def rank_goal_directory(
    goals: list[dict[str, Any]],
    *,
    query: str = "",
    builder_filter_unresolved: bool = False,
    viewer_deliverable_keys: Optional[set[str]] = None,
    limit: int = 20,
    cursor: Optional[str] = None,
    now_ts: Optional[float] = None,
) -> dict[str, Any]:
    """Aggregate by canonical goal_id; never inflate demand with procedure or post counts."""
    cur = decode_cursor(cursor)
    snapshot_ts = float(cur["ts"]) if cur else (now_ts if now_ts is not None else time.time())
    deliv_keys = viewer_deliverable_keys or set()
    limit = max(1, min(int(limit), 50))

    scored: list[tuple[float, str, dict[str, Any]]] = []
    for g in goals:
        if g.get("status", "active") == "withdrawn":
            continue
        q_supply = int(g.get("qualified_supply") or 0)
        unresolved = q_supply == 0
        if builder_filter_unresolved and not unresolved:
            continue

        reasons: list[str] = []
        text = f"{g.get('canonical_name') or ''} {g.get('short_description') or ''}"
        sem_rel = lexical_bm25_score(query, text) if query.strip() else 0.0
        if sem_rel > 0.15:
            reasons.append("search_relevance")

        # Independent demand ONLY (unique viewer searches/runs/opens — never procedure/post counts!)
        indep_demand = int(g.get("independent_demand_30d") or 0)
        demand_s = min(1.0, math.log1p(indep_demand) / math.log1p(200.0))
        supply_s = min(1.0, math.log1p(q_supply) / math.log1p(20.0))

        req_inputs = set(g.get("required_inputs") or [])
        compat = len(req_inputs & deliv_keys) / max(1, len(req_inputs)) if (req_inputs and deliv_keys) else 0.0
        if compat > 0:
            reasons.append("compatible_deliverables")
        if unresolved:
            reasons.append("unresolved_goal")

        if query.strip():
            # Preserve explicit search relevance
            score = 0.65 * sem_rel + 0.15 * demand_s + 0.10 * supply_s + 0.10 * compat
        else:
            score = 0.45 * demand_s + 0.30 * supply_s + 0.25 * compat

        item = dict(g)
        item["unresolved"] = unresolved
        item["score"] = round(score, 6)
        item["reason_codes"] = reasons or ["directory_browse"]
        item["eligibility"] = "unresolved" if unresolved else "qualified_supply_available"
        item["evidence_level"] = "observed" if indep_demand > 0 else "metadata_only"
        scored.append((score, str(g["goal_id"]), item))

    scored.sort(key=lambda t: (-t[0], t[1]))
    if cur:
        last_s, last_id = float(cur["s"]), str(cur["id"])
        scored = [t for t in scored if (-t[0], t[1]) > (-last_s, last_id)]

    page = scored[:limit]
    next_cursor = encode_cursor(page[-1][0], page[-1][1], snapshot_ts) if len(scored) > limit and page else None
    return {
        "request_id": str(uuid.uuid4()),
        "surface": "directory",
        "policy_version": POLICY_VERSION,
        "items": [t[2] for t in page],
        "next_cursor": next_cursor,
    }


# ---------------------------------------------------------------------------
# Surface 3: Procedures for a Goal (and Solution Sidebar)
# ---------------------------------------------------------------------------


def rank_goal_procedures(
    goal: dict[str, Any],
    candidates: list[dict[str, Any]],
    *,
    preset: Literal["default", "reliability", "cheapest", "fastest"] = "default",
    supplied_inputs: Optional[set[str]] = None,
    exclude_procedure_id: Optional[str] = None,
    limit: int = 20,
    cursor: Optional[str] = None,
    now_ts: Optional[float] = None,
) -> dict[str, Any]:
    """Complete-coverage qualification gate first; Beta(1+s,1+f) 10th-pct reliability;
    never ranks by step count or broad name fallback."""
    cur = decode_cursor(cursor)
    snapshot_ts = float(cur["ts"]) if cur else (now_ts if now_ts is not None else time.time())
    mandatory_outputs = set(goal.get("mandatory_outputs") or [])
    mandatory_assertions = set(goal.get("mandatory_assertions") or [])
    supplied = supplied_inputs or set()
    limit = max(1, min(int(limit), 50))

    qualified_scored: list[tuple[float, str, dict[str, Any]]] = []
    related_items: list[dict[str, Any]] = []

    # Price normalization ceiling across eligible candidates
    prices = [max(0, int(c.get("buyer_price_paise") or 0)) for c in candidates]
    max_price = max(prices) if prices else 1
    max_price = max(max_price, 1)

    for c in candidates:
        pid = str(c["procedure_id"])
        if exclude_procedure_id and pid == str(exclude_procedure_id):
            continue
        if c.get("status", "active") != "active" or c.get("visibility", "public") != "public":
            continue
        if c.get("completeness_state", "complete") != "complete":
            continue

        # 1. Direct contract coverage check (NOT step count or name similarity!)
        proc_outputs = set(c.get("declared_outputs") or [])
        proc_assertions = set(c.get("verified_assertions") or [])
        missing_out = mandatory_outputs - proc_outputs
        missing_assert = mandatory_assertions - proc_assertions
        is_complete_coverage = (len(missing_out) == 0) and (len(missing_assert) == 0)

        # Unavailability classification (kept distinct)
        req_inputs = set(c.get("declared_inputs") or [])
        missing_normal_inputs = sorted(req_inputs - supplied) if supplied else []
        setup_required = list(c.get("missing_setup_credentials") or [])
        unavailable_reason: Optional[str] = None
        if c.get("temporarily_unavailable"):
            unavailable_reason = "temporary_unavailability"
        elif c.get("incompatible"):
            unavailable_reason = "incompatible"
        elif setup_required:
            unavailable_reason = "required_setup"
        elif missing_normal_inputs:
            unavailable_reason = "missing_normal_inputs"

        if not is_complete_coverage:
            rel = dict(c)
            rel["eligibility"] = "partial_or_related"
            rel["missing_mandatory_outputs"] = sorted(missing_out)
            rel["missing_mandatory_assertions"] = sorted(missing_assert)
            related_items.append(rel)
            continue

        # 2. V1 Qualified Score: 35% reliability, 25% quality, 15% context, 12% price, 8% speed, 5% ease
        prod_s = int(c.get("prod_successes") or 0)
        prod_f = int(c.get("prod_failures") or 0)
        prod_n = prod_s + prod_f
        rel_beta10 = conservative_reliability_beta10(prod_s, prod_f)

        # Conservative prior (0.50) when independent quality is unknown
        quality = float(c["independent_quality"]) if c.get("independent_quality") is not None else 0.50
        quality = min(1.0, max(0.0, quality))

        ctx_fit = 1.0 - (len(missing_normal_inputs) / max(1, len(req_inputs))) if req_inputs else 1.0
        price_paise = max(0, int(c.get("buyer_price_paise") or 0))
        price_util = 1.0 - (math.log1p(price_paise) / math.log1p(max_price))
        p50_ms = int(c.get("p50_duration_ms") or 60_000)
        speed = 1.0 / (1.0 + p50_ms / 60_000.0)
        ease = 1.0 if not setup_required else 0.3

        reasons = ["complete_coverage"]
        if prod_n > 0:
            reasons.append(f"beta10_reliability_n={prod_n}")
        if price_paise == 0:
            reasons.append("free_qualified")

        if preset == "reliability":
            score = rel_beta10
        elif preset == "cheapest":
            score = 1.0 / (1.0 + price_paise)
        elif preset == "fastest":
            score = 1.0 / (1.0 + p50_ms)
        else:
            score = (
                0.35 * rel_beta10
                + 0.25 * quality
                + 0.15 * ctx_fit
                + 0.12 * price_util
                + 0.08 * speed
                + 0.05 * ease
            )

        out = dict(c)
        out["score"] = round(score, 6)
        out["reliability_beta10"] = round(rel_beta10, 6)
        out["prod_sample_size"] = prod_n
        out["bench_sample_size"] = int(c.get("bench_successes") or 0) + int(c.get("bench_failures") or 0)
        out["eligibility"] = "qualified"
        out["availability_status"] = unavailable_reason or "ready"
        out["missing_normal_inputs"] = missing_normal_inputs
        out["setup_required"] = setup_required
        out["reason_codes"] = reasons
        out["evidence_level"] = "production_observed" if prod_n >= 3 else ("benchmark_only" if out["bench_sample_size"] > 0 else "prior_only")
        qualified_scored.append((score, pid, out))

    # Rank ALL qualified candidates BEFORE pagination (so a strong candidate beyond page 1 wins!)
    qualified_scored.sort(key=lambda t: (-t[0], t[1]))
    if cur:
        last_s, last_id = float(cur["s"]), str(cur["id"])
        qualified_scored = [t for t in qualified_scored if (-t[0], t[1]) > (-last_s, last_id)]

    page = qualified_scored[:limit]
    next_cursor = encode_cursor(page[-1][0], page[-1][1], snapshot_ts) if len(qualified_scored) > limit and page else None
    return {
        "request_id": str(uuid.uuid4()),
        "surface": "solution_sidebar" if exclude_procedure_id else "goal_procedures",
        "policy_version": POLICY_VERSION,
        "preset": preset,
        "goal_id": goal.get("goal_id"),
        "qualified": [t[2] for t in page],
        "related": related_items[:10],
        "empty_qualified_state": len(page) == 0,
        "next_cursor": next_cursor,
    }


# ---------------------------------------------------------------------------
# Surface 4: Creator Studio Composition
# ---------------------------------------------------------------------------


def _would_create_cycle(parent_id: str, child_id: str, dep_graph: dict[str, list[str]]) -> bool:
    if parent_id == child_id:
        return True
    visited: set[str] = set()
    stack = [child_id]
    while stack:
        node = stack.pop()
        if node == parent_id:
            return True
        if node in visited:
            continue
        visited.add(node)
        stack.extend(dep_graph.get(node) or [])
    return False


def _max_subtree_depth(node_id: str, dep_graph: dict[str, list[str]], seen: Optional[set[str]] = None) -> int:
    seen = seen or set()
    if node_id in seen:
        return 999
    children = dep_graph.get(node_id) or []
    if not children:
        return 1
    return 1 + max(_max_subtree_depth(ch, dep_graph, seen | {node_id}) for ch in children)


def suggest_studio_children(
    *,
    parent_procedure_id: str,
    draft_revision: int,
    step_intent: str,
    upstream_guaranteed_inputs: dict[str, str],  # key -> type
    upstream_conditional_inputs: Optional[dict[str, str]] = None,
    downstream_needed_outputs: Optional[set[str]] = None,
    parent_price_paise: int = 0,
    parent_depth: int = 1,
    max_kernel_depth: int = 4,
    sweep_fanout: int = 1,
    max_allowed_fanout: int = 20,
    candidates: list[dict[str, Any]],
    dep_graph: Optional[dict[str, list[str]]] = None,
    locator_scheme: Literal["proc", "way"] = "proc",
    limit: int = 10,
) -> dict[str, Any]:
    """Revision-aware child suggestions with bi-directional contract, cycle, depth, sweep,
    expanded quote, and `/proc/` & `/way/` round-trip validation."""
    graph = dep_graph or {}
    cond_inputs = upstream_conditional_inputs or {}
    downstream = downstream_needed_outputs or set()
    results: list[dict[str, Any]] = []

    for c in candidates:
        cid = str(c["procedure_id"])
        if c.get("status", "active") != "active" or c.get("completeness_state", "complete") != "complete":
            continue

        # 1. Cycle & depth & sweep fanout checks
        if _would_create_cycle(parent_procedure_id, cid, graph):
            continue
        child_depth = _max_subtree_depth(cid, graph)
        if parent_depth + child_depth > max_kernel_depth:
            continue
        child_fanout = max(1, int(c.get("max_sweep_bound") or 1))
        expanded_fanout = max(1, int(sweep_fanout)) * child_fanout
        if expanded_fanout > max_allowed_fanout:
            continue

        # 2. Bi-directional contract & type validation
        child_req: dict[str, str] = dict(c.get("required_input_types") or {})
        missing_mappings: list[str] = []
        conditional_warnings: list[str] = []
        type_mismatches: list[str] = []

        for rk, rtype in child_req.items():
            if rk in upstream_guaranteed_inputs:
                utype = upstream_guaranteed_inputs[rk]
                if rtype != "any" and utype != "any" and rtype != utype:
                    type_mismatches.append(f"{rk}: expected {rtype}, got {utype}")
            elif rk in cond_inputs:
                conditional_warnings.append(f"{rk} is only conditionally present on an optional branch")
            else:
                missing_mappings.append(rk)

        if type_mismatches:
            continue

        child_outputs = set(c.get("declared_outputs") or [])
        downstream_hit = len(downstream & child_outputs) / max(1, len(downstream)) if downstream else 0.5
        sem_fit = lexical_bm25_score(step_intent, f"{c.get('title') or ''} {c.get('description') or ''}")
        input_fit = 1.0 - (len(missing_mappings) / max(1, len(child_req))) if child_req else 1.0
        reuse_s = min(1.0, math.log1p(int(c.get("successful_parent_reuses") or 0)) / math.log1p(25.0))
        score = 0.35 * input_fit + 0.30 * downstream_hit + 0.25 * sem_fit + 0.10 * reuse_s

        # 3. Authoritative `/proc/` or `/way/` locator round-trip validation
        locator = serialize_child_locator(cid, scheme=locator_scheme)
        parsed = parse_child_locator(locator)
        assert parsed == (locator_scheme, cid), "locator round-trip invariant failed"

        child_price = max(0, int(c.get("buyer_price_paise") or 0))
        expanded_price_paise = parent_price_paise + child_price * max(1, int(sweep_fanout))
        auto_insert_allowed = (len(missing_mappings) == 0) and (len(conditional_warnings) == 0)

        results.append({
            "procedure_id": cid,
            "version_id": c.get("current_version_id"),
            "title": c.get("title") or "",
            "locator": locator,
            "score": round(score, 6),
            "auto_insert_allowed": auto_insert_allowed,
            "missing_mappings": missing_mappings,
            "conditional_warnings": conditional_warnings,
            "expanded_price_paise": expanded_price_paise,
            "incremental_price_paise": child_price * max(1, int(sweep_fanout)),
            "incremental_latency_ms": int(c.get("p50_duration_ms") or 15_000),
            "has_side_effect_commit": bool(c.get("has_side_effect_commit")),
            "has_human_checkpoint": bool(c.get("has_human_checkpoint")),
            "expanded_fanout": expanded_fanout,
            "preview_markdown_step": f"N. [{c.get('title') or cid}][procedure][{locator}]",
            "reason_codes": [
                r
                for r, ok in (
                    ("exact_input_match", not missing_mappings),
                    ("downstream_output_match", downstream_hit > 0),
                    ("semantic_fit", sem_fit > 0.15),
                    ("proven_reuse", reuse_s > 0.2),
                )
                if ok
            ],
        })

    results.sort(key=lambda x: (-x["score"], x["procedure_id"]))
    return {
        "request_id": str(uuid.uuid4()),
        "surface": "studio_composition",
        "policy_version": POLICY_VERSION,
        "draft_revision": draft_revision,
        "items": results[: max(1, min(limit, 30))],
    }
