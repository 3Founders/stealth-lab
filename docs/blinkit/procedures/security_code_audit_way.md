# Static Security Code Audit & Defensive Remediation
End-to-end static security code audit using Pi CLI, Hinoki, and Claude Agent SDK in Kell's isolated warm sandbox. Accepts either a public GitHub repository URL or an uploaded source archive (`bb:sha256/...` locator), maps trust boundaries, performs static code review with exact `file:line` evidence, filters false positives, drafts minimal defensive remediation patches, and outputs a structured JSON scorecard.
Specializes: Application Security & Code Audit
Visibility: private
Pricing: auto_paid
Data-Class: standard
Inputs: Target name, GitHub repo URL (optional), Locator (optional), Focus areas, Compliance lens, Authorization confirmation

## Steps

1. [Collect repository target and audit scope][human][human:self]
   - assignee: buyer
   - do: Provide the target repository name, either a public GitHub repo URL or an uploaded archive locator (`bb:sha256/...`), security focus areas, compliance lens, and written authorization confirming this is a static defensive code review only.
   - inputs: Target name, GitHub repo URL (optional), Locator (optional), Focus areas, Compliance lens, Authorization confirmation
   - outputs: audit_intake

2. [Acquire repository snapshot and map attack surface][model][auto][pi]
   - network: public_only
   - prompt: Acquire the codebase for Target name into `/home/node/work/repo`: (1) first check if `/home/node/work/.kell/locator/` contains any file; if so, create `/home/node/work/repo` and unpack it there (`tar -xzf` or `unzip`); (2) otherwise shallow-clone `GitHub repo URL` (`git clone --depth 1`) into `/home/node/work/repo`. Then inspect manifests, server entrypoints, authentication/authorization middleware, HTTP/proxy handlers, and database/file I/O modules. Write a concise, accurate JSON architecture and trust-boundary map to `/out/repo_map.json` listing exact file paths and line counts.
   - outputs: repo_map_json

3. [Static security review with Hinoki][model][hinoki/hinoki-offensive][pi]
   - network: deny-all
   - prompt: Respecting Authorization confirmation strictly, perform a defensive static code review ONLY (no live network requests, no exploitation, no weaponized exploit scripts or attack payloads) of `/home/node/work/repo` guided by `repo_map_json` and Focus areas. Inspect actual source files directly in `/home/node/work/repo` for injection (SQL/command/template/XSS), authentication/authorization/IDOR bugs, SSRF, path traversal, header/proxy spoofing, and hardcoded secrets or weak crypto. Write `/out/hinoki_audit.md` separating `CONFIRMED` findings (each with exact `file:line`, verbatim quoted code snippet, root cause, preconditions, severity, and Compliance lens mapping) from `HYPOTHESIS` items. Never invent file paths or line numbers.
   - outputs: hinoki_audit_md

4. [Verify findings and draft defensive remediation patches][model][auto][claude-agent-sdk]
   - network: deny-all
   - prompt: Independently verify every `CONFIRMED` finding in `hinoki_audit_md` by reading the exact files and line numbers in `/home/node/work/repo`. Mark each finding as `VERIFIED_TRUE_POSITIVE`, `DOWNGRADED`, or `FALSE_POSITIVE` with concrete code evidence. For every verified true positive (High/Critical/Medium), draft a minimal, safe defensive remediation diff and a unit/regression test outline. Write the complete report to `/out/verified_remediation.md`. Strictly defensive code review and patching only; no exploit code.
   - outputs: verified_remediation_md

5. [Compile structured security audit scorecard][model][glm-5.3-flash]
   - prompt: Synthesize `repo_map_json`, `hinoki_audit_md`, and `verified_remediation_md` into a strict raw JSON object (no markdown fences) with keys: `target`, `tech_stack`, `total_hinoki_confirmed`, `verified_true_positives`, `false_positives_filtered`, `severity_counts` (`critical`, `high`, `medium`, `low`), `top_findings` (array of `{id, title, severity, status, file_line, root_cause, remediation_summary}`), and `overall_posture_summary`.
   - outputs: audit_scorecard_json
