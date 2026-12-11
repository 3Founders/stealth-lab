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

### B. AI Model Step (`[model]`) — With Optional Headless Agent Harness
Use `auto` (Kell's default managed model; zero keys required) or a model ID from `https://mcp.kell.org.in/v1/models/catalog`.

To give a step an autonomous sandboxed coding/research loop (`bash`, `read`, `write`, `edit`, `git`, Kell MCP tools), add an optional **4th bracket** (`[<harness>]`) or `- harness:` property:

```markdown
2. [Inspect repo and compile PDF][model][auto][pi]
   - prompt: Clone the repo, read its experiments, search related papers, and compile /out/report.pdf.
   - network: public_only
   - group: synthesis
   - outputs: brief_html
   - produces: brief.html
   - check: $.brief_html != ''
```

- **Supported harnesses:** `none` (default single-turn), `auto` (resolves to `pi`), `pi` (minimalist 4-tool harness), `opencode`, `dsh` (DeepSeek Harness), `kell-loop` (zero-install pure-Python fallback), `claude-code`, `codex`, `openhands`.
- **Canvas rendering:** Markdown (`*_md`), standalone single-file HTML (`*_html`), LaTeX (`*_tex`), JSON (`*_json`), and CSV (`*_csv`) render natively in Kell's Canvas.
- **Long deliverables:** For large multi-chapter LaTeX or HTML documents (6+ sections), split synthesis across parallel branches (`6a.`, `6b.`) and merge/compile in a final step.
- **Rule:** Never put `- do:` on a `[model]` step. Single-turn `[model]` steps (without a harness) have no direct internet or shell access — add a `[tool]` step, hosted script, or `[<harness>]`.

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
- **Live catalog tools (`https://mcp.kell.org.in/v1/tools/catalog?q=<query>`):** e.g., `tool:exa/web_search_exa`, `tool:ai.exa/exa/web_fetch_exa`.
- **Custom registered tools:** `tool:<slug_or_id>/<action>` registered inline in Studio (**Probe & Register**) or `/account/tools` (supports Remote MCP, OpenAPI, Plain HTTPS REST/Webhooks, OAuth 2.1, `byo_only`, `per_call`, and `Async 202`).
- **Rules:** Always include a concrete `- prompt:` describing what to query/pass. Never put API keys or Bearer tokens in `procedure.md`. Never put `- needs:` on a `[tool]` step.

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

### E. Parallel Fan-Out Sweep (`- sweep:`)
Run any automated step in parallel over every element of an upstream JSON array, injecting each element as `{{item}}`:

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
- **Syntax & Discovery Index:** `https://kell.org.in/llms.txt`
- **Tool Catalog (20,000+ tools + published creator tools):** `https://mcp.kell.org.in/v1/tools/catalog?q=<query>`
- **Model Catalog (`auto` + curated models + public creator models):** `https://mcp.kell.org.in/v1/models/catalog?q=<query>`
