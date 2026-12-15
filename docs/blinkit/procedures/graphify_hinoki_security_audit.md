# Graphify + Hinoki Multi-Hop Codebase Security Audit

Graph-guided offensive security audit combining deterministic codebase knowledge-graph extraction (`graphifyy` / Tree-sitter AST) with parallel `hinoki/hinoki-offensive` cluster hunting, air-gapped PoC verification, an adversarial Blue-Team skeptic filter, and minimal remediation patches. Produces an interactive codebase graph (`codebase_graph.html`), an interactive Kill-Chain scorecard (`security_scorecard.html`), and a compiled LaTeX audit report (`graphify_hinoki_report.tex`).

Specializes: Codebase Security & Multi-Hop Attack-Path Audit
Visibility: private
Pricing: auto_paid
Data-Class: standard
Inputs: GitHub repo URL, Focus directories (optional), Authorization confirmation

## Steps

1. [Collect repository target and authorization][human][human:self]
   - assignee: buyer
   - do: Provide the public or authorized GitHub repository URL, optional comma-separated focus directories (e.g. `backend/app/api,backend/app/mcp_server`), and explicit written authorization confirming this is an authorized static/sandbox security audit.
   - inputs: GitHub repo URL, Focus directories (optional), Authorization confirmation
   - outputs: intake_package

2. [Clone repository and inventory codebase in sandbox][model][auto][pi]
   - network: public_only
   - prompt: Respecting Authorization confirmation strictly, shallow-clone GitHub repo URL into /home/node/work/repo (`git clone --depth 1`). Count files by language and top-level directories, noting any Focus directories requested, and write /out/repo_inventory.json.
   - outputs: repo_inventory_json

3. [Build deterministic AST codebase knowledge graph][model][auto][pi]
   - network: deny-all
   - prompt: Inside the `deny-all` sandbox, run a deterministic Python AST + import/route/sink graph builder over /home/node/work/repo (scoping to Focus directories if specified in intake_package so large monorepos stay crisp). Write /out/graph.json (nodes, edges, file paths, route/sink/auth tags), /out/GRAPH_REPORT.md, and a clean self-contained interactive HTML graph viewer at /out/codebase_graph.html. Return the HTML.
   - outputs: codebase_graph_html
   - produces: codebase_graph.html
   - check: $.codebase_graph_html != ''

4. [Trace multi-hop attack paths and draft risk clusters][model][auto][pi]
   - network: deny-all
   - prompt: Run a Python script over /out/graph.json and /home/node/work/repo to find multi-hop paths connecting external entrypoints (HTTP routes, webhooks, MCP handlers, auth endpoints) to sensitive sinks (SQL queries, subprocess/shell calls, file I/O, outbound HTTP/SSRF fetchers, secret/JWT handling, and routes missing auth/ownership checks). Partition the highest-risk connected subgraphs into 3 focused clusters (5-12 files each), write /out/hot_clusters.json, and print the full JSON clearly.
   - outputs: hot_clusters_raw

5. [Normalize attack-path clusters into strict sweep JSON][model][deepseek-v4.1-flash]
   - prompt: Parse hot_clusters_raw into a strict raw JSON object of the exact shape `{"clusters": ["cluster-1: files=[...] paths=[...]", "cluster-2: ...", "cluster-3: ..."]}` with 3 concise string summaries (one per cluster, including exact file paths and top attack paths). Return raw JSON only, no markdown fences or prose.
   - outputs: hot_clusters_json

6. [Parallel offensive cluster audit via Hinoki][model][hinoki/hinoki-offensive][pi]
   - sweep: $.hot_clusters_json.clusters
   - network: deny-all
   - prompt: Respecting Authorization confirmation strictly, audit ONLY the files and multi-hop attack paths in cluster {{item}} of /home/node/work/repo for IDOR/BOLA, auth bypass, SSRF, path traversal, command/SQL injection, header spoofing, and webhook/token forgery. For every finding, quote the exact `file:line` code path, explain the preconditions, and propose a concrete local verification check. Separate confirmed code-path behaviors from hypotheses.
   - outputs: hinoki_cluster_findings_json

7. [Verify top findings in air-gapped sandbox][model][auto][pi]
   - network: deny-all
   - prompt: Inspect the top 5 findings from hinoki_cluster_findings_json directly against /home/node/work/repo inside the `deny-all` sandbox. Run deterministic Python/AST/unit checks (never hitting live external networks) to confirm whether each cited `file:line` code path actually exists and is reachable without mitigating guards. Strictly classify each as `CONFIRMED_CODE_PATH`, `HYPOTHESIS`, or `FALSE_POSITIVE`. Save reproducible verification logs to /out/poc_verification.json.
   - outputs: poc_verification_json

8. [Adversarial Blue-Team skeptic filter and risk reconciliation][model][deepseek-v4.1-flash]
   - prompt: Act as a skeptical Blue-Team staff engineer reconciling hinoki_cluster_findings_json, poc_verification_json, and repo_inventory_json. Challenge weak claims, move disproven or already-mitigated items into `debunked_false_positives`, and produce a deduplicated JSON risk register with exact `file:line` citations, severity (critical/high/medium/low), plain-English blast radius, estimated fix time, and an overall security score (0-100). Return raw JSON only.
   - outputs: risk_register_json

9. [Draft minimal remediation patches and regression tests][model][auto][claude-agent-sdk]
   - network: deny-all
   - prompt: Using risk_register_json and /home/node/work/repo, draft minimal unified-diff remediation patches and targeted regression tests for the top confirmed findings. Write clean Markdown diffs and tests to /out/remediation_patches.md.
   - outputs: remediation_patches_md

10. [Generate interactive HTML Kill-Chain security scorecard][model][auto][pi]
    - network: deny-all
    - prompt: Using Python in the sandbox, generate a clean, self-contained single-file HTML dashboard (`/out/security_scorecard.html`) from risk_register_json, poc_verification_json, and remediation_patches_md. Include the Security Score (0-100), visual multi-hop Kill-Chain cards with exact `file:line` citations, plain-English blast radius, a collapsible "Debunked False Positives" drawer, and 1-click copy buttons for patch diffs. Save to /out/security_scorecard.html and return the HTML.
    - outputs: security_scorecard_html
    - produces: security_scorecard.html
    - check: $.security_scorecard_html != ''

11. [Compile LaTeX Graphify + Hinoki security audit report][model][glm-5.3-flash]
    - prompt: Draft a complete, compilable LaTeX security audit report (`graphify_hinoki_report.tex`) incorporating repo_inventory_json, risk_register_json, poc_verification_json, and remediation_patches_md. Include an executive summary, Graphify multi-hop methodology, confirmed findings table with exact `file:line` citations, debunked false positives, and patch diffs. Return ONLY valid LaTeX source (`\documentclass...` to `\end{document}`).
    - outputs: security_report_tex
    - produces: graphify_hinoki_report.tex
    - check: $.security_report_tex != ''

12. [Final verification and faithfulness audit][model][deepseek-v4.1-flash]
    - prompt: Audit all deliverables (intake_package, codebase_graph_html, hot_clusters_json, poc_verification_json, risk_register_json, security_scorecard_html, security_report_tex) against 5 strict criteria: (1) written authorization acknowledged, (2) codebase graph built and used to scope Hinoki clusters, (3) every confirmed finding has exact `file:line` and verification status, (4) HTML scorecard produced, (5) LaTeX report complete. Return raw JSON `{"verified": true/false, "summary": "...", "criteria": [...]}`.
    - outputs: final_audit_json
    - check: $.final_audit_json != ''
