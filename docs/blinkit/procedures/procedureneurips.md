# Create a Research Report in NeurIPS Format
Generates a complete, publication-grade NeurIPS-format LaTeX research paper and a strict NeurIPS reviewer audit from your project notes, experiment results, and live literature search.
Specializes: Academic & ML Research Writing
Visibility: public
Pricing: auto_paid
Data-Class: standard
Needs: Research topic and core contribution, Experiment notes or results (optional), GitHub repository URL (optional), Author names and affiliation (optional)

## Steps
1. [Provide research topic, experiment notes, and project context][human][human:self]
   - assignee: buyer
   - do: Enter your research topic and core contribution. Attach any experiment logs, results tables, or draft notes (Markdown, PDF, TXT, CSV, or JSON), and optionally provide a GitHub repository URL and author names/affiliations.
   - needs: Research topic and core contribution, Experiment notes or results (file:.md,.txt,.pdf,.csv,.json, optional), GitHub repository URL (optional), Author names and affiliation (optional)
   - outputs: project_inputs
   - ttl: 24h
2a. [Fetch GitHub repository tree, README, and key experiment files][tool][tool:web/web_fetch]
   - prompt: Fetch the user's GitHub repository URL from project_inputs (directory tree, README, report/summary docs, and core algorithm/benchmark scripts) into clean Markdown so all downstream steps have full code and experiment context.
   - outputs: repo_context_md
2b. [Search latest NeurIPS 2026 formatting & checklist guidelines][tool][tool:web/web_search]
   - prompt: Search for the latest NeurIPS 2026 formatting instructions, page limits, and Paper Checklist requirements.
   - outputs: neurips_guidelines_md
3. [Search domain-specific peer-reviewed literature via Exa MCP][tool][tool:exa/web_search_exa]
   - prompt: Using the exact technical domain, algorithms, datasets, and benchmarks found in project_inputs and repo_context_md, search for 10–15 authoritative peer-reviewed papers (NeurIPS, ICML, ICLR, arXiv) directly relevant to this research topic. Return exact titles, authors, venues, years, quantitative baselines, limitations, and URLs.
   - outputs: literature_sources
4. [Write 5-part introduction and exhaustive literature review][model][auto][pi]
   - prompt: Using project_inputs, repo_context_md, and literature_sources, write an exhaustive, cited 1,000–1,500 word Research Article Introduction and Related Work section in Markdown. Structure the Introduction strictly around these 5 components: (1) What is the problem? (2) How are people currently trying to solve it? (3) What are the concrete issues/limitations with current approaches? (4) What do we propose (grounded in the actual files, algorithms, and metrics in repo_context_md)? (5) What are the large-scale implications of our solution? Cite only real papers from literature_sources with author/year and URL; never fabricate citations.
   - group: drafting
   - outputs: literature_review_md
   - produces: literature_review.md
   - check: $.literature_review_md != ''
5. [Draft 4-part NeurIPS abstract][model][auto]
   - prompt: Using project_inputs, repo_context_md, and literature_review_md, write a crisp, high-impact NeurIPS abstract (150–250 words) strictly structured into four parts (without section headers inside the paragraph): (1) Large-scale problem; (2) Specific challenge; (3) Specific merits and details of our approach (grounded in repo_context_md and project_inputs); (4) Wider implications. Never invent experimental numbers not present in project_inputs or repo_context_md.
   - group: drafting
   - outputs: abstract_md
   - check: $.abstract_md != ''
6. [Compose complete NeurIPS-format LaTeX manuscript][model][auto]
   - prompt: Using project_inputs, repo_context_md, neurips_guidelines_md, literature_sources, literature_review_md, and abstract_md, write a complete, compilable NeurIPS-format LaTeX manuscript starting with \documentclass{article} and ending with \end{document}. Include standard NeurIPS structure: title, authors/affiliations (or Anonymous Author(s) for double-blind review if omitted), \begin{abstract}...\end{abstract}, 1. Introduction, 2. Related Work, 3. Method, 4. Experiments (datasets, baselines, metrics, ablations, tables grounded strictly in project_inputs and repo_context_md), 5. Limitations & Broader Impact, 6. Conclusion, References (in \begin{thebibliography} using only verified citations from literature_sources), and the NeurIPS Paper Checklist. Output ONLY raw compilable LaTeX.
   - group: manuscript
   - outputs: paper_tex
   - produces: paper.tex
   - check: $.paper_tex != ''
7. [Run strict NeurIPS meta-reviewer audit][model][auto]
   - prompt: Act as a harsh, senior NeurIPS Area Chair and reviewer evaluating paper_tex against NeurIPS acceptance standards (soundness, novelty, empirical rigor, ablations, statistical significance, reproducibility, clarity, and formatting/checklist compliance). Produce a structured Markdown review containing: (1) Exactly 10 concrete faults ranked from most fatal to least fatal — for each fault, quote or cite the specific section, state a percentage chance (0–100%) that this fault alone would cause rejection, and give an actionable fix; (2) Missing experiments or ablations required to push the paper above the acceptance bar; (3) Final Verdict (Strong Accept / Weak Accept / Borderline / Weak Reject / Strong Reject) and overall Percentage Chance of Acceptance at NeurIPS.
   - group: review
   - outputs: neurips_review_md
   - produces: neurips_review.md
   - check: $.neurips_review_md != ''

## Example
- Research topic and core contribution: Sparse block-recurrent attention for 1M-token code retrieval that cuts KV-cache memory by 68% with <0.4% Recall@10 drop on RepoBench
- Author names and affiliation: Anonymous Author(s)

