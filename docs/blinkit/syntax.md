# Kell Way Syntax Reference (`procedure.md` + `goal.md`)

A Kell **Way** is defined by two plain Markdown files:
1. **`procedure.md`** — the executable step plan (human inputs, AI models, MCP/HTTPS tools, hosted scripts, parallel branches, sweeps, and nested Ways).
2. **`goal.md`** — the outcome summary and final verification checks.

---

## 1. `procedure.md` Header

```markdown
# Clear, Specific Way Title
One or two plain sentences describing what this Way produces and who it is for.
Specializes: Deep Research
Visibility: public
Pricing: auto_paid
Data-Class: standard
Needs: Topic, Reference doc (optional)
```

| Header Key | Allowed Values | Notes |
| :--- | :--- | :--- |
| `Specializes` | Free text | Parent goal/category name (optional) |
| `Visibility` | `public` \| `unlisted` \| `private` | Default `public` |
| `Pricing` | `auto_paid` \| `free` | Default `auto_paid` |
| `Data-Class` | `standard` \| `strict_zdr` | `strict_zdr` enforces zero-data-retention models and blocks `network: public_only` |
| `Needs` | Comma-separated summary | Human-readable summary of Step 1 inputs |

---

## 2. Step Heading Syntax (`## Steps`)

Every step uses a coordinate followed by **3 bracket tags**:

```markdown
<coord>. [<Step Title>][<kind>][<target>]
```

- **Sequential coordinates:** `1.`, `2.`, `3.`, …
- **Parallel fork-join coordinates:** `2a.`, `2b.` (run concurrently at stage 2; Step `3.` waits for both `2a` and `2b` before starting). Hierarchical sub-coords like `2a.1.` are also supported.
- All step properties are indented by **3 spaces** (`   - key: value`).

---

## 3. Step Kinds

### A. Human Intake or Mid-Run Checkpoint (`[human]`)
- `human:self` (`- assignee: buyer`) — the user running the Way.
- `human:expert` (`- assignee: reviewer`) — a specialist human reviewer.

```markdown
1. [Provide brief and attachments][human][human:self]
   - assignee: buyer
   - do: Enter your topic and optionally attach a spec document or diagram screenshot.
   - needs: Topic, Spec doc (file:.pdf,.md,.txt,.csv,.json, optional), Diagram (image, optional)
   - outputs: brief_intake
```

**`- needs:` field modifiers:**
- Plain text (required): `Topic`
- Optional text: `Audience (optional)`
- Document/code file: `Spec (file:.pdf,.md,.txt,.csv,.json)` — scanned PDFs are automatically rendered to page images for vision models.
- Image (multimodal vision): `Screenshot (image)` or `Diagram (image, optional)` — accepts `.png,.jpg,.jpeg,.webp,.gif`.
- **Rule:** Never put `- prompt:` on a `[human]` step. Never ask for `.zip`/`.tar.gz` archives.

---

### B. AI Model Step (`[model]`) — Built-In, Any Custom Company, & Optional Harness
Choose any model in the 3rd bracket (`[model][<target>]`):
- **Default managed (zero user keys):** `[model][auto]`
- **Verified catalog model:** Any ID from `https://mcp.kell.org.in/v1/models/catalog?q=<query>&trust=verified` (e.g., `[model][deepseek-v4.1-flash]`, `[model][hinoki/hinoki-1]`, `[model][custom:<listing_id>]`).
- **Any brand-new OpenAI-compatible company inline (keyed or keyless):** `[model][https://api.example.com/v1::model-id]` (e.g., `[model][https://api.turbofire.ai/v1::turbo-70b]`, self-hosted vLLM/SGLang/Modal). On submit, Kell auto-probes `GET /models`, auto-drafts a private `unreviewed` listing, and surfaces a 1-click **Connect & Verify** strip in Studio (or `/account/models`) to bind an encrypted API key, run the 3-probe canary smoke test, attest ZDR/pricing, and optionally verify domain ownership (`/.well-known/kell-verify.txt` or DNS `TXT`).

To give any model step (managed or custom) an autonomous sandboxed coding/research loop (`bash`, `read`, `write`, `edit`, `git`, scoped verified MCP tools), add an optional **4th bracket** (`[<harness>]`) or `- harness:` property:

```markdown
2. [Inspect repo and compile PDF][model][auto][pi]
   - prompt: Clone the repo, read its experiments, search related papers, and compile /out/report.pdf.
   - network: public_only
   - group: synthesis
   - context: auto
   - max_input_kb: 160
   - outputs: brief_html
   - produces: brief.html
   - check: $.brief_html != ''
```

- **Supported harnesses:** `none` (default single-turn), `auto` (resolves to `pi`), `pi` (minimalist 4-tool harness), `opencode`, `dsh` (DeepSeek Harness), `kell-loop` (zero-install pure-Python fallback), `claude-code`, `codex`, `openhands`.
- **Custom model + harness:** Any combination works, e.g. `[model][https://api.turbofire.ai/v1::turbo-70b][opencode]`.
- **Sandbox & gateway security:** All model calls route through Kell's governed gateway (`strict_zdr` hard-blocks `unreviewed`/non-ZDR endpoints and locks sandbox egress to `network: deny-all`). Proxied tools inside sandboxes use short-lived `KELL_RUN_TOKEN` and `<reg_slug>__<tool>` anti-shadowing — raw API keys never enter sandboxes.
- **Canvas rendering:** Markdown (`*_md`), standalone single-file HTML (`*_html`), LaTeX (`*_tex`), JSON (`*_json`), and CSV (`*_csv`) render natively in Kell's Canvas.
- **Long deliverables:** For large multi-chapter LaTeX or HTML documents (6+ sections), split synthesis across parallel branches (`6a.`, `6b.`) and merge/compile in a final step.
- **Rule:** Never put `- do:` or API keys on a `[model]` step. Single-turn `[model]` steps (without a harness) have no direct internet or shell access — add a `[tool]` step, hosted script, or `[<harness>]`.

---

### B2. External Complex Agent Step (`[agent][<endpoint>]`)
Delegate a step to an external autonomous agent (with its own complex harness, memory, and internal tools) speaking **A2A** (`/.well-known/agent-card.json` → `tasks/send`) or HTTPS JSON:

```markdown
3. [Run specialist diligence agent][agent][https://agent.example.com/a2a]
   - prompt: Perform full technical due diligence on the target repo and market brief.
   - outputs: diligence_report_md
```

---

### C. Tool / MCP / HTTPS Step (`[tool]`)
```markdown
2a. [Search live web sources][tool][tool:web/web_search]
   - prompt: Search for authoritative recent benchmarks and engineering write-ups on the topic.
   - outputs: web_results
```

**Valid tool handles:**
- **Zero-key built-in Kell tools:**
  - `tool:web/web_search` — keyless public web search
  - `tool:web/web_fetch` — keyless URL → clean Markdown fetch
  - `tool:github/fetch_github_repo` — fetch public/private GitHub repo tree & files
- **Pre-seeded official platform MCPs & verified catalog (`https://mcp.kell.org.in/v1/tools/catalog?q=<query>&trust=verified`):** e.g. `tool:exa/web_search_exa`, `tool:exa/web_fetch_exa`, `tool:linear/list_issues`, `tool:notion/search`, `tool:stripe/list_invoices`, `tool:slack/search_messages`, `tool:supabase/execute_sql`, `tool:cloudflare/search_cloudflare_documentation`, `tool:figma/get_design_context`, `tool:composio/execute_action`.
- **Any brand-new custom tool / MCP / OpenAPI / REST / Async 202 endpoint:** Paste its live URL directly (`[tool][https://mcp.example.com/mcp]`) — Kell runs its 6-shape auto-probe (including OAuth 2.1 `401`/RFC 9728) + MCPTox semantic scan and auto-drafts it for 1-click verification in Studio (`+ Register & Verify` or `/account/tools`), or reference a registered handle `tool:<slug_or_id>/<action>`.
- **Rules:** Always include a concrete `- prompt:` describing what to query/pass. Third-party tool outputs are wrapped in `<tool_output trust="untrusted">`. Never put API keys or Bearer tokens in `procedure.md`. Never put `- needs:` on a `[tool]` step.

---

### D. Hosted Script Step (`- locator:` → Python / Shell / JS Sandbox)
Attach a public script URL via `- locator:`. Kell automatically resolves **GitHub blob**, **GitHub Gist**, **GitLab blob**, and **public Google Drive (`/file/d/<ID>/view`)** links to raw source bytes and executes them in an isolated Agent37 / Modal sandbox with all prior inputs on `stdin` as JSON.

```markdown
5. [Compute deterministic scores and compile PDF][model][auto]
   - prompt: Run score_and_compile.py on stdin JSON and return its stdout JSON and compiled PDFs in /out.
   - locator: https://raw.githubusercontent.com/org/repo/main/score_and_compile.py
   - network: deny-all
   - sandbox: modal
   - outputs: build_report_json
```

- **Supported runtimes:** `.py`, `.sh`, `.bash`, `.js`, `.mjs` (and Google Drive `.py` script links).
- **LaTeX compilation:** Scripts invoking `pdflatex` / `tectonic` / `xelatex` / `lualatex` automatically run on Modal's TeX Live image and capture files written to `/out/*`.
- **Network policies:** `deny-all` (default), `github` (GitHub hosts only), `public_only` (public internet; refused on `strict_zdr`).
- **Sandbox override (optional):** `agent37` | `modal` | `e2b` | `daytona`.

---

### E. Parallelism: Fork-Join Branches, Multi-Step Chains & Fan-Out Sweeps
Kell's Rust kernel executes parallel branches concurrently (`InvokeParallelBatch`, up to 8 concurrent steps per batch) with strict sibling isolation and automatic join barriers:

1. **Parallel sibling fork-join (`2a.`, `2b.` → `3.`):** Lettered steps sharing a stage number run concurrently and cannot read each other's unfinished outputs; the next numbered step (`3.`) waits for every `2*` branch to finish and receives all their outputs.
2. **Multi-step parallel pipelines (`2a.` → `2a.1.` beside `2b.` → `2b.1.` → `3.`):** Dotted sub-coordinates run sequentially *within* their branch (`2a.1` sees `2a`'s output) while staying concurrent with and isolated from sibling track `2b` / `2b.1` until the join barrier (`3.`).
3. **Parallel chunking for long deliverables:** Split large multi-chapter LaTeX or HTML documents across parallel siblings (`5a.` Sections 1–5, `5b.` Sections 6–10) to avoid single-turn truncation, then stitch/compile in Step `6.`.
4. **Declarative fan-out sweep (`- sweep:` + `{{item}}`):** Run any automated step in parallel over every element of an upstream JSON array, injecting each element as `{{item}}` and aggregating all results into `- outputs:`:

```markdown
3. [Fetch and summarize each competitor URL][model][auto]
   - sweep: $.competitor_urls
   - prompt: Analyze {{item}} and return positioning, pricing, and key differentiators as JSON.
   - outputs: competitor_cards_json
```

---

### F. Nested Way / Sub-Procedure (`[procedure]` / `[goal]`)
Invoke another approved Kell Way in its own child room and receive its outputs back:

```markdown
4. [Run live research brief Way][procedure][https://kell.org.in/way/<way_id>]
   - prompt: Delegate live web research and cited brief generation to the child Way.
   - outputs: nested_brief
```

---

## 4. Optional `## Example` Section (Concrete Sample Inputs)

Add `## Example` at the bottom of `procedure.md` with one realistic, non-secret sample value per Step 1 input so Kell's sample runner produces concrete preview outputs for `/way/<id>`:

```markdown
## Example
- Topic: Comparing vLLM vs SGLang throughput on H100 GPUs in 2026
- Audience: ML infrastructure engineering team
```

---

## 5. `goal.md` Syntax

```markdown
# Clear, Specific Way Title
Specializes: Deep Research

A concise 1–2 sentence description of the finished deliverable.

## Verify
1. [Verify deliverable is complete and non-empty][model][auto]
   - check: $.brief_html != ''
```

---

## 6. Machine-Readable Catalog Endpoints (No Auth Required)
- **Syntax & Discovery Index:** `https://www.kell.org.in/llms.txt` · `https://www.kell.org.in/syntax.md` · `https://www.kell.org.in/SKILL.md`
- **Callable Tool Catalog (Platform + Creator-Verified):** `https://mcp.kell.org.in/v1/tools/catalog?q=<query>&trust=all|platform|verified|zdr` (inspect Passport: `/v1/tools/catalog/<id>/inspect`)
- **Callable Model Catalog (`auto` + curated + Creator-Verified):** `https://mcp.kell.org.in/v1/models/catalog?q=<query>&trust=all|platform|verified|zdr` (inspect Passport: `/v1/models/catalog/<id>/inspect`)
