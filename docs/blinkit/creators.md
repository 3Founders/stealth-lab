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

### 4. Rust Kernel Settlement, Canary & Regression Primitives (Not Yet Wired to UI)
- [`htn-kernel/crates/htn-server/src/settlement.rs`](../../htn-kernel/crates/htn-server/src/settlement.rs) computes:
  - **Dispute windows (`dispute_window`):** `24h` for deterministic `.wasm` / `assert:` runs; `72h` for `htn://human` / model / agent judgements or runs `> ₹25,000`.
  - **Causal tree & royalties (`tree()`, `own_margin_inr()`, `royalties()`):** Reconstructs parent/child `BlackboardDoc` margins (`locked - settled - refunded - sliced_out`) across sub-workflows.
  - **Gap:** Today `settlement.rs` is pure computation and `POST /api/registry/settlements` writes only to local SQLite `registry_settlements` with no `room_id` idempotency key and no bridge into Postgres `creator_earnings`.
- [`htn-kernel/crates/htn-server/src/clearinghouse.rs`](../../htn-kernel/crates/htn-server/src/clearinghouse.rs) & [`problem_bank.rs`](../../htn-kernel/crates/htn-server/src/problem_bank.rs):
  - **Stage 0 `shadow_replay()`:** Replays historical verified runs offline while skipping `commit: true` side-effect steps (`replay_step`), reporting pass rate vs incumbent and mean settled cost.
  - **Stage 1 `MicroCanary`:** Rolls a challenger out at 5% traffic with an automatic circuit breaker on failure/override spikes.
  - **`problem_bank::mine_regression`:** Auto-mines 1 redacted regression fixture (`pinned_json`) per verified room where a user pinned a correction, alongside [`backend/app/services/way_objections.py`](../../backend/app/services/way_objections.py) for dispute tracking.
  - **Gap:** None of `shadow_replay`, `MicroCanary`, `step_refutations`, or `way_objections` are surfaced in a Creator Studio UI yet.

---

## Part B — Creator Plan & What Capabilities We Should Build

To support the full two-sided marketplace (**Builders, Model Makers, Tool Providers, Upstream Repo Authors, and Domain Consultants**), here is what is left and the exact features creators need:

### 1. Five Creator Roles & Unified Ledger Splits
Every paid, verified procedure run produces **one** `room_settlements` record (`S05`), which feeds one unified `creator_earnings` ledger (`kind` expanded cleanly instead of building separate payout engines):

| Creator Role | What They Contribute | How They Earn (`creator_earnings.kind`) | Status / Next Slice |
|---|---|---|---|
| **Procedure Author** | Authored/tested `.procedure.md` + `.wasm` checks + `human_forms` | `'sale'` (`25%` of net receipts if self-verified, or `20%` creator + `5%` verifier pool; split by causal tree across parent/child Hypertasks) | Exists for inline `way_runs`; wire to Rust kernel + `room_settlements` in `S05` / `S07` |
| **QA Verifier** | Ran untested Way (`unverified -> verified`) on real fixtures, measured `auto_price` or caught `REGRESSION` bugs | `'verifier'` (`5%` pooled from the `25%` supply share until capped at `10x` test spend, then reverts to author; reverses on refund; self-verify earns same total `25%` cap -> `₹0` Sybil profit) | Add in `S05` (`verifier_paise`) + `S06` (`/review?tab=verify`) |
| **Upstream Repo Owner** | Claimed open-source repo imported into a procedure (`htn.yaml` / verified maintainer) | `'upstream_royalty'` (`upstream_licences.royalty_bps` pooled strictly inside the `25%` author/supply share) | Table & `/claim` built; add bounded pool split in `S05` |
| **Model Maker / Host** | Listed specialist endpoint (`custom_model_listings` — e.g., Hinoki, fine-tuned HF/small models) | `'model_usage'` (metered tokens $\times$ listed rate from `model_attempts`) | Build in `S03` (`visibility='public'`) + settle in `S05` |
| **Tool Builder** | Verified paid tool / MCP server (`tool_listings` / `tool_registrations`) | `'tool_usage'` (metered successful calls from `tool_calls`) | Build in `S04` + settle in `S05` |
| **Human Consultant** | Claimed & submitted `human_jobs` deliverable/review | `'reviewer'` (`reward_paise` held/reversed under same 7-day / refund rules) | Build in `S06` |

### 2. Specific Creator Capabilities to Build

#### A. Building New Procedures (`0 -> 1`: Easy to Author, Safe to Price & Publish)
1. **Three Fast Starting Doors:**
   - **1-Line Goal Scaffold:** Type `"Series A Readiness for Biotech"` $\rightarrow$ calls `choose_goal`, checks parent/sibling Goals, and creates a Simple Markdown checklist draft.
   - **GitHub Repo Import:** Visual flow over `/v1/import/github` + `htn.yaml` (`royalty_bps`, SPDX detection) so maintainers claim upstream royalties cleanly.
   - **Chat / Run-to-Way Recorder:** Pick an existing room/agent trace and save its steps as a clean `.procedure.md` draft.
2. **Live Guided Card Builder & `IFC` Privacy Map:**
   - Validate `.procedure.md` + `.goal.md` in live preflight, toggle **Isolated step (default)** vs **Continue same chat (`context_group`)**, and visually trace which steps/models (`ZDR`-checked) or external domains touch `PRIVATE` / `INTERNAL` fields before publishing.
3. **Input-Tier & Price Simulator:**
   - Run bounded sample fixtures across small / medium / max `way_tiers` (`S05 §3.8`), see `model_attempts` + `tool_calls` + `agent37` cost (`p50`/`p95`/`p99`), attach/resolve to a **canonical Goal** (`achieves_goal_id`), configure JSON-Schema `human_forms` (`S06`), preview the derived floor price & creator take-home, and **Publish** (`POST /v1/submissions/{id}/publish`, immutable `content_sha256` + `version + 1`).
4. **Retire `goal_submissions` split (`244` follow-up):** Complete the migration to `way_publishers` / `procedures.body_md` so draft rooms live in `trial_documents` and published immutable versions live in `procedures`.

#### B. Improving Old / Existing Procedures (`1 -> N`: Studio Operations & Safe Upgrades)
1. **Failure, Pin-Override & Objection Inbox:**
   - Live dashboard combining `step_refutations` counterexamples (`violated`, `read_set`, `values`), manual buyer `data-pinned` field overrides, pass/refund rates, latency/cost drift vs priced tier, and `way_objections` disputes — sorted by impact and refunded rupees.
2. **1-Click "Load Failed Case into Draft `v+1`" & Surgical Test:**
   - Load any redacted failure (`problem_bank.pinned_json` / `mine_regression`) directly into a `v+1` draft, adjust the prompt/check or swap a step model (`auto` $\rightarrow$ `hinoki`), and re-run *only from the broken step forward*.
3. **Stage 0 `shadow_replay` Side-by-Side Diff (`clearinghouse.rs`):**
   - Replay `v+1` offline against the last ~20 historical verified runs without firing `commit: true` side effects; inspect **Pass Rate (`v+1` vs `v1`), Cost Delta (`₹`), Latency Delta, and Output Diffs** before shipping.
4. **Cost-Drift Guard, Stage 1 `MicroCanary` & Instant Rollback:**
   - Warn at publish if `v+1` exceeds `v1`’s tier margin (trigger `auto_price` re-measure instead of silent budget failures), ship `v+1` to **5% of new buyers** via `MicroCanary` with automatic circuit-breaker rollback (while active paid rooms finish safely on frozen `v1` snapshots), and keep a **Pause / Delist** kill switch.
5. **"Fork to Specialize" & Sub-Goal Upgrade Nudges (`S05`/`S07`):**
   - Notify creators when a `goal://` child dependency gains a better/cheaper verified procedure or when buyers keep customizing a broad Way for one niche (`"Series A Readiness"` $\rightarrow$ 1-click fork into `"Series A Readiness for Biotech"` while preserving upstream royalty lineage).
6. **Itemized Earnings, Model/Tool Spend & Tax Compliance (`/account/creator`):**
   - Filterable ledger rows (`sale`, `reviewer`, `model_usage`, `tool_usage`, `upstream_royalty`, `refund_debit`, `available_at`), live `model_attempts`/`tool_calls` spend caps for creator keys, synced `MAX_PRICE_PAISE` (`1,000,000`+ paise vs `249`), KYC/PAN + TDS readiness, and aligned `HOLD_DAYS` vs `settlement.rs` dispute windows (`24h`/`72h`).

---

### 3. Zero-Boilerplate Authoring ("1-Line Goal, 5-Line Way & Prompt Improver UI")

To let someone less technical than ChatPRD build complex multi-step workflows, **never maintain two separate runtimes**. Keep `htn-core`'s `.goal.md` / `.procedure.md` AST as the single verified execution format underneath, and put **two simple doors** in front of it:

#### A. Simple Markdown Shorthand (Progressive Formalization, `S05 §3.4–3.5`)
A deterministic pre-parse compiler normalizes plain Markdown into full canonical `.goal.md` / `.procedure.md` before running or publishing:

1. **1-Line Goal (`goal.md` Level 0 $\rightarrow$ Level 2):**
   - **Level 0 (anyone):** `# Make me a presentation` — valid immediately with zero YAML frontmatter or `.wasm` required (`goals` dedups semantically and places subtypes like `Series A Readiness for Biotech` under `Series A Readiness` via `SPECIALIZES`).
   - **Level 1–2 (progressive):** Authors, reviewers, or `problem_bank.mine_regression` add `Needs:`, `- check: ...`, or `.wasm` `## Verify` gates later without breaking Level 0/1 goals.
2. **5-Line Procedure (`procedure.md` Shorthand):**
   ```markdown
   # Series A Pitch Deck
   Goal: Series A Readiness for Biotech

   Needs: financial CSV file, stage (Seed or Series A)

   1. Extract metrics and runway from the financial CSV file
      - group: draft
   2. Tighten narrative for clinical milestones (pinned: hinoki)
      - group: draft
      - check: every runway number matches step 1
   3. [Build slide deck][goal://make-presentation]
   ```
   - No YAML frontmatter required (safe defaults for `trust_ceiling` and measured cost).
   - Plain numbered steps (`1. ...`) default to isolated `auto` model calls; `[Title][goal://...]` compiles to `[Title][procedure][goal://...]` (`S07` child rooms).
   - Optional `- group: <name>` links sequential steps on the same model into one conversation (`S03 §3.7`); omitted = isolated 1-prompt-per-step with static-prefix KV caching.

#### B. Guided Simple Studio & In-Room Prompt Improver (`routing_kell_frontend/`, post-S02/S05)
A point-and-click interface for non-technical builders and everyday prompt iteration:
1. **Simple Way Builder:**
   - **Goal line:** Type 1 sentence (auto-matches or creates a canonical Goal + suggests narrower sibling Goals).
   - **Input pills:** Add `File`, `URL / Repo`, or `Choice chips` (`Needs:`).
   - **Step cards:** Stack plain prompts, `goal://` Lego blocks, specialist models (`auto` vs pinned like Hinoki), tools (`S04`), or human reviews (`S06`) — with a single per-step toggle: **Isolated step (default)** vs **Continue same model chat (`context_group`)**.
   - **Plain check templates:** Toggle checks like *"totals match file"*, *"cited URLs return 200"*, or *"renders cleanly in canvas"* instead of writing raw `.wasm` syntax.
2. **1-Click "Improve Step / Prompt" Loop Inside `WayRunPanel`:**
   - When a buyer or author fixes/pins a step output (`data-pinned="true"`) or hits `Redo with note`, clicking **Improve prompt** proposes an updated instruction or regression check on `trial_documents`, replays it against the room's saved inputs, shows the side-by-side diff, and saves/publishes `version + 1` in one click.
