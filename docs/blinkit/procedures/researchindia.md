# Composability-Bounded Industry Pain Points & Founder Playbook (India → Global)

*Prepared for an IISc + IIT Bombay final-year founding duo building **Kell** (Services as Code / `htn-kernel`).*
*Date: December 2026*

---

## 1. Executive Summary: Why Composability Is the Real Enterprise AI Bottleneck

Most AI startups today fail at the **Pilot-to-Production Chasm**—not because base LLMs are too weak, but because real enterprise services are **bounded by composability**:

1. **The Multiplicative Error Trap (Lusser's Law):** If a single probabilistic LLM step succeeds 95% of the time, a 10-step workflow succeeds only $0.95^{10} \approx 59.9\%$ of the time, and a 20-step workflow drops to $0.95^{20} \approx 35.8\%$. Worse, enterprise workflows suffer from **soft failures**—grammatically polished, authoritative-looking outputs containing silent upstream hallucinations that downstream steps treat as ground truth.
2. **Compositional Policy Violations (CPVs):** Recent enterprise AI governance research highlights that even when every individual step passes its local guardrail, the *composed end-to-end sequence* can still violate institutional, security, or regulatory policy (e.g., untrusted scraped text silently tainting a committed database/API action, or cumulative financial/clinical drift).
3. **Why Zapier, n8n, and Single-Agent Loops Hit a Wall:**
   - **Implicit state bloat:** Passing flat JSON blobs between nodes breaks down in non-linear, multi-turn workflows with artifacts (PDFs, codebases, LaTeX, CSVs).
   - **Standing, broad-access credentials:** Workspace-level API keys give any agent node full permissions rather than per-run, least-privilege tokens.
   - **No deterministic verification or provenance:** Visual builders log *"Node X ran"*, not *"which exact commit/file:line/raw source justified Claim Y"* (violating audit standards like SOC 2 and FDA/EMA ALCOA+).
   - **Single-model homogeneity:** Real work requires composing **heterogeneous specialists** (e.g., an offensive security model like Hinoki + an adversarial code verifier like Claude Agent SDK + deterministic Python/sandbox execution + MCP tools + mandatory human sign-off gates).

**Kell's architectural wedge:** Your Rust `htn-kernel` already solves these exact composability walls via a content-addressed blackboard & commit log, FIDES information-flow control (taint tracking preventing `UNTRUSTED → commit`), short-lived HMAC `krt1.*` least-privilege run tokens, isolated warm sandboxes, heterogeneous specialist routing, and first-class HITL gates.

---

## 2. How Paras Chopra & AIBoomi (SaaSBoomi) / Upekkha Say to Find Problems

### A. Paras Chopra (Wingify / Lossfunk — *Inverted Passion*)
Across *Inverted Passion* (`invertedpassion.com`), *Mental Models for Startup Founders*, and his current work leading the AI research lab **Lossfunk**, Paras Chopra's problem-finding framework boils down to four strict rules:

1. **Hunt for Anomalies, Not "Unique Ideas":** Stop brainstorming clever startup ideas in a room. Look for *anomalies*—painful, expensive workarounds that professionals accept as *"just the way things are"* because no tool could compose the workflow before.
2. **Be in the "Desire Market," Not the "Solutions Market":** Founders with strong technical infrastructure (like an HTN compiler/runtime) are at high risk of falling in love with their solution and hunting for a nail. Evidence of real desire lives in **existing behavior and existing budget spend**, never in polite interview compliments.
3. **Compress Existing Spend Instead of Inventing New Habits:** The fastest path to revenue is taking a high-friction workflow that companies *already pay humans or agencies significant money to do* and making it 10× faster, cheaper, or more auditable.
4. **The Lossfunk Frontier-AI Lens:** Don't build thin prompt wrappers that get wiped out by the next frontier model release. Target the **structural reliability gaps** preventing autonomous agents from executing real multi-step economic tasks end-to-end.

### B. AIBoomi (formerly SaaSBoomi), Upekkha & Foundation Capital ("Service as Software")
India's flagship B2B/AI founder communities—**AIBoomi** (rebranded from SaaSBoomi to reflect the AI-native shift) and **Upekkha** (led by Prasanna Krishnamoorthy)—converge with Foundation Capital's **"Service as Software"** thesis on four execution rules for India-to-Global founders:

1. **Sell Guaranteed Outcomes, Not Seat-Tax Dashboards:** Enterprises are suffering from "seat-tax" fatigue. Instead of selling another SaaS dashboard for humans to click around in, sell **completed, verified outcomes** (outcome-based or per-deliverable pricing) that replace or 10× a human service function.
2. **India's "Great Inversion" — Audit BPOs, GCCs & Agencies:** Global enterprises outsource their messiest, multi-step cognitive workflows to India-based Global Capability Centers (GCCs), IT services firms, and boutique agencies. Shadowing those exact teams reveals where armies of analysts manually glue together PDFs, codebases, ERPs, and spreadsheets—the highest-signal map of Service-as-Software opportunities on earth.
3. **Go Deep, Not Wide (Verticalization First):** Horizontal "build any AI workflow" platforms struggle with retention and enterprise trust at seed stage. Winning Indian AI-native startups pick **one high-value vertical workflow**, embed deeply into its domain constraints and compliance requirements, and use their horizontal engine as an *internal unfair advantage* before ever opening it up as a platform.
4. **Validation, Governance & Auditability Are the New UX:** AIBoomi's enterprise studies (alongside EY India and Nasscom) show that fragmented data, missing deterministic guardrails, and un-auditable black boxes are what stall enterprise AI pilots. Making **provenance trails, deterministic checks, and HITL sign-off** visible in the product UI is what closes enterprise deals.

---

## 3. Top 8 Composability-Bounded Industry Pain Points Kell Can Solve

Each problem below was historically **impossible to automate end-to-end** because it requires composing *heterogeneous specialists + sandboxed code/math execution + external tool calls + strict data-privacy/IFC boundaries + mandatory human sign-off*.

| Rank | Industry Pain Point | Why It Was Bounded by Composability | Existing Spend / Pricing Anchor | Kell Executor Composition | IISc + IITB Fit |
|---|---|---|---|---|---|
| **1** | **Code-Grounded Security Audits, VAPT & SOC 2 / ISO 27001 Evidence Dossiers** | Scanners (Snyk/Semgrep) drown teams in false positives; single LLMs hallucinate `file:line` or miss cross-file auth/SSRF bugs. Needs sandboxed repo inspection + specialist offensive model + adversarial verifier + minimal patch diffs + CISO sign-off. | \$15K–\$50K per manual pentest/audit; \$2K–\$5K/run or \$1.5K–\$3K/mo continuous | `pi` (clone/map) → `hinoki/hinoki-offensive` (static review) → `claude-agent-sdk` (verify & patch) → `human` (CISO sign-off) → LaTeX/PDF report | **10/10** *(Already live-verified on Juice Shop, Axum, FastAPI)* |
| **2** | **VC / PE / M&A Technical, Financial & Security Due Diligence** | Requires fusing unstructured pitch decks, CSV cohort math (NRR/ARR/burn), live repo architecture & security review, competitor web sweeps, and a board-ready IC memo with zero hallucinated numbers. | \$25K–\$150K per M&A/PE tech DD; \$1K–\$5K per VC deal memo | `human` intake → MCP (`exa`, `keenable`, `deepwiki`) + `pi` (Python cohort math + repo map) + `hinoki` + `claude-agent-sdk` + `sweep` → `pdflatex` IC memo | **10/10** *(Already live-verified in 20-step & 30-step suites; viral VC distribution)* |
| **3** | **Enterprise Security Questionnaires (SIG-Lite / CAIQ / VSAQ) & Technical RFPs Grounded in Live Code** | Existing tools (Vanta/SafeBase/Loopio) only retrieve stale Q&A text. Accurate enterprise answers require checking *actual* current repo configs, infra Terraform, and SOC 2 policies, then routing risky claims to human approval. | 20–40 hrs of Solutions Engineer + Security Engineer time per enterprise deal (\$500–\$2K/mo SaaS) | Repo/infra sandbox check (`pi`/`claude-agent-sdk`) + policy doc lookup + FIDES IFC (no private code leak) + `human` approval gate → filled Excel/JSON/PDF | **9/10** *(Direct upsell from Wedge #1)* |
| **4** | **Legacy Codebase & Cloud Modernization Audits (Java/.NET/Monolith → Cloud-Native)** | Single coding agents break production when refactoring large repos. Needs dependency graph extraction, dead-code/CVE mapping, sandboxed build/test execution, incremental patch generation, and deterministic regression verification. | Multi-million \$ SI/GCC modernization contracts; \$5K–\$25K/repo audit | `pi` (AST/build/test in sandbox) → `claude-agent-sdk` (refactor + tests) → deterministic `pytest`/`cargo`/`mvn` check → `human` architect review | **9/10** *(Massive demand in Bangalore/Mumbai GCCs & Indian SIs)* |
| **5** | **Clinical Trial Regulatory Dossiers, Prior Auth & Pharmacovigilance Synthesis (ALCOA+)** | Regulated by FDA/EMA **ALCOA+** data integrity rules. Soft failures (misread lab unit at Step 2) cascade into rejected IND/CSR filings. Requires raw-blob provenance, deterministic cross-checks, and mandatory MD/regulatory HITL gates. | \$50K–\$300K per regulatory medical writing / CSR package (CROs & pharma GCCs) | Sealed PDF/EHR blobs (`bb:sha256`) + deterministic Python checks + multi-model consensus verification + mandatory `human` clinician gate + immutable commit log | **8/10** *(Strong IISc biotech/pharma & Bangalore/Hyderabad CRO access, slower sales cycle)* |
| **6** | **Semiconductor / Deep-Tech Patent Prior-Art, Claim Charting & Freedom-to-Operate (FTO)** | Requires composing patent database queries, arXiv/IEEE literature search, circuit/code/spec comparison, element-by-element claim mapping, and patent attorney sign-off without leaking confidential invention disclosures (`strict_zdr`). | \$10K–\$40K per FTO / invalidity search at IP law firms & deep-tech R&D teams | `strict_zdr` IFC isolation + MCP search + specialist reasoning + `sweep` over candidate patents + `human` IP counsel review → claim-chart PDF | **9/10** *(Unique IISc + IITB hardware/semiconductor/deep-tech credibility)* |
| **7** | **Cross-Border Tax, Transfer Pricing & Trade/Customs Compliance (India–US/EU)** | Messy invoices, inter-company agreements, and statutory rules that change frequently. Requires deterministic statutory calculation (Python), multi-document reconciliation, and mandatory CA/legal sign-off before filing. | \$5K–\$30K/yr per cross-border SaaS/export company (CAs, Big-4, FinTech CFOs) | Sealed PDF/CSV ingestion + Python tax/reconciliation engine + legal/policy check + `human` CA sign-off → filing-ready schedules | **7/10** *(Needs CA/tax domain co-design partner)* |
| **8** | **Complex Insurance Claims, Underwriting & Financial Chargeback Investigations** | High-volume, messy multi-modal evidence (PDF policies, photos, call logs, ERP ledgers) with strict coverage rules and fraud/exception escalation. | Billions in BPO labor (major Upekkha / Foundation Capital thesis) | Multi-modal extraction + deterministic policy-rule engine + `human` adjuster escalation for edge cases + full audit trail | **7/10** *(Huge TAM, requires deep vertical insurer access)* |

---

## 4. Your Unfair Advantage as an IISc + IIT Bombay Final-Year Duo

Being an **IISc + IIT Bombay final-year duo** is one of the strongest technical founder profiles in India—*if* you weaponize it correctly and avoid the classic academic-founder trap.

### What Your Profile Unlocks Immediately
1. **Deep Systems Credibility (Anti-Wrapper Signal):** Most student AI startups pitch thin wrappers around OpenAI APIs. You have a **Rust HTN-kernel**, **FIDES information-flow control**, **cryptographic `krt1.*` least-privilege run tokens**, and **multi-executor sandboxes**. When you pitch a Series A–C CTO, CISO, or technical VC, you immediately clear the *"can these founders actually build enterprise-grade infrastructure?"* bar.
2. **Dual Ecosystem Network (Bangalore + Mumbai + Silicon Valley):**
   - **IISc Bangalore (FSID — Foundation for Science, Innovation and Development):** Direct proximity to Bangalore's enterprise GCCs, deep-tech/cybersecurity/AI labs, AIBoomi headquarters, and Lossfunk's Bangalore community.
   - **IIT Bombay (SINE & Y-Point VC Fund + Alumni Mafia):** One of the densest alumni networks of US/India Series A–C CTOs, CISOs, and VC partners (Peak XV, Accel, Lightspeed, Elevation, Nexus). Warm alumni intros compress enterprise discovery from months to days.
3. **High-Leverage Non-Dilutive & Pre-Seed Programs Built for Your Exact Profile:**
   - **AIBoomi ONE / Demo Rooms / AI Bootcamps:** Peer feedback from Indian AI founders scaling \$100K–\$2M ARR globally.
   - **IITB SINE / Y-Point VC & IISc FSID:** Campus deep-tech grants, compute credits, and institutional backing.
   - **Accel Atoms (AI cohort), Peak XV Surge, Lightspeed Extreme Entrepreneurs, Lossfunk:** Active funds specifically backing technical Indian AI-infrastructure and Service-as-Software founders right out of top institutes.

### The #1 Trap to Avoid (Paras Chopra + AIBoomi Warning)
> **Do NOT pitch "Kell — a horizontal multi-agent HTN compiler" to your first 20 customers.**

Enterprises do not have a budget line item for *"composability compilers."* They have burning budgets for **passing SOC 2 to close a \$100K enterprise deal**, **getting a pre-Series-A security & architecture audit before a term sheet**, or **running technical + financial DD on 15 deals a month**.

**Keep Kell's horizontal `htn-kernel` as your secret factory, and sell ONE vertical "Service as Software" product externally first.**

---

## 5. Recommended Beachhead Strategy & 30-60-90 Day Playbook

### The Ideal Dual-Wedge Flywheel for Your Duo
- **Primary Wedge (Immediate Revenue + Already Proven Live):** **Code-Grounded Offensive/Defensive Security Audit & Enterprise Readiness Dossier**
  - *Buyer:* Series A–B startup CTOs / VP Engineering (especially US & India DevTools / SaaS selling upmarket into SOC 2 / enterprise buyers).
  - *Why it wins:* You already proved on live public repos that Hinoki + Claude Agent SDK + Pi catches real Critical/High vulnerabilities with exact `file:line` citations, filters false positives, drafts minimal patches, and compiles a board-ready report in <5 minutes.
  - *Pricing:* Start at **\$1,500–\$3,000 per deep audit** (or **\$2,000/mo** for continuous PR/release security + SIG-Lite enterprise readiness).
- **Distribution Flywheel Wedge:** **VC Technical + Security + Financial Due Diligence**
  - *Buyer:* Seed / Series A VC partners (IITB/IISc alumni at Indian & US funds).
  - *Why it's genius:* Every VC who runs Kell's DD Way on a deal introduces you to **10–20 portfolio CTOs** who immediately need your Primary Wedge (Security & Enterprise Readiness)!

### 30-60-90 Day Execution Plan
1. **Days 1–30 (Anomaly Hunting — Paras Chopra Method):**
   - Message **25 IITB + IISc alumni** (15 Series A–C CTOs/CISOs + 10 Seed/Series A VC partners). Don't pitch Kell; ask: *"What multi-step technical/security/DD deliverable did you last pay an agency, auditor, or senior engineer >20 hours to produce—and where did it still fall short?"*
   - Run **5 free "show, don't tell" audits** on their *public* repos or sanitized snapshots through Kell, and hand them the compiled PDF + verified patch diffs in 24 hours.
2. **Days 31–60 (First 5 Paid Design Partners — AIBoomi / Upekkha Method):**
   - Convert 3–5 design partners into paid monthly/per-audit contracts (\$1K–\$3K) with a clear SLA (e.g., *"verified security & SOC 2 readiness dossier + minimal patches in <1 hour per release"*).
   - Productize the exact friction they hit (GitHub App / private repo OAuth instead of manual tarballs, PR comment / Slack delivery, zero false-positive noise).
   - Apply to **AIBoomi Demo Rooms** and engage **IITB SINE / IISc FSID** for compute + enterprise GCC introductions.
3. **Days 61–90 (Repeatable Vertical Wedge → Platform Expansion):**
   - Publish 2–3 public benchmark case studies on X/Twitter & LinkedIn (e.g., *"How our multi-model static audit pipeline scored 9/9 precision on OWASP Juice Shop and filtered 4/11 false positives on Rust Axum in 4 minutes"* — high-signal technical content that attracts CTOs and VCs organically).
   - Once 10+ paying customers rely on the Security/DD vertical, let power users author custom internal Ways on the same `htn-kernel`—expanding naturally from a winning vertical Service-as-Software into the horizontal Services-as-Code platform.

---

## 6. Primary Sources & References

1. **Paras Chopra (*Inverted Passion* & Lossfunk):** Essays on finding startup anomalies, desire markets vs. solutions markets, *Mental Models for Startup Founders*, and autonomous AI agent friction (`invertedpassion.com`).
2. **AIBoomi (formerly SaaSBoomi):** *Service as Software* playbook, *AIBoomi Annual* takeaways on agent-ready systems & validation/auditability UX, *AIRadar* mapping of India's AI-native startups (`aiboomi.org`, `saasboomi.org`).
3. **Upekkha (Prasanna Krishnamoorthy) & Foundation Capital:** *Service as Software* ($4.6T services-to-software shift) and *AI SaaS India Opportunity* frameworks (`foundationcapital.com`, `upekkha.io`, `prasannais.com`).
4. **Enterprise Multi-Agent Reliability & Governance:** Lusser's Law / multiplicative error compounding in multi-step agents, **Compositional Policy Violations (CPVs)** (arXiv), FDA/EMA **ALCOA+** data integrity requirements, and architectural limits of Zapier/n8n for multi-agent orchestration (Composio, Trussed, n8n, ISACA, EY India, Nasscom).
5. **India Deep-Tech Campus & VC Ecosystem:** IISc FSID (`fsid-iisc.in`), IIT Bombay SINE & Y-Point VC Fund (`iitbombay.org`), Accel Atoms, and Peak XV Surge.
