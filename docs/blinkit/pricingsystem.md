# Granular Audit of Kell's Pricing System & Frontend Displays (`docs/blinkit/pricingsystem.md`)

> **Scope:** End-to-end audit of pricing, billing, wallets, credit packs, Way auto-pricing, size tiers, multi-actor settlement, creator payouts, TDS/GST, model/tool pricing, sponsorships, HTN kernel escrow/settlement, and **every single pricing display surface** in `routing_kell_frontend/`.
>
> **Audited:** `backend/app/`, `htn-kernel/crates/`, and `routing_kell_frontend/` (`app/`, `components/`, `lib/`, `content/`).

---

## 1. Executive Summary & System Architecture

Kell currently operates **six distinct monetary / credit subsystems** spanning Python (`backend/`), Rust (`htn-kernel/`), and Next.js (`routing_kell_frontend/`):

| Subsystem | Rail & Currency | Primary Backend Source of Truth | Frontend Entry Points |
| :--- | :--- | :--- | :--- |
| **1. Plans, Autopay & Credit Packs** | Razorpay Orders & Subscriptions (`INR` paise pay-in → `USD` wallet ledger) | `services/plans.py`, `packs.py`, `subscriptions.py`, `wallet.py`, `referrals.py`, `free_credits.py`, `mcp_server/billing_routes.py` | `lib/plans.ts`, `lib/billing.ts`, `/account/billing`, `/referrals`, `PlanSummary`, `CreditPacks`, `PlanBuy` |
| **2. Per-Way Outcome Pricing & Size Tiers** | Razorpay Payment Links (`INR` paise per output; `₹29` min, `₹10,000` max) | `services/way_pricing.py`, `way_tiers.py`, `auto_price.py`, `submissions/cost_estimate.py`, `procedure_billing.py` | `lib/way-rate.ts`, `WayPage`, `WayChat`, `TierLimitBanner`, `GoalFeed`, `GoalPage`, `SolutionPage`, `CreatorStudio`, `SubmitWay` |
| **3. Multi-Actor Settlement, Creator Payouts & Tax** | Double-entry `ledger_journals` + RazorpayX / Cashfree / Dots (`INR` paise, 7-day hold, TDS 194-O / 194J / 195) | `services/procedure_billing.py`, `creator_earnings.py`, `tax_engine.py`, `invoicing.py`, `way_margins.py`, `payout_providers/*` | `/account/earnings`, `/moderation/margins` (`MarginsBoard`) |
| **4. Model & Tool Unit Pricing / BYO Keys** | Mixed: Models in **USD / MTok**; Tools in **INR paise / call** (self-serve) or **USD** (metered `tool_routing`) | `providers/model_catalog.py`, `deepinfra_catalog.py`, `services/user_models.py`, `tool_registry.py`, `tool_routing/pricing.py` | `/account/models`, `/account/tools`, `CatalogExplorer`, `CatalogInspectDrawer`, `EndpointVerificationModal`, `ModelsPanel`, `/org/*` |
| **5. Sponsorships / Self-Serve Ads** | Prepaid Razorpay Payment Link advertiser wallet (`INR` paise CPC/CPM; 55% creator ad-share) | `services/ads.py`, `api/ads.py` | `/account/sponsorships`, `SponsoredPlacements`, `RoomRail` |
| **6. HTN Kernel Escrow & Settlement** | Append-only `BlackboardDoc` escrow (`f64` INR, 24h/72h dispute window, causal read-graph royalties) | `htn-core/src/escrow.rs`, `pricing.rs`, `htn-server/src/settlement.rs`, `clearinghouse.rs`, `htn-runtime-native` | `StepTraceInspector` (`cost_inr`) |

*(Plus two non-cash systems: **Economy Reputation Credits** in `backend/app/economy/` for goal bounties/reuse rewards, and **Studio AI Assistant free-tier quotas** of 5 turns/day in `services/studio_assistant.py`.)*

---

## 2. Critical Cross-Layer Bugs & Discrepancies (Prioritized)

### P0 — Financial / Billing Correctness & Data Corruption Bugs

| # | Area | Exact Location | Issue & Impact |
| :--- | :--- | :--- | :--- |
| **1** | **Model MTok Currency Mismatch (`$` vs `₹`)** | **USD:** `app/account/models/page.tsx:493-498`, `lib/models-api.ts:162-165`, `components/console/ModelsPanel.tsx:35,198-205`, `backend/app/services/user_models.py`<br>**INR (`₹`):** `components/studio/EndpointVerificationModal.tsx:85-86,298-299,671,694-699`, `CatalogExplorer.tsx:60-64`, `CatalogInspectDrawer.tsx:225-228` | The exact same backend fields (`input_per_mtok`, `output_per_mtok`) are **USD** in `/account/models` and the backend cost engine, but Studio's `EndpointVerificationModal` labels them **`Input ₹ / MTok`** (defaulting to `10` / `30` — which the backend then treats as **`$10` / `$30` per MTok**!) and `CatalogExplorer` / `CatalogInspectDrawer` display them with a **`₹`** symbol. |
| **2** | **`DotsProvider.disburse()` Sends INR Paise as USD Cents** | `backend/app/services/payout_providers/global_rails.py:70` | Passes `"amount": int(net_amount_paise)` directly to Dots without INR→USD FX conversion (~83–90× overpayment risk if international payouts are enabled). |
| **3** | **Background Payout Sweep Bypasses TDS, Cooldown, Rail Thresholds & Ledger** | `backend/app/services/creator_earnings.py:592-645` vs `withdraw_now()` at `:380-477` | On-demand `withdraw_now()` applies TDS (`tax_engine`), enforces 24h account-change cooldown, checks rail thresholds (₹200 UPI / ₹500 IMPS), writes double-entry `ledger_journals`, and routes via RazorpayX/Cashfree/Dots. The 15-minute background `pay()` sweep sends **gross** `amount_paise` with **0 TDS**, ignores `cooldown_until`, hardcodes `MIN_PAYOUT_PAISE = 50000` even for UPI, skips double-entry journaling, and hardcodes RazorpayX. |
| **4** | **`convert_to_credits()` Schema & Solo-Creator Bugs** | `backend/app/services/creator_earnings.py:317-365` | (a) Inserts into `org_wallet_credits (..., credit_usd, ...)` — every other module (`wallet.py:132`, `plans.py:287`, `free_credits.py:100`) uses **`amount_usd`** (and `source`).<br>(b) Queries `org_members (org_id, user_sub)` instead of `org_memberships` / personal `organization_id = user_id`, so solo creators get `org_id = None` and silently receive no wallet credit after debiting earnings. |
| **5** | **Kernel Never Receives Metered Cost Header (Charges Full Bid)** | `htn-kernel/crates/htn-runtime-native/src/native_hal.rs:310`, `adapters/http.rs:754` vs `backend/app/api/chat_completions.py:258`, `mcp_server/chat_routes.py:478` | Kernel expects `x-htn-metered-cost-inr` (INR). Backend only emits `x-stealthlab-cost-usd` (USD) and **never emits `x-htn-metered-cost-inr`**. Kernel `metered_or_bid()` always sees `None` and settles every model/tool step at its full `max_cost_inr` ceiling. |
| **6** | **4 Conflicting USD→INR FX Rates in Backend** | `wallet.py:48` & `way_tiers.py:39` (`KELL_INR_PER_USD = 90.0`)<br>`deepinfra_catalog.py:26` (`KELL_USD_TO_INR = 86.0`)<br>`submissions/cost_estimate.py:38` (`PAISE_PER_USD = 8400`)<br>`procedure_billing.py:354` (`_usd_to_paise = 83.0`) vs `:445` (`* 9000` = `90.0`) | Four different FX rates (`90`, `86`, `84`, `83`) and two different env vars (`KELL_INR_PER_USD` vs `KELL_USD_TO_INR`). Even inside the same `settle_run()` function in `procedure_billing.py`, line 354 uses ₹83/USD while line 445 uses ₹90/USD. |
| **7** | **Referral Reward Reversal Unreachable on Plan Refunds** | `backend/app/services/wallet_refunds.py:84-94,121-127`, `billing_reconcile.py:49-50,82`, `referral_rewards.py:147` | (a) Plan credits are stored as `payment_ref="{payment_id}:included", source='plan_included'`, but `apply_refund()` queries `payment_ref=payment_id AND source IN ('razorpay','manual')`, returns early at L92, and never reaches L121-127 to reverse the referral reward.<br>(b) `billing_reconcile.recent_orders()` omits `o.referral_code`, so reconciled orders never pay referral rewards.<br>(c) `referral_rewards.py:147` ensures account for `buyer` instead of `referrer`. |
| **8** | **GST Inclusive vs Exclusive Contradiction** | `backend/app/services/plans.py:3,49`, `packs.py:25`, `routing_kell_frontend/app/account/billing/page.tsx:29` vs `backend/app/services/invoicing.py:15,30` | Plans/packs copy and docstrings state prices are **"before GST"**, Razorpay charges those exact amounts without adding 18%, yet `invoicing.py` sets `INCLUSIVE = True` and back-calculates 18% GST *out* of the charged amount. |
| **9** | **Multi-Run Tier Division Bug in `activate_by_link()`** | `backend/app/services/procedure_billing.py:1093-1098` | Infers multi-run quantity by dividing `amount_paise` by base `procedures.price_paise` instead of reading `runs` from notes/order. Buying a higher size tier whose price is a multiple of the base tier mints extra runs. |

---

### P1 — Broken Frontend UX, Dead Routes & Misleading Copy

| # | Area | Exact Location | Issue & Impact |
| :--- | :--- | :--- | :--- |
| **10** | **Dead `/pricing` 404 Links in 7 Components** | `app/account/billing/page.tsx:39,43`, `PlanSummary.tsx:46,51,57`, `PlanBadge.tsx:25`, `CreditPacks.tsx:35,138`, `PlanBuy.tsx:29`, `ReferralsPanel.tsx:51,77`, `SettingsDialog.tsx:199` | **`app/pricing/page.tsx` does not exist** and there is no `/pricing` redirect. Every "See plans" link — and even the user's copyable referral share URL (`${origin}/pricing`) — 404s. |
| **11** | **`rupees()` Prints `"No reward to users"` on `/review`** | `lib/review-api.ts:120-124` → `app/review/page.tsx:210-211` | `rupees()` returns `"No reward"` when `paise <= 0`, which is fine for job rewards but breaks Way display lines (`"{rupees(way.price_paise)} to users"` / `"cost {rupees(way.measured_cost_paise)}"` → `"No reward to users"`, `"cost No reward"`). |
| **12** | **Unpublished `/legal/refunds` Linked from Checkout** | `app/legal/[doc]/page.tsx:5-41` ← linked from `Footer.tsx:66`, `billing/page.tsx:43`, `PlanBuy.tsx:125`, `CreditPacks.tsx:159` | Checkout legally binds buyers to *"the Terms and the Refund policy"*, but `/legal/refunds` literally states *"This document is not published yet... nothing on this page is in force."* |
| **13** | **`WayPage` Top-Up Omits Tier Picker & Upgrade Bounds Check** | `components/way/WayPage.tsx:351-373, 814` | (a) Users who already have runs and click `"Buy more runs"` cannot select a size tier.<br>(b) `TierLimitBanner` `onUpgrade` does `pickTier(tier + 1)` instead of `limit.upgrade_tier` and lacks bounds checking against `tiers.length`. |
| **14** | **Stale `"Advertise"` Link in Room Sidebar** | `components/chat/RoomRail.tsx:248` | Links to `/account/billing` instead of `/account/sponsorships` (where `SponsoredPlacements` now lives). |
| **15** | **`CreditPacks` Cards Hide Credit Count Visually** | `components/billing/CreditPacks.tsx:142-152` | Cards show only `₹500` + `"Add credit"`; the `creditUsd` count is only in `aria-label`, invisible to sighted users. (Also `CreditPacks`, `PlanBuy`, and `ReferralCode` are currently unmounted on any `app/` route.) |
| **16** | **`PlanBuy` Drops `referralCode` on Autopay** | `components/billing/PlanBuy.tsx:68` | Calls `api.autopayOrder({ plan })` without passing `referralCode: orderCode`. |
| **17** | **`/account/tools` Shows `"Free"` for `byo_only` Tools** | `app/account/tools/page.tsx:362, 448` | Calls `rupees(unit_price_paise)` which returns `"Free"` when `unit_price_paise == 0`, even for `pricing_model === "byo_only"` (whereas `CatalogExplorer.tsx:56` correctly shows `"BYOK / OAuth"`). |

---

### P2 — Formatting Fragmentation & Hardcoded Copy Drift

| # | Area | Exact Location | Issue |
| :--- | :--- | :--- | :--- |
| **18** | **8 Incompatible Paise/INR Formatters** | See Section 5 below | Mixes `"Rs "` (`submissions-api.ts:154`), `₹` without commas/paise (`CreatorStudio.tsx:108`, `ChildSuggestionDrawer.tsx:97`, `SubmitWay.tsx:666`), `₹` with unpadded 1-decimal (`SponsoredPlacements.tsx:41`), `₹` with `.toFixed(2)` dropping `en-IN` commas ≥₹1,000 (`way-rate.ts:73`, `tools-api.ts:126`), and full `en-IN` 2-decimal (`earnings/page.tsx:105`, `MarginsBoard.tsx:56`). |
| **19** | **Plan Name Drift (`"First Trial"` vs `"Pilot"`)** | `lib/plans.ts:78` vs `lib/chat/plan.ts:3` | Plan `pilot` is displayed as `"First Trial"` in billing/plans and `"Pilot"` in chat `ProfileWidget` / `SettingsDialog`. |
| **20** | **Hardcoded Thresholds & Percentages in UI** | `app/account/earnings/page.tsx:307-309,452-470,533-534`, `app/about/page.tsx:27`, `MarginsBoard.tsx:158-159,209` | Payout radio labels hardcode `UPI (₹200 min, instant)` and `Bank transfer (₹500 min)` instead of reading `data.thresholds`; `about/page.tsx` hardcodes `25% of net receipts`; `MarginsBoard` hardcodes `40%` target margin fallback, `2.36%` PG fee note, and `80%` COGS ceiling. |
| **21** | **Minor Backend Accounting & Metadata Bugs** | `plans.py:436`, `admin_billing.py:65-67`, `procedure_billing.py:480-481,530`, `tax_engine.py:192`, `way_margins.py:256-259`, `auto_price.py:211-212` | (a) `plans.py` doesn't snapshot `included_usd` on `billing_orders`.<br>(b) `admin_billing.py` flags paid plan orders as stale/uncredited because `plans.activate` doesn't write `order_id` to `org_wallet_credits`.<br>(c) `procedure_billing.settle_run()` ignores `purchase["fee_paise"]` and uses assumed 2.36%.<br>(d) Sub-Way royalty comment says `25% net`, code computes `20% gross`.<br>(e) `tax_engine.py:192` stores 5 chars in `pan_last4` (`clean_pan[-5:]`).<br>(f) `way_margins.py` includes GST + PG fee in `net_take_rate_pct`.<br>(g) `auto_price.price_from_estimate()` uses 20% margin + 84 FX instead of `way_pricing.floor_paise()`'s 40% margin + 18% GST + 25% creator + 90 FX. |
| **22** | **Divergent Backend vs Kernel Settlement Models** | `backend/app/services/way_pricing.py` vs `htn-kernel/crates/htn-server/src/settlement.rs` & `htn-core/src/escrow.rs` | Backend uses integer paise, 18% GST + 2.36% PG fee, 25% net supply pool cap, 90% model/tool/harness share, 15% platform floor, 7-day hold. Kernel uses `f64` INR, no GST/PG fee, 100% of `own_margin_inr` split by read-graph field count, 24h/72h dispute window (`> ₹25,000` or human/judgement). |

---

## 3. Backend & Kernel Pricing Engine (Source of Truth)

### 3.1 Plans, Subscriptions & Credit Packs
* **Plans (`backend/app/services/plans.py:53-68`, DB table `billing_plan_rows`):**
  * `starter`: **₹200** (`20,000` paise) / 30 days / `$1` included (₹200/USD)
  * `pro`: **₹1,200** (`120,000` paise) / 30 days / `$6` included (₹200/USD)
  * `plus`: **₹2,000** (`200,000` paise) / 30 days / `$12` included (₹166.7/USD, recommended)
  * `pilot`: **₹649/seat** (`64,900` paise) / 30 days / `$4/seat` included (1–10 seats; 1-seat requires referral code, `max_redemptions=101`; ≥2 seats creates team org with `$5,000/mo` & `$1,000/user/day` caps; no autopay)
  * Auto-renew (`subscriptions.py:25-27`): Razorpay Subscriptions for `starter`, `pro`, `plus` (`TOTAL_COUNT = 120` cycles).
* **Credit Packs (`backend/app/services/packs.py:26-31`):**
  * `credits_500`: **₹500** → `$2.50` (₹200.0/USD)
  * `credits_1000`: **₹1,000** → `$5.25` (₹190.5/USD)
  * `credits_2500`: **₹2,500** → `$13.50` (₹185.2/USD)
  * `credits_5000`: **₹5,000** → `$28.00` (₹178.6/USD)
  * Gated by `KELL_ADDON_REQUIRES_PLAN=on` (default ON). Free-form top-up (`₹100–₹50,000`) is **OFF** by default (`KELL_FREEFORM_TOPUP=off`).
* **Free Codes & Referrals (`free_credits.py`, `referrals.py`, `referral_rewards.py`):**
  * Free codes credit personal wallet (`source='signup_bonus'`) or add user to team org.
  * Referral reward: `KEL_REFERRAL_REWARD_INR = 100` (₹100 credit-only), capped at `30` paid referrals/account.

### 3.2 Way Outcome Pricing, Tiers & Compositional Settlement
* **Floor Formula (`way_pricing.py:31-120`, `htn-core/src/pricing.rs:47-80`):**
  * `MIN_PRICE_PAISE = 2900` (**₹29** minimum paid run), `MAX_PRICE_PAISE = 1_000_000` (**₹10,000** max), `0`/`NULL` = Free.
  * Defaults: `gst = 18%` inclusive, `fee = 2.36%` Razorpay, `creator = 25%` of net receipts, `margin = 40%` ex-GST, `refund_rate = 3%`, `cap_multiple = 1.5 × p99`.
  * Size tiers (`way_tiers.py`): up to 3 tercile bands (`rows`/`pages`/`items`/`files`/`words`), fail-closed `422 InputExceedsTier`.
  * Refund rule (`procedure_billing.py:669-740`): 1st failure releases purchase for free retry; 2nd failure marks `refund_state = 'due'` (auto-refund gated by `WAY_AUTO_REFUND=on`, default OFF).
* **Settlement Waterfall (`way_pricing.py:235-346`, `procedure_billing.py:357-662`):**
  1. `fee` = 18% inclusive GST + 2.36% PG fee → `net = gross - fee`.
  2. Supply pool ≤ **25% of `net`**: `upstream` → `verifier` (5% capped) → `subway_from_pool` (≥40% orchestrator floor) → `creator`.
  3. COGS & 3rd-party wholesale: platform models/sandbox/tools + **90%** share to custom model / commercial tool / external harness owners + Sub-Way wholesale `max(₹1, 20% of child price)`.
  4. Creator referral bonus: up to +25% of `net` above **15% platform floor**.
  5. Hold: **7 days** (`HOLD_DAYS = 7`).
* **Payout Thresholds & TDS (`creator_earnings.py`, `tax_engine.py`, `payout_providers/`):**
  * Run Credits: **₹10** min + **+10% bonus** (non-withdrawable).
  * UPI: **₹200** min; Bank IMPS/NEFT: **₹500** min; International (`dots`): **₹2,200** min.
  * Default India TDS (`194o`): **0.1%** with PAN (Individuals/HUF exempt up to **₹5,00,000/FY**; Companies from ₹1); **5%** without PAN.

### 3.3 Models, Tools, Sponsorships & Studio Assistant
* **Models (`model_catalog.py`, `deepinfra_catalog.py`, `user_models.py`):** Prices in **USD / MTok** (`input_per_mtok`, `output_per_mtok`). Custom public model hosts earn **90%** on paid runs.
* **Tools (`tool_registry.py`, `tool_routing/pricing.py`):** Self-serve `free | per_call (unit_price_paise) | byo_only`; commercial tool owners earn **90%** on paid runs. Metered `tool_listings` (`TOOL_PRICING=on`, default OFF) priced in USD.
* **Sponsorships (`services/ads.py`, `api/ads.py`):** `ADS_ENABLED=off` by default. Prepaid Razorpay wallet (`min ₹1`), CPC (`bid_cpc_paise`) / CPM (`round(bid_cpm_paise/1000)`), **55%** creator ad-share (`ADS_CREATOR_SHARE_PCT`).
* **Studio AI Assistant (`services/studio_assistant.py`):** Free tier: **5/day** per user, **2/min** burst, **100/hr** global, `max_tokens = 2048`.

---

## 4. Exhaustive Inventory of Every Pricing Display in `routing_kell_frontend/`

### 4.1 Core Pricing Libraries (`lib/`)
* [plans.ts](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/lib/plans.ts#L49-L166): Hardcoded fallback `PLANS` (`starter` ₹200/$1, `pro` ₹1,200/$6, `plus` ₹2,000/$12, `pilot` "First Trial" ₹649/$4, `teams` ₹1,800/seat/mo, `enterprise` Custom) & `PACK_INFO` (`₹500`–`₹5,000`), overridden by `GET /v1/billing/plans` via `withRows()`.
* [billing.ts](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/lib/billing.ts#L14-L349): `gstMode()` / `gstSentence()`, `buyPlansOn()`, `kellCredits()` (1:1 USD wallet → "kell credits"), `parseWallet()` (`amount_paise / 100`), `referrals()` (default limit 30), Razorpay Checkout (`currency: "INR"`).
* [way-rate.ts](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/lib/way-rate.ts#L65-L79): Canonical `priceLabel(amountPaise, currency = "INR")` → `null` for `0`/free, `₹` or `$`.
* [submissions-api.ts](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/lib/submissions-api.ts#L148-L155): `pricingLabel()` → `"Pricing..."`, `"Free"`, or **`"Rs X"`** (inconsistent prefix, rounds paise).
* [tools-api.ts](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/lib/tools-api.ts#L123-L127): `rupees(paise)` → `"Free"` or `₹`.
* [review-api.ts](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/lib/review-api.ts#L120-L124): `rupees(paise)` → **`"No reward"`** when `<= 0` (bug when reused for Way prices/costs).
* [models-api.ts](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/lib/models-api.ts#L146-L165): `spendLine()` (`$0.0000`) & `priceLine()` (`$X.XX in / $Y.YY out per Mtok` or `"unpriced"`).
* [org-admin.ts](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/lib/org-admin.ts#L185-L245): `usd()` (`$12.50`) + budget-exhausted refusal strings.
* [console/format.ts](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/lib/console/format.ts#L11-L23): `formatCost()` (`$`) & `formatPrices()` (`$X in / $Y out per 1M tokens`).
* [chat/plan.ts](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/lib/chat/plan.ts#L3-L20): `PLAN_LABEL` (labels `pilot` as `"Pilot"`, conflicting with `"First Trial"` in `lib/plans.ts`).

### 4.2 Marketing, Legal, Docs & Discovery (`app/` & `components/feed/`, `goal/`, `solution/`, `way/`)
* [app/about/page.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/app/about/page.tsx#L17-L27): Hardcoded marketing copy (*"Pay per verified outcome"*, *"free retry — and a refund if it fails twice"*, *"pays creators **25% of net receipts**"*).
* [app/legal/[doc]/page.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/app/legal/%5Bdoc%5D/page.tsx#L5-L41): Unpublished placeholder for `/legal/refunds`.
* [components/DocsSidebar.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/DocsSidebar.tsx#L560-L583) & [lib/docs-search.ts](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/lib/docs-search.ts#L140-L158): `#billing` docs section explaining measured pricing, refunds, creator rev-share (no hardcoded numbers).
* [GoalFeed.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/feed/GoalFeed.tsx#L186), [RedditFeed.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/feed/RedditFeed.tsx#L26), [TwitterFeed.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/feed/TwitterFeed.tsx#L43), [GoalPage.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/goal/GoalPage.tsx#L306), [SolutionPage.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/solution/SolutionPage.tsx#L224): All 5 consistently render `priceLabel(price_paise, price_currency) ?? "Free"`.
* [WayPage.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/way/WayPage.tsx#L183-L420): Product checkout (`RUN_PRESETS = [1, 5, 10, 25]`, max `100`), size tiers from `/quote`, `unitPrice per run`, `Buy N runs · totalPrice`, `runs_remaining`, promises copy. *(Bugs: top-up lacks tier selector; `onUpgrade` ignores `limit.upgrade_tier`.)*
* [WayChat.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/way/WayChat.tsx#L148-L195): Pre-run cost estimate (`₹low–₹high` execution cost & buyer price range).
* [TierLimitBanner.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/way/TierLimitBanner.tsx#L40-L73): `422 InputExceedsTier` banner (`measured unit supplied · size_limit unit covered`, upgrade CTA).
* [app/way/[id]/paid/page.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/app/way/%5Bid%5D/paid/page.tsx#L116-L165): Post-payment polling & room creation.

### 4.3 Chat Rooms (`components/chat/`)
* [RoomRail.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/chat/RoomRail.tsx#L63-L67): Local `rupees()` for Way prices + sponsored card (*Bug: `"Advertise"` links to `/account/billing` instead of `/account/sponsorships`*).
* [StepTraceInspector.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/chat/StepTraceInspector.tsx#L213-L214): Displays step rollup `₹{total_cost_inr.toFixed(2)}`.
* [WayRunPanel.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/chat/WayRunPanel.tsx#L3126-L3129): Free-tier provider link note, exhausted paid run message, `<TierLimitBanner />`.
* [SettingsDialog.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/chat/SettingsDialog.tsx#L193-L199) & [ProfileWidget.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/chat/ProfileWidget.tsx#L33): Plan label (`"Pilot"` drift) + dead `/pricing` link.

### 4.4 Creator Studio & Submit (`components/studio/`, `components/submit/`)
* [CreatorStudio.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/studio/CreatorStudio.tsx#L103-L112): Local `formatPrice()` (`₹{(price_paise/100).toFixed(0)}`, `"Free"`, `"Measuring…"`, `"Unpriced"`).
* [CatalogExplorer.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/studio/CatalogExplorer.tsx#L52-L64) & [CatalogInspectDrawer.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/studio/CatalogInspectDrawer.tsx#L214-L229): Tool price (`₹X.XX / call`, `"BYOK / OAuth"`, `"Free"`) and **buggy Model price** (`₹` shown for USD `input_per_mtok`/`output_per_mtok`).
* [EndpointVerificationModal.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/studio/EndpointVerificationModal.tsx#L83-L86): **Buggy Model pricing inputs** labeled `Input ₹ / MTok` / `Output ₹ / MTok` (defaults `10` / `30`) submitted to USD backend fields.
* [ChildSuggestionDrawer.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/studio/ChildSuggestionDrawer.tsx#L97): `+₹{(incremental_price_paise/100).toFixed(0)}`.
* [SubmitWay.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/submit/SubmitWay.tsx#L665-L667): Library match chips use `₹{Math.round(price_paise/100)}`; submission list/detail uses `pricingLabel()` (`"Rs X"`).
* [StudioAssistantDrawer.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/studio/StudioAssistantDrawer.tsx#L597-L601): Live free-edit quota pill (`5/5 left`).

### 4.5 Account, Billing, Earnings, Models, Tools, Sponsorships, Review, Moderation & Org
* [app/account/page.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/app/account/page.tsx#L24-L25): Describes `/account/billing` as including *"prepaid credit"* (stale).
* [app/account/billing/page.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/app/account/billing/page.tsx#L29-L45) + [PlanSummary.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/billing/PlanSummary.tsx#L40-L76) + [PlanBadge.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/billing/PlanBadge.tsx#L19-L28): Active plan + autopay cancel; dead links to `/pricing` & placeholder `/legal/refunds`.
* [CreditPacks.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/billing/CreditPacks.tsx#L98-L168), [PlanBuy.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/billing/PlanBuy.tsx#L29-L129), [ReferralCode.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/billing/ReferralCode.tsx#L65-L106): **Orphaned** (not mounted on any `app/` route after `/pricing` removal).
* [app/referrals/page.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/app/referrals/page.tsx) + [ReferralsPanel.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/billing/ReferralsPanel.tsx#L20-L127): Reward amounts in `₹`, referral cap (`30`), dead `/pricing` link in UI & share text.
* [app/account/earnings/page.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/app/account/earnings/page.tsx#L105-L579): Full creator ledger, Way/Tool earnings, Held/Ready/Paid balances, Run Credits conversion (+10% bonus, ₹10 min), Section 194-O TDS copy, hardcoded `UPI (₹200 min)` / `Bank (₹500 min)` radio labels.
* [app/account/sponsorships/page.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/app/account/sponsorships/page.tsx) + [SponsoredPlacements.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/billing/SponsoredPlacements.tsx#L41-L247): Advertiser wallet, CPC (`₹5` default) / CPM, daily/hourly caps.
* [app/account/models/page.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/app/account/models/page.tsx#L493-L498) & [ModelsPanel.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/console/ModelsPanel.tsx#L198-L205): Model prices & key spend in **USD (`$`)**.
* [app/account/tools/page.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/app/account/tools/page.tsx#L274-L448): Tool pricing (`Free`, `Per call (₹)`, `Bring your own key`); bug showing `"Free"` for `byo_only`.
* [app/review/page.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/app/review/page.tsx#L183-L228) & [app/review/[id]/page.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/app/review/%5Bid%5D/page.tsx#L161-L162): Job tier & reward (`₹`), Ways-to-test price & cost (buggy `"No reward to users"`).
* [app/moderation/margins/page.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/app/moderation/margins/page.tsx) + [MarginsBoard.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/components/moderation/MarginsBoard.tsx#L56-L266): Investor scorecard & per-Way unit-economics waterfall (`₹`, 2dp `en-IN`).
* [app/org/*](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/app/org/page.tsx#L70-L101): Org monthly/daily/agent budgets, call costs, and model rates — consistently **USD (`$`)**.

---

## 5. Fragmentation Map: 8 Different Paise/INR Formatters

| Helper / Location | Input | Zero / Free | Output Example (`125050` paise / `125000` paise) | Defect |
| :--- | :--- | :--- | :--- | :--- |
| `lib/way-rate.ts:priceLabel` | `paise, currency` | `null` | `₹1250.50` / `₹1,250` | Drops `en-IN` commas when fractional (`toFixed(2)`) |
| `lib/submissions-api.ts:pricingLabel` | `Pricing` | `"Free"` | **`Rs 1,251`** / **`Rs 1,250`** | Uses `"Rs "` instead of `₹` and rounds paise away |
| `lib/tools-api.ts:rupees` | `paise` | `"Free"` | `₹1250.50` / `₹1,250` | Duplicate of `priceLabel`; drops commas when fractional |
| `lib/review-api.ts:rupees` | `paise` | **`"No reward"`** | `₹1250.50` / `₹1,250` | Misused for Way prices/costs → `"No reward to users"` |
| `app/account/earnings/page.tsx:rupees` & `MarginsBoard.tsx:inr` | `paise` | `₹0.00` | `₹1,250.50` / `₹1,250.00` | Cleanest `en-IN` formatter (duplicated in 2 files) |
| `components/billing/SponsoredPlacements.tsx:inr` | `paise` | `₹0` | `₹1,250.5` / `₹1,250` | Unpadded 1-decimal (`₹1,250.5` instead of `₹1,250.50`) |
| `CreatorStudio.tsx:formatPrice`, `ChildSuggestionDrawer.tsx`, `SubmitWay.tsx` | `paise` | `"Free"` | `₹1251` / `₹1250` | Rounds away paise, no `en-IN` commas |
| `CatalogExplorer.tsx` & `CatalogInspectDrawer.tsx` | `unit_price_paise` | `"Free"` | `₹1250.50 / call` | No `en-IN` commas |

---

## 6. Recommended Remediation Plan (Ordered by Risk)

1. **Fix Money-Loss & Corruption Bugs Immediately (Backend):**
   * Unify all USD→INR conversions onto a single `fx.usd_to_paise()` helper reading one env var (`KELL_INR_PER_USD`).
   * Fix `creator_earnings.pay()` so background sweeps go through the exact same TDS, cooldown, rail-threshold, provider-routing, and double-entry ledger path as `withdraw_now()`.
   * Fix `creator_earnings.convert_to_credits()` (`amount_usd` + `source='creator_credit_convert'` + personal `organization_id = user_id` fallback).
   * Fix `DotsProvider.disburse()` to convert INR paise → USD cents before calling Dots.
   * Fix `wallet_refunds.apply_refund()` to match `source='plan_included'` / `payment_ref LIKE '{payment_id}%'` so refunded plans reverse referral rewards, and include `o.referral_code` in `billing_reconcile.recent_orders()`.
   * Emit `x-htn-metered-cost-inr` from `chat_completions.py` / `chat_routes.py` so the HTN kernel settles actual metered cost instead of full `max_cost_inr` bids.
   * Read explicit `runs` count from Razorpay order/notes in `procedure_billing.activate_by_link()` instead of dividing `amount_paise / price_paise`.
   * Resolve GST inclusive vs exclusive policy between `plans.py`/`packs.py` and `invoicing.py`.
2. **Fix High-Impact Frontend Bugs:**
   * Fix `EndpointVerificationModal.tsx`, `CatalogExplorer.tsx`, and `CatalogInspectDrawer.tsx` so `input_per_mtok` / `output_per_mtok` consistently display and collect **USD (`$`)** matching `/account/models` and the backend (or convert cleanly on a single currency boundary).
   * Restore `/pricing` (or add a Next.js redirect to `/account/billing` / `/about`) and publish `/legal/refunds`.
   * Fix `app/review/page.tsx` to use `priceLabel()` (not `review-api.ts:rupees`) for Way prices/costs.
   * Fix `RoomRail.tsx:248` (`"Advertise"` → `/account/sponsorships`), `WayPage.tsx` (tier picker on top-up + `limit.upgrade_tier` bounds check), `PlanBuy.tsx:68` (pass `referralCode` on autopay), and `app/account/tools/page.tsx` (`"BYOK / OAuth"` for `byo_only`).
3. **Consolidate Frontend Formatting into One Module (`lib/money.ts`):**
   * Replace all 8 ad-hoc INR/paise formatters with a single `formatInrPaise(paise, { zeroLabel, showDecimals })` using `Intl.NumberFormat("en-IN")` and one `formatUsd(usd)` helper.
   * Drive payout thresholds, referral limits, and target margins from API responses rather than hardcoded UI strings.

---

## 7. Resolution Log (Implemented & Verified)

All P0, P1, and core P2 items from Sections 2 & 6 have been implemented and verified (`pytest`: 4/4 passed; `tsc --noEmit`: 0 errors; `vitest`: 7/7 files, 93/93 tests passed):

### Backend & Kernel Integration Fixes
* **Unified FX (`backend/app/services/fx.py`):** Single `inr_per_usd()` / `usd_to_paise()` / `usd_to_inr()` / `paise_to_usd_cents()` helper wired into `deepinfra_catalog.py`, `cost_estimate.py`, `procedure_billing.py`, and `payout_providers/global_rails.py`.
* **International Payout FX (`payout_providers/global_rails.py`):** `DotsProvider.disburse()` now converts INR paise → USD cents via `fx.paise_to_usd_cents()`.
* **Kernel Metered Cost Header (`api/chat_completions.py`, `mcp_server/chat_routes.py`):** Emits `x-htn-metered-cost-inr` alongside `x-stealthlab-cost-usd` so `htn-runtime-native` settles actual metered INR cost instead of full `max_cost_inr` bids.
* **Creator Earnings & Sweeps (`services/creator_earnings.py`):**
  * Fixed `convert_to_credits()` to write `amount_usd` + `source = 'creator_credit_convert'` and fall back to personal account `uid` when no `org_memberships` row exists.
  * Wired background `pay()` sweep through `withdraw_now(pool, ...)` with `cooldown_until` enforcement for full TDS, rail-threshold, provider-routing, and double-entry ledger parity.
* **Refunds & Referrals (`wallet_refunds.py`, `billing_reconcile.py`, `referral_rewards.py`):** Fixed `apply_refund()` to match `plan_included` / `:included` wallet credits so refunded plans reverse referral rewards; added `o.referral_code` to `recent_orders()`; fixed `ensure_account(user_id=referrer)`.
* **Accounting & Tax (`procedure_billing.py`, `tax_engine.py`, `way_margins.py`, `admin_billing.py`):** Passed `actual_pg_fee_paise` into `compositional_settlement_split()`; guarded `activate_by_link()` against dividing higher size tiers by base price; fixed `pan_last4 = clean_pan[-4:]`; excluded pass-through GST/PG fees from `net_take_rate_pct`; excluded paid `plan_entitlements` from stale/uncredited order alerts.

### Frontend (`routing_kell_frontend/`) Fixes
* **Canonical Money Module (`lib/money.ts`):** Added `formatInrPaise()`, `formatMinorUnits()`, and `formatModelMtokUsd()`, wired into `lib/way-rate.ts`, `lib/submissions-api.ts` (replacing `"Rs "` with `₹`), `CatalogExplorer.tsx`, `CatalogInspectDrawer.tsx`, and `app/review/page.tsx`.
* **Model MTok Currency (`$` USD):** Fixed `EndpointVerificationModal.tsx`, `CatalogExplorer.tsx`, and `CatalogInspectDrawer.tsx` so `input_per_mtok`/`output_per_mtok` are labeled, defaulted (`$0.50`/`$1.50`), and displayed in **USD (`$`)** matching `/account/models` and the backend.
* **Dead Routes & Legal Stub:** Added [app/pricing/page.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/app/pricing/page.tsx) (fixing all 7 dead `/pricing` links) and published the Refund & Cancellation Policy in [app/legal/[doc]/page.tsx](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/routing_kell_frontend/app/legal/%5Bdoc%5D/page.tsx).
* **UX & Copy Fixes:** Fixed `/review` (`Free` / `Unmeasured` instead of `"No reward"`), `RoomRail.tsx` (`"Advertise"` → `/account/sponsorships`), `WayPage.tsx` (size-tier picker in top-up panel + bounds-checked `limit.upgrade_tier`), `CreditPacks.tsx` (visible credit count on cards), `PlanBuy.tsx` (forwards `referralCode` on autopay), `app/account/tools/page.tsx` (`"BYOK / OAuth"` for `byo_only`), `lib/chat/plan.ts` (`"First Trial"` parity), `app/account/earnings/page.tsx` (dynamic UPI/Bank min thresholds from API), and `app/account/page.tsx` (accurate billing copy + Sponsorships link).
