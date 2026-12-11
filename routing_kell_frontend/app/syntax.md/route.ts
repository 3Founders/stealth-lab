import { NextResponse } from "next/server";

const SYNTAX_MD = `# Kell \`procedure.md\` Syntax Reference

> Canonical, machine-readable syntax for authoring executable Kell Ways (\`procedure.md\`).
> You only need to write \`procedure.md\` — Kell Studio automatically generates \`goal.md\` from your title, description, and verification checks.

## 1. Header
\`\`\`markdown
# <Goal Title>
1–2 sentence description of what this Way produces.
Specializes: <Domain>
Visibility: public | unlisted | private
Pricing: auto_paid | free
Data-Class: standard | strict_zdr
Needs: <comma-separated Step 1 input labels>
\`\`\`

## 2. \`## Steps\` Format
Every step is numbered \`N. [Title][kind][target]\` with 3-space indented \`- key: value\` properties.

### A. Human Input / Checkpoint Step
\`\`\`markdown
1. [Collect inputs][human][human:self]
   - assignee: buyer
   - do: Clear instruction telling the user what to provide.
   - needs: Topic, Source doc (file:.pdf,.md,.txt,.csv,.json), Diagram (image, optional), Repo URL (optional)
   - outputs: brief_inputs
\`\`\`
- Use \`human:self\` (\`- assignee: buyer\`) for inputs/approvals from the person running the Way, or \`human:expert\` (\`- assignee: reviewer\`) for an expert checkpoint.
- **Rules:** NEVER use \`- prompt:\` on human steps; do not request \`.zip\` archives; keep file uploads and URLs as separate \`- needs:\` items.

### B. Stateless Model Step
\`\`\`markdown
2. [Draft executive brief][model][auto]
   - prompt: Imperative instruction referencing earlier outputs by name.
   - outputs: brief_md
   - produces: executive_brief.md
   - group: draft
   - context: auto
   - max_input_kb: 160
   - check: $.brief_md != ''
\`\`\`
- Target: \`auto\` (recommended) or a model ID from \`https://mcp.kell.org.in/v1/models/catalog?q=<query>\`.
- \`- outputs:\` single \`snake_case\` key; \`- produces:\` optional artifact filename (\`.md\`, \`.html\`, \`.tex\`, \`.json\`, \`.csv\`).
- \`- context:\` \`auto | compact | full\`; \`- max_input_kb:\` \`1..4096\` (optional, for large-file runs).
- For long multi-section HTML/LaTeX outputs, split generation into parallel chunks (\`3a.\` / \`3b.\`).
- **Rule:** NEVER use \`- do:\` on model steps.

### C. Model + Sandboxed Harness Step (Shell / Git / Code / LaTeX / Browser)
\`\`\`markdown
3. [Clone repo, run tests, and compile PDF][model][auto][pi]
   - prompt: Clone the repo, run the verification script, and write the final report to /out/report.pdf.
   - outputs: build_summary
   - produces: report.pdf
   - check: $.build_summary != ''
\`\`\`
- Supported harnesses: \`[pi]\` (default minimalist coding agent), \`[opencode]\`, \`[kell-loop]\`.
- Use whenever a step needs bash, git clone, Python/Node execution, LaTeX compilation, or live web browsing. Write deliverables to \`/out/\`.

### D. Tool / MCP Step
\`\`\`markdown
4. [Search live web sources][tool][tool:exa/web_search_exa]
   - prompt: Search for authoritative benchmarks and primary docs on the topic. Return titles, URLs, and key metrics.
   - outputs: sources_json
\`\`\`
- Verified built-in handles: \`tool:web/web_search\`, \`tool:web/web_fetch\` (web pages & GitHub repos), \`tool:exa/web_search_exa\`, \`tool:exa/web_fetch_exa\`.
- Discover more verified handles at \`https://mcp.kell.org.in/v1/tools/catalog?q=<query>\`.
- **Rules:** NEVER invent tool handles; NEVER put \`- needs:\` or API keys inside a tool step.

### E. Hosted Script or Reference Artifact (\`- locator:\`)
Attach any publicly hosted script (\`.py\`, \`.sh\`, \`.js\`) or reference file/template (\`.tex\`, \`.html\`, \`.json\`, \`.md\`) via \`- locator:\`:
\`\`\`markdown
5. [Run hosted scoring script][model][auto][pi]
   - locator: https://raw.githubusercontent.com/org/repo/main/score.py
   - network: public_only
   - prompt: Run the hosted script against the parsed dataset and emit scores_json.
   - outputs: scores_json
\`\`\`
- Supported hosts (auto-resolved): GitHub blob/raw, GitHub Gist, GitLab blob/raw, public Google Drive share links.

### F. Parallel Siblings, Fan-Out Sweeps & Nested Ways
- **Parallel siblings:** Lettered steps (\`2a.\`, \`2b.\`) run concurrently; the next numbered step (\`3.\`) joins all of them.
- **Fan-out sweep:** Add \`- sweep: $.items_list\` and reference \`{{item}}\` in \`- prompt:\` to run one parallel branch per item.
- **Nested Way / External Agent:** \`[Title][procedure][https://www.kell.org.in/way/<id>]\` or \`[Title][agent][https://...]\`.

## 3. Verification (Built Into \`procedure.md\`)
- Add \`- check: $.field != ''\` (or JSONPath assertions) on automated steps to fail fast on empty or refused outputs.
- Include a final **Verification step** (\`N. [Verify output against constraints][model][auto]\`) whenever accuracy, citations, schema compliance, or domain rules matter.

## 4. Optional \`## Example\` Section
Include realistic, anonymized sample values for every Step 1 input so Kell can run deterministic sample checks:
\`\`\`markdown
## Example
- Topic: Firecracker microVMs vs gVisor for multi-tenant AI sandboxes
\`\`\`

## 5. Complete Minimal Example
\`\`\`markdown
# Cited Technical Benchmark Brief
Compare systems from live web sources and produce an interactive HTML deck with verified citations.
Specializes: Deep Research
Visibility: public
Pricing: auto_paid
Needs: Topic, Reference diagram (image, optional)

## Steps
1. [Define scope][human][human:self]
   - assignee: buyer
   - do: Enter the systems or topic to compare and optionally attach a diagram.
   - needs: Topic, Reference diagram (image, optional)
2a. [Search public web][tool][tool:web/web_search]
   - prompt: Find recent benchmarks and official docs for the topic. Return titles, URLs, and metrics.
   - outputs: web_results
2b. [Semantic paper search][tool][tool:exa/web_search_exa]
   - prompt: Find peer-reviewed papers and engineering write-ups answering the topic with exact URLs.
   - outputs: exa_results
3. [Build interactive HTML brief][model][auto][pi]
   - prompt: Combine Topic, web_results, and exa_results into a self-contained 6-slide HTML deck in /out/deck.html with real citations. Never invent URLs.
   - outputs: deck_html
   - produces: deck.html
   - check: $.deck_html != ''
4. [Verify citations and completeness][model][auto]
   - prompt: Audit deck_html against web_results and exa_results. Confirm every URL is real and no section is truncated.
   - outputs: verified
   - check: $.verified != ''

## Example
- Topic: Firecracker microVMs vs gVisor for multi-tenant AI sandboxes
\`\`\`
`;

export function GET() {
  return new NextResponse(SYNTAX_MD, {
    status: 200,
    headers: {
      "Content-Type": "text/markdown; charset=utf-8",
      "Access-Control-Allow-Origin": "*",
      "Cache-Control": "public, max-age=300, s-maxage=600",
    },
  });
}
