# Kell Procedure & Goal Syntax (`procedure.md` / `goal.md`)

Canonical authoring reference for Ways uploaded via Creator Studio (`/studio`).

---

## 1. `procedure.md` Structure

```markdown
# <Title of the Way>

<1–3 sentence description of what the Way produces and who it is for.>

Specializes: <Optional parent Goal name>
Visibility: public | private
Pricing: free | auto_paid
Data-Class: standard | strict_zdr
Inputs: <Comma-separated summary of Step 1 inputs>

## Steps

1. [<Step title>][human][human:self]
   - assignee: buyer
   - do: <Clear instructions for what the person enters or uploads.>
   - inputs: <Field label>, <File label> (file:.pdf,.csv,.md), <Optional field> (optional)
   - outputs: <output_key>

2. [<Step title>][tool][tool:<registration_id>/<tool_name>]
   - prompt: <What to search, fetch, or compute with this registered tool.>
   - outputs: <output_key>

3. [<Step title>][model][auto]
   - prompt: <Detailed instructions for the model. Refer to prior outputs by name.>
   - group: <optional_context_group>
   - outputs: <output_key>
   - produces: <filename.html | filename.tex | filename.md | filename.csv | filename.json>
   - check: $.<output_key> != ''
```

---

## 2. Step Types & Locators

| Step Type | Header Syntax | Notes |
|---|---|---|
| **Human intake / HITL checkpoint** | `1. [Title][human][human:self]` (or `[human:expert]`) | Include `- assignee: buyer` (or `reviewer`), `- do:`, `- inputs:`, and `- outputs:`. Add `(optional)` inside parentheses for any non-required input; add `(file:.pdf,.csv)` for file uploads (legacy `- needs:` is still accepted). |
| **Coding-Agent Q&A (CAitL)** | `3. [Title][human][human:coding_agent]` (or `[coding_agent][room:agent]`) | Include `- assignee: coding_agent` (agent-targeted, human may override) or `- assignee: human_or_agent` (either human or attached coding agent can answer). Human-only steps (`buyer` / `reviewer`) refuse coding-agent resumes (`403 HUMAN_APPROVAL_REQUIRED`). |
| **Model (LLM)** | `2. [Title][model][auto]` | Include `- prompt:`, `- outputs:`, optional `- produces: <file>` (HTML/LaTeX opens automatically in Canvas), optional `- group:`, and `- check:`. |
| **Registered Tool / MCP** | `3. [Title][tool][tool:<registration_id>/<tool_name>]` | Use `tool:<id>/<tool>` (single colon, no `//`; legacy `tool://` is still accepted for backwards compatibility). Always include `- prompt:` and `- outputs:`. Never put `- inputs:` (form fields) on a `[tool]` step. Never embed API keys — credentials live in the Tool Registry (`byo_only` tools prompt the buyer inline via OAuth or API key). |
| **Nested Way / Sub-Procedure** | `4. [Title][procedure][https://kell.org.in/proc/<id>]` | Invokes another approved Way as a child room (S10 §3.10). `kell-kernel` resolves the Way over its authenticated internal bridge so creator prompts stay private (`db:procedures/<id>` is also accepted). |

---

## 3. Registered Live Tools (Ready to Use Today)

* **Exa Web Search MCP (BYO Key / OAuth):**
  * `tool:01a26346-a0da-7559-97b6-be2c7352359b/web_search_exa`
  * `tool:01a26346-a0da-7559-97b6-be2c7352359b/web_fetch_exa`

---

## 4. `goal.md` Structure (Optional Companion)

```markdown
# <Exact same title as procedure.md>
Specializes: <Optional parent Goal name>

<1–2 sentence description of the verified outcome.>

## Verify
1. [Verify final deliverable is complete][model][auto]
   - check: $.brief_html != ''
```
