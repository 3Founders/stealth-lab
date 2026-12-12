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
- **Custom OpenAI-Compatible Model Endpoint:** Write \`[model][https://host/v1::model-id]\` (works with any OpenAI-compatible host — vLLM, Modal, Fireworks, Together, DeepInfra, self-hosted, keyed or keyless). keळ checks the catalog first, **deduplicates repeated references across steps into ONE listing**, auto-probes \`GET /models\`, and lets the creator verify (API key, pricing, ZDR, domain proof) inline in Studio before canonicalizing all matching steps to \`model-id\`.
- **Harnesses (4th bracket or \`- harness:\`):** \`none\` (stateless default), \`auto\` (\`pi\`), \`pi\`, \`opencode\`, \`dsh\`, \`kell-loop\`, \`claude-code\`, \`codex\`, \`openhands\`. Combines with any catalog or custom model (e.g. \`[model][https://inference.hinoki.security/v1::hinoki-offensive][pi]\`).
- **Sandbox Isolation:** Each harness step runs in its own fresh container (never assume \`/tmp\` persists across steps). Write deliverables to \`/out/<file>\`; set \`- network: public_only\` when cloning repos or fetching web (\`strict_zdr\` forces \`deny-all\`). Stateless steps (no harness) emit content directly via \`- outputs:\` + \`- produces: report.md\`.
- **Properties:** \`- prompt:\`, \`- outputs: snake_case\`, optional \`- produces: file.md|.html|.tex|.pdf\`, \`- locator: https://...\` (GitHub/Gist/Drive script or asset), \`- context: auto|compact|full\`, \`- max_input_kb: 1..4096\`, \`- check: $.out != ''\`. NEVER put \`- do:\`.

### 3. Tool / MCP (\`[tool][<target>]\`) & External Agent (\`[agent][https://...]\`)
- **Catalog-First Rule:** Check \`https://mcp.kell.org.in/v1/tools/catalog?q=<q>\` first. Pre-seeded verified handles: \`tool:web/web_search\`, \`tool:web/web_fetch\`, \`tool:github/fetch_github_repo\`, \`tool:exa/web_search_exa\`, \`tool:linear/list_issues\`, \`tool:notion/search\`, \`tool:stripe/list_invoices\`, \`tool:slack/search_messages\`, \`tool:supabase/execute_sql\`, \`tool:figma/get_design_context\`, \`tool:composio/execute_action\`.
- **Custom Tool / MCP / OpenAPI / REST Endpoint:** Write \`[tool][https://host/mcp]\` or \`[tool][https://host/mcp::action_name]\` (also works with OpenAPI JSON URLs or plain HTTPS REST endpoints). keळ checks existing registrations first, deduplicates repeated steps into ONE registration, runs 6-shape auto-probe + semantic poisoning scan, pins \`manifest_sha256\`, and opens the inline Verification screen in Studio before canonicalizing matching steps to \`tool:<id>/<action>\`.
- **Trust & Privacy:** Unverified custom endpoints start as \`unreviewed\` (blocked in \`strict_zdr\` rooms) and upgrade to \`creator_attested\` (after live smoke test + disclosures) or \`verified\` (after \`/.well-known/kell-verify.txt\` or DNS \`TXT\` domain proof).
- Always include \`- prompt:\` and \`- outputs:\`; NEVER put \`- needs:\` or API keys in \`procedure.md\`.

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

## Example: Custom Tool + Custom Model Endpoints
\`\`\`markdown
# Domain Filing Risk Audit
Pull live filings from a custom MCP server and score risk using a fine-tuned model endpoint.
Specializes: Compliance
Visibility: public
Pricing: auto_paid
Needs: Company ticker

## Steps
1. [Enter company ticker][human][human:self]
   - assignee: buyer
   - do: Provide the public ticker symbol to audit.
   - needs: Company ticker
2. [Fetch latest filing][tool][https://mcp.filings.example.com/mcp::get_latest_10k]
   - prompt: Retrieve the latest annual filing sections for Company ticker.
   - outputs: filing_json
3. [Score compliance risks][model][https://inference.legal-ai.example.com/v1::legal-risk-v3]
   - prompt: Audit filing_json for material risk clauses and emit a structured summary.
   - outputs: risk_report_md
   - produces: risk_report.md
   - check: $.risk_report_md != ''

## Example
- Company ticker: NVDA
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
