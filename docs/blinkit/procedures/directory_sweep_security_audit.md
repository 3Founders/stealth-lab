# Directory-Sweep Security Audit, Invariant Verification & Defensive Remediation
Multi-directory static security audit built on RepoAudit and Disproval-First best practices. Maps the repository directory tree and cross-directory trust boundaries, pauses at a Human / Coding-Agent-in-the-Loop gate to select critical subdirectories and security invariants, fans out parallel per-subdirectory deep static audits via `- sweep:`, runs an independent disproval-first verifier (`deepseek-v4.1-flash`, no Claude) to eliminate false positives and synthesize cross-directory attack chains with minimal defensive patches and regression tests, and compiles a coverage-ledger JSON scorecard.
Specializes: Application Security & Code Audit
Visibility: private
Pricing: auto_paid
Data-Class: standard
Inputs: Target name, GitHub repo URL (optional), Locator (optional), Authorization confirmation

## Steps

1. [Collect repository target and authorization][human][human:self]
   - assignee: buyer
   - do: Provide the target repository name, either a public GitHub repo URL or an uploaded archive locator (`bb:sha256/...`), and written authorization confirming this is a static defensive code review only.
   - inputs: Target name, GitHub repo URL (optional), Locator (optional), Authorization confirmation
   - outputs: target_intake

2. [Unpack repository and build directory coverage ledger][model][deepseek-v4.1-flash][pi]
   - network: public_only
   - prompt: Acquire the codebase into `/home/node/work/repo`: (1) check `/home/node/work/.kell/locator/` for any mounted archive and unpack it into `/home/node/work/repo` (`mkdir -p /home/node/work/repo && tar -xzf /home/node/work/.kell/locator/* -C /home/node/work/repo` or `unzip`); (2) if no locator file exists, shallow-clone `GitHub repo URL` into `/home/node/work/repo`. Then run a fast Python/shell script to enumerate top-level and 2nd-level directories, file counts, LOC, languages, and detected security signals (auth/HMAC/JWT, SQL/DB, HTTP/proxy/SSRF, sandbox/exec, crypto/secrets) plus cross-directory imports. Write `/out/coverage_ledger.json` and summarize the top candidate subdirectories so the human or coding agent can pick which directories to audit.
   - outputs: coverage_ledger_md

3. [Select target subdirectories and security invariants][human][human:self]
   - assignee: buyer
   - do: Review the directory coverage ledger from Step 2. Specify the exact list of subdirectories to audit in parallel and 3-5 plain-English security invariants to enforce (e.g., tenant isolation, auth fail-closed, no secret leakage).
   - outputs: scope_and_invariants

4. [Extract structured sweep directories and invariants JSON][model][glm-5.3-flash]
   - prompt: Parse `scope_and_invariants` into a strict raw JSON object (no markdown fences) with keys `directories` (array of exact relative directory paths to audit, e.g. `["backend/app/api", "backend/app/services"]`) and `invariants` (array of plain-English security invariant strings). Return raw JSON only.
   - outputs: scope_json

5. [Parallel per-subdirectory deep static security audit][model][hinoki/hinoki-offensive][pi]
   - sweep: $.scope_json.directories
   - network: deny-all
   - prompt: Strictly static defensive code review ONLY (no live requests, no exploitation, no exploit payloads). Focus exclusively on subdirectory `{{item}}` inside `/home/node/work/repo`. Read the actual source files in `/home/node/work/repo/{{item}}` thoroughly. Check for: (a) auth/HMAC/tenant-isolation/IDOR flaws, (b) SSRF/URL-guard/header-spoofing/path-traversal, (c) command/SQL/template injection and secret handling, and (d) violations of the security invariants in `scope_and_invariants`. For every candidate finding, require an unbroken `Source -> Propagation -> Sink` trace with exact `file:line`, verbatim quoted code, and severity. Write a concise JSON/markdown report for `{{item}}` (never invent file paths or line numbers).
   - outputs: subdir_audit_sweep

6. [Disproval-first adversarial verification, cross-directory chain synthesis & remediation][model][deepseek-v4.1-flash][pi]
   - network: deny-all
   - prompt: Act as an independent **Disproval-First Verifier**. Read all per-subdirectory candidate findings in `subdir_audit_sweep` and verify each one directly against the actual source files in `/home/node/work/repo`. For each candidate, actively try to **disprove** it by checking upstream middleware, auth guards, type constraints, and sanitization. Classify each as `CONFIRMED`, `DISPROVED` (with exact counter-evidence `file:line`), or `DOWNGRADED`. Next, check whether any findings across different directories chain into a **Cross-Directory Attack Chain**. For every `CONFIRMED` High/Critical/Medium finding, draft a minimal defensive patch diff and a unit/regression test (`FAIL before patch -> PASS after patch` outline). Write the full verified report to `/out/verified_remediation.md`. Strictly defensive only; no exploit payloads.
   - outputs: verified_remediation_md

7. [Compile final coverage ledger and verified security scorecard][model][glm-5.3-flash]
   - prompt: Synthesize `coverage_ledger_md`, `scope_json`, `subdir_audit_sweep`, and `verified_remediation_md` into a strict raw JSON object (no markdown fences) with keys: `target`, `audited_directories`, `invariants_checked` (array of `{invariant, status, evidence}`), `total_candidates`, `confirmed_count`, `disproved_count`, `cross_directory_chains`, `confirmed_findings` (array of `{id, directory, file_line, severity, title, source_to_sink, remediation_summary}`), and `executive_summary`.
   - outputs: audit_scorecard_json
