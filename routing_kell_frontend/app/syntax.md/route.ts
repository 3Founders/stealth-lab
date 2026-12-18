import { NextResponse } from "next/server";

const SYNTAX_MD = `# keळ \`procedure.md\` Syntax & Runtime Contract

> Write ONLY \`procedure.md\` (\`goal.md\` is auto-generated). No YAML frontmatter; no API keys.

## Header
\`\`\`markdown
# <Title>
1–2 sentence description.
Specializes: <Single Domain>
Visibility: public | unlisted | private
Pricing: auto_paid
Data-Class: standard | strict_zdr
Inputs: <comma-separated Step 1 input labels>
\`\`\`

## \`## Steps\` Grammar
\`<coord>. [<Title>][<kind>][<target>]\` (optional 4th \`[<harness>]\`), 3-space indented \`- key: value\`.

### 1. Human (\`[human][human:self | human:expert]\`)
- \`- assignee: buyer | reviewer\`, \`- do:\`, \`- inputs:\`, \`- outputs: key\`
- **\`- inputs:\` exact grammar:** Comma-separated fields at top level (legacy \`- needs:\` is also accepted). Every field is **required** unless \`optional\` is inside its parentheses. Commas inside parentheses are ONLY allowed for file extension lists and \`, optional\`:
  - \`- inputs: Topic, Notes (file:.pdf,.md,.txt, optional), Whiteboard (image, optional)\`
  - Keep field labels plain (no extra commas or parentheses inside the label text itself).
  - Supported file extensions: \`.pdf,.md,.txt,.csv,.json,.py,.ts,.js\`; raw photos/diagrams via \`(image)\` or \`(image, optional)\` (\`.png,.jpg,.jpeg,.webp,.gif\`). Scanned image-only PDFs are automatically rendered as page images for vision models.
- NEVER put \`- prompt:\` on human steps; no \`.zip\` archives; keep URLs separate from file uploads.

### 2. Model (\`[model][<target>]\`) + Optional Harness (\`[model][<target>][<harness>]\`)
- **Catalog-First Rule:** Check \`https://mcp.kell.org.in/v1/models/catalog?q=<q>\` first. If listed, use its clean model ID (e.g. \`[model][auto]\`, \`[model][deepseek-v4.1-flash]\`, \`[model][hinoki-offensive]\`).
- **Custom OpenAI-Compatible Model Endpoint:** Write \`[model][https://host/v1::model-id]\` (works with any OpenAI-compatible host — vLLM, Modal, Fireworks, Together, DeepInfra, self-hosted, keyed or keyless). keळ checks the catalog first, deduplicates repeated references into ONE listing, auto-probes \`GET /models\`, and lets the creator verify inline in Studio.
- **Harnesses (4th bracket or \`- harness:\`):** \`none\` (stateless default), \`auto\` (\`pi\`), \`pi\`, \`opencode\`, \`dsh\`, \`kell-loop\`, \`claude-agent-sdk\`, \`claude-code\`, \`codex\`, \`openhands\`. Combines with any catalog or custom model (e.g. \`[model][auto][pi]\`).
- **Per-Step Output Token Budget:** Single stateless \`[model]\` steps have a finite output budget (~4k–8k tokens). Never ask one step to emit an entire multi-chapter LaTeX/HTML/report document — split long deliverables across chunked steps (\`4a.\`, \`4b.\`, \`4c.\`) and merge/compile in a final step (\`5.\`).
- **Multi-Output per Step:** \`- outputs:\` accepts one or multiple comma-separated names (e.g. \`- outputs: build_report_json, exam_guide_pdf, material_review_pdf\`). Each name binds onto the blackboard alongside \`step_<coord>\` (from top-level JSON keys on \`stdout\` or slugified filenames harvested from \`$KELL_OUTPUT_DIR\` / \`/out/\`).
- **Properties:** \`- prompt:\`, \`- outputs: key1, key2\`, optional \`- produces: file.md|.html|.tex|.pdf\`, \`- accepts: application/json | text/markdown\`, \`- env: kell-sec | latex\`, \`- cache: 24h | immutable | no-store\` (forced \`no-store\` under \`strict_zdr\` or \`Private\` inputs), \`- locator: https://...\` (hosted script or asset), \`- network: deny-all | github | public_only\`, \`- context: auto|compact|full\`, \`- max_input_kb: 1..4096\`, \`- check: <expr>\`. NEVER put \`- do:\`.
- **Fallback Target Chains:** Write pipe-separated fallbacks inside \`[model]\` or \`[tool]\` brackets (e.g. \`[model][hinoki-offensive | deepseek-v4.1-flash]\`, \`[tool][exa/web_search_exa | web/web_search]\`) for automatic circuit-broken failover.
- **Living Standard Canonicalizer:** Benign slips (\`tool:\` prefix, \`- needs:\`, 2/4-space indents, \`# kell-template:\`, YAML frontmatter, Level-0 bare steps) are auto-canonicalized on ingest; previously published \`procedure.md\` files remain permanently backward-compatible.
- **LaTeX Escaping Rule:** Inside \`\\texttt{...}\`, NEVER put raw unescaped \`^\`, \`&\`, \`_\`, \`%\`, \`#\`, \`~\`, or math-only \`\\sim\` — always escape them as \`\\textasciicircum{}\`, \`\\&\`, \`\\_\`, \`\\%\`, \`\\#\`, \`\\textasciitilde{}\`.

### 3. Script Steps (\`- locator: https://.../*.py | *.js | *.sh\`) — Exact Sandbox & I/O Contract
When a step attaches a hosted script via \`- locator:\` (raw GitHub/Gist/public URL ending in \`.py\`, \`.js\`, \`.sh\`):
- **Input (\`stdin\` JSON — NO CLI arguments):** keळ pipes **one JSON object** into \`sys.stdin\` containing:
  - Every Step 1 text input keyed by its slugified label (e.g. \`"topic"\`), and every Step 1 file input's extracted text keyed as \`"<slug>_text"\`.
  - Every visible upstream step's output keyed BOTH as \`"step_<coord>"\` (e.g. \`"step_2"\`, \`"step_3a"\`) AND under each declared \`- outputs:\` key (e.g. \`"youtube_candidates_json"\`).
  - Always read with \`data = json.load(sys.stdin)\` and check \`data.get("<output_key>") or data.get("step_<coord>")\`.
- **Output (\`stdout\` vs \`stderr\`):** Print the step's final result (clean JSON object, Markdown, or text — up to 200 KB) to \`stdout\`; send debug logs to \`stderr\`. Top-level keys of a JSON object on \`stdout\` automatically bind to matching \`- outputs:\` names and \`- check:\` expressions.
- **Binary & Disk Artifacts (\`$KELL_OUTPUT_DIR\` = \`/out/\`):** Write deliverable files (including binary \`.pdf\`, \`.png\`, \`.docx\`, \`.html\`, \`.md\`, \`.csv\`, \`.json\`) into \`os.environ.get("KELL_OUTPUT_DIR", "/out")\` (i.e. \`/out/<filename>\`). keळ automatically harvests up to **8 regular files (<= 8 MB each)** from \`/out/\`, seals them into the room's blob store, binds each under its slugified filename (e.g. \`Exam_Guide.pdf\` -> \`exam_guide_pdf\`), and renders **only the downloadable/openable file cards** on the Guided UI step card (keeping raw JSON stdout in the Workspace tab).
- **Sandbox Environment & Network:** Ephemeral fresh container per step (never assume \`/tmp\` persists across steps). Python 3, Node.js, and Bash are pre-installed; if the script invokes \`pdflatex\` / LaTeX, keळ automatically provisions the LaTeX sandbox template. Default egress is \`deny-all\`; set \`- network: public_only\` (or \`github\`) when the script needs outbound HTTP (\`strict_zdr\` forbids \`public_only\`).

### 4. Tool / MCP (\`[tool][<server>/<tool>]\`) & External Agent (\`[agent][https://...]\`)
- **NO \`tool:\` prefix!** Always write \`[tool][<server>/<tool>]\` (keळ's validator rejects \`tool:exa/web_search_exa\`).
- **Pre-seeded verified handles:** \`web/web_search\`, \`web/web_fetch\`, \`keenable/search_web_pages\`, \`keenable/fetch_page_content\`, \`github/fetch_github_repo\`, \`exa/web_search_exa\`, \`linear/list_issues\`, \`notion/search\`, \`stripe/list_invoices\`, \`slack/search_messages\`, \`supabase/execute_sql\`, \`figma/get_design_context\`, \`composio/execute_action\`. Check \`https://mcp.kell.org.in/v1/tools/catalog?q=<q>\` for others.
- **Custom Tool / MCP / OpenAPI / REST Endpoint:** Write \`[tool][https://host/mcp]\` or \`[tool][https://host/mcp::action_name]\`. keळ auto-probes, scans, deduplicates repeated references, and opens inline verification in Studio.
- **Single-Call Runtime Semantics:** A \`[tool]\` step executes **one direct tool call** (NOT an agentic multi-call LLM loop) and returns the tool's raw payload (often raw Markdown or text, NOT formatted JSON).
  - For multiple queries, fan out with \`- sweep: $.queries\` and \`{{item}}\` in \`- prompt:\`.
  - If downstream steps need structured JSON from raw search Markdown, follow the \`[tool]\` step with a \`[model]\` parser step.
- Always include \`- prompt:\` and \`- outputs:\`; NEVER put \`- inputs:\` (form fields) or API keys in \`procedure.md\` tool steps.

### 5. Execution Barriers, Parallelism, Checks & Nested Ways
- **Strict Stage Barriers:** Stage \`N\` waits for ALL steps in stages \`< N\` to complete before dispatching. Sibling branches (\`2a.\`, \`2b.\`) run concurrently (isolated from each other) and join at \`3.\`. Multi-step branch tracks (\`2a.\` -> \`2a.1.\` beside \`2b.\` -> \`2b.1.\`) stay isolated until \`3.\`. Add \`- on_error: continue\` on best-effort research/tool branches so one flaky endpoint never rolls back the whole run. \`- group:\` is for context-window grouping only, NOT dependency ordering.
- **Fan-Out Sweep:** \`- sweep: $.array_key\` with \`{{item}}\` in \`- prompt:\` runs up to 25 parallel child calls (one per item).
- **\`- check:\` Evaluator:** Bounded expression language supporting JSON paths (\`$.key\`, \`$.nested.field\`, optional \`$.key?\`), literals, arithmetic, comparisons (\`==\`, \`!=\`, \`<\`, \`<=\`, \`>\`, \`>=\`), and \`and\`/\`or\`/\`not\`. Built-in checks automatically reject empty outputs, refusals, and placeholders; for JSON outputs, assert concrete parsed fields (e.g. \`$.verified == true\`, \`$.count > 0\`) instead of only \`!= ''\`.
- **Nested Service:** \`[Title][procedure][https://www.kell.org.in/proc/<id>]\` (also accepts \`/way/<id>\`).

## Mandatory \`## Example\` Section (Required for Every Compulsory Input)
A \`## Example\` section at the bottom of \`procedure.md\` is **MANDATORY** whenever your Way declares any required \`- inputs:\` fields (submission is blocked if any required input is missing an example):
- **Every required input** declared in \`- inputs:\` across any \`[human]\` step MUST have a matching \`- <Exact field label>: <realistic non-secret value>\` line under \`## Example\` (for required file inputs, provide a representative text excerpt or public sample URL).
- Optional inputs may also be included when helpful; mid-run \`[human]\` checkpoints without \`- inputs:\` get \`- Step <coord> (<Step title>): <realistic reply>\`.
- **How keळ uses \`## Example\`:** During pricing & judging, keळ runs your Way **twice** — **once with your submitted \`## Example\` inputs** (producing the live **Example output** shown to buyers on \`/way/[id]\`), and **once without your example** (independent synthetic inputs to verify generalizability and measure cost fairly).

## Minimal Example
\`\`\`markdown
# Cited Technical Benchmark Brief
Compare systems from live sources and deliver a verified HTML deck.
Specializes: Deep Research
Visibility: public
Pricing: auto_paid
Inputs: Topic, Focus areas (optional)

## Steps
1. [Define scope][human][human:self]
   - assignee: buyer
   - do: Enter the systems to compare and any specific focus areas.
   - inputs: Topic, Focus areas (optional)
2a. [Search web][tool][web/web_search]
   - prompt: Find recent benchmarks and official docs for Topic.
   - outputs: web_results
2b. [Search papers][tool][exa/web_search_exa]
   - prompt: Find peer-reviewed benchmarks answering Topic with URLs.
   - outputs: paper_results
3. [Review outline][human][human:self]
   - assignee: buyer
   - do: Confirm or adjust the proposed comparison outline before building the deck.
   - outputs: approved_outline
4. [Build deck][model][auto][pi]
   - prompt: Combine Topic, web_results, paper_results, and approved_outline into /out/deck.html with real citations.
   - outputs: deck_html
   - produces: deck.html
   - check: $.deck_html != ''

## Example
- Topic: Firecracker microVMs vs gVisor for multi-tenant AI sandboxes
- Focus areas: Cold-start latency, memory overhead per tenant, and syscall isolation
- Step 3 (Review outline): Outline looks good — prioritize p99 cold-start numbers and real production benchmarks.
\`\`\`

## Example: Custom Tool + Custom Model Endpoints
\`\`\`markdown
# Domain Filing Risk Audit
Pull live filings from a custom MCP server and score risk using a fine-tuned model endpoint.
Specializes: Compliance
Visibility: public
Pricing: auto_paid
Inputs: Company ticker

## Steps
1. [Enter company ticker][human][human:self]
   - assignee: buyer
   - do: Provide the public ticker symbol to audit.
   - inputs: Company ticker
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

## Example: Custom Model Endpoint + Sandbox Harness (Hinoki)
\`\`\`markdown
# Repo Security Audit
Clone an authorized repository and run an offensive security review with a custom OpenAI-compatible model endpoint.
Specializes: Security
Visibility: public
Pricing: auto_paid
Inputs: Repo URL, Authorization confirmation

## Steps
1. [Collect repo and authorization][human][human:self]
   - assignee: buyer
   - do: Provide the GitHub repository URL and written authorization to audit it.
   - inputs: Repo URL, Authorization confirmation
2. [Clone and scan repository][model][https://inference.hinoki.security/v1::hinoki-offensive][pi]
   - network: public_only
   - prompt: Clone Repo URL, inspect auth and state-machine flows, and write evidence-backed findings to /out/findings.md.
   - outputs: findings_md
   - produces: findings.md
   - check: $.findings_md != ''
3. [Prioritize fixes][model][https://inference.hinoki.security/v1::hinoki-offensive]
   - prompt: Rank findings_md by exploitability and impact and emit minimal patch guidance.
   - outputs: action_plan_md
   - produces: action_plan.md
   - check: $.action_plan_md != ''

## Example
- Repo URL: https://github.com/example/nextjs-saas
- Authorization confirmation: I own this repository and authorize local/staging security testing.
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
