# Series A Technical, Security & Market Due Diligence Dossier
End-to-end Series A technical, offensive security, financial, and market diligence pipeline combining Hugging Face Inference models, Hinoki Offensive One, Claude Agent SDK, public remote MCP endpoints, parallel branches, fan-out sweeps, and HITL partner review into a compiled PDF IC Memo.
Specializes: Venture Due Diligence
Visibility: private
Pricing: auto_paid
Data-Class: standard
Inputs: Company name, GitHub repo URL, Staging URL, Pitch deck (file:.pdf,.md,.txt, optional), Customer ARR CSV (file:.csv,.txt, optional), Authorization confirmation

## Steps

1. [Collect diligence package and authorization][human][human:self]
   - assignee: buyer
   - do: Provide the target company name, public or authorized GitHub repo URL, live staging URL, pitch deck PDF, customer ARR cohort CSV, and explicit written authorization to audit.
   - inputs: Company name, GitHub repo URL, Staging URL, Pitch deck (file:.pdf,.md,.txt, optional), Customer ARR CSV (file:.csv,.txt, optional), Authorization confirmation
   - outputs: intake_package

2a. [Query DeepWiki MCP for repository architecture][tool][https://mcp.deepwiki.com/mcp::ask_question]
   - prompt: Ask DeepWiki to summarize the high-level architecture, core services, auth boundaries, and dependency footprint of GitHub repo URL.
   - outputs: deepwiki_arch_md

2b. [Search market and competitor news][tool][exa/web_search_exa]
   - prompt: Find recent funding rounds, customer reviews, pricing tiers, and top 6 direct competitors for Company name.
   - outputs: market_search_md

2c. [Verify edge and infra best practices via Cloudflare Docs MCP][tool][https://docs.mcp.cloudflare.com/mcp::search_cloudflare_documentation]
   - prompt: Retrieve current Cloudflare Workers, Zero Trust, and WAF security best practices relevant to Staging URL and Company name.
   - outputs: infra_docs_md

2d. [Resolve core framework documentation via Context7 MCP][tool][https://mcp.context7.com/mcp::resolve-library-id]
   - prompt: Resolve the primary web and backend framework library IDs referenced in deepwiki_arch_md and GitHub repo URL for version-accurate security auditing.
   - outputs: framework_docs_json

3. [Clone repository and map codebase in sandbox][model][auto][pi]
   - network: public_only
   - prompt: Clone GitHub repo URL into /home/node/work/repo, inspect package manifests, auth middleware, DB migrations, and state machines, and write /home/node/work/arch_map.md.
   - outputs: arch_map_md
   - check: $.arch_map_md != ''

4. [Compute ARR cohorts, NRR, and runway scenarios][model][auto][pi]
   - network: deny-all
   - prompt: Using Python in the sandbox, parse Customer ARR CSV, compute monthly cohorts, net dollar retention (NRR), logo churn, and 3 runway scenarios; write /home/node/work/cohorts.json and /out/nrr_summary.md.
   - outputs: cohorts_json, nrr_summary_md
   - check: $.cohorts_json != ''

5a. [Offensive security and state-machine audit][model][hinoki/hinoki-offensive][pi]
   - network: deny-all
   - prompt: Respecting Authorization confirmation strictly, audit /home/node/work/repo for authentication/authorization flaws, IDORs, injection, SSRF, and state-machine races. Separate confirmed findings (with file:line and reachability) from hypotheses. Write /home/node/work/security_findings.md and /home/node/work/security_scores.json.
   - outputs: security_findings_md, security_scores_json
   - check: $.security_findings_md != ''

5b. [Deep technical risk reasoning via Hugging Face DeepSeek-R1][model][https://router.huggingface.co/v1::deepseek-ai/DeepSeek-R1:fastest]
   - prompt: Analyze deepwiki_arch_md, arch_map_md, infra_docs_md, and cohorts_json to identify the top 5 architectural scalability bottlenecks and single points of failure. Return structured JSON with risk_score (0-100) and bottlenecks array.
   - outputs: hf_tech_risk_json
   - check: $.hf_tech_risk_json != ''

6. [Quantitative risk scoring stage][model][deepseek-v4.1-flash]
   - prompt: Combine cohorts_json, security_scores_json, and hf_tech_risk_json into a strict JSON risk_profile_json object containing overall_grade, security_risk, financial_risk, scalability_risk, and top_5_red_flags. Return raw JSON only.
   - outputs: risk_profile_json
   - check: $.risk_profile_json != ''

7. [Verify red flags and draft minimal patches via Claude Agent SDK][model][auto][claude-agent-sdk]
   - network: deny-all
   - prompt: Read risk_profile_json from Step 6 and security_findings.md in /home/node/work/; verify the top 5 high-severity findings directly against /home/node/work/repo, produce minimal patch diffs for each confirmed issue, and write /home/node/work/verified_patches.md.
   - outputs: verified_patches_md
   - check: $.verified_patches_md != ''

8. [Extract structured competitor list for parallel sweep][model][deepseek-v4.1-flash]
   - prompt: Parse market_search_md into a raw JSON object {"competitors": ["Comp1", "Comp2", ...]} with up to 5 direct competitors of Company name. Return raw JSON only.
   - outputs: competitors_json
   - check: $.competitors_json != ''

9. [Deep-dive each competitor pricing and positioning][model][auto][pi]
   - sweep: $.competitors_json.competitors
   - network: public_only
   - prompt: Fetch live pricing tiers, positioning, and developer ecosystem strengths for {{item}} compared to Company name. Return a concise JSON summary.
   - outputs: competitor_sweep_json
   - check: $.competitor_sweep_json != ''

10. [Partner review of red flags and valuation assumptions][human][human:expert]
    - assignee: reviewer
    - do: Review cohorts_json, verified_patches_md, risk_profile_json, and competitor_sweep_json. Confirm or adjust the target valuation and key IC thesis focus areas before final memo synthesis.
    - inputs: Target valuation USD, Thesis focus (optional)
    - outputs: partner_steer

11. [Synthesize IC memo payload via Claude Agent SDK][model][auto][claude-agent-sdk]
    - network: deny-all
    - prompt: Combine partner_steer, verified_patches_md, cohorts_json, risk_profile_json, and competitor_sweep_json into a single structured /home/node/work/ic_draft.json with sections: executive_summary, market_landscape, technical_architecture, security_audit, financial_cohorts, and valuation_verdict.
    - outputs: ic_draft_json
    - check: $.ic_draft_json != ''

12. [Executive narrative polish via Hugging Face Llama-3.3-70B][model][https://router.huggingface.co/v1::meta-llama/Llama-3.3-70B-Instruct:fastest]
    - prompt: Transform ic_draft_json into crisp, partner-ready Investment Committee prose with clear bull/bear cases, quantified diligence conditions, and an explicit note that no automated scan proves absence of vulnerabilities. Return structured JSON ic_sections_json.
    - outputs: ic_sections_json
    - check: $.ic_sections_json != ''

13a. [Draft Executive and Market LaTeX chapters][model][deepseek-v4-pro]
    - prompt: Using ic_sections_json and competitor_sweep_json, write Chapters 1 and 2 (Executive Summary, Market & Competitor Matrix) in clean LaTeX. Escape special characters inside \texttt{...}.
    - outputs: chapters_1_2_tex
    - check: $.chapters_1_2_tex != ''

13b. [Draft Technical, Security, and Financial LaTeX chapters][model][hinoki/hinoki-offensive]
    - prompt: Using verified_patches_md, cohorts_json, and ic_sections_json, write Chapters 3 and 4 (Technical Architecture, Offensive Security Audit with file:line evidence, and Financial Cohorts) in clean LaTeX. Escape special characters inside \texttt{...}.
    - outputs: chapters_3_4_tex
    - check: $.chapters_3_4_tex != ''

14. [Compile PDF IC Memo and interactive HTML scorecard][model][auto][pi]
    - network: deny-all
    - prompt: Merge chapters_1_2_tex and chapters_3_4_tex into a complete LaTeX document, compile /out/ic_memo.pdf using pdflatex/tectonic, and generate a clean standalone /out/scorecard.html summarizing the risk_profile_json and valuation_verdict.
    - outputs: ic_memo_pdf, scorecard_html
    - produces: ic_memo.pdf
    - check: $.ic_memo_pdf != ''

15. [Final IC Memo verification audit][model][auto]
    - prompt: Audit the compiled deliverable metadata, ic_sections_json, and verified_patches_md to confirm: written authorization acknowledged, confirmed vs hypothesis findings separated, real citations present, financial cohorts grounded in Customer ARR CSV, and explicit non-guarantee security disclaimer included. Return JSON {"verified": true, "summary": "..."}.
    - outputs: final_verification_json
    - check: $.final_verification_json != ''

## Example
- Company name: Acme Cloud Workflows
- GitHub repo URL: https://github.com/vercel/next.js
- Staging URL: https://nextjs.org
- Pitch deck: Acme Cloud Workflows Series A Deck — $2.4M ARR, 132% NRR, 48 enterprise customers, seeking $12M at $60M pre-money valuation.
- Customer ARR CSV: customer_id,month,arr_usd\ncust_001,2026-01,45000\ncust_001,2026-06,58000\ncust_002,2026-01,32000\ncust_002,2026-06,36000\ncust_003,2026-03,60000\ncust_003,2026-06,72000
- Authorization confirmation: I confirm this is an authorized diligence review against public open-source code and synthetic sample cohort data only.
- Target valuation USD: 55000000
- Thesis focus: Verify enterprise security posture, NRR durability, and infrastructure scalability before term sheet.
