# Linear Engineering Sprint & Blocker Risk Audit (Online OAuth Tool)

Connects to your live Linear workspace via Linear's official OAuth MCP server (`https://mcp.linear.app/mcp`), pulls open/blocked/high-priority issues, and produces an HTML Sprint Risk & Triage Report.

> **Before submitting in `/studio`:** In Step 2's **Tool / MCP** locator field, paste `https://mcp.linear.app/mcp` and click **Probe & Register** (set pricing to `byo_only` and `auth_url` to `https://linear.app/settings/api`), then pick the issue-listing tool so Step 2 resolves to `tool:<your_registration_id>/<tool_name>`. When you run this Way, Kell will prompt you to **Connect with OAuth** to Linear and auto-resume once signed in.

Specializes: Engineering Operations
Visibility: public
Pricing: auto_paid
Data-Class: strict_zdr
Needs: Linear team or project name, Sprint focus or release deadline (optional)

## Steps

1. [Specify Linear team and sprint scope][human][human:self]
   - assignee: buyer
   - do: Enter the Linear team or project name to audit, and optionally add the upcoming release date or risk areas to highlight.
   - needs: Linear team or project name, Sprint focus or release deadline (optional)
   - outputs: sprint_scope

2. [Pull live open and high-priority issues from Linear][tool][tool:linear/list_issues]
   - prompt: Fetch active, blocked, urgent, and recently updated issues for the specified Linear team or project, including issue identifier, title, priority, status, assignee, labels, and updated timestamp.
   - outputs: linear_issues

3. [Analyze blocker chains and slip risk][model][auto]
   - prompt: Analyze the live Linear issues returned in Step 2 against the sprint scope. Identify: (1) critical-path blockers and unassigned urgent bugs, (2) stale in-progress tickets (>5 days without movement), (3) workload concentration by assignee, and (4) concrete scope cuts or reassignments needed to hit the release date. Return structured JSON.
   - group: triage
   - outputs: risk_analysis_json
   - check: $.risk_analysis_json != ''

4. [Produce HTML Sprint Risk & Triage Report][model][auto]
   - prompt: Using the sprint scope, live Linear issues, and risk analysis JSON, generate a clean, standalone HTML Engineering Sprint Risk Report (`sprint_risk_report.html`). Include an executive traffic-light summary, a table of top blockers with issue IDs, assignee load breakdown, and a concrete 48-hour action plan. Style with clean editorial typography and `@media print` support. Return ONLY the complete `<!DOCTYPE html>...</html>` document.
   - outputs: sprint_risk_report_html
   - produces: sprint_risk_report.html
   - check: $.sprint_risk_report_html != ''
