# Slice 14 — Unified Multi-Actor Creator Earnings, Compositional Settlement & Global Payout Rails

**Last edited:** 2026-12-11
**Status:** Draft specification (ready for CA review on tax/RBI gates + phased implementation)
**Next free DB migration:** `backend/db/273_slice14_creator_earnings_v2.sql`
**Builds on:**
- `docs/blinkit/marketplace_pricing_and_quality.md` (D2, D6, §9–§10)
- `docs/blinkit/slice03spec.md` (`custom_model_listings`, `model_attempts`, `db/251`, `db/252`)
- `docs/blinkit/slice05spec.md` (`room_settlements`, `way_verifications`, `db/255`, `db/256`)
- `docs/blinkit/slice06spec.md` & `db/261` (`human_jobs` reviewer payouts, per-creator `refund_debit` keys)
- `docs/blinkit/slice07spec.md` & `db/258` (nested child rooms / recursive Sub-Way composition)
- `docs/blinkit/slice09spec.md` & `db/266` (IVT-reconciled `ad_share`)
- `docs/blinkit/slice12spec.md` & `db/267` (universal tools, hosted scripts/repos, `per_call` tool earnings, async 202 jobs)
- `docs/blinkit/slice13spec.md` (`agent_harnesses.py`: model-agnostic + harness-agnostic sandboxes & external `[agent]` A2A endpoints)
- `db/270_procedure_fork_edge.sql` & `db/271_channel_attribution.sql` (fork lineage & first-touch/last-touch UTM referral attribution)

---

## 1. Goal

With Slices 12 and 13 shipped, a single paid Way run on keळ is no longer a single-author transaction. One verified execution can simultaneously compose:

1. A **Parent Way** (orchestrator procedure),
2. Zero or more **Nested Sub-Ways** (`[procedure]` / `goal:` child rooms),
3. Zero or more **Third-Party or Creator Tools** (Remote MCP, OpenAPI, GraphQL, hosted Python/Node scripts, GitHub repo runners, async `202` webhooks),
4. Zero or more **Creator-Hosted Public Models** (`custom_model_listings` with `visibility = 'public'`),
5. An **Agent Harness** (`none`, `kell-loop`, `pi`, `opencode`, `dsh`, `claude-code`, `codex`, `openhands`, future custom harnesses) or an **External Complex Agent** (`[agent][<endpoint>]` via A2A / HTTPS),
6. An external **Quality Verifier** (`way_verifications`) and/or **Human HITL Reviewer** (`human_jobs`),
7. An **Upstream OSS / Fork Licensor** (`upstream_licences` / `procedure_fork_edge`), and
8. A **Creator-Referred Acquisition Attribution** (`user_attribution` UTM / `?ref=`).

Today, `backend/app/services/creator_earnings.py` only accrues a flat Way sale share and pays out exclusively through a single hard-coded **RazorpayX** integration with a fixed **₹500** minimum threshold and no progressive KYC/TDS workflow, while `procedure_billing.py::settle_run()` settles `sale`, `verifier`, and `tool_usage` but does **not** yet attribute earnings to public custom model hosts, nested Sub-Way authors, external `[agent]` / commercial harness providers, or creator-referred traffic boosts.

**Slice 14 delivers five locked outcomes:**
1. **Compositional Multi-Actor Settlement:** Every contributor class (Ways, Sub-Ways, Tools/Scripts, Public Models, Commercial Harnesses / External A2A Agents, Verifiers, Reviewers, Upstream Licensors, Referrers) is metered in exact integer paise inside one balanced, non-negative `room_settlements` waterfall.
2. **Double-Entry Financial Ledger:** Every accrual, hold, release, tax withholding, credit conversion, payout, and post-payout clawback posts balanced debits and credits ($\sum \text{Debits} = \sum \text{Credits}$) so balances are derived from immutable facts and reconcile to the exact paisa against bank/provider statements.
3. **Zero-Dead-Zone Creator Liquidity:** Combine **₹10-minimum instant closed-loop keळ Run Credits** (optional, with an incentive bonus) + **low-threshold instant UPI payouts (₹100–₹200)** + **on-demand withdrawal** alongside scheduled sweeps, eliminating the ₹500 micro-creator trap.
4. **Pluggable Multi-Rail & Cross-Border Payout Architecture:** Decouple the ledger from RazorpayX behind a `PayoutProvider` adapter (`razorpayx`, `cashfree`, `razorpay_route`, `wise`, `dots`, `trolley`, `stripe_connect`) with penny-drop / VPA name verification before money ever moves.
5. **Progressive KYC & Tax Compliance (India + Global):** Keep Day-0 publishing completely frictionless; collect PAN / bank verification / W-8BEN progressively at payout time, enforcing **Section 194-O** (0.1% with PAN above ₹5L/FY for Individuals/HUFs; 5% without PAN under §206AA) or **Section 194-J** as confirmed by CA, and routing international creators cleanly around India's FEMA outward-remittance bottleneck.

---

## 2. Non-Goals

- **Do not alter D6 pricing mechanics** (`way_pricing.py` quantile floor, `MIN_PRICE_PAISE = 2900` floor, or `MAX_PRICE_PAISE = 1_000_000` ceiling). Slice 14 feeds real measured multi-actor wholesale costs *into* the existing pricing engine; it does not invent manual pricing overrides.
- **Do not create a withdrawable stored-value wallet / RBI PPI.** Earnings converted to keळ Run Credits land in closed-loop compute credits (`org_wallet_credits`): strictly non-withdrawable, non-transferable P2P, usable only to run Ways/models on keळ. This keeps keळ outside RBI Prepaid Payment Instrument (PPI) licensing.
- **Do not require bank/KYC onboarding to publish.** A creator must be able to publish a Way, Tool, Model, or Agent on Day 0 and accrue earnings immediately; KYC triggers only when withdrawing or approaching statutory tax thresholds.
- **Do not allow BYO-key / OAuth usage to create phantom payouts.** When a buyer supplies their own API key (`tier = 'byo'`) or OAuth token (`pricing_model = 'byo_only'`), keळ bills ₹0 for that upstream call and accrues ₹0 payout for it.
- **Do not wire cross-border individual creator payouts directly out of an Indian bank account** without Form 15CA/CB + FEMA purpose-code clearance (see §3.3 and §6.3).

---

## 3. Industry & Regulatory Research Synthesis

### 3.1 How Leading Creator & AI Marketplaces Process Payouts

| Platform | Primary Model | Platform Take / Structure | Payout Rails & Thresholds | Key Lesson for keळ |
| :--- | :--- | :--- | :--- | :--- |
| **Gumroad** | Merchant of Record (MoR) | 10% direct / 30% Discover + card MDR | Local bank (ACH/SEPA), PayPal, Instant Debit; \$100 std min; 7-day hold | MoR solves global VAT/sales tax, but high \$100 min frustrates small creators |
| **Substack** | Bring-Your-Own PA (Stripe Connect) | 10% + 2.9%+\$0.30 + 0.7% billing | Stripe Connect local rails | Cleanest compliance in US/EU, but Stripe India is invite-only & forces Day-0 KYC |
| **Patreon** | Centralized Ledger + Aggregator | 10% + processing + 1.55%–2.5% FX | ACH, PayPal, Payoneer, local bank | Internal ledger + hold absorbs chargebacks cleanly across many micro-pledges |
| **Topmate** | India + Global Ledger Marketplace | 10% creator link / 20% marketplace discovery | UPI, local bank, intl wire | **Channel-differentiated take rate** (lower take on creator-brought traffic) drives organic growth |
| **Whop** | Unified Checkout + Multi-Rail Payout | ~2.7%+\$0.30 base; extra for instant/crypto | ACH, instant debit, crypto | Letting creators pick **Free Standard vs. Paid Instant** increases perceived liquidity |
| **PromptBase** | AI Asset Marketplace (Stripe Connect) | 20% marketplace / **0% referral link** | Stripe Connect | Creator-referral boost is the single strongest acquisition loop for AI marketplaces |
| **Civitai** | Platform Currency + Creator Cashout | Internal currency (Buzz) → fiat cashout | Internal ledger → intl payout rails | Dual **ecosystem credit + cashout** keeps micro-earnings liquid from Day 1 |
| **Poe (Quora)** | Metered Per-Message + Sub Share | Point-metered compute + creator margin | Platform ledger → scheduled payouts | Metering per-turn compute cleanly separates variable inference cost from creator IP |
| **Apify** | Compositional Developer Store | Usage-metered Actors (~20% platform cut) | Wire, PayPal | Composable tools/actors must meter **per-call or per-CU** with strict budget caps |
| **OpenRouter / Replicate / RapidAPI** | Model & API Routers | Wholesale provider rate + ~5–10% gateway fee | Stripe Connect / ACH / Wire | Custom model & tool hosts expect **90–95% of declared wholesale rate**, settled from exact gateway logs |

### 3.2 Payout Infrastructure Comparison (India + Global)

| Provider | Role | India Support | Typical Cost | Tax / KYC Automation | Best Fit in keळ |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **RazorpayX Payouts** *(wired today)* | India domestic payout API from ledger | Native (UPI, IMPS, NEFT, RTGS) | ~₹3–₹10 / transfer + 18% GST | Penny-drop / VPA validation API; manual TDS deposit | **Phase 1 default** (already integrated in `creator_earnings.py`) |
| **Cashfree Payouts** | High-speed India bulk/instant payouts | Native (UPI, IMPS, NEFT) | ₹3–₹15 / transfer + 18% GST; ₹0 setup | Built-in beneficiary name-match & UPI verify | **Phase 1 alternative / failover** (often lower slabs & faster onboarding without full RX current acct) |
| **Razorpay Route / Cashfree Easy Split** | Checkout-time PA Escrow splits | Native RBI PA-O Escrow | Split fee + gateway MDR | Enforces full sub-merchant KYC per seller | **Optional Phase 3** if CA mandates pure PA-escrow separation at scale |
| **Dodo Payments** | Merchant of Record (MoR) for Indian startups | Supports Indian founders (INR + global cards) | MoR % + FX | Global VAT/GST handled; settles net to India (use Skydo/Xflow for e-FIRA) | **Phase 2 inbound global checkout** (unblocks international buyers immediately) |
| **Wise Platform** | Low-FX cross-border bank payout rail | Great inward/global; India outward needs FEMA | ~1.5–1.8% total, true mid-market FX | Minimal tax forms (pure FX rail) | **Phase 3** low-cost international bank payouts from US entity |
| **Dots (`usedots.com`)** | Developer-first micro-payout orchestration | Supports payouts *to* India & 190+ countries | \$19+/mo + \$1–\$2 dom / 2.9%+\$1 intl / ~2% crypto | Hosted payee link + W-9 / W-8BEN / 1099 | **Phase 3** fastest multi-rail global payout integration (US entity) |
| **Trolley / Tipalti** | Enterprise mass payout + tax compliance | Global payouts to 200+ countries | \$35–\$49+/mo (Trolley) / enterprise (Tipalti) + ~2% FX | Automated W-8BEN, W-9, 1099-K/NEC, OFAC | **Phase 3/4** once >500 global creators require automated tax filing |
| **Stripe Connect / Global Payouts** | Global marketplace splits + payouts | **Invite-only** for Indian entities; native for US entities | Connect + \$2.50 local intl rail + 0.5–1% FX | Stripe Identity + 1099 automation | **Phase 3** once US subsidiary (Delaware C-Corp) handles non-India GMV |

### 3.3 Regulatory & Tax Compliance Gates (Verified for 2025–2026)

> **Important:** Nothing in this spec substitutes for formal Chartered Accountant (CA) / legal counsel sign-off. The gates below are engineered into the schema and code so the right regime can be switched on cleanly via configuration once CA confirms keळ's exact legal classification.

1. **RBI Master Directions on Regulation of Payment Aggregators (September 2025):**
   - Divides PAs into **PA-O** (Online), **PA-P** (Physical), and **PA-CB** (Cross-Border, with strictly segregated Inward Collection Accounts `InCA` and Outward Collection Accounts `OCA` — zero commingling).
   - Phases out legacy nodal accounts for non-bank PAs in favor of strictly regulated **Bank Escrow Accounts**, and mandates that a PA powering a marketplace **must not accept payments for sellers who are not onboarded and KYC-verified** on the marketplace.
   - **Architectural implication for keळ — Two explicit legal postures:**
     - **Posture A — Principal / Reseller ("Services as Software", recommended for Phases 1–2):** keळ is the principal seller of the verified Way execution outcome to the buyer (charging 18% GST on the full run price). keळ independently licenses procedures, tools, models, and agent endpoints from creators/vendors and pays them **royalties / metered B2B API usage fees** from keळ's operating/RazorpayX/Cashfree account. Because keळ is not acting as an unlicensed pass-through payment aggregator for third-party sellers, Day-0 creator onboarding stays frictionless while KYC/PAN is verified before payout disbursement.
     - **Posture B — Pure Marketplace Facilitator (PA Escrow Split, optional Phase 3):** If CA determines keळ acts as an E-Commerce Operator (ECO) facilitating direct buyer→creator sales, India collections route through **Razorpay Route / Cashfree Easy Split** with delayed T+7 settlement and sub-merchant KYC before first sale. Our `PayoutProvider` abstraction supports both postures without rewriting the ledger.

2. **Indian Income Tax & GST (Confirm Exact Section with CA Before `CREATOR_PAYOUTS=on`):**
   - **Section 194-O (E-Commerce Operator TDS):** Reduced by **Finance (No. 2) Act, 2024** from 1% to **0.1%** effective **October 1, 2024**.
     - Resident Individual / HUF creators with valid PAN/Aadhaar are **exempt up to ₹5,00,000 gross facilitated value per Financial Year** (April 1 – March 31).
     - Resident Companies / LLPs / Partnership Firms: **0.1% from ₹1** (no ₹5L exemption).
     - Missing / unverified PAN: **5% statutory penalty rate under Section 206AA**.
     - Filed quarterly via **Form 26Q**; creators receive **Form 16A** certificates.
   - **Section 194-J (Professional / Technical / Royalty Fees):** Applies under Posture A if CA classifies creator payouts as software royalties / technical API fees rather than 194-O (2% technical services / 10% professional & royalty, ₹30,000/FY threshold per payee; 20% under §206AA without PAN).
   - **GST TCS (Section 52 CGST Act):** Applies *only* under Posture B (ECO facilitating taxable supplies by GST-registered sellers: 0.5% CGST + 0.5% SGST or 1% IGST via GSTR-8). Does **not** duplicate under Posture A where keळ charges full 18% output GST as Principal.
   - **Taxation of Closed-Loop Credit Conversion:** Converting ₹100 of payable creator earnings into keळ Run Credits is **constructive settlement** of earned income. The tax engine **must** compute and record applicable TDS on the gross earning *at conversion time* (identical to cash payout) so keळ never under-withholds.

3. **Cross-Border Payouts (FEMA / Section 195):**
   - Paying non-resident creators/tool-makers/model-hosts from an Indian bank account triggers **FEMA outward remittance**, **Section 195 withholding / DTAA verification**, and **CA-certified Form 15CA/15CB** per remittance — completely unworkable for ₹500–₹5,000 creator payouts.
   - **Rule:** Never disburse non-INR foreign creator payouts directly from an Indian domestic operating account. Collect international revenue via an MoR (**Dodo Payments**) in Phase 2 (for Indian creators), and once non-Indian creators supply paid Ways/Tools/Models, handle non-India collections + payouts through a **US subsidiary (Delaware C-Corp)** paired with **Stripe Connect / Dots / Trolley / Wise** (collecting W-8BEN / W-9 cleanly).

---

## 4. Complete Multi-Actor Supply Taxonomy & Compositional Settlement Math

### 4.1 Every Contributor Class & How Each Is Metered

| # | Contributor Class | Ledger `kind` | Source Table / Identifier | Pricing / Metering Basis | Platform Take / Pool Rule | BYO / Free Behavior |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | **Parent Way Author** | `sale` | `procedures.owner_id` (`way_runs.procedure_row_id`) | Share of run net receipts (`gross - fee`) | Residual of **25% Supply Pool** after upstream & verifier (boosted by `referral_bonus` when creator brings buyer) | Self-buy earns ₹0; free Way earns ₹0 |
| 2 | **Nested Sub-Way Author(s)** | `subway_usage` | Child `way_runs` (`parent_room_key = root.room_key`) → child `procedures.owner_id` | **Mode A (Wholesale):** child's locked per-run creator royalty baked into parent price. **Mode B (Fallback):** proportional split of Supply Pool (parent keeps ≥40% orchestrator floor) | Deducted inside Supply Pool (Mode B) or Execution COGS (Mode A, pre-priced into parent floor) | Self-nested (same owner as parent) merges into parent `sale`; failed/skipped child earns ₹0 |
| 3 | **Tool & Hosted-Repo Owners** | `tool_usage` | `tool_calls` (`outcome='ok'`) → `tool_registrations.owner_id` | `SUM(unit_price_paise)` for `pricing_model='per_call'` (MCP, OpenAPI, GraphQL, async `202`, hosted repo runner) | **90%** to tool owner, **10%** gateway/fraud/billing fee (`Terms.tool_owner_share = 0.90`), clamped to step `max_cost_inr` | `free`, `byo_only`, or `platform` wholesale earns ₹0 creator payout |
| 4 | **Public Custom Model Hosts** | `model_usage` | `model_attempts` (`outcome='ok'`, `tier='creator'`) → `custom_model_listings.owner_id` | Exact `(tokens_in * input_per_mtok + tokens_out * output_per_mtok) / 1e6 * fx_paise_per_usd` across ALL turns (direct `[model]` AND turns emitted inside Slice 13 harnesses!) | **90%** to model host, **10%** gateway routing/billing fee (`Terms.model_owner_share = 0.90`), clamped to step `max_cost_inr` | `tier='platform'` (keळ keys) or `tier='byo'` (buyer keys) earns ₹0 creator payout; `unpriced` listings earn ₹0 |
| 5 | **Commercial Harnesses & External `[agent]` Endpoints** | `harness_usage` | Built-in harnesses (`agent_harnesses.py`) vs. `harness_registrations` / `tool_registrations` (`kind='a2a'`) | **Built-in OSS harnesses** (`none`, `kell-loop`, `pi`, `opencode`, `dsh`, `openhands`): ₹0 harness royalty (only sandbox + gateway model/tool calls metered). **External `[agent][<url>]` (A2A)** or **commercial custom harness**: `unit_price_paise` per call OR verified `actual_cost_paise` bounded by `min(reported, step_budget_paise)` | **90%** to agent/harness owner, **10%** platform gateway fee (or negotiated `harness_bps` if registered) | BYO vendor harnesses (`claude-code`/`codex` with buyer key): ₹0 model/harness payout; only sandbox + Way author settled |
| 6 | **Quality Verifier** | `verifier` | `way_verifications` (`payout_cap_paise > earned_paise`) | `5%` of `net` capped at `payout_cap_paise - earned_paise` | Deducted **inside** 25% Supply Pool (S05 §3.9) | Self-verification never dilutes platform margin |
| 7 | **Human HITL Reviewer** | `reviewer` | `human_jobs` (`db/257`, `db/261`) | Fixed/quoted job fee (`job_id` natural idempotency key) | Deducted from Execution COGS | Paid per completed reviewed job |
| 8 | **Upstream OSS / Fork Licensor** | `upstream` | `upstream_licences.royalty_bps` + `procedure_fork_edge` (`db/270`) | `royalty_bps` of `net` (e.g., 500 bps = 5% of net) | Deducted **first** inside 25% Supply Pool (never on top of buyer price) | 0 bps when no upstream license / fork royalty |
| 9 | **Creator Referral Boost** | `referral_bonus` | `user_attribution` (`db/271`) matched to Way creator (`ref_code` / `utm_source`) within 30-day window | Up to `+25%` of **positive post-COGS contribution margin** (bringing creator's effective share on self-sourced traffic up to ~50% of net contribution, PromptBase/Topmate model) | Paid strictly from `platform_paise` surplus *after* all COGS are covered; **clamped so `platform_paise >= min_platform_floor_paise`** | ₹0 on self-referrals, expired attribution (>30d), or when COGS consumes margin |
| 10 | **Ad / Sponsorship Share** | `ad_share` | Monthly IVT-reconciled `ad_settlement_period` (`db/266`) | Proportional share of verified ad revenue | Independent monthly journal (separate from per-run `room_settlements`) | Only non-IVT verified impressions |

### 4.2 Exact Integer Conservation Invariant (Upgraded `room_settlements` Waterfall)

Every settled run MUST satisfy the exact paisa conservation equation in Postgres (`CHECK` constraint):

$$\text{gross} = \text{fee} + \text{creator} + \text{subway} + \text{verifier} + \text{upstream} + \text{referral\_bonus} + \text{model\_platform} + \text{model\_creator} + \text{tool\_platform} + \text{tool\_creator} + \text{harness\_agent} + \text{sandbox} + \text{reviewer} + \text{platform}$$

*(Backward compatibility note: existing columns `model_paise` and `tool_paise` on `room_settlements` remain populated as `model_platform + model_creator` and `tool_platform + tool_creator`, OR explicit additive split columns `subway_paise`, `model_creator_paise`, `tool_creator_paise`, `harness_agent_paise`, `sandbox_paise`, `referral_bonus_paise` are added with an updated `CHECK` constraint so S05/S08 readers never break!)*

#### Deterministic Allocation Precedence (All Integer Arithmetic, Zero Floats)

Given buyer price $G = \text{gross\_paise} \ge 0$:

1. **Statutory & Payment Gateway Fee (`fee`):**
   $$\text{gst} = G - \text{round}\!\left(\frac{G}{1 + g}\right), \quad \text{pg\_fee} = \text{actual\_pg\_fee\_paise} \text{ (or } \text{round}(f \cdot G)\text{)}, \quad \text{fee} = \min(G, \text{gst} + \text{pg\_fee})$$
   $$\text{net} = \max(0, G - \text{fee})$$

2. **Supply Pool (`supply_pool`, hard-capped at 25% of `net`):**
   $$P_{\text{pool}} = \left\lfloor \frac{25 \cdot \text{net}}{100} \right\rfloor$$
   Inside $P_{\text{pool}}$:
   - $\text{upstream} = \min\!\left(\left\lfloor \frac{\text{upstream\_bps} \cdot \text{net}}{10\,000} \right\rfloor, P_{\text{pool}}\right)$
   - $\text{verifier} = \min\!\left(\text{verifier\_request}, P_{\text{pool}} - \text{upstream}\right)$
   - Remaining creator pool $C_{\text{rem}} = P_{\text{pool}} - \text{upstream} - \text{verifier}$:
     - If Mode B (unpriced nested Sub-Ways exist): allocate `subway` from $C_{\text{rem}}$ while guaranteeing parent Way creator retains $\ge \lceil 0.40 \cdot C_{\text{rem}} \rceil$; otherwise `subway = 0` inside pool (and wholesale Sub-Way fees are funded in Step 3 COGS because they were pre-priced into the parent floor!).
     - $\text{creator} = C_{\text{rem}} - \text{subway}_{\text{pool}}$.

3. **Execution COGS (Strictly Clamped to `remaining = G - fee - P_pool`):**
   Deduct in deterministic priority order so total disbursements can **never** exceed $G$:
   1. `model_platform` (keळ's actual upstream LLM spend for `tier = 'platform'` calls)
   2. `sandbox` (actual Modal / Agent37 / E2B microVM compute for scripts & Slice 13 harnesses)
   3. `tool_platform` (keळ's wholesale spend on platform-keyed tools like Exa)
   4. `model_creator` (payable to `custom_model_listings` owners: `floor(cost_paise * 0.90)` to owners; remaining 10% stays in `platform`)
   5. `tool_creator` (payable to `tool_registrations` `per_call` owners: `floor(unit_price_paise * 0.90)` to owners; 10% stays in `platform`)
   6. `harness_agent` (payable to commercial harness / external A2A `[agent]` owners: `floor(agent_cost_paise * 0.90)` to owners; 10% stays in `platform`)
   7. `subway_wholesale` (Mode A pre-priced nested Sub-Way creator royalties)
   8. `reviewer` (HITL `human_jobs` fee)

   *(Each deduction is clamped to `min(requested, remaining)`; if a run ever hits a clamp because actual runtime cost exceeded the buyer's price, keळ logs a `settlement_cogs_clamped` alert and immediately queues a re-pricing update in `auto_price.py`.)*

4. **Creator Referral Bonus (`referral_bonus`):**
   Let $R_{\text{after\_cogs}}$ be the remaining surplus before platform margin.
   - Define `min_platform_floor = floor(0.15 * net)` (keळ always retains at least 15% of net for infra/support/fraud reserve).
   - If the purchase carries a verified non-self `creator_referral` matching `procedures.owner_id` (via `user_attribution` within 30 days):
     $$\text{referral\_bonus} = \min\!\left(\left\lfloor \frac{25 \cdot \text{net}}{100} \right\rfloor,\ \max\!\left(0,\ R_{\text{after\_cogs}} - \text{min\_platform\_floor}\right)\right)$$
   - Otherwise $\text{referral\_bonus} = 0$.

5. **Platform Contribution (`platform`):**
   $$\text{platform} = R_{\text{after\_cogs}} - \text{referral\_bonus} \ge 0$$

#### Largest-Remainder (Hamilton) Integer Distribution Across Multiple Owners
Whenever one bucket (`tool_creator`, `model_creator`, `harness_agent`, `subway`) is split across $k > 1$ distinct owners with weights $w_1, \dots, w_k$ summing to $W > 0$:
- Give each owner $i$ their floor share $q_i = \lfloor B \cdot w_i / W \rfloor$ and compute exact integer remainder $r_i = (B \cdot w_i) \bmod W$.
- Distribute the leftover $L = B - \sum q_i$ paise (1 paisa each) to the top-$L$ owners sorted by `(-r_i, owner_id)` deterministically.
- **Invariant:** $\sum_i \text{share}_i = B$ **always**, with zero last-element distortion bias (replacing the `index == len - 1` remainder dump currently in `procedure_billing.py:451`).

### 4.3 How Slice 13 Harnesses & External Agents Meter Automatically

Because Slice 13 (`agent_harnesses.py`) enforces **two architectural invariants**:
1. Every headless harness (`pi`, `opencode`, `dsh`, `kell-loop`, `openhands`) runs inside a keळ sandbox with `OPENAI_BASE_URL=https://mcp.kell.org.in/v1/runs/{run_id}/chat/completions`, and
2. Every MCP tool call from inside that harness routes through `https://mcp.kell.org.in/mcp` with the same run-scoped token,

**all multi-turn model calls and tool calls triggered autonomously inside a harness are automatically logged into `model_attempts` and `tool_calls` with the exact `run_id` and `step_coord`!**
- If a creator uses `pi` with a **public custom model** (`custom_model_listings`), every agent loop turn increments `model_attempts` with `listing_id`, `tokens_in`, `tokens_out`, and `harness = 'pi'` → the custom model host gets paid for every turn automatically!
- If `pi` calls a **creator-published `per_call` MCP tool** 3 times during its reasoning loop, `tool_calls` records 3 `ok` calls → the tool owner gets paid for all 3 calls automatically (within `step.max_cost_inr`)!
- If a step delegates to an **external `[agent][https://...]` (A2A)**, the A2A dispatcher logs one `tool_calls` row with `actor_kind = 'agent'` and `unit_price_paise = min(reported_or_flat_paise, step_budget_paise)` → the external agent creator gets paid through the exact same settlement transaction!

---

## 5. Locked Boundary Contracts & Database Schema (`db/273_slice14_creator_earnings_v2.sql`)

All changes are strictly additive and idempotent.

```sql
-- 273_slice14_creator_earnings_v2.sql
-- Next free number: 274.
-- Slice 14: Double-entry creator ledger, multi-actor compositional settlement (Sub-Ways, Models,
-- Harnesses/Agents, Referrals), progressive KYC/tax profiles (194-O / 194-J / W-8BEN),
-- pluggable payout rails, and closed-loop keळ Run Credit conversions.

-- ---------------------------------------------------------------------------------------------
-- 1. Model & Harness/Agent metering columns for exact settlement attribution
-- ---------------------------------------------------------------------------------------------
ALTER TABLE model_attempts
    ADD COLUMN IF NOT EXISTS listing_id   uuid REFERENCES custom_model_listings (id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS tokens_in    integer NOT NULL DEFAULT 0 CHECK (tokens_in >= 0),
    ADD COLUMN IF NOT EXISTS tokens_out   integer NOT NULL DEFAULT 0 CHECK (tokens_out >= 0),
    ADD COLUMN IF NOT EXISTS cost_paise   integer NOT NULL DEFAULT 0 CHECK (cost_paise >= 0),
    ADD COLUMN IF NOT EXISTS harness      text NOT NULL DEFAULT 'none';

CREATE INDEX IF NOT EXISTS idx_model_attempts_run_creator
    ON model_attempts (run_id, listing_id)
    WHERE tier = 'creator' AND outcome = 'ok' AND listing_id IS NOT NULL;

ALTER TABLE tool_calls
    ADD COLUMN IF NOT EXISTS actor_kind      text NOT NULL DEFAULT 'tool'
        CHECK (actor_kind IN ('tool', 'script', 'agent', 'harness')),
    ADD COLUMN IF NOT EXISTS net_owner_paise integer NOT NULL DEFAULT 0 CHECK (net_owner_paise >= 0);

-- Optional commercial harness registry (built-in OSS harnesses stay 0-royalty in agent_harnesses.py)
CREATE TABLE IF NOT EXISTS harness_registrations (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    slug               text NOT NULL UNIQUE,
    owner_id           text NOT NULL,
    display_name       text NOT NULL,
    runtime            text NOT NULL CHECK (runtime IN ('node', 'python', 'docker', 'a2a')),
    endpoint_or_pkg    text NOT NULL,
    pricing_model      text NOT NULL DEFAULT 'free' CHECK (pricing_model IN ('free', 'per_run', 'per_turn', 'byo_only')),
    unit_price_paise   integer NOT NULL DEFAULT 0 CHECK (unit_price_paise >= 0),
    visibility         text NOT NULL DEFAULT 'private' CHECK (visibility IN ('private', 'public')),
    status             text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------------------------
-- 2. Extend room_settlements for compositional multi-actor waterfall (100% backward-compatible)
-- ---------------------------------------------------------------------------------------------
ALTER TABLE room_settlements
    ADD COLUMN IF NOT EXISTS subway_paise          bigint NOT NULL DEFAULT 0 CHECK (subway_paise >= 0),
    ADD COLUMN IF NOT EXISTS model_creator_paise   bigint NOT NULL DEFAULT 0 CHECK (model_creator_paise >= 0),
    ADD COLUMN IF NOT EXISTS tool_creator_paise    bigint NOT NULL DEFAULT 0 CHECK (tool_creator_paise >= 0),
    ADD COLUMN IF NOT EXISTS harness_agent_paise   bigint NOT NULL DEFAULT 0 CHECK (harness_agent_paise >= 0),
    ADD COLUMN IF NOT EXISTS sandbox_paise         bigint NOT NULL DEFAULT 0 CHECK (sandbox_paise >= 0),
    ADD COLUMN IF NOT EXISTS referral_bonus_paise  bigint NOT NULL DEFAULT 0 CHECK (referral_bonus_paise >= 0),
    ADD COLUMN IF NOT EXISTS cogs_clamped          boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS fx_paise_per_usd      integer NOT NULL DEFAULT 9000;

-- Replace waterfall CHECK to include new columns while preserving exact paisa conservation.
-- Note: model_paise continues to store platform model cost; model_creator_paise stores custom-model host payouts.
-- tool_paise continues to store platform tool cost; tool_creator_paise stores per_call tool owner payouts.
ALTER TABLE room_settlements DROP CONSTRAINT IF EXISTS room_settlements_waterfall_check;
ALTER TABLE room_settlements ADD CONSTRAINT room_settlements_waterfall_check CHECK (
    fee_paise + creator_paise + subway_paise + verifier_paise + upstream_paise + referral_bonus_paise
    + model_paise + model_creator_paise + tool_paise + tool_creator_paise
    + harness_agent_paise + sandbox_paise + reviewer_paise + platform_paise = gross_paise
);

-- ---------------------------------------------------------------------------------------------
-- 3. Widen creator_earnings vocabulary & add source attribution metadata
-- ---------------------------------------------------------------------------------------------
ALTER TABLE creator_earnings DROP CONSTRAINT IF EXISTS creator_earnings_kind_check;
ALTER TABLE creator_earnings ADD CONSTRAINT creator_earnings_kind_check CHECK (kind IN (
    'sale', 'subway_usage', 'tool_usage', 'model_usage', 'harness_usage',
    'verifier', 'reviewer', 'upstream', 'referral_bonus', 'ad_share',
    'refund_debit', 'credit_conversion', 'tds_withholding'
));

ALTER TABLE creator_earnings
    ADD COLUMN IF NOT EXISTS source_entity_id   text,           -- listing_id / registration_id / child procedure_row_id
    ADD COLUMN IF NOT EXISTS source_label       text NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS run_id             uuid,
    ADD COLUMN IF NOT EXISTS hold_reason        text NOT NULL DEFAULT 'standard_7d',
    ADD COLUMN IF NOT EXISTS tds_paise          integer NOT NULL DEFAULT 0 CHECK (tds_paise >= 0),
    ADD COLUMN IF NOT EXISTS conversion_id      uuid;

CREATE INDEX IF NOT EXISTS idx_creator_earnings_creator_kind
    ON creator_earnings (creator_user_id, kind, created_at DESC);

-- ---------------------------------------------------------------------------------------------
-- 4. Append-only Double-Entry Ledger (SUM(debit) == SUM(credit) per journal)
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ledger_journals (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    idempotency_key text NOT NULL UNIQUE,
    event_type      text NOT NULL,              -- 'settlement', 'hold_release', 'payout_init', 'payout_settled',
                                                -- 'payout_reversed', 'credit_conversion', 'refund_clawback', 'tds_remit'
    reference_id    text NOT NULL,              -- room_id / payout_id / conversion_id / purchase_id
    currency        text NOT NULL DEFAULT 'INR',
    metadata        jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ledger_entries (
    id              bigserial PRIMARY KEY,
    journal_id      uuid NOT NULL REFERENCES ledger_journals (id) ON DELETE RESTRICT,
    account         text NOT NULL,              -- e.g. 'asset:gateway_razorpay', 'liability:creator_payable:<uid>'
    direction       text NOT NULL CHECK (direction IN ('debit', 'credit')),
    amount_paise    bigint NOT NULL CHECK (amount_paise > 0),
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_ledger_entries_account ON ledger_entries (account, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ledger_entries_journal ON ledger_entries (journal_id);

-- Enforce immutability (no UPDATE/DELETE on posted ledger rows)
CREATE OR REPLACE FUNCTION reject_ledger_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'ledger_entries is append-only; post a reversing journal instead';
END;
$$;

DROP TRIGGER IF EXISTS trg_ledger_entries_immutable ON ledger_entries;
CREATE TRIGGER trg_ledger_entries_immutable
    BEFORE UPDATE OR DELETE ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();

-- ---------------------------------------------------------------------------------------------
-- 5. Progressive Tax & KYC Profiles (India 194-O / 194-J + Global W-8BEN / W-9)
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS creator_tax_profiles (
    creator_user_id    text PRIMARY KEY,
    country_iso2       text NOT NULL DEFAULT 'IN',
    entity_type        text NOT NULL DEFAULT 'individual_huf'
        CHECK (entity_type IN ('individual_huf', 'company_llp_firm', 'foreign_individual', 'foreign_entity')),
    legal_name         text NOT NULL DEFAULT '',
    pan_enc            text,                    -- sealed via secret_box; never returned raw
    pan_last4          text,                    -- e.g. '1234A'
    pan_verified       boolean NOT NULL DEFAULT false,
    gstin              text,
    tax_form_kind      text CHECK (tax_form_kind IN ('none', 'pan_194o', 'w8ben', 'w8bene', 'w9')),
    tax_form_signed_at timestamptz,
    kyc_status         text NOT NULL DEFAULT 'none'
        CHECK (kyc_status IN ('none', 'light_verified', 'full_verified', 'rejected')),
    tds_regime         text NOT NULL DEFAULT '194o'
        CHECK (tds_regime IN ('194o', '194j_tech', '194j_prof', '195_foreign', 'us_1099', 'exempt')),
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now()
);

-- Financial-year gross tracker for India Section 194-O Rs 5,00,000 Individual/HUF exemption
CREATE TABLE IF NOT EXISTS creator_fy_tax_totals (
    creator_user_id  text NOT NULL,
    fy_label         text NOT NULL,             -- e.g. 'FY2026-27' (Apr 1 – Mar 31)
    gross_paise      bigint NOT NULL DEFAULT 0,
    tds_paise        bigint NOT NULL DEFAULT 0,
    updated_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (creator_user_id, fy_label)
);

-- ---------------------------------------------------------------------------------------------
-- 6. Multi-Rail Payout Accounts, Payouts v2 & Instant Closed-Loop Credit Conversions
-- ---------------------------------------------------------------------------------------------
ALTER TABLE creator_payout_accounts
    ADD COLUMN IF NOT EXISTS provider            text NOT NULL DEFAULT 'razorpayx'
        CHECK (provider IN ('razorpayx', 'cashfree', 'razorpay_route', 'wise', 'dots', 'trolley', 'stripe_connect')),
    ADD COLUMN IF NOT EXISTS rail                text NOT NULL DEFAULT 'upi'
        CHECK (rail IN ('upi', 'imps', 'neft', 'ach', 'sepa', 'local_bank', 'paypal', 'usdc')),
    ADD COLUMN IF NOT EXISTS currency            text NOT NULL DEFAULT 'INR',
    ADD COLUMN IF NOT EXISTS country_iso2        text NOT NULL DEFAULT 'IN',
    ADD COLUMN IF NOT EXISTS verification_status text NOT NULL DEFAULT 'unverified'
        CHECK (verification_status IN ('unverified', 'pending', 'verified', 'failed')),
    ADD COLUMN IF NOT EXISTS verified_name       text NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS name_match_score    integer,
    ADD COLUMN IF NOT EXISTS auto_payout_cadence text NOT NULL DEFAULT 'weekly'
        CHECK (auto_payout_cadence IN ('weekly', 'monthly', 'manual'));

ALTER TABLE creator_payouts
    ADD COLUMN IF NOT EXISTS provider            text NOT NULL DEFAULT 'razorpayx',
    ADD COLUMN IF NOT EXISTS rail                text NOT NULL DEFAULT 'upi',
    ADD COLUMN IF NOT EXISTS currency            text NOT NULL DEFAULT 'INR',
    ADD COLUMN IF NOT EXISTS gross_paise         integer,
    ADD COLUMN IF NOT EXISTS tds_paise           integer NOT NULL DEFAULT 0 CHECK (tds_paise >= 0),
    ADD COLUMN IF NOT EXISTS payout_fee_paise    integer NOT NULL DEFAULT 0 CHECK (payout_fee_paise >= 0),
    ADD COLUMN IF NOT EXISTS fx_rate             numeric(14, 6),
    ADD COLUMN IF NOT EXISTS provider_payout_id  text,
    ADD COLUMN IF NOT EXISTS trigger_mode        text NOT NULL DEFAULT 'auto_sweep'
        CHECK (trigger_mode IN ('auto_sweep', 'on_demand', 'account_close')),
    ADD COLUMN IF NOT EXISTS journal_id          uuid REFERENCES ledger_journals (id);

CREATE TABLE IF NOT EXISTS creator_credit_conversions (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    creator_user_id    text NOT NULL,
    org_id             uuid,
    gross_paise        integer NOT NULL CHECK (gross_paise >= 1000),   -- min Rs 10
    tds_paise          integer NOT NULL DEFAULT 0 CHECK (tds_paise >= 0),
    net_paise          integer NOT NULL CHECK (net_paise > 0),
    bonus_bps          integer NOT NULL DEFAULT 1000 CHECK (bonus_bps BETWEEN 0 AND 2500), -- default +10%
    credited_paise     integer NOT NULL CHECK (credited_paise >= net_paise),
    credited_usd       numeric(12, 6) NOT NULL,
    journal_id         uuid REFERENCES ledger_journals (id),
    non_withdrawable   boolean NOT NULL DEFAULT true CHECK (non_withdrawable = true),
    created_at         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_creator_credit_conv_user ON creator_credit_conversions (creator_user_id, created_at DESC);
```

---

## 6. Pluggable Payout Rail Architecture & Phased Rollout

### 6.1 `PayoutProvider` Adapter Interface (`backend/app/services/payout_providers/base.py`)

Decouple `creator_earnings.py` from RazorpayX so switching or adding a rail never touches the ledger, hold logic, TDS engine, or UI:

```python
class PayoutProvider(Protocol):
    name: str  # "razorpayx" | "cashfree" | "wise" | "dots" | "trolley" | "stripe_connect"

    async def register_and_verify_account(
        self, *, creator_id: str, account: PayoutAccountInput
    ) -> VerifiedAccount:
        """Create beneficiary + run penny-drop / VPA validation before saving."""

    async def disburse(
        self, *, payout_id: str, account: StoredPayoutAccount,
        net_amount_minor: int, currency: str, narration: str
    ) -> DisbursementReceipt:
        """Idempotent push keyed by `payout_id`. Must never pay twice on retry."""

    async def fetch_status(self, *, provider_payout_id: str) -> DisbursementStatus:
        """Poll fallback when webhooks are delayed or missed."""

    def verify_webhook(self, *, raw_body: bytes, headers: Mapping[str, str]) -> WebhookEvent:
        """HMAC-SHA256 verified state transition (processed | reversed | failed)."""
```

### 6.2 Dynamic Thresholds, Speed & Fee Schedule (Creator-Friendly Design)

| Withdrawal Method | Rail / Provider | Minimum Threshold | Fee Shown Upfront | Settlement Speed | KYC Required |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **keळ Run Credits** *(closed-loop)* | Internal ledger → `org_wallet_credits` | **₹10** (`1000` paise) | **₹0 fee + 10% bonus compute credit** | **Instant (<1s)** | Light (email verified); TDS tracked on gross |
| **India UPI** | `razorpayx` or `cashfree` | **₹200** (`20000` paise) *(configurable down to ₹100)* | **₹0** (₹3–₹5 rail fee absorbed by keळ) | **Instant (seconds)** | VPA verify + PAN (for 0.1% 194-O vs 5% no-PAN) |
| **India Bank Transfer (IMPS/NEFT)** | `razorpayx` or `cashfree` | **₹500** (`50000` paise) | **₹0** (absorbed by keळ) | **Instant (IMPS) – 2h (NEFT)** | Penny-drop name match (≥75% score) + PAN |
| **International Local Bank / Wallet** | `dots` / `wise` / `trolley` / `stripe_connect` *(US entity)* | **\$25 USD** (~₹2,200) | Exact rail + FX spread shown before confirm | **Same-day – 2 business days** | W-8BEN / W-9 + bank verification |
| **Account-Close Exit Sweep** | Same as saved rail | **₹20** (UPI) / **\$5** (intl) | At-cost rail fee deducted if below std min | Standard | Verified account |

**Why this beats a flat ₹500 threshold:**
- A new creator whose Way sells 5 runs at ₹29 earns ~₹30: instead of feeling trapped at ₹30 / ₹500, they can **1-click convert ₹30 → ₹33 of keळ Run Credits** immediately to test/run other Ways and tools!
- At **₹200**, Indian creators cash out to **UPI with ₹0 fee** in seconds.
- Creators choose their cadence (**Weekly Auto**, **Monthly Auto**, or **Manual / Withdraw Now**).

### 6.3 Phased Rollout Plan (India-First → Global)

1. **Phase 1 — India Launch (Now, zero new legal entity needed):**
   - **Collections:** Razorpay (live today for INR UPI/cards/netbanking).
   - **Payouts:** `razorpayx` (already wired) + `cashfree` adapter as fast drop-in alternative (₹0 setup, instant UPI/IMPS + built-in VPA/penny-drop).
   - **Tax:** Progressive PAN collection at first cashout; TDS calculator implementing **Section 194-O** (0.1% / ₹5L Individual-HUF exemption / 5% no-PAN) with feature-flag switch to `194j_tech` / `194j_prof` pending CA sign-off.
   - **Instant Liquidity:** Ship 1-click **Convert to keळ Run Credits** (`+10%` bonus, non-withdrawable).
2. **Phase 2 — International Buyers (Still Indian Entity):**
   - **Inbound Global Checkout:** Add **Dodo Payments** (MoR) for non-INR buyers (USD/EUR cards, Apple Pay, global VAT/sales tax handled automatically).
   - **Repatriation:** Settle net MoR balances into India with automated digital **e-FIRA** (via Dodo / Skydo / Xflow) for zero-rated GST export LUT compliance.
   - **Payouts:** Pay Indian creators/tool-makers/model-hosts via Phase 1 INR rails (`razorpayx` / `cashfree`).
3. **Phase 3 — Global Creators & High-Volume Compliance:**
   - **Non-India Creators (Tools, Models, Harnesses, Ways):** Incorporate US subsidiary (Delaware C-Corp / Stripe Atlas); route international buyer collections into US Stripe/Dodo and pay non-India creators via **Stripe Connect / Global Payouts** or **Dots / Trolley / Wise** (automated W-8BEN/W-9/1099, zero FEMA Form 15CA/CB bottleneck).
   - **High-Volume India PA-Escrow Option:** If CA advises Posture B under RBI's Sept 2025 Master Directions at scale, enable the `razorpay_route` / Cashfree Easy Split adapter with T+7 delayed settlement so creator shares settle directly from PA Escrow.

---

## 7. Anti-Fraud, Self-Dealing, Reserves & Clawback Invariants

Compositional AI marketplaces have unique attack vectors that single-seller platforms don't face. Slice 14 enforces seven hard invariants:

1. **No Self-Dealing / Wash-Run Farming:**
   - If `buyer_user_id == procedures.owner_id`, `sale` and `referral_bonus` accrue **₹0**.
   - If `buyer_user_id == tool_owner_id` or `model_owner_id`, wholesale payout accrues **₹0** (buyer is running their own tool/model).
   - **Collusion Ring Detection:** Daily background check flags pairs/cliques where >60% of a creator's earnings come from ≤2 buyer accounts within 7 days and moves those accruals to `hold_reason = 'fraud_review'` (14-day manual/automated review).
2. **Anti-Stuffing (Looping Paid Tools / Custom Models to Drain Margin):**
   - Every step in `htn-kernel` enforces a hard `max_cost_inr` ceiling, and the gateway (`org_governance.reserve_call`) refuses any model/tool turn that would breach the run's cap.
   - Even in a worst-case race, `room_settlements` clamps `model_creator + tool_creator + harness_agent` strictly inside `gross - fee - supply_pool` — **total payouts across all actors can NEVER exceed the buyer's paid price**.
3. **Outcome-Gated Vesting:**
   - Earnings for ALL actors (`sale`, `subway_usage`, `tool_usage`, `model_usage`, `harness_usage`, `verifier`, `referral_bonus`) accrue **only once the run reaches `verified` / `done`**. Failed/rolled-back runs earn ₹0 and trigger the buyer's automatic free retry / 2-failure refund (S05 §3.3).
   - *(Exception: high-volume verified model/tool partners on an explicit platform SLA may opt into platform-covered call payouts funded from keळ's `refund_rate` reserve, flagged explicitly on their registration.)*
4. **Risk-Tiered Hold Windows:**
   - **New creator** (<30 days since first sale OR <5 verified paid runs): **14-day hold** (`hold_reason = 'new_creator_14d'`).
   - **Established creator** (≥30 days AND ≥5 verified runs AND refund rate <5%): **7-day hold** (`hold_reason = 'standard_7d'`).
   - **High-refund Way** (trailing 30-day refund rate >10%): automatic **21-day hold + 15% rolling reserve** until refund rate normalizes.
5. **Proportional Multi-Party Clawback on Refund / Chargeback:**
   - **Pre-payout refund:** Every `held` or un-disbursed `payable` earning tied to `purchase_id` (`sale`, `subway_usage`, `tool_usage`, `model_usage`, `harness_usage`, `verifier`, `referral_bonus`) transitions to `status = 'reversed'` in one transaction, with a balanced reversing `ledger_journal`.
   - **Post-payout refund / bank chargeback:** Insert per-actor negative `refund_debit` rows (`uq_creator_earnings_purchase_kind_creator`, `db/261`) for every paid actor on that purchase. Future payouts automatically net against negative balances; any creator with `net_payable_paise < 0` cannot withdraw or convert credits until cleared.
6. **Beneficiary Name-Match Gate (Anti-Hijack & Anti-Typo):**
   - Saving or changing a payout account runs penny-drop / VPA validation (`name_match_score >= 75` against verified legal name / PAN).
   - Changing a payout account triggers a **24-hour cooling-off lock** + email security notification before the next disbursement can fire.
7. **Daily Zero-Drift Reconciliation (`billing_reconcile.py`):**
   - Every 24 hours, assert four exact SQL invariants:
     1. Every `ledger_journals` row has `SUM(debit) = SUM(credit)`.
     2. For every `room_id`, `SUM(creator_earnings WHERE kind IN (sale, subway_usage, tool_usage, model_usage, harness_usage, verifier, upstream, referral_bonus)) = room_settlements.(creator + subway + tool_creator + model_creator + harness_agent + verifier + upstream + referral_bonus)`.
     3. Every `creator_payouts` row in `processed` state matches the provider's webhook/API settlement amount to the exact paisa.
     4. Any mismatch ≥ 1 paisa pauses `CREATOR_PAYOUTS` automatically and fires an owner alert.

---

## 8. API Contract & `/account/earnings` UX Specification

### 8.1 Backend Endpoints (`backend/app/mcp_server/earnings_routes.py`)

| Method & Route | Purpose | Key Request / Response Fields |
| :--- | :--- | :--- |
| `GET /v1/creator/earnings` | Unified balance + breakdown across all actor classes | `{ held_paise, payable_paise, in_payout_paise, paid_paise, negative_debit_paise, by_kind: { sale, subway_usage, tool_usage, model_usage, harness_usage, verifier, reviewer, referral_bonus, ad_share }, thresholds: { credits_paise, upi_paise, bank_paise, intl_usd_cents }, tax_status: { regime, pan_verified, fy_gross_paise, fy_exempt_remaining_paise }, account, payouts_on, payouts[] }` |
| `GET /v1/creator/earnings/ledger` | Paginated per-run receipt feed (`?kind=&cursor=`) | Each row: `{ id, created_at, kind, source_label, gross_paise, net_share_paise, tds_paise, status, available_at, run_id, waterfall_summary }` |
| `POST /v1/creator/payout-account` | Register & penny-drop/VPA-verify payout account | `{ provider?, rail, currency?, legal_name, vpa?, ifsc?, account_number?, auto_payout_cadence? }` → `{ kind, rail, label, verification_status, verified_name, cooldown_until }` |
| `POST /v1/creator/tax-profile` | Progressive PAN / GSTIN / W-8BEN submission | `{ country_iso2, entity_type, legal_name, pan?, gstin? }` → `{ pan_last4, pan_verified, tds_regime, effective_tds_bps }` |
| `POST /v1/creator/withdraw` | Creator-initiated on-demand withdrawal | `{ idempotency_key }` → verifies threshold + KYC + 24h cooldown + balance > 0 → creates `creator_payouts` row & dispatches immediately |
| `POST /v1/creator/convert-credits` | 1-click convert payable earnings → keळ Run Credits | `{ amount_paise, idempotency_key }` → computes TDS on gross, posts balanced `ledger_journal`, credits `org_wallet_credits` with `net * (1 + bonus_bps/10000)` (`non_withdrawable = true`) |
| `GET /v1/creator/tax-statements/{fy}` | Downloadable FY summary CSV/PDF + Form 16A bundle | Quarterly gross, TDS deducted, challan refs, payout receipts |
| `POST /v1/webhooks/payouts/{provider}` | Provider-signed async payout status webhook | Verifies HMAC-SHA256, updates `creator_payouts`, posts `payout_settled` or `payout_reversed` journal idempotently |

### 8.2 `/account/earnings` UI Upgrades (Following `docs/design.md` & `docs/ios_animation.md`)

1. **Zero-Stroke Tonal Summary Cards (`--surface` / `--paper` + `--shadow-card`):**
   - Four crisp metric tiles: **Held**, **Ready to pay**, **In flight**, **Paid lifetime** — plus an inline **Threshold Progress Bar** (*"₹145 / ₹200 for free instant UPI payout"*).
2. **Dual Action Strip (Never Traps Small Creators):**
   - Primary pill: **Withdraw ₹X via UPI** (enabled once `payable_paise >= threshold`, shows exact `Gross - TDS = Net arriving in seconds` preview before confirm).
   - Secondary pill: **Convert to keळ Run Credits (+10% bonus · ₹10 min)** (enabled as soon as `payable_paise >= 1000`, explicitly labeled *non-withdrawable compute credit*).
3. **Unified Source Filter Pills (`useSlideHighlight` iOS sliding pill):**
   - `All` | `Ways` | `Sub-Ways` | `Tools & Scripts` | `Models` | `Harnesses & Agents` | `Reviews & Verifications` | `Referrals & Ads`.
   - Clicking any ledger row opens a slide-down **Transparent Receipt** showing the exact paisa waterfall for that run (`Buyer paid → GST & PG fee → Net → Your share`).
4. **Progressive KYC Inline Banner:**
   - Never shown while `entries == 0`.
   - Appears gently when `payable_paise > 0` and `!pan_verified`: *"Add your PAN to keep TDS at 0.1% (₹0 up to ₹5L/yr for individuals) instead of the 5% no-PAN rate."*

---

## 9. Horizontal Implementation Slices

| Sub-Slice | Scope | Primary Files |
| :--- | :--- | :--- |
| **14.1 — Schema & Double-Entry Ledger Core** | Apply `db/273_slice14_creator_earnings_v2.sql`; build `backend/app/services/ledger.py` (`post_journal`, balanced debit/credit assertion, account balance queries) | `backend/db/273_slice14_creator_earnings_v2.sql`, `backend/app/services/ledger.py` |
| **14.2 — Compositional Multi-Actor Settlement** | Upgrade `way_pricing.py::settlement_split` (Hamilton allocator, new buckets, referral boost), log `listing_id`/`tokens`/`cost_paise`/`harness` in `attempts.py` & `agent_harnesses.py`, update `procedure_billing.py::settle_run` to accrue `sale`, `subway_usage`, `model_usage`, `tool_usage`, `harness_usage`, `verifier`, `upstream`, `referral_bonus` atomically | `backend/app/services/way_pricing.py`, `backend/app/services/procedure_billing.py`, `backend/app/providers/attempts.py`, `backend/app/services/agent_harnesses.py` |
| **14.3 — Pluggable Payout Providers & Verification** | Extract `payout_providers/` (`base.py`, `razorpayx.py`, `cashfree.py`), add penny-drop / VPA name verification, 24h account-change cooldown, webhook receiver, dynamic thresholds, and `POST /v1/creator/withdraw` | `backend/app/services/payout_providers/`, `backend/app/services/creator_earnings.py`, `backend/app/mcp_server/earnings_routes.py` |
| **14.4 — Tax/KYC Engine & Run Credit Conversion** | Implement `tax_engine.py` (194-O 0.1%/₹5L/5% no-PAN + 194-J toggle, FY accumulator, Form 26Q CSV export) and `convert_to_credits()` → `org_wallet_credits` (`non_withdrawable = true`) | `backend/app/services/tax_engine.py`, `backend/app/services/creator_earnings.py`, `backend/app/services/wallet.py` |
| **14.5 — Unified `/account/earnings` UI & Reconciliation** | Upgrade `routing_kell_frontend/app/account/earnings/page.tsx` with multi-actor tabs, threshold progress bar, instant credit conversion modal, transparent run receipt, progressive PAN/UPI card; add daily 1-paisa drift check in `billing_reconcile.py` | `routing_kell_frontend/app/account/earnings/page.tsx`, `backend/app/services/billing_reconcile.py` |
| **14.6 — Global Inbound (MoR) & Outbound (US Entity)** | Wire Dodo Payments inbound checkout adapter for non-INR buyers + pluggable `dots.py` / `wise.py` / `stripe_connect.py` outbound adapters gated by `PAYOUT_ENTITY_REGION` | `backend/app/services/dodo_billing.py`, `backend/app/services/payout_providers/{dots,wise,stripe_connect}.py` |

---

## 10. Exit Criteria & Verification Tests

1. **Exact Paisa Conservation (Property Test):** Across 10,000 randomized multi-actor runs (combining parent Way + 3 nested Sub-Ways + 4 `per_call` tools + 2 public custom models + 1 external A2A `[agent]` + verifier + upstream royalty + creator referral), `room_settlements` waterfall sums to `gross_paise` with **0-paisa drift**, all buckets are `>= 0`, and Hamilton remainder distribution matches `SUM(creator_earnings)` to the exact paisa.
2. **Harness Auto-Metering Test:** A Slice 13 `pi` harness run that executes 4 turns on a public `custom_model_listings` endpoint and 2 calls to a `per_call` MCP tool logs all 6 invocations under the parent `run_id`, settles both the model host (`model_usage`) and tool owner (`tool_usage`) at 90% of metered cost, and pays ₹0 to the open-source `pi` harness.
3. **BYO Zero-Payout Test:** Running a Way with buyer-supplied model keys (`tier='byo'`) and OAuth tool credentials (`byo_only`) produces `model_creator_paise = 0` and `tool_creator_paise = 0`.
4. **Double-Entry Immutability Test:** Attempting `UPDATE` or `DELETE` on `ledger_entries` raises a Postgres trigger exception; every posted `ledger_journals` row balances `SUM(debit) == SUM(credit)`.
5. **Multi-Party Refund Clawback Test:** Refunding a purchase *before* payout reverses all linked actor rows (`sale`, `subway_usage`, `model_usage`, `tool_usage`, `harness_usage`, `verifier`, `referral_bonus`); refunding *after* payout writes exact negative `refund_debit` rows per affected actor and blocks withdrawal until net balance is positive.
6. **194-O Tax Boundary Test:** Resident Individual with verified PAN pays 0% TDS up to ₹5,00,000 FY gross and 0.1% on the rupee crossing ₹5,00,000; Resident Individual *without* PAN pays 5% (§206AA) from ₹1; Company/LLP pays 0.1% from ₹1.
7. **Closed-Loop Credit Conversion Test:** Converting ₹50 (`5000` paise) of payable earnings deducts applicable TDS, posts a balanced `credit_conversion` journal, credits `org_wallet_credits` with `+10%` bonus (`non_withdrawable = true`), and rejects any attempt to withdraw converted credits back to fiat.
8. **Idempotent Disbursement & Webhook Recovery Test:** Re-running `pay()` or replaying a provider webhook twice never creates a duplicate `creator_payouts` transfer or double-debits a creator's ledger.
9. **Account-Change Cooldown & Penny-Drop Test:** Unverified/mismatched bank details (`name_match_score < 75`) are rejected; changing a verified account enforces a 24h hold before disbursement.
10. **CA / Legal Pre-Launch Sign-Off Gate (Required before `CREATOR_PAYOUTS=on`):**
    - [ ] Confirm **Posture A (Principal Reseller)** vs. **Posture B (Marketplace ECO / PA Escrow)** with Indian CA & fintech counsel under RBI Sept 2025 PA Master Directions.
    - [ ] Confirm applicable TDS section (`194-O` at 0.1% vs `194-J` at 2%/10%) and GST TCS (§52) applicability.
    - [ ] Confirm non-withdrawable keळ Run Credit terms of service exclude PPI classification.
    - [ ] Provision production `RAZORPAYX_*` or `CASHFREE_PAYOUTS_*` credentials + webhook secrets + Form 26Q quarterly filing cadence.
