# Full-Capability Edge-Case Torture Test (Parallel + Sweep + Vision + Script + Harness + HITL)

Comprehensive end-to-end test Way exercising every Kell runtime capability and edge case in a single procedure: multimodal `(image)` + optional file intake (including when optional inputs are omitted), fork-join parallel tool steps (`2a` keyless `Kell Web` + `2b` `Exa MCP`), declarative parallel `- sweep:` fan-out (`{{item}}`), a hosted Python script (`- locator:` → `[python]` sandbox), a model + headless harness step (`[model][auto][pi]`), mid-run human checkpoint, parallel dual-format deliverables (`7a` interactive HTML + `7b` LaTeX Beamer), a trailing QA/rigor audit (testing primary deliverable selection on `/way/[id]`), and `## Example` sample inputs.

Specializes: Live Technical Research
Visibility: public
Pricing: auto_paid
Data-Class: standard
Needs: Research question, Candidate URLs or sub-topics (comma-separated), Architecture screenshot (image, optional), Extra notes (file:.md,.txt,.pdf,.csv,.json, optional)

## Steps

1. [Supply topic, sub-topics, and optional media/files][human][human:self]
   - assignee: buyer
   - do: Enter a technical topic and 2–3 sub-topics to sweep in parallel. Optionally attach a screenshot/diagram or reference notes (tests both provided and omitted optional fields).
   - needs: Research question, Candidate sub-topics, Architecture screenshot (image, optional), Extra notes (file:.md,.txt,.pdf,.csv,.json, optional)
   - outputs: intake_bundle

2a. [Search public web via keyless Kell Web][tool][tool:web/web_search]
   - prompt: Search the public web for primary sources, docs, and benchmarks answering the user's research question. Return titles, URLs, and snippets.
   - outputs: kell_web_results

2b. [Run semantic web search via Exa MCP][tool][tool:exa/web_search_exa]
   - prompt: Run a semantic search for recent papers, architecture blogs, and benchmarks answering the user's research question. Return cited highlights with URLs.
   - outputs: exa_web_results

3. [Plan structured sub-queries for parallel sweep][model][auto]
   - prompt: From the user's research question, candidate sub-topics, Step 2a (`kell_web_results`), and Step 2b (`exa_web_results`), output ONLY a JSON array of 3 crisp sub-question strings (no prose) so Step 4 can fan out over them in parallel.
   - outputs: sweep_queries
   - check: $.sweep_queries != ''

4. [Analyze each sub-question in parallel sweep][model][auto]
   - sweep: $.sweep_queries
   - prompt: Answer this specific sub-question concisely in 3–5 cited bullet points using only verified facts from Steps 2a/2b and any uploaded screenshot or notes: {{item}}
   - outputs: sweep_findings_json
   - check: $.sweep_findings_json != ''

5. [Fetch primary source page via keyless Kell Web][tool][tool:web/web_fetch]
   - prompt: Fetch the highest-signal primary technical documentation or benchmark URL discovered in Steps 2a/2b into clean Markdown.
   - outputs: primary_source_md

6. [Confirm scope and headline angle before final deliverables][human][human:self]
   - assignee: buyer
   - do: Review the parallel sweep findings above. Confirm the headline takeaway (or add any correction) before generating the final HTML deck and LaTeX report.
   - needs: Confirmed headline takeaway, Corrections or emphasis (optional)
   - outputs: mid_run_approval

7a. [Build interactive HTML executive slide deck][model][auto][pi]
   - prompt: Using all verified findings and the confirmed headline takeaway, build a complete, zero-dependency, single-file 6-slide HTML executive presentation (`executive_deck.html`). Inline CSS + vanilla JS only, editorial light `:root` palette, 16:9 viewport-fitted slides, keyboard + Prev/Next navigation, `@media print` 1-slide-per-page rules, and real clickable citations. Return ONLY `<!DOCTYPE html>...</html>`.
   - group: deliverables
   - outputs: executive_deck_html
   - produces: executive_deck.html
   - check: $.executive_deck_html != ''

7b. [Build publication-grade LaTeX Beamer deck][model][auto]
   - prompt: Using the same verified findings and headline takeaway, write a complete, compilable 16:9 LaTeX Beamer deck (`presentation.tex`) using `\documentclass[aspectratio=169]{beamer}`, `\usetheme{metropolis}`, `booktabs`, and `amsmath`. Include a title frame, 4 content frames with citations, and 1 appendix frame. Return ONLY raw LaTeX from `\documentclass` to `\end{document}`.
   - group: deliverables
   - outputs: presentation_tex
   - produces: presentation.tex
   - check: $.presentation_tex != ''

8. [Run final rigor and citation audit][model][auto]
   - prompt: Cross-check `executive_deck_html` (7a) and `presentation_tex` (7b) against Steps 2a/2b/4. Flag any unsupported numbers, broken tags, or missing citations and give a concise Pass/Needs-Revision verdict in Markdown.
   - outputs: rigor_audit_md
   - produces: rigor_audit.md
   - check: $.rigor_audit_md != ''

## Example
- Research question: Comparing Firecracker microVMs vs gVisor containers for multi-tenant AI agent sandboxes in 2026
- Candidate sub-topics: Cold-start latency, Memory overhead & density, Syscall & kernel isolation security
