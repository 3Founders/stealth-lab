# Creators Plan & Codebase Inventory (`docs/blinkit/creators.md`)

**Status:** Part A documents everything **already implemented** in the repository as of 2026-12-09. Part B lays out the concrete plan and creator-facing features to build next across procedure authors, upstream repository owners, model makers, tool builders, and human consultants.

---

## Part A — What Exists Today in the Codebase

### 1. Authoring & Publishing Pipeline
- **Legacy Way submission & review:**
  - `goal_submissions` (aliased via updatable view `way_publishers` in [`backend/db/244_way_publishers.sql`](../../backend/db/244_way_publishers.sql)) stores submitted Ways with `owner_id`, `publisher_id`, review state, and link to `parent_procedure_id`.
  - Migration `244` staged the rename toward `way_publishers` (leaving `DELETE` / full FK migration for a follow-up migration) so published runs reference `procedures` versions immutably rather than mutable submissions.
  - Approval triggers automatic measured pricing ([`backend/app/submissions/review.py`](../../backend/app/submissions/review.py) $\rightarrow$ [`backend/app/services/auto_price.py`](../../backend/app/services/auto_price.py)).
- **Trial authoring & GitHub import:**
  - [`backend/db/239_trial_rooms.sql`](../../backend/db/239_trial_rooms.sql) holds draft `.procedure.md` / `.goal.md` documents in `trial_documents` and tracks open-source provenance + royalties in `upstream_licences`.
  - [`backend/app/api/trials.py`](../../backend/app/api/trials.py) (`POST /v1/trials`, `PUT /v1/trials/{id}/documents`, `GET /v1/trials/{id}/preflight`, `POST /v1/trials/{id}/run`) lets an author paste and run a `.procedure.md` on the Rust kernel—**but** has no publish endpoint yet (`PublishDrawer` in `TrialRoomView.tsx` is disabled).
  - [`backend/app/api/github_import.py`](../../backend/app/api/github_import.py) & [`backend/app/services/github_importer.py`](../../backend/app/services/github_importer.py) parse `htn.yaml` (`royalty_bps`, `price_per_run_inr`), detect SPDX licences, create `upstream_licences` rows, and expose `POST /v1/import/github/claim` so verified repository admins/maintainers can claim a repo’s `royalty_bps` (`0..10000`).
- **Procedure storage (`238_execution_rooms.sql`):**
  - `procedures.body_md` and `goals.body_md` already exist as nullable Markdown columns; `procedures.achieves_goal_id` links a procedure version to a canonical `goals` row.

### 2. Automated Pricing & Guardrails
- **Measured cost $\rightarrow$ price (`way_pricing.py` & `auto_price.py`):**
  - [`backend/app/services/auto_price.py`](../../backend/app/services/auto_price.py) runs bounded sample runs on approval (floor ₹300, default ceiling ₹5,000) because `procedure_billing.set_price` refuses to price an unmeasured Way.
  - [`backend/app/services/way_pricing.py`](../../backend/app/services/way_pricing.py) computes floor prices (`MIN_PRICE_PAISE = 2900` = ₹29), size tiers (`tiers()`), per-run spending caps (`cap_multiple = 1.5 * p99`), BYO/desktop pass-through discounts (`desktop_price_paise`), and the `waterfall()` split (`18%` GST, `2.36%` Razorpay fee, `25%` creator share of net receipts, `40%` target margin, `3%` refund allowance).
  - [`backend/db/249_raise_way_price_cap.sql`](../../backend/db/249_raise_way_price_cap.sql) raised the Postgres `procedures_price_paise_check` constraint to **₹10,000** (`1,000,000` paise), while [`backend/app/services/procedure_billing.py`](../../backend/app/services/procedure_billing.py) still enforces `MAX_PRICE_PAISE = 100_000` (₹1,000) in Python.

### 3. Creator Earnings & Payout Ledger (`235_creator_earnings.sql`)
- **Database schema ([`backend/db/235_creator_earnings.sql`](../../backend/db/235_creator_earnings.sql)):**
  - `creator_earnings`: `id`, `purchase_id`, `kind CHECK ('sale', 'refund_debit')`, `creator_user_id`, `procedure_row_id`, `gross_paise`, `amount_paise`, `status CHECK ('held', 'payable', 'paid', 'reversed')`, `available_at`, `payout_id`. Unique on `(purchase_id, kind)`.
  - `creator_payouts`: tracks batched RazorpayX payouts (`created -> queued -> pending -> processing -> processed` or failure states).
  - `creator_payout_accounts`: stores RazorpayX `contact_id`, `fund_account_id`, `kind ('bank_account' | 'vpa')`, and masked display label (never raw account/UPI secrets).
- **Accounting & sweep service ([`backend/app/services/creator_earnings.py`](../../backend/app/services/creator_earnings.py)):**
  - `share_paise`: computes `floor(0.25 * (gross / 1.18 - 0.0236 * gross))`.
  - `accrue`: credits `25%` of net receipts once `procedure_purchases.consumed_at IS NOT NULL` (skipping self-purchases and ₹0 comps), holding funds for `HOLD_DAYS = 7`.
  - `reverse_refunded`: reverses unpaid `held`/`payable` earnings or inserts negative `'refund_debit'` rows if refunded after payout.
  - `sweep`: runs every 15 minutes under a Postgres advisory lock; pays out via **RazorpayX Payouts** once payable balance $\ge$ `MIN_PAYOUT_PAISE = 50000` (₹500) when `CREATOR_PAYOUTS=on`.
- **Routes & UI:**
  - Endpoints in [`backend/app/mcp_server/procedure_billing_routes.py`](../../backend/app/mcp_server/procedure_billing_routes.py): `GET /v1/creator/earnings`, `POST /v1/creator/payout-account`.
  - Frontend page at [`routing_kell_frontend/app/account/earnings/page.tsx`](../../routing_kell_frontend/app/account/earnings/page.tsx) showing balance cards (*Held*, *Ready to pay*, *Being paid*, *Paid to you*), payout history, and bank/UPI account onboarding.

### 4. Rust Kernel Settlement Primitives (Not Yet Wired to Product Ledger)
- [`htn-kernel/crates/htn-server/src/settlement.rs`](../../htn-kernel/crates/htn-server/src/settlement.rs) computes:
  - **Dispute windows (`dispute_window`):** `24h` for deterministic `.wasm` / `assert:` runs; `72h` for `htn://human` / model / agent judgements or runs `> ₹25,000`.
  - **Causal tree & royalties (`tree()`, `own_margin_inr()`, `royalties()`):** Reconstructs parent/child `BlackboardDoc` margins (`locked - settled - refunded - sliced_out`) across sub-workflows.
  - **Gap:** Today `settlement.rs` is pure computation and `POST /api/registry/settlements` writes only to local SQLite `registry_settlements` with no `room_id` idempotency key and no bridge into Postgres `creator_earnings`.

---

## Part B — Creator Plan & What Capabilities We Should Build

To support the full two-sided marketplace (**Builders, Model Makers, Tool Providers, Upstream Repo Authors, and Domain Consultants**), here is what is left and the exact features creators need:

### 1. Five Creator Roles & Unified Ledger Splits
Every paid, verified procedure run produces **one** `room_settlements` record (`S05`), which feeds one unified `creator_earnings` ledger (`kind` expanded cleanly instead of building separate payout engines):

| Creator Role | What They Contribute | How They Earn (`creator_earnings.kind`) | Status / Next Slice |
|---|---|---|---|
| **Procedure Author** | Authored/tested `.procedure.md` + `.wasm` checks + `human_forms` | `'sale'` (25% of net receipts, or causal tree share across parent/child Hypertasks) | Exists for inline `way_runs`; wire to Rust kernel + `room_settlements` in `S05` / `S07` |
| **Upstream Repo Owner** | Claimed open-source repo imported into a procedure (`htn.yaml` / verified maintainer) | `'upstream_royalty'` (`upstream_licences.royalty_bps` deducted cleanly from author/causal slice) | Table & `/claim` built; add settlement deduction/accrual in `S05` |
| **Model Maker / Host** | Listed specialist endpoint (`custom_model_listings` — e.g., Hinoki, fine-tuned HF/small models) | `'model_usage'` (metered tokens $\times$ listed rate from `model_attempts`) | Build in `S03` (`visibility='public'`) + settle in `S05` |
| **Tool Builder** | Verified paid tool / MCP server (`tool_listings` / `tool_registrations`) | `'tool_usage'` (metered successful calls from `tool_calls`) | Build in `S04` + settle in `S05` |
| **Human Consultant** | Claimed & submitted `human_jobs` deliverable/review | `'reviewer'` (`reward_paise` held/reversed under same 7-day / refund rules) | Build in `S06` |

### 2. Specific Creator Capabilities to Build

#### A. Creator Authoring & Pre-Publish Workbench (Inside Unified Way Room `Workspace View`, `S02`/`S05`)
1. **Live Preflight & Typed Dry-Run:** Validate `.procedure.md` + `.goal.md`, inspect `IFC` data flows (`Public`/`Internal`/`Private`), and see exact parser line errors before launching.
2. **Sample & Price Simulator:** Run bounded test runs directly from the Way Room, see `model_attempts` + `tool_calls` + `agent37` cost distribution (`p50`, `p95`, `p99`), attach/resolve to a **canonical Goal** (`achieves_goal_id`), configure JSON-Schema `human_forms` (for `S06`), preview the derived floor price & creator take-home, and click **Publish** (`POST /v1/rooms/{id}/publish`, immutable `content_sha256` + `version + 1`).
3. **Retire `goal_submissions` split (`244` follow-up):** Complete the migration to `way_publishers` / `procedures.body_md` so draft rooms live in `trial_documents` and published immutable versions live in `procedures`.

#### B. Creator Operations & Quality Dashboard (Expand `/account/earnings` into `/account/creator`)
1. **Itemized Earnings Statement:** Break down `/account/earnings` beyond aggregate totals—filterable ledger rows showing timestamp, `room_id`, procedure/model/tool/review kind (`sale`, `reviewer`, `model_usage`, `tool_usage`, `upstream_royalty`, `refund_debit`), hold release date (`available_at`), and refund linkage.
2. **Quality & Failure Telemetry (`step_refutations` & `way_objections`):**
   - Pass rate (`verified` vs `failed`), refund rate, average & p95 latency/cost vs pricing ceiling.
   - Live list of top `step_refutations` counterexamples (`violated`, `read_set`, `values`) and buyer objections so creators know *exactly* which edge case broke their procedure.
3. **Version Control & Kill Switch:**
   - Version list (`v1`, `v2`, ...) with `content_sha256`, side-by-side active buyer counts, **Publish new version**, and **Pause / Delist** (stops new purchases immediately while letting in-flight purchased runs finish cleanly on their frozen `way_runs.procedure_text` snapshot).
4. **Specialist Model & Tool Spend Guardrails (`S03`/`S04`):**
   - For creators attaching their own specialist model key (`scope='way'`) or paid tool: live daily/per-run spend readout from `model_attempts` / `tool_calls`, hard cap alerts, and instant key rotation/revocation without breaking published definitions.
5. **Payout & Tax Compliance Readiness:**
   - Sync `procedure_billing.py` `MAX_PRICE_PAISE` (`1,000,000`+ paise) with `249_raise_way_price_cap.sql`.
   - Enforce KYC/PAN + TDS deduction metadata before enabling `CREATOR_PAYOUTS=on` (as noted in `creator_earnings.py:19`), and match dispute-hold alignment between `HOLD_DAYS` (7 days) and kernel dispute windows (`24h`/`72h` in `settlement.rs`).
