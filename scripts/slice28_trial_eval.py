"""Slice 28 One-Command Trial Dataset, CLI Scorecard & Interactive Local Playground.

Usage:
  1. One-command CLI trial benchmark (runs all 4 ranking surfaces, 3 discussion policies,
     and the 5-way Reason-Weighted PageRank ablation in <1s, zero prod writes):
       python scripts/slice28_trial_eval.py

  2. Interactive local trial webpage (spins up an isolated in-memory server at
     http://127.0.0.1:8728 with the full trial dataset so you can click through every surface):
       python scripts/slice28_trial_eval.py --serve
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.discussions import InMemoryDiscussionStore
from app.services.ranking_index import extract_public_contract_features
from app.services.ranking_surfaces import (
    rank_goal_directory,
    rank_goal_procedures,
    rank_social_feed,
    suggest_studio_children,
)
from app.services.reason_pagerank import (
    CallEdge,
    filter_and_cap_edges,
    run_five_way_ablation,
    run_reason_weighted_pagerank,
)


BENCHMARK_FIXTURE = ROOT / "backend" / "tests" / "fixtures" / "slice28_benchmark_dataset.json"


def build_trial_dataset(dataset_path: Path | None = None) -> dict:
    """Load the multi-vertical Slice 28 benchmark dataset from JSON (8 domains, 19 procedures,
    multi-hop call graph, posts, and discriminated discussion threads)."""
    now = time.time()
    src = dataset_path or BENCHMARK_FIXTURE
    raw = json.loads(src.read_text(encoding="utf-8"))
    goals = raw["goals"]
    procedures = raw["procedures"]
    dep_graph = raw["dep_graph"]
    call_edges = [
        CallEdge(
            e["parent_id"],
            e["child_id"],
            e["call_state"],
            e["purpose_text"],
            tuple(e["embedding"]),
            e.get("creator_family_id", ""),
        )
        for e in raw["call_edges"]
    ]

    posts = [
        {
            "id": "post-1",
            "post_kind": "original",
            "author_user_id": "author-ananya",
            "author_name": "Ananya (IITB)",
            "goal_id": "goal-sec-audit",
            "goal_name": "Directory-Sweep Static Security Audit",
            "linked_procedure_id": "proc-dir-sweep",
            "body": "Ran the 4-directory sweep on our backend + Rust kernel — caught 3 cross-directory chains in 6 min.",
            "impressions": 420,
            "unique_likes": 48,
            "unique_saves": 19,
            "unique_solution_opens": 31,
            "created_ts": now - 3600 * 4,
        },
        {
            "id": "post-rp-1",
            "post_kind": "repost",
            "repost_of_post_id": "post-1",
            "author_user_id": "author-rohan",
            "author_name": "Rohan",
            "body": None,
            "impressions": 60,
            "unique_likes": 3,
            "created_ts": now - 3600 * 3,
        },
        {
            "id": "post-rp-2",
            "post_kind": "repost",
            "repost_of_post_id": "post-1",
            "author_user_id": "author-meera",
            "author_name": "Meera",
            "body": None,
            "impressions": 50,
            "unique_likes": 2,
            "created_ts": now - 3600 * 2,
        },
        {
            "id": "post-quote-1",
            "post_kind": "quote",
            "repost_of_post_id": "post-1",
            "author_user_id": "author-vikram",
            "author_name": "Vikram (Series A CTO)",
            "goal_id": "goal-series-a-dd",
            "goal_name": "Series A Technical & Financial Due Diligence",
            "body": "We plugged this directly into our pre-Series-A DD room — disproval-first verifier cut false positives to zero.",
            "impressions": 180,
            "unique_likes": 29,
            "unique_saves": 14,
            "unique_solution_opens": 22,
            "created_ts": now - 3600 * 1.5,
        },
        {
            "id": "post-discovery-1",
            "post_kind": "original",
            "author_user_id": "author-new-creator",
            "author_name": "Karthik (IISc)",
            "goal_id": "goal-soc2-siglite",
            "goal_name": "Code-Grounded SIG-Lite Security Questionnaire",
            "body": "Looking for design partners to benchmark automated SIG-Lite answers against live Terraform + GitHub repos.",
            "impressions": 18,
            "unique_likes": 4,
            "unique_saves": 3,
            "unique_solution_opens": 5,
            "created_ts": now - 3600 * 5,
        },
    ]

    # Discriminated discussions fixture
    disc = InMemoryDiscussionStore()
    disc.register_subject("post", "post-1", owner_id="author-ananya")
    disc.register_subject("post", "post-quote-1", owner_id="author-vikram")
    disc.register_subject("procedure", "proc-dd-gold", owner_id="author-ananya", current_version_id="ver-dd-gold-3")
    disc.register_subject("procedure", "proc-dd-fast-cheap", owner_id="author-rohan", current_version_id="ver-dd-fc-1")
    disc.register_subject("goal", "goal-series-a-dd", owner_id="admin")
    disc.verified_runs[("u-buyer-1", "proc-dd-gold", "ver-dd-gold-3")] = "run-verified-1"

    disc.create_comment(subject_type="post", subject_id="post-1", author_user_id="u-1", author_name="Dev A", body="Great writeup on cross-directory chains!")
    disc.create_comment(
        subject_type="procedure",
        subject_id="proc-dd-gold",
        author_user_id="u-buyer-1",
        author_name="Verified Buyer",
        body="Repro note on step 7: handled 50k-row ARR CSV cleanly; verified LaTeX PDF output.",
    )
    disc.create_comment(
        subject_type="goal",
        subject_id="goal-series-a-dd",
        author_user_id="u-vc-1",
        author_name="Seed Partner",
        body="Benchmark requirement: every qualified procedure must separate NRR cohort expansion from logo churn.",
    )

    return {
        "goals": goals,
        "goals_by_id": {g["goal_id"]: g for g in goals},
        "procedures": procedures,
        "posts": posts,
        "dep_graph": dep_graph,
        "discussions": disc,
        "call_edges": call_edges,
    }


def run_cli_report() -> None:
    ds = build_trial_dataset()
    t0 = time.perf_counter()

    print("=" * 76)
    print("SLICE 28 ONE-COMMAND TRIAL SCORECARD (100% LOCAL, ZERO PROD WRITES)")
    print("=" * 76)

    # 1. Social Goal Feed
    feed = rank_social_feed(ds["posts"], session_query="security audit")
    print(f"\n[1] SOCIAL GOAL FEED ({len(feed['items'])} shown from {len(ds['posts'])} raw — ordinary reposts collapsed):")
    for idx, p in enumerate(feed["items"], 1):
        print(f"    #{idx} [{p['post_kind']:8s}] score={p['score']:.4f} | {p['id']} | reasons={p['reason_codes']}")

    # 2. Goal Directory
    gdir = rank_goal_directory(ds["goals"])
    unres = rank_goal_directory(ds["goals"], builder_filter_unresolved=True)
    print(f"\n[2] GOAL DIRECTORY ({len(gdir['items'])} total, {len(unres['items'])} unresolved for builders):")
    for idx, g in enumerate(gdir["items"], 1):
        tag = "UNRESOLVED" if g["unresolved"] else f"supply={g['qualified_supply']}"
        print(f"    #{idx} score={g['score']:.4f} | demand={g['independent_demand_30d']:3d} | {tag:10s} | {g['canonical_name']}")

    # 3. Procedures for a Goal
    gp = rank_goal_procedures(ds["goals_by_id"]["goal-series-a-dd"], ds["procedures"])
    print(f"\n[3] PROCEDURES FOR GOAL (Series A DD): {len(gp['qualified'])} qualified, {len(gp['related'])} partial/related:")
    for idx, p in enumerate(gp["qualified"], 1):
        print(
            f"    #{idx} score={p['score']:.4f} | beta10={p['reliability_beta10']:.3f} (n={p['prod_sample_size']}) "
            f"| Rs.{p['buyer_price_paise']/100:.0f} | {p['title']}"
        )
    for rel in gp["related"]:
        print(f"    [RELATED/EXCLUDED] {rel['title']} (missing: {rel['missing_mandatory_outputs']})")

    # 4. Creator Studio Composition
    st = suggest_studio_children(
        parent_procedure_id="parent-dd-draft",
        draft_revision=4,
        step_intent="static security audit",
        upstream_guaranteed_inputs={"github_repo_url": "string"},
        downstream_needed_outputs={"security_audit_md"},
        parent_price_paise=10000,
        sweep_fanout=2,
        candidates=ds["procedures"],
        dep_graph=ds["dep_graph"],
    )
    print(f"\n[4] CREATOR STUDIO CHILD SUGGESTIONS ({len(st['items'])} safe candidates; cycle trap excluded):")
    for item in st["items"][:4]:
        print(
            f"    score={item['score']:.4f} | auto_insert={item['auto_insert_allowed']} "
            f"| expanded=Rs.{item['expanded_price_paise']/100:.0f} | {item['locator']} | missing={item['missing_mappings']}"
        )

    # 5. Discriminated Discussions
    disc: InMemoryDiscussionStore = ds["discussions"]
    print("\n[5] DISCRIMINATED DISCUSSIONS (isolated across post / procedure / goal):")
    for stype, sid in [("post", "post-1"), ("procedure", "proc-dd-gold"), ("goal", "goal-series-a-dd")]:
        r = disc.list_roots(subject_type=stype, subject_id=sid)
        top = r["items"][0] if r["items"] else {}
        print(f"    [{stype:9s}] {sid:18s} | count={r['visible_count']} | reasons={top.get('reason_codes')} | verified_run={top.get('verified_run')}")

    # 6. Optional Reason-Weighted PageRank 5-Way Ablation
    eligible_edges = filter_and_cap_edges(ds["call_edges"])
    q_eval = (0.95, 0.08, 0.06)
    rw = run_reason_weighted_pagerank(eligible_edges, q_eval, tau=0.05)
    ablation = run_five_way_ablation(
        train_edges=eligible_edges,
        holdout_parent_targets={"parent-holdout": {"proc-dir-sweep", "proc-sast-fast"}},
        query_text="security verification evaluation protocol static audit",
        query_embedding=q_eval,
        node_descriptions={p["procedure_id"]: p.get("description", "") for p in ds["procedures"]},
        k=3,
    )
    diag = rw["diagnostics"]
    print(
        f"\n[6] REASON-WEIGHTED PAGERANK (FLAG=OFF BY DEFAULT) — "
        f"nodes={diag['node_count']} edges={diag['edge_count']} mass={diag['mass']:.12f} | row_err={diag['max_row_stochasticity_err']:.1e} | {diag['elapsed_ms']} ms:"
    )
    for m, vals in ablation["methods"].items():
        print(f"    - {m:26s}: Recall@3 = {vals['recall_at_k']:.2f}")

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    print(f"\nCompleted full Slice 28 trial evaluation in {elapsed_ms:.1f} ms (CPU only, 0 GPUs, 0 prod writes).")
    print("Tip: run `python scripts/slice28_trial_eval.py --serve` to explore this dataset interactively in your browser.")


PLAYGROUND_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"/><title>Kell Slice 28 — Local Trial Playground</title>
<style>
  body { font-family: system-ui, -apple-system, sans-serif; max-width: 1020px; margin: 24px auto; padding: 0 16px; color: #111; background: #fafafa; }
  h1 { font-size: 20px; margin: 0 0 6px; }
  .sub { color: #555; font-size: 13px; margin: 0 0 16px; }
  .tabs { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 16px; }
  .tab { padding: 7px 13px; border-radius: 999px; border: 1px solid #d4d4d8; background: #fff; cursor: pointer; font-size: 13px; }
  .tab.active { background: #111; color: #fff; border-color: #111; }
  .card { background: #fff; border: 1px solid #e4e4e7; border-radius: 10px; padding: 14px; margin-bottom: 10px; }
  .meta { font-size: 12px; color: #52525b; display: flex; gap: 10px; flex-wrap: wrap; margin-top: 4px; }
  .badge { background: #f4f4f5; padding: 2px 7px; border-radius: 999px; font-size: 11px; }
  .controls { display: flex; gap: 8px; margin-bottom: 12px; flex-wrap: wrap; }
  input, select { padding: 7px 10px; border-radius: 8px; border: 1px solid #d4d4d8; font-size: 13px; }
  button.primary { background: #111; color: #fff; border: none; padding: 7px 14px; border-radius: 8px; cursor: pointer; }
  pre { background: #18181b; color: #e4e4e7; padding: 12px; border-radius: 8px; overflow-x: auto; font-size: 12px; }
</style></head><body>
<h1>Kell Slice 28 — Local Trial Playground</h1>
<p class="sub">Isolated in-memory dataset (zero production writes). Click tabs to test all 4 ranking surfaces, 3 discriminated discussion threads, and Reason-Weighted PageRank.</p>
<div class="tabs" id="tabs"></div>
<div id="view"></div>
<script>
const TABS = [
  ["feed", "1. Social Goal Feed"],
  ["directory", "2. Goal Directory"],
  ["procedures", "3. Procedures for a Goal"],
  ["studio", "4. Creator Studio Composition"],
  ["discussions", "5. Discriminated Discussions"],
  ["pagerank", "6. Reason-Weighted PageRank"]
];
let active = "procedures";
function renderTabs() {
  document.getElementById("tabs").innerHTML = TABS.map(([k, l]) =>
    `<button class="tab ${active===k?'active':''}" onclick="setTab('${k}')">${l}</button>`).join("");
}
function setTab(k) { active = k; renderTabs(); loadView(); }
async function loadView() {
  const el = document.getElementById("view");
  el.innerHTML = "<p class='sub'>Loading…</p>";
  if (active === "feed") {
    const q = document.getElementById("feed_q")?.value || "";
    const d = await (await fetch(`/v1/ranking/feed?q=${encodeURIComponent(q)}`)).json();
    el.innerHTML = `<div class="controls"><input id="feed_q" value="${q}" placeholder="Filter feed (e.g. security audit)"/><button class="primary" onclick="loadView()">Search</button></div>`
      + d.items.map(p => `<div class="card"><strong>${p.author_name || p.author_user_id}</strong> <span class="badge">${p.post_kind}</span><p>${p.body || '(ordinary repost)'}</p><div class="meta"><span>score=${p.score}</span><span>reasons=${(p.reason_codes||[]).join(', ')}</span>${p.collapsed_repost_count?`<span>collapsed=${p.collapsed_repost_count}</span>`:''}</div></div>`).join("");
  } else if (active === "directory") {
    const unres = document.getElementById("dir_unres")?.checked ? "true" : "false";
    const d = await (await fetch(`/v1/ranking/directory?unresolved_only=${unres}`)).json();
    el.innerHTML = `<div class="controls"><label><input type="checkbox" id="dir_unres" ${unres==='true'?'checked':''} onchange="loadView()"/> Unresolved goals only (Builder filter)</label></div>`
      + d.items.map(g => `<div class="card"><strong>${g.canonical_name}</strong> <span class="badge">${g.unresolved?'UNRESOLVED':'supply='+g.qualified_supply}</span><p>${g.short_description}</p><div class="meta"><span>score=${g.score}</span><span>independent_demand_30d=${g.independent_demand_30d}</span></div></div>`).join("");
  } else if (active === "procedures") {
    const preset = document.getElementById("proc_preset")?.value || "default";
    const d = await (await fetch(`/v1/ranking/goals/goal-series-a-dd/procedures?preset=${preset}`)).json();
    el.innerHTML = `<div class="controls"><select id="proc_preset" onchange="loadView()">${["default","reliability","cheapest","fastest"].map(p=>`<option ${p===preset?'selected':''}>${p}</option>`).join("")}</select></div>`
      + `<h3>Qualified (${d.qualified.length})</h3>`
      + d.qualified.map((p,i) => `<div class="card"><strong>#${i+1} ${p.title}</strong> <span class="badge">Beta10=${p.reliability_beta10} (n=${p.prod_sample_size})</span><div class="meta"><span>score=${p.score}</span><span>₹${(p.buyer_price_paise/100).toFixed(0)}</span><span>${Math.round((p.p50_duration_ms||0)/1000)}s</span></div></div>`).join("")
      + `<h3>Partial / Related (${d.related.length} — excluded from qualified)</h3>`
      + d.related.map(p => `<div class="card"><strong>${p.title}</strong> <span class="badge">partial_or_related</span><div class="meta"><span>missing: ${(p.missing_mandatory_outputs||[]).join(', ')}</span></div></div>`).join("");
  } else if (active === "studio") {
    const intent = document.getElementById("st_intent")?.value || "static security audit";
    const d = await (await fetch(`/v1/ranking/studio/suggest-children`, {
      method: "POST", headers: {"Content-Type":"application/json"},
      body: JSON.stringify({parent_procedure_id:"parent-dd-draft", draft_revision:4, step_intent:intent, upstream_guaranteed_inputs:{github_repo_url:"string"}, downstream_needed_outputs:["security_audit_md"], parent_price_paise:10000, sweep_fanout:2})
    })).json();
    el.innerHTML = `<div class="controls"><input id="st_intent" value="${intent}" style="min-width:260px"/><button class="primary" onclick="loadView()">Suggest children</button></div>`
      + d.items.map(x => `<div class="card"><strong>${x.title}</strong> <span class="badge">${x.auto_insert_allowed?'auto-insert OK':'map inputs first'}</span><code>${x.preview_markdown_step}</code><div class="meta"><span>expanded=₹${(x.expanded_price_paise/100).toFixed(0)}</span><span>missing=${(x.missing_mappings||[]).join(', ')||'none'}</span></div></div>`).join("");
  } else if (active === "discussions") {
    const [st, sid] = (document.getElementById("disc_subj")?.value || "procedure:proc-dd-gold").split(":");
    const d = await (await fetch(`/v1/discussions/${st}/${sid}/roots?sort=best`)).json();
    el.innerHTML = `<div class="controls"><select id="disc_subj" onchange="loadView()"><option value="post:post-1" ${st==='post'?'selected':''}>Post: post-1</option><option value="procedure:proc-dd-gold" ${st==='procedure'?'selected':''}>Procedure: proc-dd-gold</option><option value="goal:goal-series-a-dd" ${st==='goal'?'selected':''}>Goal Directory: goal-series-a-dd</option></select></div>`
      + d.items.map(c => `<div class="card"><strong>${c.author_name}</strong> ${c.verified_run?'<span class="badge">Verified run</span>':''}<p>${c.body}</p><div class="meta"><span>score=${c.score}</span><span>reasons=${(c.reason_codes||[]).join(', ')}</span></div></div>`).join("");
  } else if (active === "pagerank") {
    const d = await (await fetch(`/trial/pagerank`)).json();
    el.innerHTML = `<div class="card"><strong>5-Way Reason-Weighted PageRank Ablation (docs/pagerank.tex §2.1–2.2)</strong><pre>${JSON.stringify(d, null, 2)}</pre></div>`;
  }
}
renderTabs(); loadView();
</script></body></html>"""


def serve_playground(port: int) -> None:
    import uvicorn
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse
    from app.api import discussions, ranking

    ds = build_trial_dataset()
    app = FastAPI(title="Kell Slice 28 Trial Playground")
    app.state.discussion_store = ds["discussions"]
    app.state.ranking_catalog = {
        "goals": ds["goals"],
        "goals_by_id": ds["goals_by_id"],
        "procedures": ds["procedures"],
        "posts": ds["posts"],
        "dep_graph": ds["dep_graph"],
    }
    app.include_router(discussions.router)
    app.include_router(ranking.router)

    @app.get("/", response_class=HTMLResponse)
    async def index():
        return PLAYGROUND_HTML

    @app.get("/trial/pagerank")
    async def trial_pagerank():
        eligible = filter_and_cap_edges(ds["call_edges"])
        q = (0.95, 0.08, 0.06)
        rw = run_reason_weighted_pagerank(eligible, q, tau=0.05)
        ab = run_five_way_ablation(
            train_edges=eligible,
            holdout_parent_targets={"parent-holdout": {"child-eval-verify"}},
            query_text="evaluation protocol verification benchmark",
            query_embedding=q,
            node_descriptions={
                "child-eval-verify": "General utility module",
                "child-bg-summary": "General web overview",
                "child-cohort-data": "ARR cohort helper",
            },
            k=1,
        )
        return {"diagnostics": rw["diagnostics"], "scores": rw["scores"], "ablation": ab}

    print(f"Slice 28 Trial Playground running at http://127.0.0.1:{port} (Ctrl+C to stop)")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", action="store_true", help="Start interactive local trial webpage")
    parser.add_argument("--port", type=int, default=8728)
    args = parser.parse_args()
    if args.serve:
        serve_playground(args.port)
    else:
        run_cli_report()
