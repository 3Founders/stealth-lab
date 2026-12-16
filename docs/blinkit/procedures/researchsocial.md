# Composability-Bounded Problems: Blind-Spot Discovery & High-WTP Procedures to Build

> **Scope:** Pure problem-finding and demand mapping — identifying **immediate pain points and desires** that were previously **bounded by composability** (unsolvable by a single LLM prompt, Zapier/n8n, or monolithic SaaS) and that people scrolling **X/Twitter, Reddit, Hacker News, LinkedIn, or Instagram/YouTube** would pay for *on the spot* if they saw a real artifact. (GTM / distribution mechanics are intentionally left out for later.)

---

## 1. What "Composability-Bounded" Actually Means

Most "AI wrappers" fail because they wrap a single prompt around a single model. Conversely, most workflow tools (Zapier, Make, n8n, RPA) fail on real knowledge work because they are stateless, linear API pipes with no reasoning, no code execution sandbox, no security boundary, and no deliverable compiler.

A problem is **composability-bounded** when solving it reliably requires **crossing at least 3 of these 5 boundaries inside a single run**:

1. **Multi-modal execution boundary:** Live external web/API research (`MCP tools`) + deterministic computation/repo inspection (`sandbox` running Python/bash/linters/tests) + specialized model inference (`hinoki-offensive`, math/reasoning models, prose models) + compiled visual output (`LaTeX → PDF` + interactive HTML scorecard).
2. **Verification & reality-check boundary:** A single LLM prompt hallucinates file paths, URLs, math, and LaTeX syntax because it has no compiler or execution runtime checking its work. Composability lets Step N execute code/tests/compilers and feed real errors or verified artifacts into Step N+1.
3. **Fan-out / recursion boundary:** Real deliverables require auditing 10 competitors, 15 files, or 25 clauses in parallel (`- sweep:`) or invoking nested sub-procedures (`L1 → L2 → L3`) with strict per-branch budget caps and deterministic 3-way merge.
4. **Trust & security boundary (IFC / FIDES):** Real enterprise/founder work mixes **untrusted public data** (web pages, competitor sites, vendor PDFs, GitHub issues) with **sensitive private inputs** (source code, ARR cohorts, contracts). Single prompts suffer indirect prompt injection; Zapier has no taint tracking. Kell's FIDES/CaMeL integrity lattice (`TRUSTED` vs `UNTRUSTED`) + zero-key sandboxes (`krt1.*`) make crossing this boundary safe.
5. **Accountability / HITL boundary:** High-stakes work cannot be 100% blind autonomy. It requires pausing at exact decision/authorization checkpoints for human input, then resuming with full typed state (`bb:sha256/...` blackboard + `workspace_tree`).

### Why Existing Tools Hit a Wall

| Dimension | Single LLM (ChatGPT / Claude) | Zapier / n8n / RPA | Vertical SaaS | **Kell (Services as Code)** |
| :--- | :--- | :--- | :--- | :--- |
| **Multi-step state & verification** | Context dilution; hallucinated math/URLs; no compiler loop | Stateless flat JSON; breaks on unstructured PDFs/edge cases | Rigid, opinionated; forces CSV export to Excel | Typed blackboard + sandboxed code/test/LaTeX compiler loops |
| **Specialized models in one run** | 1 general model does everything poorly | Awkward bolt-on nodes; per-task cost explosion | Locked to vendor's single model | Mix `hinoki-offensive` + reasoning + prose + coding harnesses in 1 DAG |
| **Parallel fan-out & recursion** | Sequential, hits context limit | Fragile loops; no budget escrow | Rarely supported | Native `- sweep:`, parallel branches, 3-layer nested sub-procedures |
| **Untrusted data + private repo** | Vulnerable to indirect prompt injection | No information-flow control | Siloed to one data source | FIDES/CaMeL taint lattice + 2-zone IFC + zero-key sandboxes |
| **Final artifact quality** | Copy-paste markdown | Slack ping / Airtable row | Generic dashboard screenshot | Compiled board-ready LaTeX PDF + interactive HTML scorecard |

### The 4-Question "Composability Filter"
Before building any procedure, score it against these 4 questions. **If it scores < 3/4, it's a ChatGPT wrapper, not a Kell procedure:**
1. **Can a smart user get 80% of this with one Claude/ChatGPT prompt?** *(Must be NO — requires real code execution, live multi-source sweeps, specialized models, or compiled artifacts.)*
2. **Does it currently require gluing 3+ tools or hiring a $500–$5,000 specialist?** *(Must be YES.)*
3. **Is there a verifiable ground truth?** *(Code compiles, numbers reconcile, CVEs cite exact `file:line`, pricing quotes cite live URLs, PDF renders cleanly.)*
4. **Would someone pull out a credit card ($19–$299) *today* to fix this bleeding neck or unlock a deal?** *(Must be YES.)*

---

## 2. How to Find Composability Blind Spots (Problem-Finding Literature & Signals)

Instead of brainstorming "cool AI ideas," use four proven problem-finding frameworks adapted specifically for composability blind spots:

### A. Four Frameworks That Uncover Blind Spots

1. **Composability Schlep Blindness (Paul Graham)**
   - *Core idea:* People subconsciously filter out business ideas that involve tedious, multi-step, cross-system drudgery ("schleps"). Because builders suffer from schlep blindness, the highest-WTP workflows—the ugly 12-step processes spanning a repo, a CSV, 8 browser tabs, a compliance rubric, and a formatted PDF—remain completely unautomated.
   - *How to apply:* Ask *"What deliverable makes an expert groan 'ugh, that's going to take me 2 full days of gluing tools together'?"* That groan is the sound of a composability blind spot.

2. **Struggling Moments & Compensating Behaviors (Bob Moesta & Clayton Christensen — JTBD)**
   - *Core idea:* Demand is never created by features; it is created by a **Struggling Moment** (the exact event where the status quo becomes unacceptable: *"Our enterprise prospect just sent a 180-question SIG-Lite questionnaire and wants it by Friday"*). When no product fits, people invent **Compensating Behaviors** (exporting CSVs, stitching 4 SaaS tools with a 15-tab Excel sheet, hiring an Upwork freelancer to copy-paste between PDFs and spreadsheets).
   - *How to apply:* Ignore what people *say* they want. Hunt for ugly multi-tool workarounds people *already do* under deadline pressure.

3. **The Mom Test Filter (Rob Fitzpatrick)**
   - *Core idea:* Never ask *"Would you pay for an automated X?"* (people lie politely). Only trust evidence of **past spend, lost deals, or painful hours already burned**: *"When was the last time you had to produce X? How much did you pay / how many hours did it take / what broke?"*
   - *How to apply:* Every procedure you build should directly replace an existing line item (a $2,500 freelancer invoice, a $5,000 agency audit, or a weekend lost to manual glue work).

4. **Painkiller vs. Vitamin + The "Corporate-Card Impulse Threshold"**
   - *Core idea:* A $29/mo subscription ("vitamin") triggers subscription fatigue and procurement friction. A **$29–$299 one-off, high-stakes deliverable** ("painkiller") sits below the corporate-card / founder-impulse threshold—buyers purchase it in 60 seconds because a single catch or unlocked deal pays for it 50× over.

---

### B. The 6 Telltale Signals of a Composability Blind Spot

Whenever you see one of these 6 patterns in the wild, you have found a composability-bounded problem:

1. **The "$1,500–$10,000 Static PDF" Signal:** Boutique consultants, agencies, or lawyers charge thousands for a one-off PDF audit/memo/dossier because assembling it requires pulling data from 4–6 sources, running analysis, and typesetting a board-ready report.
2. **The "Spreadsheet-as-Glue" Signal:** A business runs a critical decision on a brittle multi-tab Excel/Google Sheet fed by manual CSV exports from Stripe, Shopify, GitHub, QuickBooks, or Jira.
3. **The "Code + Web + Math" Triangle:** Answering the question requires *simultaneously* inspecting a codebase/data file, checking live external docs/prices/regulations on the web, and running deterministic scripts to verify math or state. Single LLMs fail all three at once.
4. **The "N-Item Parallel Sweep" Signal:** The user has to do the exact same deep investigation across 10–30 items (10 competitors' pricing pages, 20 customer contracts, 15 vendor security policies, 25 prior-art patents) and synthesize them into one comparative matrix.
5. **The "Embarrassment / Deal-Blocker Deadline" Signal:** A high-stakes external deadline hits suddenly (Series A data room, SOC 2 audit, enterprise RFP, App Store rejection, investor board meeting, grant deadline, tax/audit notice). Urgency kills price sensitivity.
6. **The "Trust Deficit / Second-Pair-of-Eyes" Signal:** People *already tried* ChatGPT/Claude on the task and got burned by hallucinated citations, wrong math, or missed edge cases—so they now crave a **verifiable, file-and-line-cited, code-checked** output.

---

### C. Concrete Mining Playbook (Exact Queries to Harvest Blind Spots)

Run these searches weekly to surface real, live pain points people are actively bleeding over:

| Source | What It Reveals | Exact Search Queries |
| :--- | :--- | :--- |
| **Reddit** | Unfiltered compensating behaviors & deadline panic | `site:reddit.com "we still use excel for"`<br>`site:reddit.com "took me all weekend" (audit OR report OR spreadsheet)`<br>`site:reddit.com "paid $*" (audit OR review OR consultant) (worth it OR ripoff)`<br>`site:reddit.com "tired of copying and pasting"`<br>`site:reddit.com "is there a tool that" (pdf OR repo OR csv)` |
| **X / Twitter** | Real-time founder/builder desires & impulse WTP | `"I would pay" (audit OR report OR tool OR workflow)`<br>`"shut up and take my money" (tool OR AI OR script)`<br>`"anyone know a good" (freelancer OR agency OR consultant) (audit OR teardown OR review)`<br>`"spent 6 hours" (spreadsheet OR PDF OR compliance OR diligence)` |
| **Upwork / Fiverr** | Verified cash spend on manual human glue work | Search active jobs $250–$3,000 for: `"audit report"`, `"due diligence"`, `"competitor pricing matrix"`, `"contract redline"`, `"prior art search"`, `"RFP response"`, `"financial model audit"`, `"Shopify CRO audit"`, `"grant proposal"` |
| **G2 / Capterra** | Paying buyers hitting vertical SaaS walls | Filter 1–3 star reviews of category leaders for: `"export to Excel"`, `"have to manually"`, `"doesn't connect to"`, `"reporting is terrible"`, `"still need a consultant"` |

---

## 3. 16 Immediate, High-WTP Composability-Bounded Pain Points & Desires

Every item below passes the 4-question Composability Filter and maps to a **real struggling moment** where someone scrolling social media would pay **$19–$299 per run** immediately.

### Category I: Fear, Risk & Deal-Blocker Elimination (Highest Urgency)

#### 1. Pre-Enterprise / Pre-SOC2 Codebase & Security Readiness Audit
- **Struggling Moment:** A seed/Series A startup just got a $100k enterprise prospect asking for a pentest/security review or SOC 2 Type II readiness, or they just shipped fast with AI coding tools ("vibe-coded" SaaS) and are terrified of leaking user data / getting roasted on X.
- **Why Bounded by Composability:** Requires cloning the actual repo into a sandbox, running static analysis/dependency/CVE checks, feeding hot paths into an offensive security model (`hinoki/hinoki-offensive`), verifying findings against framework docs (`Context7`/`DeepWiki` MCP), and compiling a `file:line`-cited remediation PDF + executive scorecard—under strict IFC so untrusted web CVE feeds can't exfiltrate private code.
- **Status-Quo Cost → Impulse Price:** $5,000–$25,000 pentest / 3 weeks → **$49–$199/run**.
- **Scroll-Stopping Hook:** *"Paste your GitHub repo. Get a `file:line`-verified offensive security audit (SSRF, auth bypass, IDOR, header spoofing) + SOC 2 control mapping PDF in 12 minutes."*

#### 2. Enterprise Security Questionnaire (SIG-Lite / CAIQ / VSA) Auto-Completer with Codebase Evidence
- **Struggling Moment:** A founder or solutions engineer gets handed a 150-row Excel security questionnaire at 4 PM on a Thursday blocking a $60k deal.
- **Why Bounded by Composability:** ChatGPT guesses generic answers (which fail enterprise Infosec review). Real completion requires inspecting the actual repo + infra configs (`Terraform`, `Dockerfile`, `auth` middleware) in a sandbox, cross-checking SOC 2/ISO/NIST controls via web MCP, fanning out across all 150 questions in parallel (`- sweep:`), flagging true gaps for HITL sign-off, and outputting a filled CSV/Excel + evidence appendix PDF.
- **Status-Quo Cost → Impulse Price:** 2 full days of CTO time or $15k/yr Vanta/Loopio seat → **$79–$199/run**.
- **Scroll-Stopping Hook:** *"Drop your prospect's 150-question Excel security questionnaire + your repo. Get every row answered with exact `file:line` codebase proof + a gap-remediation checklist."*

#### 3. Cloud / AWS / Vercel / LLM Bill Forensic FinOps Audit
- **Struggling Moment:** A startup or indie hacker wakes up to a surprise $4,000 AWS/Supabase/Vercel/LLM bill and doesn't know which query, cron, egress loop, or uncached prompt caused it.
- **Why Bounded by Composability:** Requires ingesting billing CSVs + Terraform/infra/app repo in a sandbox, running Python cost-attribution + anomaly scripts, cross-referencing live cloud pricing docs via MCP, locating the exact offending code paths, and generating prioritized PR-ready diffs + savings projection PDF.
- **Status-Quo Cost → Impulse Price:** $2,000–$5,000 FinOps consultant or 20% of savings → **$49–$149/run**.
- **Scroll-Stopping Hook:** *"Upload your AWS/Vercel/OpenAI billing CSV + repo. Get the exact 5 code lines burning 70% of your cloud bill + ready-to-merge fixes."*

#### 4. Commercial Lease / SaaS MSA / Employment & SAFE Redline Dossier
- **Struggling Moment:** A founder, freelancer, or small-business owner is about to sign a 40-page enterprise MSA, commercial office lease, or investor SAFE/term sheet and doesn't want to spend $3,000 on a lawyer just to find the 5 toxic clauses.
- **Why Bounded by Composability:** Requires parsing the full PDF/DOCX into structured clauses in a sandbox, running parallel `- sweep:` risk checks against jurisdiction-specific statutory/market-standard benchmarks via web search MCP, cross-referencing defined terms across sections (where single prompts miss cross-clause traps), pausing for HITL negotiation priorities, and compiling a side-by-side redline table + fallback language PDF.
- **Status-Quo Cost → Impulse Price:** $1,500–$5,000 law firm review (5–10 days) → **$39–$99/run**.
- **Scroll-Stopping Hook:** *"Drop a 40-page enterprise MSA or SAFE. Get every non-standard indemnity, IP-grab, and auto-renewal trap with copy-paste fallback redlines in 8 minutes."*

---

### Category II: Money-on-the-Table & Revenue Unblocking (Direct ROI)

#### 5. Live Competitor Pricing, Positioning & Feature-Gap Teardown (10 Competitors in Parallel)
- **Struggling Moment:** A SaaS founder or PM is repricing their product, launching a new tier, or losing deals to 5–10 competitors and has 30 browser tabs open trying to compare hidden pricing tiers, G2 complaints, and changelogs.
- **Why Bounded by Composability:** Requires fanning out (`- sweep:`) across 10 competitor domains, scraping live pricing/docs/G2 reviews via MCP tools, running Python pricing-tier normalization and feature-matrix synthesis, and compiling an executive PDF + interactive HTML comparison scorecard.
- **Status-Quo Cost → Impulse Price:** $2,500–$5,000 strategy agency or 15 hours of PM work → **$29–$79/run**.
- **Scroll-Stopping Hook:** *"Enter your URL + 8 competitors. Get a live-scraped pricing matrix, G2 1-star complaint goldmine, and recommended pricing tiers as an interactive scorecard + PDF."*

#### 6. E-Commerce / Shopify Store Forensic Conversion, Speed & Unit-Economics Audit
- **Struggling Moment:** A DTC/Shopify owner is spending $10k/mo on Meta/TikTok ads, ROAS just tanked, and they don't know if it's mobile speed, checkout friction, broken pixels, or SKU-level margin bleed.
- **Why Bounded by Composability:** Combines live storefront inspection (HTTP headers, Core Web Vitals, PDP/checkout structure, ad-library competitor sweep via MCP) with sandboxed Python cohort/margin/SKU analysis on their Shopify order CSV, outputting a prioritized 30-day revenue-recovery PDF with before/after copy rewrites.
- **Status-Quo Cost → Impulse Price:** $500–$2,000 CRO agency teardown → **$39–$99/run**.
- **Scroll-Stopping Hook:** *"Drop your Shopify URL + last 90 days of orders CSV. Find the exact checkout leaks, dead SKUs, and ad-to-PDP mismatches costing you 15–30% of revenue."*

#### 7. Investor / VC Technical, Financial & Market Due Diligence Dossier (Already Proven in Kell!)
- **Struggling Moment:** An angel, micro-VC, or acquirer (MicroAcquire / Acquire.com buyer) is evaluating a $250k–$10M deal and has 48 hours before the IC call or LOI deadline.
- **Why Bounded by Composability:** Simultaneously inspects the target's GitHub repo (architecture + security via Hinoki), computes exact ARR/NRR/churn cohorts in Python from raw Stripe/CSV exports, sweeps 5–10 competitors live on the web, and compiles a 15-page IC-ready LaTeX PDF memo + risk scorecard.
- **Status-Quo Cost → Impulse Price:** $5,000–$25,000 technical + commercial DD → **$99–$299/run**.
- **Scroll-Stopping Hook:** *"Drop a startup's pitch deck, Stripe ARR CSV, and GitHub repo. Get a 16-page VC Investment Committee DD memo with verified cohort math and code-level red flags."*

#### 8. RFP / Government Tender / Non-Dilutive Grant (SBIR, YC, EU Horizon) Proposal Builder
- **Struggling Moment:** A startup, agency, or lab sees a $250k RFP or SBIR grant due in 72 hours with a 40-page rubric, mandatory compliance matrix, and strict budget-justification tables.
- **Why Bounded by Composability:** Ingests the RFP/grant solicitation PDF + company capability docs, extracts every rubric requirement into a typed checklist, runs web research for prior awarded grants/citations, computes compliant budget tables in Python, pauses for HITL founder sign-off on technical claims, and compiles a rubric-matched LaTeX/PDF submission package.
- **Status-Quo Cost → Impulse Price:** $3,000–$10,000 grant/RFP writer → **$79–$199/run**.
- **Scroll-Stopping Hook:** *"Upload the 50-page RFP/SBIR PDF + your company brief. Get a 100% rubric-mapped proposal, compliant budget math, and compliance matrix PDF ready to submit."*

#### 9. Real Estate / STR / Commercial Deal Underwriting & Comp Package
- **Struggling Moment:** A real estate investor or broker finds an off-market multifamily/Airbnb property and needs to verify rent comps, cap rate, DSCR, rehab sensitivity, and local zoning/STR regulations before another buyer submits an offer tonight.
- **Why Bounded by Composability:** Combines live web/MCP lookups (local STR ordinances, tax rates, neighborhood comps, crime/school/employment trends) with sandboxed Python DCF / sensitivity / debt-service modeling on the T12/rent-roll CSV, outputting a lender-ready PDF underwriting package.
- **Status-Quo Cost → Impulse Price:** $300–$1,500 analyst underwriting or 6 hours in Excel → **$29–$79/run**.
- **Scroll-Stopping Hook:** *"Drop the property address + T12/rent roll. Get a lender-ready underwriting PDF with live comp sweep, zoning/STR legality check, and 3-scenario IRR sensitivity."*

---

### Category III: Technical, IP & Academic Rigor (Zero-Tolerance for Hallucination)

#### 10. Patentability & Prior-Art Deep Search Dossier
- **Struggling Moment:** A hardware/AI founder or inventor wants to know if their idea is actually patentable (or infringes an existing patent) *before* spending $15,000 on a patent attorney.
- **Why Bounded by Composability:** Requires decomposing an invention disclosure into independent/dependent technical elements, fanning out parallel searches (`- sweep:`) across Google Patents, arXiv, GitHub, and IEEE/USPTO via MCP tools, mapping each claim element against real retrieved prior-art documents in a structured claim chart, and compiling an attorney-ready PDF.
- **Status-Quo Cost → Impulse Price:** $1,500–$3,500 patent search firm → **$49–$149/run**.
- **Scroll-Stopping Hook:** *"Describe your invention. Get a multi-database prior-art claim chart (patents + arXiv + GitHub) showing exactly what's novel vs. blocked before you pay a patent lawyer $15k."*

#### 11. Peer-Review / Rebuttal & Citation-Verified LaTeX Paper Audit (NeurIPS / ICML / arXiv)
- **Struggling Moment:** A PhD student, lab, or AI startup is 48 hours from a conference deadline (or just received harsh Reviewer 2 comments) and needs to verify every equation, check for missing related work, validate experiment tables against logs, and draft a crisp LaTeX rebuttal.
- **Why Bounded by Composability:** Parses `.tex` + experiment logs/code in a sandbox, runs Python to verify reported numbers/p-values/tables match raw logs, sweeps arXiv/Semantic Scholar via MCP to verify every citation actually exists and isn't misquoted, simulates 3 adversarial reviewers, and compiles a redlined PDF + rebuttal `.tex`.
- **Status-Quo Cost → Impulse Price:** Priceless (career/acceptance stakes) or $500–$1,500 editing service → **$19–$49/run**.
- **Scroll-Stopping Hook:** *"Upload your `.tex` + experiment logs. Catch hallucinated citations, table-vs-log math mismatches, and Reviewer 2 kill-shots before submission."*

#### 12. Open-Source / Dependency Upgrade & Breaking-Change Migration Blueprint
- **Struggling Moment:** An engineering team is stuck on Next.js 13, React 17, Python 3.9, or an EOL AWS SDK; every time they try to upgrade, 40 files break and no single coding agent sees the whole blast radius cleanly.
- **Why Bounded by Composability:** Clones the repo into a sandbox, inspects lockfiles + AST/imports, fetches exact migration guides and changelogs via `Context7`/web MCP, runs a dry-run upgrade/typecheck in the sandbox to capture real compiler errors, groups breaking changes into an ordered PR plan, and emits a migration blueprint PDF + patch bundle.
- **Status-Quo Cost → Impulse Price:** 1–2 weeks of senior engineer sprint time ($3k–$8k) → **$49–$149/run**.
- **Scroll-Stopping Hook:** *"Paste your repo + target version. Get an exact blast-radius map, sandbox-verified typecheck errors, and an ordered PR-by-PR migration plan."*

#### 13. Pre-Launch App Store / Chrome Web Store / Stripe Compliance & Rejection Audit
- **Struggling Moment:** An indie dev or startup is launching an iOS app, Chrome extension, or fintech SaaS and dreads getting rejected by Apple Review / Chrome Web Store / Stripe underwriting on launch week.
- **Why Bounded by Composability:** Inspects the actual repo (permissions, `Info.plist`/`manifest.json`, privacy strings, IAP flows, third-party SDKs) in a sandbox, cross-checks against live Apple/Google/Stripe policy docs via MCP, inspects live privacy policy / Terms URLs, and compiles a pass/fail rejection-risk scorecard PDF.
- **Status-Quo Cost → Impulse Price:** 1–3 weeks of launch delay → **$19–$49/run**.
- **Scroll-Stopping Hook:** *"Paste your repo + privacy URL. Catch the exact Apple App Store / Stripe underwriting rejection triggers before you hit Submit."*

---

### Category IV: High-Stakes Personal, Financial & Operational Reconciliation

#### 14. Bookkeeping / Stripe-vs-Bank / SaaS-Metrics Reconciliation & Tax-Deduction Leak Audit
- **Struggling Moment:** A small business owner, agency, or solo founder is heading into tax season or a fundraise and realizes Stripe payouts, QuickBooks exports, and bank CSVs don't reconcile—and they're probably missing $5k–$15k in R&D credits or deductions.
- **Why Bounded by Composability:** Runs deterministic Python reconciliation scripts across multiple messy CSVs in a sandbox (zero LLM math hallucination), flags exact unmatched transactions/duplicate subscriptions/revenue-recognition errors, cross-checks current IRS/R&D tax-credit rules via web MCP, and outputs a CPA-ready reconciliation workbook + PDF memo.
- **Status-Quo Cost → Impulse Price:** $1,000–$3,000 fractional CFO / CPA cleanup → **$49–$129/run**.
- **Scroll-Stopping Hook:** *"Drop your Stripe + Bank + QuickBooks CSVs. Get every penny reconciled, duplicate SaaS charges flagged, and a CPA-ready R&D credit checklist in 10 minutes."*

#### 15. Supply-Chain / Manufacturer / B2B Vendor Vetting & Tariff-Risk Dossier
- **Struggling Moment:** An e-commerce brand or hardware startup is about to wire a $50,000 deposit to an overseas factory or sign a critical B2B vendor, and wants to verify ownership, litigation/sanctions, tariff/HTS codes, and backup suppliers.
- **Why Bounded by Composability:** Runs parallel web/MCP sweeps across corporate registries, trade/import records, sanctions lists, and tariff schedules, calculates landed-cost sensitivity across 3 countries in Python, and compiles a sourcing-risk PDF dossier.
- **Status-Quo Cost → Impulse Price:** $1,000–$3,000 sourcing agent / risk report → **$49–$149/run**.
- **Scroll-Stopping Hook:** *"Enter a supplier name + product specs. Get a corporate/sanctions check, exact HTS tariff landed-cost math, and 5 vetted backup factories in 10 minutes."*

#### 16. Deep Technical Candidate / Repo / Portfolio Verification & Custom Interview Loop Generator
- **Struggling Moment:** A hiring manager or founder gets 300 AI-generated resumes for a Staff Engineer role, can't tell who actually wrote the code on their GitHub, and has an interview in 2 hours.
- **Why Bounded by Composability:** Clones the candidate's public repos into a sandbox, runs git-history/complexity/test-quality analysis in Python, cross-checks claims on their resume PDF against actual commits and PRs, and compiles a bespoke 60-minute technical interview guide with questions anchored to *their own* code lines.
- **Status-Quo Cost → Impulse Price:** 3 hours of Staff Engineer prep time or a bad $180k hire → **$19–$49/run**.
- **Scroll-Stopping Hook:** *"Drop a candidate's resume + GitHub URL. Verify what they actually built and get a custom 60-minute deep-dive interview script anchored to their own commits."*

---

## 4. Channel-Native Pain & Desire Map (What Each Audience Craves Right Now)

Different platforms house people in completely different **emotional states and struggling moments**. Here is what each platform's audience is actively hurting from or desiring—so you know *what to build* for each channel:

| Platform | Who Is Scrolling & Their Mindset | Immediate Bleeding Necks / Desires (Impulse-Buy Triggers) | Best Procedures to Build for This Audience |
| :--- | :--- | :--- | :--- |
| **X / Twitter** | AI/SaaS founders, vibe-coders, indie hackers, VCs, security researchers. High urgency, high status/fear sensitivity, fast corporate-card buyers ($19–$199). | 1. *"Is my AI-built app going to get hacked on launch day?"*<br>2. *"Why is my landing page / pricing not converting vs competitors?"*<br>3. *"Why is my AWS/Vercel/LLM bill exploding?"*<br>4. *"Will Apple/Stripe reject my launch?"*<br>5. *"Should I write a $50k angel check into this startup?"* | **#1** Offensive Security Audit (`hinoki`)<br>**#5** Competitor Pricing & Positioning Teardown<br>**#3** Cloud/LLM Bill Forensic Audit<br>**#13** App Store / Stripe Rejection Audit<br>**#7** Startup / Acquire.com DD Dossier |
| **Reddit** | Pragmatic operators venting in vertical silos (`r/cybersecurity`, `r/shopify`, `r/smallbusiness`, `r/accounting`, `r/lawyers`, `r/realestateinvesting`, `r/GradSchool`, `r/startups`). Skeptical of hype; obsessed with *verifiable proof* and *saving thousands on consultants*. | 1. *"A lawyer wants $3k just to review this lease/MSA."*<br>2. *"My Shopify ROAS died and agencies want a $4k retainer."*<br>3. *"My QuickBooks and Stripe don't match before taxes."*<br>4. *"Reviewer 2 wrecked my paper / deadline is in 48 hours."*<br>5. *"Is this rental property deal actually cash-flow positive?"* | **#4** Contract / Lease / MSA Redline<br>**#6** Shopify Conversion & Margin Audit<br>**#14** Stripe/Bank/QB Reconciliation<br>**#11** LaTeX Paper & Citation Audit<br>**#9** Real Estate Underwriting Package |
| **Hacker News** | Staff/Principal engineers, CTOs, OSS maintainers, technical founders. Zero tolerance for fluff; high respect for deterministic verification, sandboxed execution, and formal security (IFC/FIDES). | 1. *"We need to upgrade a legacy framework without breaking prod."*<br>2. *"An enterprise customer just sent a 180-row SIG-Lite questionnaire."*<br>3. *"Verify if this candidate actually wrote their GitHub code."*<br>4. *"Find real SSRF/auth bugs in our repo—not noisy scanner slop."* | **#1** Offensive Security Audit (`file:line` confirmed vs hypothesis)<br>**#12** Framework Upgrade & Blast-Radius Blueprint<br>**#2** Code-Backed SIG-Lite Auto-Completer<br>**#16** GitHub-Verified Interview Generator |
| **LinkedIn** | B2B SaaS CEOs, CISOs, VP Sales/RevOps, CFOs, PE/M&A associates, boutique agency owners. Driven by **revenue unblocking, compliance deadlines, and looking prepared in front of the board**. | 1. *"This enterprise deal is stalled in Infosec review."*<br>2. *"We have 72 hours to answer a $250k RFP."*<br>3. *"We need a board-ready competitive + pricing memo by Monday."*<br>4. *"We need to vet a supplier or acquisition target fast."* | **#2** Enterprise Security Questionnaire<br>**#8** RFP / Grant Proposal Builder<br>**#7** M&A / Series A DD Dossier<br>**#5** Executive Competitive Landscape<br>**#15** Vendor / Supplier Risk Dossier |
| **Instagram / YouTube / TikTok** | DTC/Shopify brand owners, solo creators, real estate investors, students/researchers, freelancers. Visual-first; respond to dramatic **before/after scorecards and dollar-savings reveals**. | 1. *"Show me the exact leaks killing my Shopify store."*<br>2. *"Check this commercial lease / brand sponsorship contract before I sign."*<br>3. *"Underwrite this Airbnb/rental deal in 5 minutes."*<br>4. *"Audit my thesis/paper citations before I submit."* | **#6** Shopify Forensic Audit<br>**#9** Real Estate / STR Underwriting<br>**#4** Brand Deal / Lease Redline<br>**#11** Academic Paper & Citation Audit |

---

## 5. Top 6 Procedures to Build First (Ranked by "Pay-on-Sight" Score)

Scoring each candidate 1–5 on: **Urgency (Bleeding Neck)**, **Composability Moat (Impossible in ChatGPT)**, **Impulse-Buy Fit ($29–$199)**, and **Visual "Wow" Artifact (Shareable PDF/Scorecard)**.

| Rank | Procedure | Urgency | Composability Moat | Impulse-Buy Fit | Visual Artifact | Total (/20) | Why Start Here |
| :---: | :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **1** | **#1 Offensive Security & Vibe-Code Audit (`hinoki` + sandbox)** | 5 | 5 | 5 | 5 | **20** | Already half-built & battle-tested (`hinoki/hinoki-offensive` + `file:line` confirmed/hypothesis table). Huge fear trigger for every founder & vibe-coder on X/HN. |
| **2** | **#2 Code-Backed SIG-Lite / Security Questionnaire Completer** | 5 | 5 | 5 | 4 | **19** | Directly unblocks $50k–$250k enterprise deals. Impossible in ChatGPT because it proves answers from the actual repo + IFC taint safety. |
| **3** | **#5 10-Competitor Live Pricing & G2 Complaint Teardown** | 4 | 5 | 5 | 5 | **19** | Universal desire across X, LinkedIn, and IndieHackers. Parallel `- sweep:` + interactive HTML scorecard is instantly jaw-dropping. |
| **4** | **#3 Cloud / Vercel / LLM Bill Forensic Audit** | 5 | 5 | 5 | 4 | **19** | Literal cash recovery (pays for itself 10–50× on the first run). Combines Python CSV math + repo code inspection + live pricing docs. |
| **5** | **#6 Shopify Store Conversion + Margin Forensic Audit** | 4 | 4 | 5 | 5 | **18** | Massive audience on X, Reddit (`r/shopify`), IG/YouTube. Combines live storefront check + Python order-CSV margin math. |
| **6** | **#4 Contract / MSA / SAFE Redline Dossier** | 5 | 4 | 5 | 4 | **18** | Acute deadline pain for founders, freelancers, and SMBs across every platform. Replaces a $2,000–$4,000 lawyer bill for $49. |

### The Underlying Pattern Across All Top 6
Notice what the top 6 have in common—this is the north star for every future blind spot you discover:
1. **The buyer already has a concrete artifact in hand** (a GitHub repo, a CSV, a 40-page PDF, a storefront URL, an Excel questionnaire) — *zero blank-page friction*.
2. **The output has verifiable ground truth** (`file:line` citations, reconciled dollar figures, live scraped URLs, compiled PDFs) — *zero "AI slop" suspicion*.
3. **The status quo costs $1,500–$15,000 or 2 lost days**, so **$29–$199 feels like stealing**.

---

## 6. Category Framing: Why Kell Is the "Agentic Web" (HTML + Xanadu for Services), Not Workflow Automation

### Why Avoid the "Workflow Automation" Bucket
Calling Kell a "workflow tool" drags it into a Zapier/n8n comparison (integration counts, \$29/mo IT-plumbing budgets). The real architectural parallel is **HTML + the Browser + Project Xanadu** applied to executable services:

| Era | Imperative Code (Private Programs) | Declarative Protocol + Safe Runtime (The Web) |
| :--- | :--- | :--- |
| **1990s (Information)** | **C / C++** — powerful, but isolated, OS-bound, unsafe to run from strangers | **HTML + Browser** — declarative format, sandboxed runtime, permissionless hyperlinks |
| **2020s (Work / Services)** | **Python / LangGraph / Agent SDKs** — powerful, but private, monolithic, unsafe to run from strangers | **Kell (`procedure.md` + `htn-kernel`)** — declarative services, IFC/sandboxed runtime, recursive hyperlinks + Xanadu escrow |

### The Project Xanadu Completion
Ted Nelson's **Project Xanadu** wanted three things HTML dropped in 1990:
1. **Live Transclusion** (composing someone else's work live inside yours, not copy-pasting) → Kell's **recursive `L1 → L2 → L3` invocation** and **Mathlib step reuse**.
2. **Automatic Royalty / Micropayment Splitting** → Kell's **escrow + automatic budget slicing** down the call tree.
3. **Immutable Provenance & Versioning** → Kell's **content-addressed blackboard (`bb:sha256/...`)** and **`workspace_tree` artifact graph**.

### The 3-Layer Stack
1. **Authoring layer:** *Services as Code* (`procedure.md` — readable, auditable, forkable by domain experts, or drafted by LLMs and audited by experts).
2. **Buyer layer:** *Departments as Code* (invoke an on-demand Security Team, Diligence Team, or FinOps Team for a fixed-cap verified deliverable).
3. **Network layer:** *The Agentic Web* (cross-author services hyperlinking into each other with kernel-enforced security + automatic economic settlement).

### High-Leverage L2/L3 Composable Primitives (The "Mathlib" Backbone)
Beyond standalone L1 products, the Agentic Web creates massive compounding value around **reusable L2/L3 specialist primitives** called by many L1 departments:

| L2/L3 Specialist Primitive | What It Produces (Typed Contract) | L1 "Departments" That Call It |
| :--- | :--- | :--- |
| **Repo Offensive Security Verifier (`hinoki` + sandbox)** | `findings_json` (`file:line`, confirmed vs. hypothesis) + SOC 2 map | Vibe-Code Launch Audit, Series A DD, SIG-Lite Completer, M&A Tech Audit, PR Security Gate |
| **Stripe / Bank / ARR Cohort Math Engine (Python sandbox)** | `cohorts_json` (NRR, GRR, churn, burn, anomalies) | Series A DD, Acquire.com Buyer Audit, Board Deck Prep, Tax/Bookkeeping Cleanup |
| **Live Competitor & G2 Complaint Sweeper (`- sweep:` MCP)** | `market_matrix_json` (live pricing tiers, feature gaps, 1-star quotes) | Pricing Teardown, VC Market Memo, RFP Win Strategy, Positioning Audit |
| **Contract / Policy Clause Extractor & Risk Scorer** | `clauses_json` (defined terms, risk flags, fallback redlines) | MSA/SAFE Redline, Commercial Lease Review, Vendor Vetting, Compliance Gap Audit |
| **LaTeX / Scorecard Deliverable Compiler** | Compiled `report.pdf` + interactive `scorecard.html` | Almost every L1 procedure on the platform |
