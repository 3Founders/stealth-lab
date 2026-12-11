# Executive Market Brief & Slide Deck (Nested Way Composition)

Demonstrates composable sub-procedures on Kell: takes a research question, invokes the approved **Live Web Research Brief via Exa MCP** Way as a child room (`db://procedures/0002529e-2c95-464a-8fce-e961cb690fee`), and transforms the child room's cited brief into an interactive 8-slide HTML executive presentation that opens directly in Canvas.

Specializes: Executive Research & Presentation
Visibility: public
Pricing: auto_paid
Data-Class: standard
Needs: Research question or topic, Target audience (optional)

## Steps

1. [Define topic and executive audience][human][human:self]
   - assignee: buyer
   - do: Enter the topic or market question to research, and optionally specify the audience (e.g., board, engineering leadership, investors).
   - needs: Research question or topic, Target audience (optional)
   - outputs: deck_request

2. [Run Live Web Research Brief via Exa MCP][procedure][db://procedures/0002529e-2c95-464a-8fce-e961cb690fee]
   - locator: db://procedures/0002529e-2c95-464a-8fce-e961cb690fee
   - prompt: Delegate live web research and cited brief generation to the approved Exa MCP research Way as a child room.
   - outputs: nested_research_brief

3. [Turn cited research brief into an interactive HTML slide deck][model][auto]
   - prompt: Using the topic, optional audience, and the cited research output returned by Step 2's child Way, build a complete, zero-dependency, single-file 8-slide HTML executive deck (`executive_deck.html`). Requirements: (1) Inline CSS + vanilla JS only (no CDN links). (2) Clean editorial light palette using `:root` variables, generous whitespace, 16:9 viewport-fitted slides (`100dvh`, `overflow: hidden`), `clamp()` typography. (3) Keyboard (`ArrowLeft`, `ArrowRight`, `Space`) + clickable Prev/Next controls, slide counter, top progress bar, and `@media print` 1-slide-per-page layout. (4) Preserve the real citations and URLs from Step 2 — never invent URLs. Return ONLY the complete `<!DOCTYPE html>...</html>` document.
   - outputs: executive_deck_html
   - produces: executive_deck.html
   - check: $.executive_deck_html != ''
