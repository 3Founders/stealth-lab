# Kell Platform Architecture & Authoring Reference (`docs/blinkit/maindocs.md`)

> Canonical reference for how **Goals**, **Ways (`goal.md` + `procedure.md`)**, **Step Locators (including `Skill / SKILL.md`)**, **MCP & HTTPS Tools**, **Sandboxes**, and **Settlements** fit together.
> Also see: [`overview.md`](./overview.md), [`slice10spec.md`](./slice10spec.md), [`docs/design.md`](../design.md), and live user docs at `/docs`.

---

## 1. Core Model: Goals First, Ways as Competing Procedures

1. **Goal (`goal.md`)** — The primary discovery unit and outcome contract. Buyers search for a **Goal** (and its `SPECIALIZES` sub-goals). `goal.md` defines the plain-English outcome and minimal objective floor invariants (`## Verify`).
2. **Way (`procedure.md`)** — A concrete, executable multi-step procedure that achieves a Goal. Every submitted Way must bind to a Goal (no standalone orphan `procedure.md`). Multiple creators can compete, fork, or specialize Ways under the same Goal (`Specializes: <Parent Goal>`).
3. **Open & Composable by Default** — Forked Ways sit beside the original; child sub-Ways (`goal:<slug>`) and upstream GitHub imports receive automatic read-graph attribution and royalty splits.

---

## 2. Step Types & Locators (`procedure.md`)

Every step in `## Steps` uses `N. [Step Title][kind][target]`:

| Step kind | Target | Purpose |
| :--- | :--- | :--- |
| **Buyer intake / self-step** | `[Title][human][human:self]` | Collect text or file inputs (`- needs:`) from the person running the Way. Never takes `- prompt:`. |
| **Expert review** | `[Title][human][human:expert]` | Route a human checkpoint to a specialist reviewer in `/review`. |
| **Model step** | `[Title][model][auto]` *(or pinned model id)* | Run an LLM step with `- prompt:`, optional `- group:`, `- outputs:`, and `- check:`. |
| **MCP / HTTPS tool** | `[Title][tool][tool://<reg>/<tool>]` | Invoke a pinned Remote MCP or HTTPS tool directly from the kernel (supports sync & `202` async jobs). |
| **Sub-Way (child room)** | `[Title][goal][goal:<slug>]` | Delegate a step to another reusable Way (cycle-checked, `depth <= 5`, proportional royalty split). |

### The 4 Step Locators on Automated Steps (`Link | Script | Tool / MCP | Skill`)

| Locator | Example | How it executes |
| :--- | :--- | :--- |
| **Link** | `https://example.com/spec` | Reference page read for the step. |
| **Script** | `https://raw.githubusercontent.com/.../run.py` | Executed in an isolated microVM sandbox (`agent37`, `modal`, `e2b`, or `daytona`) with per-step network policy (`deny-all` default, `github`, or `public_only` when not `strict_zdr`). |
| **Tool / MCP** | `tool://<registration>/<tool_name>` | Pinned Remote MCP or HTTPS tool (Exa, Parallel, Monid, GitHub MCP, Built-in GitHub Fetch, Slack, Linear, Notion, Google Drive, or custom). |
| **Skill (`SKILL.md`)** | `skill://bb:sha256/<digest>` or `https://raw.githubusercontent.com/.../SKILL.md` | **Step-level executor:** attaches a reusable `SKILL.md` (via URL or content-addressed upload) alongside an optional `runner`. |

---

## 3. `Skill (SKILL.md)` as a Step Executor

A `SKILL.md` is **not** a replacement for a Way (`goal.md` + `procedure.md`). Instead, a Way can invoke one or more `SKILL.md` files as **step executors** alongside models, scripts, and MCP tools:

```markdown
2. [Run codebase audit skill][model][auto]
   - locator: skill://bb:sha256/9f86d081...
   - runner: sandbox_opencode
   - prompt: Focus on auth boundaries and state transitions in the fetched repo.
   - outputs: audit_html
   - check: $.audit_html != ''
```

### Supported Skill Runners
1. **`model` (default):** Injects the parsed `SKILL.md` instructions into the step's system prompt, auto-wires any MCP tools declared in its YAML frontmatter (`tools:` / `allowed-tools:`), and runs on the step's `auto` or pinned model.
2. **`sandbox_opencode` / `sandbox_openhands` (MIT open-source harnesses):** Mounts the `SKILL.md` and run workspace files inside an isolated sandbox container and executes headlessly, routing LLM calls through Kell's `/v1/chat/completions` for metering, escrow, and ZDR compliance.
3. **`byo_cli` (optional BYO-key only):** Runs an unmodified official CLI (e.g., Claude Code or Codex CLI) strictly with the buyer's own API key — never pooled consumer OAuth subscriptions.

### Inputs, Outputs & Attribution
- **Inputs:** Step `- needs:` (text answers and uploaded files) flow directly into the skill's context/workspace identically to any other step.
- **Rich Outputs:** Steps can emit Markdown (`*_md`), self-contained interactive HTML reports/decks (`*_html`), JSON/SARIF (`*_json`), CSV (`*_csv`), PDF, images, or video — all rendered natively in Kell's Canvas (`RunFilePanel`).
- **Attribution:** Skills referenced by GitHub URL or Kell `skill://<id>` carry upstream attribution just like GitHub imports and child `goal:` steps.

---

## 4. Verification, Anti-Goodhart Ranking & Economics

- **`goal.md` (`## Verify`)** enforces objective minimum invariants (schema, non-empty deliverables, groundedness, math/code checks) to gate escrow release.
- **Anti-Goodhart Ranking:** Ways competing under the same Goal are ranked by real buyer outcomes (repeat runs, low redo/edit rate, low refund rate, verified reviews, and shadow-replay / pairwise preference) rather than static rubric scores alone.
- **Settlements:** Paid runs use measured pricing + escrow + automatic rollback refunds + monthly reconciled creator settlements (7-way splits across authors, upstream repos/skills, models, tools, and reviewers); free runs can be supported by contextual sponsorships (`ADS_ENABLED=on`).
