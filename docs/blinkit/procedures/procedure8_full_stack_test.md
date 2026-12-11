# Full-Stack Technical Benchmark & Executive Dossier (E2E Stack Test)

End-to-end verification Way exercising Kell's full execution stack in one run: multimodal `(image)` + file intake, parallel fork-join tool execution (`2a` keyless `Kell Web` + `2b` `Exa MCP`), keyless `web_fetch`, vision synthesis, parallel dual-format deliverables (`5a` interactive HTML deck + `5b` LaTeX Beamer/report), a trailing rigor audit (verifying Sample Run Canvas prioritizes the primary deliverable over the audit), and `## Example` sample inputs.

Specializes: Live Technical Research
Visibility: public
Pricing: auto_paid
Data-Class: standard
Needs: Benchmark topic or systems question, Target audience (optional), Architecture diagram or screenshot (image, optional), Reference notes (file:.md,.txt,.pdf, optional)

## Steps

1. [Define benchmark scope and optional visual/doc context][human][human:self]
   - assignee: buyer
   - do: Enter the technical comparison or systems benchmark you want researched. Optionally attach an architecture diagram/screenshot or reference spec.
   - needs: Benchmark topic or systems question, Target audience (optional), Architecture diagram or screenshot (image, optional), Reference notes (file:.md,.txt,.pdf, optional)
   - outputs: benchmark_brief

2a. [Search public web via keyless Kell Web][tool][tool:web/web_search]
   - prompt: Search the public web for recent benchmarks, documentation, and production engineering write-ups on the user's benchmark topic. Return titles, URLs, and key snippets.
   - outputs: kell_web_results

2b. [Run semantic web search via Exa MCP][tool][tool:exa/web_search_exa]
   - prompt: Run a semantic search for authoritative papers, blog posts, and latency/throughput benchmarks answering the user's benchmark topic. Return cited highlights with URLs.
   - outputs: exa_web_results

3. [Fetch primary source page via keyless Kell Web][tool][tool:web/web_fetch]
   - prompt: Fetch the highest-signal primary documentation or benchmark URL discovered in Step 2a/2b into clean Markdown for exact numbers and architecture details.
   - outputs: primary_source_md

4. [Synthesize cross-source benchmark matrix and visual notes][model][auto]
   - prompt: Combine the user's benchmark scope, any attached diagram/image or reference notes, Step 2a (`kell_web_results`), Step 2b (`exa_web_results`), and Step 3 (`primary_source_md`). Produce a structured JSON object (`benchmark_matrix_json`) with: `summary`, `compared_systems[]` (name, strengths, trade-offs, quantitative metrics with exact source URLs), `diagram_observations` (if an image was uploaded, else null), and `citations[]`. Never invent numbers or URLs.
   - group: synthesis
   - outputs: benchmark_matrix_json
   - check: $.benchmark_matrix_json != ''

5a. [Generate standalone interactive HTML executive deck][model][auto]
   - prompt: Using `benchmark_matrix_json`, build a complete, zero-dependency, single-file 8-slide HTML executive presentation (`executive_deck.html`). Requirements: inline CSS + vanilla JS only, editorial light palette via `:root` variables, 16:9 viewport-fitted slides (`100dvh`, `overflow: hidden`), `clamp()` typography, keyboard (`ArrowLeft`, `ArrowRight`, `Space`) + Prev/Next controls, slide counter, top progress bar, `@media print` 1-slide-per-page rules, and real clickable citations from `benchmark_matrix_json`. Return ONLY the complete `<!DOCTYPE html>...</html>` document.
   - group: deliverables
   - outputs: executive_deck_html
   - produces: executive_deck.html
   - check: $.executive_deck_html != ''

5b. [Generate publication-grade LaTeX technical report][model][auto]
   - prompt: Using `benchmark_matrix_json`, write a crisp, compilable LaTeX technical report (`benchmark_report.tex`) starting with `\documentclass[11pt,a4paper]{article}` and ending with `\end{document}`. Load `booktabs`, `amsmath`, `hyperref`, and `geometry`. Include an abstract, methodology, a clean `booktabs` comparison table (`\toprule/\midrule/\bottomrule`), key architectural trade-offs, and a cited references section using only real URLs from `benchmark_matrix_json`. Return ONLY valid raw LaTeX source.
   - group: deliverables
   - outputs: benchmark_report_tex
   - produces: benchmark_report.tex
   - check: $.benchmark_report_tex != ''

6. [Run rigor and citation audit on both deliverables][model][auto]
   - prompt: Audit `executive_deck_html` and `benchmark_report_tex` against `benchmark_matrix_json`. Verify every cited number and URL traces back to Steps 2a/2b/3, flag any unsupported claims or broken markup, and give a concise Pass/Needs-Revision verdict with 3–5 concrete improvement notes in Markdown.
   - outputs: rigor_audit_md
   - produces: rigor_audit.md
   - check: $.rigor_audit_md != ''

## Example
- Benchmark topic or systems question: Comparing vLLM vs SGLang throughput, TTFT, and KV-cache prefix reuse on H100 GPUs
- Target audience: ML infrastructure engineering leadership
