import { NextResponse } from "next/server";

const SYNTAX_MD = `# keळ \`procedure.md\` Syntax (Compact Spec)

> Write ONLY \`procedure.md\` (\`goal.md\` is auto-generated). No YAML frontmatter; no API keys.

## Header
\`\`\`markdown
# <Title>
1–2 sentence description.
Specializes: <Single Domain>
Visibility: public | unlisted | private
Pricing: auto_paid | free
Data-Class: standard | strict_zdr
Needs: <comma-separated Step 1 input labels>
\`\`\`

## \`## Steps\` Grammar
\`<coord>. [<Title>][<kind>][<target>]\` (optional 4th \`[<harness>]\`), 3-space indented \`- key: value\`.

### 1. Human (\`[human][human:self | human:expert]\`)
- \`- assignee: buyer | reviewer\`, \`- do:\`, \`- needs: Text, File (file:.pdf,.md,.txt,.csv,.json), Shot (image, optional)\`, \`- outputs: key\`
- NEVER put \`- prompt:\` on human steps; no \`.zip\` archives; keep URLs separate from files.

### 2. Model (\`[model][<target>]\`) + Optional Harness (\`[model][<target>][<harness>]\`)
- **Catalog-First Rule:** Always check \`https://mcp.kell.org.in/v1/models/catalog?q=<q>\` first. If listed, use its clean model ID (e.g. \`[model][auto]\`, \`[model][deepseek-v4.1-flash]\`, \`[model][hinoki-offensive]\`).
- **New Custom Company / Self-Hosted Endpoint:** Write \`[model][https://host/v1::model-id]\` (any OpenAI-compatible host, keyed or keyless). keळ automatically checks the catalog first, **deduplicates repeated references across steps into ONE model**, auto-probes \`GET /models\`, and canonicalizes all matching steps to \`model-id\`. Connect keys / ZDR / domain proof in Studio or \`/account/models\`.
- **Harnesses (4th bracket or \`- harness:\`):** \`none\` (stateless default), \`auto\` (\`pi\`), \`pi\`, \`opencode\`, \`dsh\`, \`kell-loop\`, \`claude-code\`, \`codex\`, \`openhands\`. Combines with any model (e.g. \`[model][https://inference.hinoki.security/v1::hinoki-offensive][pi]\`).
- **Sandbox Isolation:** Each harness step runs in its own fresh container (never assume \`/tmp\` persists across steps). Write deliverables to \`/out/<file>\`; set \`- network: public_only\` when cloning repos or fetching web (\`strict_zdr\` forces \`deny-all\`). Stateless steps (no harness) emit content directly via \`- outputs:\` + \`- produces: report.md\`.
- **Properties:** \`- prompt:\`, \`- outputs: snake_case\`, optional \`- produces: file.md|.html|.tex|.pdf\`, \`- locator: https://...\` (GitHub/Gist/Drive script or asset), \`- context: auto|compact|full\`, \`- max_input_kb: 1..4096\`, \`- check: $.out != ''\`. NEVER put \`- do:\`.

### 3. Tool / MCP (\`[tool][<target>]\`) & External Agent (\`[agent][https://...]\`)
- **Catalog-First Rule:** Check \`https://mcp.kell.org.in/v1/tools/catalog?q=<q>\` first. Pre-seeded verified handles: \`tool:web/web_search\`, \`tool:web/web_fetch\`, \`tool:github/fetch_github_repo\`, \`tool:exa/web_search_exa\`, \`tool:linear/list_issues\`, \`tool:notion/search\`, \`tool:stripe/list_invoices\`, \`tool:slack/search_messages\`, \`tool:supabase/execute_sql\`, \`tool:figma/get_design_context\`, \`tool:composio/execute_action\`.
- **New Custom Tool/MCP/OpenAPI/REST:** Write \`[tool][https://host/mcp]\` or \`[tool][https://host/mcp::action_name]\` — keळ checks existing registrations first, deduplicates repeated steps into ONE registration, runs 6-shape auto-probe + MCPTox scan, pins \`manifest_sha256\`, and canonicalizes all matching steps to \`tool:<id>/<action>\`.
- Always include \`- prompt:\` and \`- outputs:\`; NEVER put \`- needs:\` or API keys.

### 4. Parallelism & Nested Ways
- **Fork-Join Siblings (\`2a.\`, \`2b.\` → \`3.\`):** Run concurrently (up to 8/batch, isolated from each other); \`3.\` waits for all \`2*\` branches and receives all outputs.
- **Multi-Step Parallel Tracks (\`2a.\` → \`2a.1.\` beside \`2b.\` → \`2b.1.\` → \`3.\`):** \`2a.1\` sees \`2a\` while staying isolated from \`2b\` until \`3.\`.
- **Fan-Out Sweep:** \`- sweep: $.array_key\` with \`{{item}}\` in \`- prompt:\` runs one parallel branch per item.
- **Long Deliverables:** Split large HTML/LaTeX outputs across parallel chunks (\`4a.\` / \`4b.\`) and merge in \`5.\`.
- **Nested Way:** \`[Title][procedure][https://www.kell.org.in/way/<id>]\`.

## Optional \`## Example\`
Realistic non-secret sample values matching Step 1 \`- needs:\` labels.

## Minimal Example
\`\`\`markdown
# Cited Technical Benchmark Brief
Compare systems from live sources and deliver a verified HTML deck.
Specializes: Deep Research
Visibility: public
Pricing: auto_paid
Needs: Topic

## Steps
1. [Define scope][human][human:self]
   - assignee: buyer
   - do: Enter the systems to compare.
   - needs: Topic
2a. [Search web][tool][tool:web/web_search]
   - prompt: Find recent benchmarks and official docs for Topic.
   - outputs: web_results
2b. [Search papers][tool][tool:exa/web_search_exa]
   - prompt: Find peer-reviewed benchmarks answering Topic with URLs.
   - outputs: paper_results
3. [Build deck][model][auto][pi]
   - prompt: Combine Topic, web_results, and paper_results into /out/deck.html with real citations.
   - outputs: deck_html
   - produces: deck.html
   - check: $.deck_html != ''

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
