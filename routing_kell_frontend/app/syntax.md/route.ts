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

### B. Model Step (\`[model][<target>]\`) — Built-In, Catalog, or Any Custom Company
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
- **Choosing or editing the model target (\`[model][<target>]\`):**
  - **Managed default (zero user keys):** \`[model][auto]\`
  - **Catalog / Creator-verified model:** Any model ID from \`https://mcp.kell.org.in/v1/models/catalog?q=<query>&trust=verified\` — e.g. \`[model][deepseek-v4.1-flash]\`, \`[model][hinoki/hinoki-1]\`, or \`[model][custom:<listing_id>]\`.
  - **Any brand-new OpenAI-compatible company inline (keyed or keyless):** \`[model][https://api.example.com/v1::model-id]\` (e.g. \`[model][https://api.turbofire.ai/v1::turbo-70b]\`, self-hosted vLLM/SGLang/Modal, or a new provider keळ has never seen). On submit, keळ auto-probes \`GET /models\`, auto-drafts a private \`unreviewed\` listing, and shows a 1-click **Connect & Verify** button in Studio (or \`/account/models\`) to bind an encrypted API key, run the 3-probe canary smoke test, attest ZDR/pricing, and verify domain ownership (\`/.well-known/kell-verify.txt\` or DNS \`TXT\`).
- **Properties:**
  - \`- outputs:\` single \`snake_case\` key; \`- produces:\` optional artifact filename (\`.md\`, \`.html\`, \`.tex\`, \`.json\`, \`.csv\`).
  - \`- context:\` \`auto | compact | full\`; \`- max_input_kb:\` \`1..4096\` (optional, for large-file runs).
  - For long multi-section HTML/LaTeX outputs, split generation into parallel chunks (\`3a.\` / \`3b.\`).
- **Rules:** NEVER use \`- do:\` on model steps. NEVER put API keys in \`procedure.md\` — all model calls route through keळ's governed gateway (enforcing \`strict_zdr\` and quarantine).

### C. Model + Sandboxed Harness Step (\`[model][<target>][<harness>]\`)
Attach any headless agent harness as a **4th bracket** (or \`- harness: <name>\`) on any \`[model]\` step — works with \`auto\`, catalog models, or any custom company endpoint:
\`\`\`markdown
3. [Clone repo, run tests, and compile PDF][model][auto][pi]
   - prompt: Clone the repo, run the verification script, and write the final report to /out/report.pdf.
   - network: public_only
   - outputs: build_summary
   - produces: report.pdf
   - check: $.build_summary != ''
\`\`\`
Custom model + custom harness example:
\`\`\`markdown
3. [Audit codebase with custom model][model][https://api.turbofire.ai/v1::turbo-70b][opencode]
   - prompt: Inspect the repository, run pytest, and write /out/audit.md.
   - outputs: audit_md
   - produces: audit.md
\`\`\`
- **Supported harnesses:**
  - \`none\` — default single-turn stateless model call (omit 4th bracket).
  - \`auto\` — resolves to \`pi\`.
  - \`pi\` — minimalist coding/research agent (\`bash\`, \`read\`, \`write\`, \`edit\`, git, live web).
  - \`opencode\` — coding agent with native MCP, LSP, and sub-agents.
  - \`dsh\` — DeepSeek Harness (modular headless coding harness).
  - \`kell-loop\` — zero-install pure-Python ReAct fallback.
  - \`claude-code\` | \`codex\` | \`openhands\` — headless SWE harnesses routed through keळ's gateway.
- **Sandbox & security rules:** Write deliverables to \`/out/\`. Network policies: \`deny-all\` | \`github\` | \`public_only\` (\`Data-Class: strict_zdr\` forces \`network: deny-all\`). Optional \`- sandbox: agent37 | modal | e2b | daytona\`. Verified tools bound to the Way are proxied via short-lived \`KELL_RUN_TOKEN\` as \`<reg_slug>__<tool>\` (never shadowing built-ins; raw keys never enter sandboxes).
- **External complex agent step:** Delegate to an external autonomous agent speaking A2A (\`tasks/send\`) or HTTPS JSON via \`[Title][agent][https://agent.example.com/a2a]\`.

### D. Tool / MCP / HTTPS Step (\`[tool][<target>]\`)
\`\`\`markdown
4. [Search live web sources][tool][tool:exa/web_search_exa]
   - prompt: Search for authoritative benchmarks and primary docs on the topic. Return titles, URLs, and key metrics.
   - outputs: sources_json
\`\`\`
- **Built-in & pre-seeded platform verified handles:**
  - Keyless Web & GitHub: \`tool:web/web_search\`, \`tool:web/web_fetch\`, \`tool:github/fetch_github_repo\`
  - Exa: \`tool:exa/web_search_exa\`, \`tool:exa/web_fetch_exa\`, \`tool:exa/get_code_context_exa\`
  - Official Platform MCPs (BYOK / OAuth 2.1): \`tool:linear/list_issues\`, \`tool:notion/search\`, \`tool:stripe/list_invoices\`, \`tool:slack/search_messages\`, \`tool:supabase/execute_sql\`, \`tool:cloudflare/search_cloudflare_documentation\`, \`tool:figma/get_design_context\`, \`tool:composio/execute_action\`
- **Discover verified callable tools:** \`https://mcp.kell.org.in/v1/tools/catalog?q=<query>&trust=verified\` (supports \`trust=all|platform|verified|zdr\`; inspect any tool's Passport at \`/v1/tools/catalog/<id>/inspect\`).
- **Any brand-new custom tool / MCP / OpenAPI / REST / Async 202 endpoint inline:**
  - Paste its live URL directly: \`[tool][https://mcp.example.com/mcp]\` (or register first via Studio → **Models, tools, & MCP → + Register & Verify** or \`/account/tools\` and reference \`tool:<slug_or_id>/<action>\`).
  - keळ runs a 6-shape auto-probe (keyless MCP, OAuth 2.1 \`401\`/RFC 9728, OpenAPI, plain HTTPS REST, Async \`202\`) + MCPTox semantic poisoning scan, pins \`manifest_sha256\`, and wraps third-party responses in \`<tool_output trust="untrusted">\`.
- **Rules:** Always include a concrete \`- prompt:\`. NEVER invent handles; NEVER put \`- needs:\` or API keys inside a tool step.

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

### F. Parallelism: Fork-Join Branches, Multi-Step Chains, Fan-Out Sweeps & Nested Ways
keळ's Rust kernel executes parallel branches concurrently (\`InvokeParallelBatch\`, up to 8 concurrent steps per batch) with strict sibling isolation and automatic join barriers:

1. **Parallel Sibling Fork-Join (\`2a.\`, \`2b.\` → \`3.\`):**
   - Lettered steps sharing a stage number run **simultaneously** and cannot read each other's unfinished outputs.
   - The next numbered step (\`3.\`) acts as a **join barrier**: it waits for every \`2*\` branch to finish, then receives all of their outputs.
   \`\`\`markdown
   2a. [Search public web][tool][tool:web/web_search]
      - prompt: Find recent benchmarks for the topic.
      - outputs: web_results
   2b. [Search academic papers][tool][tool:exa/web_search_exa]
      - prompt: Find peer-reviewed papers on the topic.
      - outputs: paper_results
   3. [Synthesise combined brief][model][auto]
      - prompt: Merge web_results and paper_results into a single cited brief.
      - outputs: brief_md
   \`\`\`

2. **Multi-Step Parallel Pipelines (\`2a.\` → \`2a.1.\` beside \`2b.\` → \`2b.1.\` → \`3.\`):**
   - Use dotted sub-coordinates when each parallel track needs multiple sequential steps.
   - **Intra-branch visibility:** \`2a.1\` sees \`2a\`'s output, while sibling \`2b\` / \`2b.1\` stay isolated until the join step \`3.\`.
   \`\`\`markdown
   2a. [Fetch competitor A docs][tool][tool:web/web_fetch]
      - prompt: Fetch pricing and architecture docs for Competitor A.
      - outputs: comp_a_raw
   2a.1. [Score competitor A][model][auto]
      - prompt: Score comp_a_raw on latency, pricing, and ZDR posture.
      - outputs: comp_a_score
   2b. [Fetch competitor B docs][tool][tool:web/web_fetch]
      - prompt: Fetch pricing and architecture docs for Competitor B.
      - outputs: comp_b_raw
   2b.1. [Score competitor B][model][auto]
      - prompt: Score comp_b_raw on latency, pricing, and ZDR posture.
      - outputs: comp_b_score
   3. [Build comparison matrix][model][auto]
      - prompt: Compare comp_a_score and comp_b_score side by side.
      - outputs: matrix_html
   \`\`\`

3. **Declarative Fan-Out Sweep (\`- sweep:\` + \`{{item}}\`):**
   - Run one parallel branch per item in an upstream JSON array and automatically collect all branch results into \`- outputs:\`:
   \`\`\`markdown
   3. [Analyse each competitor URL][model][auto]
      - sweep: $.competitor_urls
      - prompt: Evaluate {{item}} and return positioning, pricing, and key gaps as JSON.
      - outputs: competitor_cards_json
   \`\`\`

4. **Parallel Chunking for Long Deliverables:**
   - For long LaTeX papers or multi-section HTML decks (6+ sections), split generation across parallel siblings (\`5a.\` Sections 1–5, \`5b.\` Sections 6–10) to avoid output truncation, then merge/compile in \`6.\`.

5. **Nested Way / External Agent:**
   - Invoke another approved Way in its own child room (\`[Title][procedure][https://www.kell.org.in/way/<id>]\`) or an external A2A agent (\`[Title][agent][https://agent.example.com/a2a]\`) — both can also sit inside parallel branches (\`2a.\` / \`2b.\`).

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
