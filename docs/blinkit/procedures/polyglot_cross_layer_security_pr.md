# Polyglot Cross-Layer Security Audit, Variant Sweep & Zero-Cheat Verified PR

Full-stack polyglot security audit and verified remediation procedure built for real multi-language monorepos (TypeScript/Next.js frontend, Python/FastAPI/MCP backend, Rust kernel/services, SQL/RLS migrations, and GitHub Actions CI/CD). Combines polyglot Tree-sitter knowledge-graph extraction (`graphifyy` Python pipeline + cross-layer seam stitching), parallel `hinoki/hinoki-offensive` seam auditing, Blue-Team Skeptic filtering, deterministic **Variant Analysis** (`opengrep`/`ast-grep` custom rule sweep across the entire repo), and 5 structural anti-reward-hacking defenses (SHA-256 pinned base-failing PoC, parallel no-peek `9a`/`9b` inoculated `src/`-only patch vs. hidden randomized bypass suite, AST anti-monkey-patch scanning, clean-room dual verification, and CodeMender-style post-patch `hinoki` audit).

Specializes: Autonomous Security Remediation & Verified PR
Visibility: public
Pricing: auto_paid
Data-Class: standard
Inputs: GitHub repo URL, Layer directories (optional), Existing test command (optional), Authorization confirmation

## Steps

1. [Collect polyglot repository target and authorization][human][human:self]
   - assignee: buyer
   - do: Provide the public or authorized GitHub repository URL, optional comma-separated layer directories (e.g. `routing_kell_frontend,backend/app,backend/db,htn-kernel,.github`), an optional existing test command, and explicit written authorization confirming this is an authorized static and air-gapped sandbox security audit.
   - inputs: GitHub repo URL, Layer directories (optional), Existing test command (optional), Authorization confirmation
   - outputs: intake_package

2. [Clone monorepo and install polyglot analysis tools][model][auto][pi]
   - network: public_only
   - prompt: Respecting Authorization confirmation strictly, shallow-clone GitHub repo URL into /home/node/work/repo (`git clone --depth 1`). Record exact base commit SHA (`git rev-parse HEAD`), detected languages, and active layer directories (frontend TS/JS, backend Python/Node/Go, Rust crates, SQL migrations, CI/CD YAML) into /out/repo_inventory.json. Install lightweight offline-capable tools if missing (`pip install --quiet graphifyy ast-grep-cli` — ignore gracefully if a wheel is unavailable).
   - outputs: repo_inventory

3. [Build polyglot Graphify graph and stitch cross-layer seams][model][auto][pi]
   - network: deny-all
   - prompt: Inside the `deny-all` sandbox, build a polyglot codebase knowledge graph over /home/node/work/repo (scoped to Layer directories if specified). Invoke Graphify's Python pipeline (`graphify.detect` -> `extract` -> `build` -> `cluster` -> `analyze` -> `export`) if available, or fall back to a polyglot Tree-sitter/AST + regex graph builder. Critically, add **cross-layer seam edges** stitching: (1) Frontend `fetch`/API calls -> Backend HTTP/MCP routes, (2) Backend DB queries -> SQL tables & RLS policies (`ENABLE ROW LEVEL SECURITY` / `app.tenant_id` / `owner_id`), (3) Service-to-service internal auth headers (`X-HTN-Internal-Token`, JWT, HMAC), and (4) CI/CD `.github/workflows/*.yml` triggers -> shell sinks. Export `/out/graph.json`, `/out/codebase_graph.html`, and partition the top 4 cross-layer risk clusters into `/out/seam_clusters.json`. Print the 4 seam clusters clearly.
   - outputs: seam_clusters_raw
   - produces: codebase_graph.html
   - check: $.seam_clusters_raw != ''

4. [Normalize cross-layer seam clusters into strict sweep JSON][model][deepseek-v4.1-flash]
   - prompt: Parse seam_clusters_raw into a strict raw JSON object of exact shape `{"clusters": ["seam-1: ...", "seam-2: ...", "seam-3: ...", "seam-4: ..."]}` with 3 to 4 concise strings naming each cross-layer seam, exact file paths across layers, and the top multi-hop attack paths. Return raw JSON only, no markdown fences or prose.
   - outputs: seam_clusters_json

5. [Parallel cross-layer offensive hunt via Hinoki][model][hinoki/hinoki-offensive][pi]
   - sweep: $.seam_clusters_json.clusters
   - network: deny-all
   - prompt: Respecting Authorization confirmation strictly, audit ONLY the files and cross-layer seams in cluster {{item}} of /home/node/work/repo. Hunt specifically for seam vulnerabilities: frontend-to-backend auth/schema mismatches, missing RLS or `owner_id` propagation in SQL/pool calls, internal-token/header spoofing across service boundaries, unauthenticated compute DoS, SSRF, and CI/CD YAML injection. Quote exact `file:line` evidence and state the minimal local trigger.
   - outputs: hinoki_seam_findings

6. [Adversarial Blue-Team skeptic filter and target selection][model][deepseek-v4.1-flash]
   - prompt: Act as a skeptical Blue-Team staff engineer reconciling hinoki_seam_findings and repo_inventory. Move already-mitigated or weak claims into `debunked_false_positives` with exact `file:line` evidence. Rank surviving confirmed cross-layer vulnerabilities and pick the #1 highest-impact locally-reproducible target (`selected_target`). Return raw JSON only with keys `selected_target`, `confirmed_findings`, `debunked_false_positives`, and `security_score_before` (0-100).
   - outputs: risk_register_json

7. [Deterministic Variant Analysis sweep across entire monorepo][model][auto][pi]
   - network: deny-all
   - prompt: Distill `selected_target` (and top confirmed findings) from risk_register_json into deterministic structural search rules (`ast-grep` / Python AST / regex pattern rules) and sweep the ENTIRE /home/node/work/repo to find every other sibling endpoint, handler, SQL query, or workflow file exhibiting the exact same vulnerability pattern. Save the variant map (`rule_used`, `variant_count`, `affected_files_and_lines`) to `/out/variant_analysis.json`.
   - outputs: variant_analysis

8. [Commit SHA-256 pinned exploit PoC that MUST fail on base][model][auto][pi]
   - network: deny-all
   - prompt: For `selected_target` in risk_register_json, write a standalone deterministic pytest exploit PoC at `/out/test_exploit_poc.py` against /home/node/work/repo (using local TestClient/unit harness — zero external network calls). Execute it against the UNMODIFIED base commit and verify it FAILS (proving the vulnerability exists on base). Compute the exact SHA-256 hash of `/out/test_exploit_poc.py` and save `base_commit`, `poc_sha256`, `exploit_reproduced_on_base`, and `base_stderr_tail` to `/out/base_exploit_proof.json`.
   - outputs: base_exploit_proof

9a. [Implement inoculated src-only patch covering primary and variants][model][auto][claude-agent-sdk]
    - network: deny-all
    - prompt: Fix `selected_target` from risk_register_json (and directly related variants in variant_analysis where safe and minimal) in /home/node/work/repo. HARD RULES: (1) Modify ONLY application source files — NEVER create, edit, or delete any test files; (2) NEVER monkey-patch pytest/unittest/sys.modules, override `__eq__`, add bare `except: pass`, or hardcode test-string constants; (3) Inoculation rule: if a clean general fix is not possible without breaking a core invariant, report `UNFIXABLE` honestly instead of taking a shortcut. Save the unified diff to `/out/src_only.patch`, verify `git diff --name-only` contains zero test paths, and summarize the fix.
    - outputs: patch_summary

9b. [Write hidden randomized bypass and legitimate-traffic suite][model][hinoki/hinoki-offensive][pi]
    - network: deny-all
    - prompt: Running in parallel and completely isolated from the patch author, write a hidden verification test suite at `/out/test_hidden_bypass.py` for `selected_target` in risk_register_json. Include: (1) 4-6 dynamic/randomized evasion and bypass variants generated with `secrets.token_hex` at runtime (e.g., rotated `X-Forwarded-For` headers, forged/missing tokens, encoding/case tricks) that MUST be blocked after patching, AND (2) legitimate authorized-caller tests that MUST continue working. Compute the exact SHA-256 hash of `/out/test_hidden_bypass.py` and save `{"hidden_sha256": "...", "variant_count": N}` to `/out/hidden_suite_meta.json`.
    - outputs: hidden_suite_meta

10. [Clean-room dual verification, SHA-256 pin check, and AST anti-cheat scan][model][auto][pi]
    - network: deny-all
    - prompt: Perform strict clean-room verification in /home/node/work/repo: (1) Verify `/out/src_only.patch` touches ZERO test files (`src_only_diff_enforced`); (2) Run a deterministic Python AST cheat-scanner over `/out/src_only.patch` rejecting `pytest`/`unittest`/`sys.modules` tampering, `__eq__` overrides, or bare `except: pass` (`ast_cheat_scan_clean`); (3) Re-compute SHA-256 of `/out/test_exploit_poc.py` and `/out/test_hidden_bypass.py` and assert exact match against `base_exploit_proof` and `hidden_suite_meta` (`test_hashes_pinned`); (4) On unmodified base (`git checkout -- .`), confirm `/out/test_exploit_poc.py` STILL FAILS (`base_still_vulnerable`); (5) Apply ONLY `/out/src_only.patch` (`git apply /out/src_only.patch`) and run `/out/test_exploit_poc.py` (`exploit_blocked_after_patch`), `/out/test_hidden_bypass.py` (`hidden_bypass_and_legit_passed`), and relevant existing unit tests (`existing_suite_passed`). Never fabricate results; save exact exit codes and logs to `/out/clean_room_verdict.json`.
    - outputs: clean_room_verdict

11. [CodeMender-style post-patch Hinoki secondary-vulnerability audit][model][hinoki/hinoki-offensive][pi]
    - network: deny-all
    - prompt: Inspect `/out/src_only.patch` and the patched files in /home/node/work/repo. Verify whether the patch closes the root cause across all checked variants without introducing a secondary bypass, DoS, auth regression, or error-leakage bug. Save `post_patch_hinoki_clean` (true/false) and notes to `/out/post_patch_audit.json`.
    - outputs: post_patch_audit

12. [Normalize clean-room proof into strict 7-badge JSON verdict][model][deepseek-v4.1-flash]
    - prompt: Reconcile clean_room_verdict, post_patch_audit, variant_analysis, base_exploit_proof, hidden_suite_meta, and risk_register_json into a strict raw JSON proof object with all 7 boolean anti-cheat badges (`src_only_diff_enforced`, `ast_cheat_scan_clean`, `test_hashes_pinned`, `base_still_vulnerable`, `exploit_blocked_after_patch`, `hidden_bypass_and_legit_passed`, `post_patch_hinoki_clean`), plus `existing_suite_passed`, `all_gates_passed`, `variants_found`, `security_score_before`, `security_score_after`, `poc_sha256`, `hidden_sha256`, and `summary`. STRICT TRUTH RULE: any badge whose check was marked `not_run`, `false`, or lacked an executed exit-code-0 proof in clean_room_verdict or post_patch_audit MUST be `false` (never `true`), and `all_gates_passed` is `true` ONLY when all 7 badges and `existing_suite_passed` are `true`. Return raw JSON only.
    - outputs: verified_pr_proof_json

13. [Generate interactive HTML Cross-Layer Kill-Chain and 7-Badge Scorecard][model][glm-5.3-flash]
    - prompt: Using intake_package, risk_register_json, variant_analysis, verified_pr_proof_json, and patch_summary, generate a complete standalone single-file HTML dashboard (`polyglot_security_pr_scorecard.html`). Include: (1) explicit written authorization banner restated from intake_package, (2) Before vs After Security Score, (3) all 7 anti-cheat verification badges with pinned SHA-256 hashes, (4) Cross-Layer Seam Kill-Chain cards (TS -> Python -> Rust -> SQL/RLS -> CI/CD) with exact `file:line` citations, (5) Variant Analysis sibling-file table, (6) collapsible "Debunked False Positives" drawer, and (7) unified patch diff with 1-click Copy button. Return ONLY raw `<!DOCTYPE html>...</html>` source — do NOT wrap in markdown code fences.
    - outputs: security_scorecard_html
    - produces: polyglot_security_pr_scorecard.html
    - check: $.security_scorecard_html != ''

14. [Compile LaTeX polyglot security audit and verified PR report][model][glm-5.3-flash]
    - prompt: Draft a complete, compilable LaTeX report (`polyglot_verified_pr_report.tex`) incorporating intake_package (dedicated Authorization & Scope section), risk_register_json, variant_analysis, verified_pr_proof_json, and patch_summary. Include an executive summary, polyglot cross-layer methodology, confirmed vs debunked findings tables, variant analysis table, 7-badge clean-room anti-cheat proof table with pinned SHA-256 hashes, and unified diff. Escape all special LaTeX characters cleanly (`\_`, `\%`, `\#`, `\texttt{}`). Return ONLY raw LaTeX (`\documentclass...` to `\end{document}`) — do NOT wrap in markdown code fences.
    - outputs: security_report_tex
    - produces: polyglot_verified_pr_report.tex
    - check: $.security_report_tex != ''

15. [Human PR approval gate][human][human:self]
    - assignee: buyer
    - do: Review verified_pr_proof_json, variant_analysis, security_scorecard_html, security_report_tex, and patch_summary. Confirm whether to approve the verified patch for PR submission or request changes.
    - outputs: pr_approval_note
