# Slice 13 — Agnostic Agent Harnesses (`[model][<model>][<harness>]`) & External Complex Agents (`[agent][<endpoint>]`)

> **Goal:** Make every Kell Way step **model-agnostic AND harness-agnostic**: a creator can pair *any* model (`auto`, `deepseek-v4-pro`, `glm-5.3`, or a custom `/account/models` endpoint) with *any* headless agent harness (`none`, `auto` → `pi`, `pi`, `opencode`, `dsh`, `claude-code`, `codex`, `openhands`) inside an isolated sandbox with Kell's MCP tools mounted — OR delegate an entire step to a creator's own external complex agent via `[agent][<endpoint>]` (A2A / HTTP).

---

## 1. Why Decouple Model × Harness × Sandbox?

Single-turn `[model]` steps cannot clone a GitHub repo, inspect files, run Python/LaTeX iteratively, or adapt web searches mid-step. At the same time, locking Kell to a single vendor harness (e.g., Claude Code only) breaks Kell's model-agnostic routing, cost caps, and zero-retention guarantees.

In Kell's 3-layer stack:
$$\text{Kell HTN Kernel (Orchestration, Escrow, HITL, Parallelism)} \longrightarrow \text{Selectable Headless Harness (Pi / OpenCode / dsh / ...)} \longrightarrow \text{MicroVM Sandbox (Modal / Agent37 / E2B) + Kell MCP Bridge}$$

| Harness | Core Design | Best For | Default in Kell? |
| :--- | :--- | :--- | :--- |
| **`none`** *(default when omitted)* | Single-turn completion | Fast, cheap synthesis, classification, formatting | Default when no harness is specified |
| **`pi`** (`@mariozechner/pi-coding-agent`) | Minimalist 4-tool core (`read`, `write`, `edit`, `bash`), tiny prompt, model-agnostic, headless JSON/RPC, TS extensions | Lowest token overhead, predictable trajectories, clean embedding | **Default when `harness: auto`** |
| **`opencode`** (`opencode run`) | Batteries-included (10+ tools, LSP, native MCP, sub-agents), 75+ providers | Complex multi-file codebases and built-in MCP workflows | Selectable |
| **`dsh`** (DeepSeek Harness) | Cordis plugin architecture, `--profile headless`, minimal mode | DeepSeek V4 / V4-Flash native tool-calling loops | Selectable |
| **`kell-loop`** *(built-in zero-install fallback)* | Pure-Python ReAct loop (`bash`, `read`, `write`, `edit`, `web_search`, `web_fetch`) using Kell's `/v1/chat/completions` | Zero cold-start install time on any Python sandbox (Agent37 / Modal) | Automatic fallback if CLI binary isn't cached |
| **`claude-code`** / **`codex`** / **`openhands`** | Frontier vendor / SWE harnesses | BYO-key power users or ACP-compatible SWE jobs | Selectable |

---

## 2. Syntax (`procedure.md`)

### A. Agnostic Model + Optional Harness
Both 4-bracket shorthand and indented `- harness:` property are supported (100% backward compatible):

```markdown
2. [Inspect repo, gather literature & compile LaTeX][model][auto][pi]
   - prompt: Clone the user's GitHub repo, read its experiments, search related papers via Kell Web/Exa, and compile main.tex into /out/paper.pdf.
   - network: public_only
   - outputs: paper_build_json
```

Equivalent 3-bracket form:
```markdown
2. [Inspect repo, gather literature & compile LaTeX][model][deepseek-v4-pro]
   - harness: dsh
   - network: github
   - prompt: ...
```

### B. External Complex Agent (`[agent][<endpoint>]`)
Delegate a step to an external autonomous agent (with its own complex harness, memory, and tools) speaking **A2A** (`/.well-known/agent-card.json` → `tasks/send`) or **HTTPS JSON**:

```markdown
3. [Run specialist due-diligence agent][agent][https://agent.example.com/a2a]
   - prompt: Perform full technical due diligence on the target repo and market brief.
   - outputs: diligence_report_md
```

---

## 3. Security, Billing & Sandbox Invariants

1. **All LLM turns route back through Kell's metered gateway:** Inside the sandbox, the harness receives `OPENAI_BASE_URL=https://mcp.kell.org.in/v1` (or the run's scoped `/v1/runs/{run_id}/chat/completions`) and a run-scoped bearer token — **never** raw provider API keys. Kell enforces `max_cost_inr`, `max_turns`, and `strict_zdr` on every turn.
2. **Kell MCP Bridge inside the sandbox:** Harnesses mount `https://mcp.kell.org.in/mcp` using the same scoped run token so the agent can call `web_search`, `web_fetch`, `web_search_exa`, `fetch_github_repo`, or any registered MCP tool without secrets entering the container.
3. **Network & ZDR enforcement:** Default `network: deny-all`; `github` allows only the 4 GitHub hosts; `public_only` is refused on `strict_zdr` Ways (`403 ZDR_EGRESS_FORBIDDEN`).
4. **Artifact capture:** Any files written to `/out/*` (compiled PDFs, charts, HTML decks) are returned in `artifacts` and opened directly in Kell's Canvas.
5. **External `[agent]` calls:** Every external agent URL passes `url_guard.check_endpoint` with `follow_redirects=False` and optional sealed credentials from `tool_credentials`.

---

## 4. Implementation Plan (Horizontal Slices)

- **13.1 — Backend Harness Registry & `/internal/sandbox/agent` (`agent_harnesses.py`, `internal_sandbox.py`):**
  - Registry of harnesses (`pi`, `opencode`, `dsh`, `kell-loop`, `claude-code`, `codex`, `openhands`) with `auto` → `pi` (falling back to zero-install `kell-loop` when needed).
  - `POST /internal/sandbox/agent` runs the selected harness inside Modal/Agent37 with `OPENAI_BASE_URL` pointed at Kell's gateway and collects `/out/*` artifacts.
  - A2A `tasks/send` + JSON POST dispatcher for `[agent][<endpoint>]`.
- **13.2 — Parser, Intake & Kernel Compiler (`intake.py`, `room_runs.py`):**
  - Accept `harness` on `Step` and `[agent][<endpoint>]` steps cleanly.
- **13.3 — Creator Studio & Docs (`studio-markdown.ts`, `submissions-api.ts`, `SubmitWay.tsx`, `syntax.md`):**
  - Parse/serialize `[Title][model][<model>][<harness>]`, `- harness:`, and `[Title][agent][<endpoint>]`.
  - Add compact **Harness** selector in Guided Mode step options.
