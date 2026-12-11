import { NextResponse } from "next/server";

const LLMS_TXT = `# Kell — Services as Code

> Kell runs repeatable, multi-step procedures ("Ways") written in Markdown (\`procedure.md\` + \`goal.md\`).
> A Way combines language models, live MCP tools, hosted scripts, nested Ways, and human checkpoints.

## Live Machine-Readable Catalogs (No Auth Required)

- [Tool Catalog API](https://mcp.kell.org.in/v1/tools/catalog?q=exa): Search 20,000+ live MCP servers and tools. Returns \`server\`, \`slug\`, \`tools[]\`, and \`url\`. Use \`tool:<server>/<tool_name>\` or \`tool:<slug>/<tool_name>\` in \`procedure.md\`.
- [Model Catalog API](https://mcp.kell.org.in/v1/models/catalog?q=deepseek): Search Kell's built-in \`auto\` model, curated open-weight models, and supported OpenAI-compatible provider presets. Use \`[model][auto]\` or \`[model][<id>]\` in \`procedure.md\`.

## Authoring a Way (\`procedure.md\` + \`goal.md\`)

### Step Types
- Model step: \`1. [Title][model][auto]\` (or \`[model][<model_id>]\`) with \`- prompt:\`, optional \`- locator:\` (public web URL or hosted \`.py\`/\`.sh\`/\`.js\` script), \`- outputs:\`, \`- group:\`, \`- check:\`
- Tool / MCP step: \`2. [Title][tool][tool:<server>/<tool_name>]\` (or paste any \`https://...\` MCP / OpenAPI / REST URL in Kell Studio to probe & register inline)
- Human step: \`3. [Title][human][buyer]\` (or \`[human][reviewer]\`) with \`- assignee:\`, \`- do:\`, \`- needs: Field (file:.pdf,.md), Diagram (image), Notes (optional)\`
- Nested Way step: \`4. [Title][procedure][https://kell.org.in/way/<way_id>]\`

### Hosted Scripts
- Supported runtimes: Python (\`.py\`), Shell (\`.sh\`, \`.bash\`), JavaScript (\`.js\`, \`.mjs\`)
- Public URLs only (GitHub blob/raw, GitHub Gist, GitLab blob/raw, public Google Drive share links are resolved automatically)

### Concrete Sample Inputs
- Optional \`## Example\` section at the bottom of \`procedure.md\` with \`- key: realistic sample value\` so Kell can run safe, deterministic sample runs without placeholder prompts.

## Surfaces
- [Creator Studio](https://kell.org.in/studio): Author, upload, probe & register tools inline, and publish Ways.
- [Connect Tools & MCP](https://kell.org.in/account/tools): Register Remote MCP, OpenAPI, or plain HTTPS REST endpoints (with 1-click presets for Exa, Parallel, Monid, Composio, Hugging Face, GitHub, Slack, Linear, Notion, Google Drive).
- [Connect Models](https://kell.org.in/account/models): Add custom OpenAI-compatible model endpoints (vLLM, Modal, Fireworks, Together, DeepInfra, Groq, Cerebras, Novita).
`;

export function GET() {
  return new NextResponse(LLMS_TXT, {
    status: 200,
    headers: {
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "public, max-age=300, s-maxage=600",
    },
  });
}
