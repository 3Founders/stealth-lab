# Hinoki Offensive Codebase Security Audit (Custom BYO Model Endpoint)

Performs a Hinoki-style offensive security review of uploaded source code or modules — surfacing reachable vulnerabilities, concrete file:line evidence, exploitation scenarios, and minimal root-cause fixes with regression tests.

> **How to plug in your own Hinoki endpoint & API key:**
> 1. Open **`/account/models`** → paste Hinoki's OpenAI-compatible base URL (e.g. `https://api.<hinoki-host>/v1`), click **Detect** (`/v1/models/probe`), paste your Hinoki API key, and click **Save**.
> 2. Upload this file in `/studio` and submit it.
> 3. Run the Way — and on Step 2 or Step 3 you can route/retry directly with your registered Hinoki model ID from your account's custom models!

Specializes: Security Audit
Visibility: private
Pricing: auto_paid
Data-Class: strict_zdr
Needs: Source code or module export, Authorization confirmation, Focus areas (optional)

## Steps

1. [Upload codebase scope and confirm authorization][human][human:self]
   - assignee: buyer
   - do: Attach the source file, diff, or text bundle of the modules to audit, confirm you own or are authorized to test this code, and optionally list focus areas (e.g., auth, state machines, file uploads, SSRF, tool bridges).
   - needs: Source code or module export (file:.txt,.md,.py,.ts,.tsx,.rs,.go,.js,.json), Authorization confirmation, Focus areas (optional)
   - outputs: audit_scope

2. [Inventory high-risk surfaces and state machines][model][auto]
   - prompt: Analyze the uploaded codebase and focus areas. Inventory every authentication/authorization gate, untrusted input parser, outbound HTTP/tool call, file/upload handler, and explicit or implicit state machine (states, transitions, guards, and who can trigger them). Prioritize high-risk surfaces by blast radius. Return structured Markdown.
   - group: audit
   - outputs: risk_inventory_md
   - check: $.risk_inventory_md != ''

3. [Run Hinoki-style offensive vulnerability hunt][model][auto]
   - prompt: Using the codebase and risk inventory, perform a rigorous offensive security review. Hunt for broken access control, IDOR, injection, SSRF, unsafe deserialization, race conditions on state transitions, privilege escalation via invalid state jumps, and business-logic flaws. For each finding report: severity + confidence, exact file/symbol/line reference, concrete supporting evidence, step-by-step exploitation scenario, and reachability. Separate confirmed issues from hypotheses. Never claim the code is secure.
   - group: audit
   - outputs: findings_md
   - check: $.findings_md != ''

4. [Triage findings to patch][human][human:self]
   - assignee: buyer
   - do: Review the confirmed findings above. Name which findings should get minimal PoCs, root-cause patches, and regression tests in the final report, and optionally note any accepted risks.
   - needs: Selected findings to patch, Accepted risks or deployment constraints (optional)
   - outputs: triage_decision

5. [Generate minimal fixes, regression tests, and HTML audit report][model][auto]
   - prompt: For every finding selected in the triage decision, write: (1) a minimal, self-contained local PoC demonstrating the bug, (2) the smallest root-cause patch, and (3) a focused regression test. Compile everything — executive summary, prioritized findings table, state-machine inventory highlights, PoCs, patches, and re-verification checklist — into a clean standalone HTML Security Audit Report (`security_audit_report.html`) with `@media print` support. Return ONLY the complete `<!DOCTYPE html>...</html>` document.
   - outputs: security_audit_report_html
   - produces: security_audit_report.html
   - check: $.security_audit_report_html != ''
