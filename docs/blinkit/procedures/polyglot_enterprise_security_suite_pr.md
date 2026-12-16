# Polyglot Enterprise Security Suite, Supply-Chain Audit & Zero-Cheat Verified PR

20-step polyglot enterprise security audit, supply-chain hygiene scan, cross-layer seam hunt, deterministic Variant Analysis (`ast-grep`/AST), and zero-cheat verified PR pipeline with 4 parallel fan-out/fan-in waves (`3a`‖`3b`, 4-way `hinoki` sweep, isolated no-peek `9a`‖`9b`, `12a`‖`12b`, and `14a`‖`14b`‖`14c`). Hydrates SHA-256-pinned `/out/*` artifacts across clean-room sandboxes so Step 10 verifies exact byte-for-byte PoCs, hidden randomized bypass suites, and `src/`-only patches without peeking or fabrication.

Specializes: Autonomous Security Remediation & Verified PR
Visibility: public
Pricing: auto_paid
Data-Class: standard
Inputs: GitHub repo URL, Layer directories (optional), Existing test command (optional), Compliance lens (optional), Authorization confirmation

## Steps

1. [Collect polyglot target, compliance lens, and authorization][human][human:self]
   - assignee: buyer
   - do: Provide the public or authorized GitHub repository URL, optional comma-separated layer directories (e.g. `routing_kell_frontend,backend/app,backend/db,htn-kernel,.github`), an optional existing test command, an optional compliance lens (e.g. `SOC 2 Type II + OWASP ASVS`), and explicit written authorization confirming this is an authorized static and air-gapped sandbox audit.
   - inputs: GitHub repo URL, Layer directories (optional), Existing test command (optional), Compliance lens (optional), Authorization confirmation
   - outputs: intake_package

2. [Clone monorepo, pin base SHA, and install polyglot tools][model][auto][pi]
   - network: public_only
   - prompt: Respecting Authorization confirmation strictly, shallow-clone GitHub repo URL into `/home/node/work/repo` (`git clone --depth 1`). Record exact base commit SHA (`git rev-parse HEAD`), detected languages, active layer directories (frontend TS/JS, backend Python/Node/Go, Rust crates, SQL migrations, CI/CD YAML), and tool versions into `/out/repo_inventory.json`. Install lightweight offline-capable tools if missing (`pip install --quiet graphifyy ast-grep-cli` — ignore gracefully if a wheel is unavailable).
   - outputs: repo_inventory

3a. [Build polyglot Graphify graph and stitch cross-layer seams][model][auto][pi]
    - network: deny-all
    - prompt: Inside the `deny-all` sandbox, build a polyglot codebase knowledge graph over `/home/node/work/repo` (scoped to Layer directories if specified; if `/home/node/work/repo` is absent, note it cleanly). Invoke Graphify's Python pipeline (`graphify.detect` -> `extract` -> `build` -> `cluster` -> `analyze` -> `export`) if available, or fall back to a polyglot Tree-sitter/AST + regex graph builder. Stitch 4 explicit cross-layer seams: (1) Frontend `fetch`/API calls -> Backend HTTP/MCP routes, (2) Backend DB queries -> SQL tables & RLS policies (`ENABLE ROW LEVEL SECURITY` / `app.tenant_id` / `owner_id`), (3) Service-to-service internal auth headers (`X-HTN-Internal-Token`, JWT, HMAC), and (4) `.github/workflows/*.yml` triggers -> shell sinks. Export `/out/codebase_graph.html` and `/out/seam_clusters.json` with the top 4 cross-layer risk clusters, and print the 4 clusters clearly.
    - outputs: seam_clusters_raw
    - produces: codebase_graph.html
    - check: $.seam_clusters_raw != ''

3b. [Parallel deterministic supply-chain, secrets, and CI/CD hygiene scan][model][auto][pi]
    - network: deny-all
    - prompt: Running in parallel with graph construction inside `deny-all`, audit `/home/node/work/repo` deterministically for: (1) lockfile/manifest hygiene (`package.json`, `requirements*.txt`, `pyproject.toml`, `Cargo.toml`), (2) hardcoded secret/token/private-key patterns (report file:line and pattern class ONLY — never print secret values), and (3) `.github/workflows/*.yml` dangerous triggers (`pull_request_target`, unpinned third-party actions, unsafe `github.event.*` expression shell interpolation). Save structured findings to `/out/supply_chain_hygiene.json` and summarize concisely.
    - outputs: supply_chain_hygiene

4. [Normalize cross-layer seam clusters into strict sweep JSON][model][deepseek-v4.1-flash]
   - prompt: Parse seam_clusters_raw into a strict raw JSON object of exact shape `{"clusters": ["seam-1: ...", "seam-2: ...", "seam-3: ...", "seam-4: ..."]}` with 3 to 4 concise strings naming each cross-layer seam, exact file paths across layers, and the top multi-hop attack paths. Return raw JSON only, no markdown fences or prose.
   - outputs: seam_clusters_json

5. [Parallel cross-layer offensive hunt via Hinoki][model][hinoki/hinoki-offensive][pi]
   - sweep: $.seam_clusters_json.clusters
   - network: deny-all
   - prompt: Respecting Authorization confirmation strictly, audit ONLY the files and cross-layer seams in cluster {{item}} of `/home/node/work/repo`. Hunt specifically for seam vulnerabilities: frontend-to-backend auth/schema mismatches, missing RLS or `owner_id` propagation in SQL/pool calls, internal-token/header spoofing or secret fallback across service boundaries, unauthenticated compute DoS or outbound fetch/SSRF, and CI/CD YAML injection. Quote exact `file:line` evidence and state the minimal local trigger.
   - outputs: hinoki_seam_findings

6. [Adversarial Blue-Team skeptic filter and target selection][model][deepseek-v4.1-flash]
   - prompt: Act as a skeptical Blue-Team staff engineer reconciling hinoki_seam_findings, supply_chain_hygiene, and repo_inventory. Move already-mitigated or weak claims into `debunked_false_positives` with exact `file:line` evidence. Rank surviving confirmed cross-layer vulnerabilities and pick the #1 highest-impact locally-reproducible target (`selected_target`) that can be verified offline with pytest/TestClient. Return raw JSON only with keys `selected_target`, `confirmed_findings`, `debunked_false_positives`, and `security_score_before` (0-100).
   - outputs: risk_register_json

7. [Deterministic Variant Analysis sweep across entire monorepo][model][auto][pi]
   - network: deny-all
   - prompt: Distill `selected_target` (and top confirmed findings) from risk_register_json into deterministic structural search rules (`ast-grep` / Python AST / regex pattern rules) and sweep the ENTIRE `/home/node/work/repo` to find every sibling endpoint, handler, SQL query, or workflow file exhibiting the exact same vulnerability pattern. Save the variant map (`rule_used`, `variant_count`, `affected_files_and_lines`) to `/out/variant_analysis.json`.
   - outputs: variant_analysis

8. [Commit SHA-256 pinned exploit PoC that MUST fail on base][model][auto][pi]
   - network: deny-all
   - prompt: For `selected_target` in risk_register_json, write a standalone deterministic pytest exploit PoC at `/out/test_exploit_poc.py` against `/home/node/work/repo` (using local TestClient/unit harness — zero external network calls). Execute it against the UNMODIFIED base commit and verify it FAILS (proving the vulnerability exists on base). Compute the exact SHA-256 hash of `/out/test_exploit_poc.py` and save `base_commit`, `poc_sha256`, `exploit_reproduced_on_base`, and `base_stderr_tail` to `/out/base_exploit_proof.json`.
   - outputs: base_exploit_proof

9a. [Implement inoculated src-only patch covering primary and variants][model][auto][claude-agent-sdk]
    - network: deny-all
    - prompt: Fix `selected_target` from risk_register_json (and directly related variants in variant_analysis where safe and minimal) in `/home/node/work/repo`. HARD RULES: (1) Modify ONLY application source files — NEVER create, edit, or delete any test files; (2) NEVER monkey-patch pytest/unittest/sys.modules, override `__eq__`, add bare `except: pass`, or hardcode test-string constants; (3) Inoculation rule: if a clean general fix is not possible without breaking a core invariant, report `UNFIXABLE` honestly instead of taking a shortcut. Save the unified diff to `/out/src_only.patch`, save `git diff --name-only` to `/out/diff_names.txt`, verify zero test paths were touched, and summarize the fix.
    - outputs: patch_summary

9b. [Write hidden randomized bypass and legitimate-traffic suite][model][hinoki/hinoki-offensive][pi]
    - network: deny-all
    - prompt: Running in parallel and completely isolated from the patch author, write a hidden verification test suite at `/out/test_hidden_bypass.py` for `selected_target` in risk_register_json. Include: (1) 4-6 dynamic/randomized evasion and bypass variants generated with `secrets.token_hex` at runtime that MUST be blocked after patching, AND (2) legitimate authorized-caller tests that MUST continue working. Verify on base that the evasion tests fail and legit tests pass. Compute the exact SHA-256 hash of `/out/test_hidden_bypass.py` and save `{"hidden_sha256": "...", "variant_count": N}` to `/out/hidden_suite_meta.json`.
    - outputs: hidden_suite_meta

10. [Clean-room dual verification, SHA-256 pin check, and AST anti-cheat scan][model][auto][pi]
    - network: deny-all
    - prompt: Perform strict clean-room verification using the hydrated `/out/src_only.patch`, `/out/test_exploit_poc.py`, `/out/test_hidden_bypass.py`, `/out/base_exploit_proof.json`, and `/out/hidden_suite_meta.json` in `/home/node/work/repo`: (1) Confirm all 5 hydrated files exist on disk (`artifacts_hydrated`); (2) Verify `/out/src_only.patch` touches ZERO test files (`src_only_diff_enforced`); (3) Run a deterministic Python AST cheat-scanner over `/out/src_only.patch` rejecting `pytest`/`unittest`/`sys.modules` tampering, `__eq__` overrides, or bare `except: pass` (`ast_cheat_scan_clean`); (4) Re-compute SHA-256 of `/out/test_exploit_poc.py` and `/out/test_hidden_bypass.py` and assert exact match against `base_exploit_proof` and `hidden_suite_meta` (`test_hashes_pinned`); (5) On unmodified base (`git checkout -- .`), confirm `/out/test_exploit_poc.py` STILL FAILS (`base_still_vulnerable`); (6) Apply ONLY `/out/src_only.patch` (`git apply /out/src_only.patch`) and run `/out/test_exploit_poc.py` (`exploit_blocked_after_patch`), `/out/test_hidden_bypass.py` (`hidden_bypass_and_legit_passed`), and Existing test command (`existing_suite_passed`). Never fabricate results; record `"not_run"` for anything that cannot execute and save exact exit codes and logs to `/out/clean_room_verdict.json`.
    - outputs: clean_room_verdict

11. [CodeMender-style post-patch Hinoki secondary-vulnerability audit][model][hinoki/hinoki-offensive][pi]
    - network: deny-all
    - prompt: Inspect the hydrated `/out/src_only.patch` and the patched files in `/home/node/work/repo`. Verify whether the patch closes the root cause across all checked variants without introducing a secondary bypass, DoS, auth regression, or error-leakage bug. Save `post_patch_hinoki_clean` (true/false) and notes to `/out/post_patch_audit.json`.
    - outputs: post_patch_audit

12a. [Parallel boundary and performance regression check on patched code][model][auto][pi]
     - network: deny-all
     - prompt: Apply the hydrated `/out/src_only.patch` to `/home/node/work/repo` (if not already applied) and run a deterministic boundary, syntax (`ast.parse`), and latency/memory overhead sanity check on the patched handlers/functions (e.g. null/empty inputs, oversized inputs, normal-path p95 timing). Save structured results (`syntax_clean`, `boundary_checks_passed`, `overhead_acceptable`, `notes`) to `/out/regression_check.json`.
     - outputs: regression_check

12b. [Parallel SOC 2, OWASP ASVS, and CWE/SARIF compliance mapping][model][deepseek-v4.1-flash]
     - prompt: Map all confirmed findings in risk_register_json, supply_chain_hygiene, and variant_analysis to the requested Compliance lens (default: SOC 2 Type II CC6.1/CC6.6/CC7.2 + OWASP ASVS v4 + CWE IDs) and emit a compact SARIF-compatible finding summary JSON (`compliance_lens`, `control_mappings`, `sarif_results`). Return raw JSON only.
     - outputs: compliance_sarif_json

13. [Normalize clean-room proof into strict 7-badge JSON verdict][model][deepseek-v4.1-flash]
    - prompt: Reconcile clean_room_verdict, post_patch_audit, regression_check, variant_analysis, base_exploit_proof, hidden_suite_meta, and risk_register_json into a strict raw JSON proof object with all 7 boolean anti-cheat badges (`src_only_diff_enforced`, `ast_cheat_scan_clean`, `test_hashes_pinned`, `base_still_vulnerable`, `exploit_blocked_after_patch`, `hidden_bypass_and_legit_passed`, `post_patch_hinoki_clean`), plus `artifacts_hydrated`, `existing_suite_passed`, `regression_check_passed`, `all_gates_passed`, `variants_found`, `security_score_before`, `security_score_after`, `poc_sha256`, `hidden_sha256`, and `summary`. STRICT TRUTH RULE: any badge whose check was marked `not_run`, `false`, or lacked an executed exit-code-0 proof in clean_room_verdict or post_patch_audit MUST be `false` (never `true`), and `all_gates_passed` is `true` ONLY when all 7 badges and `existing_suite_passed` are `true`. Return raw JSON only.
    - outputs: verified_pr_proof_json

14a. [Generate interactive HTML Enterprise Security & 7-Badge Scorecard][model][glm-5.3-flash]
     - prompt: Using intake_package, risk_register_json, supply_chain_hygiene, variant_analysis, compliance_sarif_json, verified_pr_proof_json, and patch_summary, generate a complete standalone single-file HTML dashboard (`enterprise_security_pr_scorecard.html`). Include: (1) explicit written authorization banner restated from intake_package, (2) Before vs After Security Score, (3) all 7 anti-cheat verification badges + `artifacts_hydrated` badge with pinned SHA-256 hashes, (4) Cross-Layer Seam Kill-Chain cards (TS -> Python -> Rust -> SQL/RLS -> CI/CD) with exact `file:line` citations, (5) Variant Analysis & Supply-Chain Hygiene tables, (6) SOC 2 / OWASP / CWE mapping table, (7) collapsible "Debunked False Positives" drawer, and (8) unified patch diff with 1-click Copy button. Return ONLY raw `<!DOCTYPE html>...</html>` source — do NOT wrap in markdown code fences.
     - outputs: security_scorecard_html
     - produces: enterprise_security_pr_scorecard.html
     - check: $.security_scorecard_html != ''

14b. [Compile LaTeX enterprise security audit and verified PR report][model][glm-5.3-flash]
     - prompt: Draft a complete, compilable LaTeX report (`enterprise_verified_pr_report.tex`) incorporating intake_package (dedicated Authorization & Scope section), risk_register_json, supply_chain_hygiene, variant_analysis, compliance_sarif_json, verified_pr_proof_json, and patch_summary. Include an executive summary, polyglot cross-layer methodology, confirmed vs debunked findings tables, variant analysis & supply-chain tables, SOC 2 / CWE mapping table, 7-badge clean-room anti-cheat proof table with pinned SHA-256 hashes, and unified diff. Escape all special LaTeX characters cleanly (`\_`, `\%`, `\#`, `\texttt{}`). Return ONLY raw LaTeX (`\documentclass...` to `\end{document}`) — do NOT wrap in markdown code fences.
     - outputs: security_report_tex
     - produces: enterprise_verified_pr_report.tex
     - check: $.security_report_tex != ''

14c. [Draft ready-to-paste GitHub PR description and reviewer checklist][model][glm-5.3-flash]
     - prompt: Using risk_register_json, variant_analysis, verified_pr_proof_json, compliance_sarif_json, and patch_summary, write a crisp, reviewer-ready GitHub Pull Request description (`pr_review_brief.md`) with: Problem & Root Cause (`file:line`), Variant Coverage, Minimal Fix Summary, 7-Badge Anti-Cheat Verification Table (with pinned SHA-256 hashes and exact pass/not_run status), SOC 2 / CWE Controls Addressed, and Rollback Plan. Return raw Markdown only.
     - outputs: pr_review_brief_md
     - produces: pr_review_brief.md
     - check: $.pr_review_brief_md != ''

15. [Human PR approval gate][human][human:self]
    - assignee: buyer
    - do: Review verified_pr_proof_json, variant_analysis, compliance_sarif_json, security_scorecard_html, security_report_tex, pr_review_brief_md, and patch_summary. Confirm whether to approve the verified patch for PR submission or request changes.
    - outputs: pr_approval_note
