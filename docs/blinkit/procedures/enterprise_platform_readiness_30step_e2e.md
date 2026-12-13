# Enterprise Platform Readiness, Security & GTM Audit (30-Step Multi-Executor Suite)
Comprehensive 30-step enterprise readiness, offensive security, FinOps, compliance, and go-to-market audit exercising all executor permutations (human, Exa MCP, Keenable MCP, DeepWiki MCP, direct models, Pi CLI, Claude Agent SDK, Kell-Loop, parallel branches, fan-out sweeps, and HITL executive review).
Specializes: Enterprise Architecture & Security Audit
Visibility: private
Pricing: auto_paid
Data-Class: standard
Inputs: Company name, GitHub repo URL, Production URL, Authorization confirmation, Target segment (optional)

## Steps

1. [Collect enterprise audit package and authorization][human][human:self]
   - assignee: buyer
   - do: Provide the company name, public or authorized GitHub repository URL, production website URL, explicit written authorization to audit, and optional target enterprise segment.
   - inputs: Company name, GitHub repo URL, Production URL, Authorization confirmation, Target segment (optional)
   - outputs: intake_package

2a. [Search enterprise market and buyer landscape][tool][exa/web_search_exa]
   - prompt: Find enterprise buyer requirements, pricing benchmarks, and top 4 competitors for Company name in Target segment.
   - outputs: market_landscape_md

2b. [Search technical documentation and release history][tool][keenable/search_web_pages]
   - prompt: Find official documentation, security advisories, and recent release notes for Production URL and Company name.
   - outputs: docs_releases_md

2c. [Query DeepWiki MCP for repository architecture][tool][https://mcp.deepwiki.com/mcp::ask_question]
   - prompt: Summarize the repository architecture, runtime entrypoints, authentication boundaries, and core packages of GitHub repo URL.
   - outputs: deepwiki_arch_md

2d. [Draft initial threat-model hypotheses][model][glm-5.3-flash]
   - prompt: Based on Company name, GitHub repo URL, and Production URL, list the top 5 STRIDE threat-model hypotheses to test during the code audit. Return structured JSON.
   - outputs: threat_hypotheses_json

3. [Clone repository and map service boundaries in sandbox][model][auto][pi]
   - network: public_only
   - prompt: Clone or fetch GitHub repo URL into /home/node/work/repo, inspect package manifests and core server entrypoints, and write a concise architecture map to /out/service_map.md.
   - outputs: service_map_md

4. [Normalize architecture and dependency inventory][model][deepseek-v4.1-flash]
   - prompt: Combine deepwiki_arch_md and service_map_md into a strict JSON inventory of core components, runtime dependencies, and external trust boundaries. Return raw JSON only.
   - outputs: dep_inventory_json

5. [Verify authentication, RBAC, and secret handling][model][auto][claude-agent-sdk]
   - network: deny-all
   - prompt: Using dep_inventory_json and threat_hypotheses_json, audit /home/node/work/repo for authentication, authorization, and secret-handling controls. Write /out/auth_audit.md with concrete evidence.
   - outputs: auth_audit_md

6. [Offensive security and SSRF/injection audit][model][hinoki/hinoki-offensive][pi]
   - network: deny-all
   - prompt: Respecting Authorization confirmation strictly, audit /home/node/work/repo for SSRF, path traversal, injection, and header-spoofing risks. Write /out/offensive_audit.md separating confirmed findings from hypotheses.
   - outputs: offensive_audit_md

7. [Reconcile security findings into unified risk register][model][glm-5.3-flash]
   - prompt: Merge auth_audit_md and offensive_audit_md into a deduplicated JSON risk register with severity (critical/high/medium/low), evidence, and owner for each finding.
   - outputs: risk_register_json

8a. [Model SLA and latency budget in Python][model][auto][pi]
   - network: deny-all
   - prompt: Run a Python script in the sandbox to model 99.9% vs 99.95% SLA error budgets, p95 latency headroom, and failover RTO/RPO targets for Company name. Write /out/sla_model.json.
   - outputs: sla_model_json

8b. [Build SOC2 and ISO27001 control coverage matrix][model][auto][kell-loop]
   - network: deny-all
   - prompt: Using Python in the sandbox, map risk_register_json and auth_audit_md against SOC2 Trust Services Criteria (CC6, CC7, CC8) and write /out/soc2_matrix.json.
   - outputs: soc2_matrix_json

8c. [Analyze FinOps and enterprise unit economics][model][deepseek-v4.1-flash]
   - prompt: Based on dep_inventory_json and market_landscape_md, produce a structured JSON FinOps sensitivity model (gross margin at 10, 100, and 1000 enterprise tenants).
   - outputs: finops_model_json

9. [Draft concrete remediation patches for top findings][model][auto][claude-agent-sdk]
   - network: deny-all
   - prompt: Read risk_register_json and write concrete, minimal remediation patch guidance and regression tests for the top 3 findings into /out/remediation_patches.md.
   - outputs: remediation_patches_md

10. [Search CVE and security advisories for stack][tool][exa/web_search_exa]
    - prompt: Search recent CVEs, security advisories, and hardening bulletins affecting the core runtime stack of Company name and GitHub repo URL.
    - outputs: cve_search_md

11. [Map CVEs to repository dependency inventory][model][glm-5.3-flash]
    - prompt: Cross-reference cve_search_md against dep_inventory_json and produce a JSON applicability table indicating which CVEs apply, which are mitigated, and recommended upgrade targets.
    - outputs: cve_mapping_json

12. [Extract structured competitor list for parallel sweep][model][deepseek-v4.1-flash]
    - prompt: Parse market_landscape_md into a raw JSON object {"competitors": ["Comp1", "Comp2", "Comp3"]} with 3 direct competitors of Company name. Return raw JSON only.
    - outputs: competitors_json

13. [Parallel sweep of competitor enterprise tiers and SLAs][model][auto][pi]
    - sweep: $.competitors_json.competitors
    - network: public_only
    - prompt: Research enterprise pricing tiers, SOC2/HIPAA posture, and SLA commitments for {{item}} compared to Company name. Return a concise JSON summary.
    - outputs: competitor_sweep_json

14. [Synthesize competitive differentiation matrix][model][auto][claude-agent-sdk]
    - network: deny-all
    - prompt: Combine competitor_sweep_json, finops_model_json, and soc2_matrix_json into a structured competitive differentiation matrix and write /out/competitive_matrix.md.
    - outputs: competitive_matrix_md

15. [Draft enterprise procurement SIG-Lite security responses][model][glm-5.3-flash]
    - prompt: Using risk_register_json, soc2_matrix_json, and sla_model_json, draft concise, honest SIG-Lite enterprise security questionnaire responses in JSON format.
    - outputs: sig_lite_json

16a. [Look up compliance and data-residency benchmarks][tool][keenable/search_web_pages]
    - prompt: Find enterprise SaaS data-residency, GDPR, and SOC2 Type II buyer benchmarks relevant to Target segment and Company name.
    - outputs: compliance_benchmarks_md

16b. [Generate automated compliance readiness checklist][model][auto][pi]
    - network: deny-all
    - prompt: Using Python in the sandbox, combine soc2_matrix_json and sig_lite_json into an automated pre-audit compliance checklist written to /out/compliance_checklist.json.
    - outputs: compliance_checklist_json

17. [Compute composite enterprise readiness score][model][deepseek-v4.1-flash]
    - prompt: Synthesize risk_register_json, sla_model_json, soc2_matrix_json, cve_mapping_json, and compliance_checklist_json into a strict JSON readiness score (0-100) with subscores for security, reliability, compliance, and FinOps.
    - outputs: readiness_score_json

18. [Executive sign-off on remediation plan and GTM positioning][human][human:self]
    - assignee: buyer
    - do: Review the composite readiness score, top security findings, and competitive positioning. Approve or adjust priorities before final dossier generation.
    - outputs: exec_signoff_note

19. [Compile master enterprise readiness dossier JSON][model][auto][claude-agent-sdk]
    - network: deny-all
    - prompt: Incorporate exec_signoff_note with readiness_score_json, competitive_matrix_md, remediation_patches_md, and compliance_benchmarks_md into /out/master_dossier.json.
    - outputs: master_dossier_json

20. [Draft 90-day remediation and enterprise launch roadmap][model][glm-5.3-flash]
    - prompt: Based on master_dossier_json and exec_signoff_note, produce a phased 30/60/90-day engineering remediation and enterprise GTM launch roadmap in Markdown.
    - outputs: roadmap_90d_md

21. [Generate interactive HTML readiness scorecard][model][auto][pi]
    - network: deny-all
    - prompt: Using Python in the sandbox, generate a clean self-contained HTML readiness scorecard from readiness_score_json and roadmap_90d_md and save it to /out/readiness_scorecard.html.
    - outputs: readiness_scorecard_html

22a. [Draft Executive and Market LaTeX chapters][model][glm-5.3-flash]
    - prompt: Draft clean LaTeX Chapters 1 (Executive Summary & Readiness Score) and 2 (Market Positioning & FinOps) from master_dossier_json and competitive_matrix_md.
    - outputs: latex_ch1_ch2

22b. [Draft Security, Compliance, and Roadmap LaTeX chapters][model][deepseek-v4.1-flash]
    - prompt: Draft clean LaTeX Chapters 3 (Security & CVE Remediation) and 4 (Compliance Checklist & 90-Day Roadmap) from remediation_patches_md, cve_mapping_json, compliance_checklist_json, and roadmap_90d_md.
    - outputs: latex_ch3_ch4

23. [Final 30-step verification audit][model][glm-5.3-flash]
    - prompt: Audit the completed 30-step deliverable set (intake_package, readiness_score_json, exec_signoff_note, master_dossier_json, readiness_scorecard_html, latex_ch1_ch2, latex_ch3_ch4) against 5 criteria: (1) written authorization acknowledged, (2) security & CVE findings reconciled, (3) executive sign-off incorporated, (4) HTML scorecard generated, (5) LaTeX chapters complete. Return JSON {"verified": true/false, "summary": "...", "criteria": [...]}.
    - outputs: final_audit_json
