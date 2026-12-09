# Marketplace pricing and quality: what we decided and how it fits together

**2026-12-03.** Written after reviewing the owner's spec `kell_marketplace_economics_governance_spec.md` against what is
built. Companion to `pricing_discussions.md` (how pricing was decided), `open_questions.md`, `measurement.md` and
`docs/procedure_billing.md` (the payment path). **The money in full (where each rupee of a sale goes, the exact price
formula with GST, sensitivities, refunds, benchmark costs, desktop pricing, creator payouts, break-even) is §10.**
Status marks: ✅ built, ⚠️ partly built, ❌ designed, not built.

---

## 1. Decisions (owner, 2026-12-03)

| # | Decision | Status |
|---|---|---|
| D1 | **One payment buys one run.** | ✅ built: `db/217_one_run_purchases.sql`, `procedure_billing.bind_purchase` / `consume_run` / `release_run` |
| D2 | **Creator share 25% of net receipts** (payment minus tax collected, Razorpay fee and refunds). Recorded as owed; paid out of band until Razorpay Route eligibility (> ₹40 lakh domestic turnover, see `docs/procedure_billing.md` §2.3). Never show a withdrawable balance before a payout rail exists. | ✅ 2026-12-04 ledger built (`db/235_creator_earnings.sql`, `app/services/creator_earnings.py`): earned when a purchase is used up, 7-day hold, refunds reversed or debited, payouts through **RazorpayX Payouts** (not Route; no turnover threshold) behind `CREATOR_PAYOUTS=on`, Rs 500 minimum, idempotent. API: `GET /v1/creator/earnings`, `POST /v1/creator/payout-account`. Waiting on RazorpayX signup and a CA on TDS. |
| D3 | **No hand-set prices.** Each Way gets a cost distribution; prices and tiers are derived from it (§2–3). | ✅ live 2026-12-04 (db/234; sample runs started on the 5 published Ways) |
| D4 | **Desktop runs ("run on this computer") cost slightly less**: no sandbox, and the person's own lane pays the models (§6). | ❌ |
| D5 | **kell pays for runs for now**, including the sample runs that measure a Way. Recovering it through a creator upload fee or ads is undecided. | — |
| D6 | **Quality checks are required** before a run counts as delivered: correctness always, taste for creative output (§5). | ❌ |

Razorpay's fee is about **2% + 18% GST on the fee ≈ 2.36%**, not the Stripe US 3% + 30¢ the spec's example uses.

### 1.1 Gaps in the pay-per-run path as built

| Gap | Was | Fix | Status |
|---|---|---|---|
| Free retries never end | `release_run` freed the purchase on every failure, so a Way that kept failing was retried forever at kell's cost | each failure is counted (`procedure_purchases.failed_attempts`); the 2nd stops retrying and the payment is owed back (`refund_state = 'due'`). With `WAY_AUTO_REFUND=on` kell asks Razorpay to refund it (one request, guarded); otherwise, or if Razorpay refuses, the team is emailed. The webhook still marks it `refunded`. The buyer sees "being refunded" and can buy again | ✅ `db/232`, `procedure_billing.fail_run` / `request_refund`, `way_runs._settle_purchase` |
| Cancel after output | a person could run to near the end, take the files, cancel, and get the purchase back | a cancel after the run made any file or finished half its steps uses the purchase (`consumed_reason = 'cancelled_after_output'`); a cancel before that gives it back | ✅ `procedure_billing.cancel_run`, `way_runs.produced_output` |
| Used up before quality | `consume_run` fires when the run reaches `done` | used up only when the quality checks pass (§4 step 8) | ✅ 2026-12-04: a done run the judge or design review still fails after its retry keeps its output but counts a failed attempt (`way_runs.quality_failures`, `_settle_purchase`); the second refunds. Applies under RUN_JUDGE=revise and enforce, not shadow |

Tests: `backend/tests/test_purchase_gaps_db.py` runs the real migrations on a scratch Postgres (`PURCHASE_GAPS_DSN`).

---

**Judges for files (2026-12-04):** photos and charts by the design bench's vision judge, audio by Gemini listening (`app/execution/media_judge.py`), stored as `checks.media`; RUN_JUDGE applies as for text. No bench yet: measure false fails before `enforce`.

**Minimum price (owner, 2026-12-04): ₹29** for every paid run, cloud and desktop (`way_pricing.MIN_PRICE_PAISE`, `at_least_min`); stored tiers priced lower are raised when read.

## 2. Cost distributions per Way

A single price set by hand is a guess. Runs of the same Way vary up to 30× (`backend/app/submissions/cost_estimate.py`),
and cost depends on the input. So each Way version gets a **distribution of run cost, per input-size band**.

**Where the samples come from:**

1. **Sample runs before sale.** At publish, a model generates varied inputs from the Way's description and declared
   inputs: small, typical, large and awkward. The Way runs on each. Target **n ≥ 10 per band** (the n from
   `open_questions.md` Q2). These runs double as the quality test (§5.4). kell pays (D5).
2. **The estimate as a ceiling.** While n is small, `cost_estimate.py`'s token-composition bound caps the distribution
   where samples have not reached.
3. **Live runs.** Every sold run adds a sample (`way_runs.cost_usd`, `llm_spend.run_id`; `db/224_run_cost_attribution.sql`).

**From distribution to price** (per band):

```
price_floor = (mean + k·(p95 − mean) + refund_allowance) / ((1 − 0.25)·(1 − 0.0236) − margin)
hard per-run cap ≈ 1.5 × p99
```

- Price on the **mean plus a loading**, not on p95: over many runs kell pays the mean, so pricing every run at p95
  overcharges everyone. `k` is larger when n is small.
- The **tail sets the hard cap**, not the price. Rare runs past the price are paid for by the margin.
- The creator sees the histogram and the floor and chooses a price at or above it; the buyer sees only the price.

**Worked numbers** (margin 40%, so the denominator is 0.75 × 0.9764 − 0.40 = 0.332):

| Case | mean | p95 | p99 | k | refund allowance | price floor | hard cap |
|---|---|---|---|---|---|---|---|
| The one measured Way (cost ₹0.22–0.62) | ₹0.40 | ₹0.62 | ₹0.65 | 0.5 | ₹0.10 | **≈ ₹1.8** | ≈ ₹1 |
| A heavier Way | ₹20 | ₹45 | ₹60 | 0.5 | ₹3 | **≈ ₹107** | ₹90 |

Read the other way: **at a ₹150 price a run may cost about ₹50** (150 × 0.332).

---

## 3. Tiers

- **The Way declares its input measure** at submission: pages, files, repo size, number of items. The AI reviewer
  proposes it; the creator confirms.
- **Breakpoints go where cost jumps** in the distribution, so each tier's p95 sits inside its price.
- **1–3 tiers**, never set by hand. Most Ways will have one or two.
- **Limits are shown in the customer's terms** ("up to 20 pages"), never in tokens.

Status: ⚠️ the math is built, nothing calls it yet. `app/services/way_pricing.py`: quantiles, the GST-inclusive floor
(§10.2, loading 1.0 below 30 samples, 0.5 after; the cost-estimate ceiling bounds the tail below 10), the per-run cap
(1.5 x p99), tiers split at size terciles and merged when their floors differ by < 25% (a bigger input never costs
less), the desktop price and a sale's waterfall. `app/services/run_preflight.py`: measures inputs in the Way's unit
(words, pages, files, rows, items: PDF via pypdf, DOCX, XLSX, CSV, text), quotes the tier, fingerprints the exact
inputs (task + files + answers) for the payment lock, and checks a mid-run addition against the paid tier's limit.
**Wired (2026-12-03, db/234):** `app/services/way_tiers.py` picks each Way's measure from its own text
(`procedures.price_measure`, overridable), measures every run's input at start (`way_runs.input_size`), turns every
successful run with a measured cost into a sample, and recomputes the tiers after each one (`way_price_tiers`). With
fewer than 10 samples a Way has one tier bounded by the cost-estimate ceiling. A Way is still paid or free by its own
`price_paise`; the tiers set **how much** a paid Way costs. `app/services/sample_runs.py` generates realistic inputs at
4 sizes per measure and runs them headless (`purpose='sample'`, never gated, budget ₹300 per Way by default):
`python -m app.services.sample_runs --way <id> [--per-size 1] [--budget 300]`.

Fixed on the way: `measure_run` read a key run dicts do not have, so no run's cost had ever been recorded; and it
treated `llm_spend` dollars as rupees.

---

## 4. The order: when the customer pays, when things are checked

| # | Step | Who pays | Status |
|---|---|---|---|
| 1 | Person adds inputs: files, fields, the task | free | ✅ (`0.task` / `0.fileN`, `app/execution/run_additions.py`) |
| 2 | **Preflight:** code measures the input against the Way's measure; a cheap model call checks the task is in scope. Rate-limited per person | free to them, ~₹0.1 to kell | ✅ measuring (`POST /v1/procedures/{id}/quote`); scope check 2026-12-04 (`app/services/way_scope.py`): a warning in the quote, and a paid run whose request clearly does not fit refuses before any step (purchase not used). `RUN_SCOPE=off/warn/enforce` |
| 3 | Tier and quote shown; too big → larger tier offered, or refused with the reason | — | ✅ the Way page lists each size and its price (2026-12-04); the buyer picks one and the purchase carries `tier`; inputs larger than the size bought are refused at run start with "buy the larger size" |
| 4 | **Pay.** The price is locked to the tier, the Way version and **a hash of the inputs that passed preflight** | Razorpay Payment Link | ✅ purchase records tier, limit, cap, size and hash; with no inputs it is the smallest tier; a checkout for another size is cancelled at Razorpay first |
| 5 | Run starts only on Razorpay's webhook; inputs must match the hash | — | ✅ the run's measured input must fit the paid tier's limit (size, not the exact hash, so a buyer may fix a typo) |
| 6 | **Mid-run additions and answers to `ASK:` questions count against the tier's limits.** One that would exceed the tier is refused with the reason, or offered as a separate run | — | ✅ (`way_runs._check_tier_room`) |
| 7 | **Overrun:** a run that costs more than its tier predicted despite passing preflight is a kell error. kell absorbs it and the run recalibrates the distribution and the tier limits | kell | ✅ a run past its cap (1.5 × p99) stops before the next step and counts as a failed attempt (refunded on the second) |
| 8 | **Quality:** step checks, then the judge. One revision on a fail. The purchase is used up **only on pass**; a second fail = automatic refund | — | ✅ 2026-12-04 (see §1.1) |
| 9 | **Delivered.** 7-day review window ("did this do what it promised?", report a problem via the objection dialog); then the creator's 25% becomes payable | — | ❌ |

Nobody pays for a tier their input does not fit, nobody is charged mid-run, and a payment is kept only for a run that
passed its checks.

---

## 5. Quality checks

### 5.1 Per-step "done when" rules

✅ Built (`app/execution/step_checks.py`, `db/233_way_step_checks.sql`). How it works:

- **Built-in, on every model-written step of every Way:** not empty, not a refusal ("I can't…" at the start), no
  placeholders (TODO, lorem ipsum, `[insert …]`), and every declared file made (when the step's files are known).
- **Drafted per step** by a model when a Way is published (`review.settle` → `draft_soon`), and for existing Ways by
  `python -m app.execution.step_checks --backfill`. A closed set of rule types with bounded values: `min_words`,
  `max_words`, `has_sections` (Markdown, LaTeX and HTML headings), `min_links`, `min_items`, `format`
  (json / csv / markdown table), `mentions`. Stored per step's own Way in `way_step_checks`, not inside the frozen steps.
- **Shadow first:** a drafted rule is recorded but never enforced until it has held on 5 successful runs; it is retired
  if it breaks on 2 runs that otherwise succeeded. So a wrong rule cannot fail a good run.
- **On a failure:** the step reruns once, told what failed (server-run steps in `advance`; desktop/session steps get the
  turn back once in `report`). A second failure fails the run, and the purchase rules (§1.1) apply.
- Each step's entry keeps its result (`checks`: passed, failed, shadow, held, retried).

Sample drafts from the real model: a source-map step → at least 8 items and 8 links; market sizing → sections TAM, SAM,
SOM and mentions top-down / bottom-up; a LaTeX paper → its five sections and ≥ 500 words; a translation → no rules.

Not built yet: the creator editing their rules on the website, and checks that run code (a file compiles, tests pass).

### 5.1a The correctness judge (text): built

✅ `app/execution/run_judge.py`. **GLM-5.3-Flash + Gemini-3.1-flash-lite, the step fails if either fails**, chosen on the
text bench (`docs/blinkit/judge_bench_text_v1.md`): 30 labelled step outputs, six cheap judges compared.

| | correct | bad caught | good wrongly failed | cost / step |
|---|---|---|---|---|
| the pair, bench prompt | 97% | 23/24 | 0/6 | ~$0.0007, ~2 s |
| the pair, production prompt (with today's date) | 93% | 24/24 | 2/6 | same |
| best single model (GLM-5.3-Flash) | 90–93% | 21–22/24 | 0–1/6 | ~$0.0003 |

- Judges every model-written step after its "done when" checks pass; scripts and tools are not judged.
- Sees the step's task, the person's input and everything they added (answers, notes, file names); the output is
  wrapped as untrusted data. **Today's date is in the prompt**: without it Gemini called every 2025–26 report fabricated.
- `RUN_JUDGE`: `off` · `shadow` (record only) · **`revise` (default)**: a failed step reruns once with the judge's
  reasons, the run never fails on a verdict · `enforce`: a step that still fails fails the run (purchase not used up).
  A judge that does not answer never fails a step ("unjudged").
- Recommendation: stay on `revise` until real runs show the false-fail rate; `enforce` makes "used up only on pass"
  (§1.1) real.

**What the bench found in real runs:** four of the market-research Way's real outputs are wrong: two with 10x arithmetic
errors in market sizing (checked by hand), one calling a Rs 2,000 budget "$2,000", and two whose research steps never
ran (the search tool had no credit). The judge catches all of them.

Weak spot: one quietly changed figure (the pair catches it, single judges mostly do not). A code check that recomputes
stated arithmetic would be the robust fix.

### 5.1b The design (taste) review for slides and pages: built, not yet live

✅ `app/execution/design_checks.py`, run for any model-written step whose output is HTML (a deck or a page), when the
judge mode is not `off`. **Measured checks in a headless browser + Gemini-3.1-flash-lite on the rendered slides; the
design fails if either finds a problem.**

- **Measured** (no model): smallest text size, WCAG contrast against the real background, text off the slide, overlapping
  blocks, number of heading fonts, headings / lists lining up across slides.
- **Vision judge** on the screenshots: walls of text, clutter, clashing colours, anything visual code cannot measure.

Two benches of 30 decks each (`backend/tests/data/judge_bench/design_v1`, `design_v2`), 12 good / 18 bad; v1 has obvious
flaws, v2 subtle ones (16px text, grey-on-white, 20-50px drift, mixed heading fonts, busy slides) plus a plain theme
labelled good:

| | v1 obvious | v2 subtle |
|---|---|---|
| Gemini-3.1-flash-lite alone | 100% | 67% |
| Gemini-3.5-flash alone (6x the price) | 100% | 77% |
| Qwen3-VL-235B alone | 87% | 60% |
| measured checks alone | 100% | 80% (miss only busy slides) |
| **measured + Gemini-3.1-flash-lite** | **100%** | **100%** (0/12 good failed) |

No vision model caught mixed heading fonts or misalignment; code caught every one. ~$0.0015 a deck.

**Not live yet:** the production server has no headless browser, so the review is skipped there (never fails a run).
Turning it on needs Chromium in the kell-mcp image (≈ +150 MB) or rendering in the run sandbox. Markdown decks
(`talk_deck.md`) need a Markdown → slides renderer first. Caveat: the flaws in both benches were made by me; real decks
fail in other ways too (palette, imagery, story), which the human sample in `/moderation` has to watch.

### 5.2 The judge registry, by output kind

Every kind has the same four parts: **render** what a person sees or hears → **code checks** (cheap, can fail a run) →
**model judge** with that kind's rubric, scored against a reference sample → **human calibration**. A Way's outputs are
sorted into kinds by file type and description; a Way producing several kinds gets every relevant judge, and all must pass.

| Kind | Render | Code checks | Model judge on | Notes |
|---|---|---|---|---|
| **Design** (slides, posters, UI, web pages) | PNG per page / screenshot | overflow, alignment, fonts, contrast, empty areas | hierarchy, consistency, density, story | vision model; code checks carry more weight (SlidesGen-Bench) |
| **Photos / generated images** | the image | resolution, blur, noise, broken faces or hands, prompt match | composition, lighting, style fit | dedicated image-quality and aesthetic models exist; a vision model judges fit to the brief |
| **Charts / data visuals** | PNG | numbers match source data, axes labelled, readable | right chart type, clarity, misleading scales | a chart-specific trained judge beat GPT-5 (VisJudge-Bench) |
| **Writing** (reports, essays, copy, email) | text | length, required sections, banned phrases, reading level | structure, clarity, voice, answered the task | judges reward length: compare pairwise and control for it |
| **Research / factual** | text + sources | every source exists and opens, quotes found in the source | each claim supported by its source | correctness dominates; taste barely matters |
| **Code** | — | tests, build, linter, security scan | readability, fit to the request | mostly correctness |
| **Spreadsheets / data** | values, formulas | formulas evaluate, totals reconcile, schema | sensible layout and labels | mostly code checks |
| **Audio / voice / music** | the audio | duration, silence, clipping; transcribe and compare with the script | naturalness, pacing, tone | naturalness-rating models exist; music taste is the least reliable |
| **Video** | keyframes + transcript | length, resolution, frozen frames, A/V sync | pacing, visual quality, story | most expensive: judge sampled frames |
| **Translation** | text | nothing left untranslated, formatting kept | meaning kept, natural phrasing | standard automatic translation scores plus the judge |

**Judge rules:**

- **Different model family** from the one that did the work, so they do not share blind spots.
- **Pairwise against a reference**, not a free 1–10 score: the bar is "at least as good as this Way's approved sample
  output" on most criteria. The sample comes from the pre-sale test runs (§5.4).
- **Both orders**, to cancel position bias.
- **Correctness is a hard gate. Taste is a soft gate:** a taste fail triggers a revision with the critique, and fails the
  run only if the output is clearly below the bar.
- **Human calibration:** about 5% of passed runs go into the `/moderation` queue with a taste grade; if the judge passes
  what humans reject, tighten it.
- A Way whose outputs have no judge is flagged "no quality check for this output" at submission; we decide then whether
  it can be sold.

### 5.3 Can a model judge taste? What the research says

**AesEval-Bench (ICLR 2026)**, graphic-design aesthetic judgment accuracy against human labels:

| Model | Accuracy |
|---|---|
| GPT-5 | **0.7252** (best) |
| GPT-o3 | 0.7105 |
| GPT-4o | 0.7031 |
| InternVL3-14B | **0.6883** (best open-weight) |
| Qwen2.5-VL-72B | 0.6724 |
| Gemini-2.5-Pro | 0.6368 |
| Image-aesthetics specialists (AesExpert-7B, UNIAA-LLaVA) | 0.29–0.41 |

- Even the best model is wrong about 1 time in 4, so taste stays a soft gate.
- Open-weight models are only 4–5 points behind.
- **Photo-aesthetics specialists failed at design**: a judge good at one kind is no evidence for another. Each kind needs
  its own test.
- Reasoning models did not beat GPT-5.
- **SlidesGen-Bench:** for slides, measured layout metrics agree with humans better than a model judge does.
- **VisJudge-Bench:** for charts, a judge trained on human labels beat GPT-5 (MAE −23.9%).

**DeepInfra candidates for the design judge** (live model list, 2026-12-03; which accept images is not marked there and
must be checked):

| Model | $ per 1M in / out | Notes |
|---|---|---|
| **Qwen3-VL-235B-A22B-Instruct** | $0.20 / $0.88 | **pick**: newer and larger than the Qwen2.5-VL-72B above |
| Qwen3-VL-30B-A3B-Instruct | $0.15 / $0.60 | cheaper fallback |
| Gemma-4-31B-it | $0.20 / $0.40 | different family, second opinion |
| Gemini-3.1-flash-lite | $0.25 / $1.50 | cheapest closed model there |

A 10-slide deck is ~15k image tokens plus the rubric: **≈ ₹0.4** a judgment, ≈ ₹0.8 in both orders. Judging is part of a
Way's cost distribution.

**Before trusting any judge:** a bake-off of ~30 good and bad examples per kind that we label ourselves, scored by the top
candidates; keep the one that agrees with us most (≈ ₹50 of calls for design).

### 5.4 Sample test before sale

The sample runs of §2 must pass §5.1 and §5.2. This replaces "publishable, not sellable until measured"
(`pricing_discussions.md` D6, `open_questions.md` Q7) with **"not sellable until it passes and is measured"**.

### 5.5 First kinds to build

Writing, research / factual, slides (design), generated images: what current Ways produce (the thumbnail pipeline
already draws images, `app/services/way_thumbnails.py`).

---

## 6. Run on your own computer

How it works (`desktop/lib/executions.ts`):

- The run lives on kell's server, started in **session mode**, so steps, outputs and files are stored as for any run and
  the website shows it.
- Each AI step comes back as `your_turn`; the desktop's built-in engine (**OpenCode**, the version the cloud sandbox
  runs) does it in `Documents/kell/Runs/<name>-<id>` and reports the text and files back
  (`POST /v1/goals/runs/{id}/report`). Script steps are still done by kell; the person's own steps pause until answered.
- **Who pays for the model calls** (`desktop/lib/engine.ts`, `startEngine`):
  1. the company's kell gateway, if the machine ran `kell join`;
  2. otherwise the person's own API key, if set up;
  3. otherwise the person's own kell plan or wallet, through the gateway.

  kell does not pay for the models on any lane.

**Issues:**

- **Double pay:** the purchase gate (`check_entitlement`) applies on every path, so a desktop buyer pays the Way's full
  price *and* their own model use. D4 answers this: a lower desktop price, the fee without the model cost.
- **Trust:** checks that run on the person's machine are self-reported. They cannot release the creator's share unless
  the output files are uploaded and the judge checks them server-side.

---

## 7. Where the owner's spec differs from kell

| Spec | kell | What to do |
|---|---|---|
| Australian Consumer Law (ACCC), §9 | INR, Razorpay; selling to India and the US | Rewrite §9 for India's Consumer Protection (E-Commerce) Rules 2020 (grievance officer, seller details, refund policy shown) and US rules. GST: an e-commerce operator must register whatever its turnover; foreign buyers plausibly OIDAR at 18% (`docs/procedure_billing.md`). Tax deducted on creator payouts. **Counsel and a CA must confirm.** |
| Stripe Connect split payouts, §6.3 | Razorpay Route needs > ₹40 lakh turnover | kell is merchant of record; creator share recorded as owed (D2) |
| No routine mid-run interaction, §4.2 | Steps can pause with an `ASK:` question (`run_additions.py`) | Compatible if a question asks for **information only**, never approval or money. A Way that asks often has an incomplete input contract: track the question rate as a quality signal, and let preflight collect answers up front |
| BYOK as a future mode, §11 | Desktop runs already are it | §6 |

**Defects in the spec document:** §5 and §13 contain raw LaTeX left over from conversion and do not render; §10.1 has an
editing leftover ("[S13? No --- use S16 below.]"); S19 is listed but never cited.

---

## 8. Open questions

1. Is **7 days** right for the creator-payout hold? The spec's 48 hours is short for outputs that take time to try.
2. **How many sample runs** before a Way can be sold (n ≥ 10 per band proposed), and is kell always the payer?
3. **Judge model:** the bake-off decides between Qwen3-VL-235B, Qwen3-VL-30B and Gemma-4-31B (plus a closed model as
   reference).
4. **Which photo, chart and speech judges can we host or call**, and at what price? Likely not on DeepInfra; maybe Modal.
5. **Recovering the cost of runs:** creator upload fee, ads, or neither.
6. On a failed check: one free rerun then a refund (proposed), or refund straight away?

---

## 9. Build order

Each item is useful without the next.

1. **Close the pay-per-run gaps** (§1.1): failure cap with automatic refund, cancel-after-output rule.
2. **Step "done when" rules** + rerun once on failure (§5.1).
3. **Judge registry** with the first kinds (writing, research, slides, images), after each kind's bake-off; consume the
   purchase only on pass (§4 step 8).
4. **Sample runs on generated inputs** → cost distribution per band → price floor shown to the creator (§2, §5.4).
5. **Input measure + preflight + tiers**; input hash locked at payment; mid-run additions counted against the tier (§3, §4).
6. **Review window, creator payable ledger (25%), human calibration sample** (§4 step 9, §5.2).
7. **Desktop pricing** (§6) and the legal review for India and the US (§7).

---

## 10. The economics in full

Everything in §2 and §3 is the *method*; this section is the money. Figures marked *illustrative* are not
measurements: only one Way has a measured cost (₹0.22–0.62 a run). Tax rules are **our current understanding, to be
confirmed by a CA and counsel before any money moves** (`docs/procedure_billing.md` §2.3 and the OIDAR note).

### 10.1 Where one sale's money goes

**Illustrative cloud run:** the buyer pays **₹150, GST-inclusive** (showing consumers the final price is the plan; the
price field stays configurable). Run cost from the Way's distribution: mean ₹20 of models.

| Line | ₹ | How it is computed | Where it is recorded |
|---|---|---|---|
| Buyer pays | **150.00** | the tier's price | `procedure_purchases.amount_paise` |
| − GST (18%) | 22.88 | 150 − 150/1.18; passed to the government, never revenue | ❌ no tax line yet |
| = Price excluding GST | 127.12 | | |
| − Razorpay fee | 3.54 | 2% of 150 = 3.00, + 18% GST on the fee = 0.54 | ✅ 2026-12-04 actual fee read back from Razorpay (db/236) |
| = **Net receipts** | **123.58** | the creator's share base (D2) | |
| − Creator share (25%) | 30.90 | 0.25 × 123.58; owed, paid out of band | ❌ no payable ledger |
| = kell's gross | 92.69 | | |
| − Models | 20.00 | mean of the distribution | ✅ `llm_spend.run_id`, `way_runs.cost_usd` |
| − Sandbox (Agent37) | 3.00 | *illustrative*; per-step instance minutes | ⚠️ instance lifetime recorded; priced only once `AGENT37_USD_PER_HOUR` is set |
| − Tool calls (search, locators) | 2.00 | *illustrative* | ⚠️ `tool_gateway_calls.run_id`; cost not populated for every tool |
| − Quality judge | 1.00 | §5; ~₹0.4–0.8 for a 10-slide deck, more for long text | ✅ 2026-12-04 `llm_spend` operation 'judge' (`judge_spend.py`) |
| − Preflight | 0.10 | one cheap model call + code | ❌ |
| − Storage + delivery | 0.20 | R2 storage of outputs; R2 has no egress fee | ⚠️ not attributed |
| − Refund allowance | 3.00 | expected refunds and failed-run costs (§10.5) | ❌ |
| = **Contribution** | **63.39** | 42% of what the buyer paid, 50% of the price excluding GST | ✅ 2026-12-04 `way_margins.py`, `GET /v1/admin/margins`, website /moderation/margins |

Contribution is not profit: fixed costs (§10.9) come after it.

### 10.2 The price formula, stated exactly

With **P** the GST-inclusive price, **g** = 0.18, **f** = 0.0236 (Razorpay fee incl. its GST, charged on P),
**s** = 0.25, **m** = target contribution as a share of the price excluding GST, and **C** = expected cost per run
(mean + loading + refund allowance, §2):

```
net receipts      N = P/(1+g) − f·P
contribution        = (1 − s)·N − C
price floor     P_min = C / ( (1 − s)·(1/(1+g) − f) − m/(1+g) )
                      = C / ( 0.75 × 0.8239 − m × 0.8475 )
```

At m = 40%: P_min = C / 0.2789, so **every ₹1 of expected cost needs ₹3.59 of GST-inclusive price**.
Read the other way: **a ₹150 price allows about ₹41.8 of expected cost** per run.

(§2's simpler formula treats the price as GST-exclusive; use this one for anything shown to a buyer.)

### 10.3 Sensitivity: what a ₹150 price allows a run to cost

Expected cost per run (mean + loading + refund allowance) that a ₹150 GST-inclusive price can carry:

| Creator share ↓ / kell margin → | 30% | 40% | 50% |
|---|---|---|---|
| 20% | ₹60.7 | ₹48.0 | ₹35.3 |
| **25%** | ₹54.6 | **₹41.8** | ₹29.1 |
| 30% | ₹48.4 | ₹35.7 | ₹23.0 |

Each 5 points of creator share costs about ₹6 of allowed run cost at this price; each 10 points of margin about ₹13.

### 10.4 Cost components, and which are measured

| Component | Varies with | Measured today? |
|---|---|---|
| Model tokens | input size, step count, re-reads, retries (up to 30× across runs) | ✅ per call and per run (db/224, db/225 micros) |
| Sandbox time | steps that need `process`, script steps | ❌ |
| Tool calls | search, fetch, locators | ⚠️ partly (`tool_gateway_calls`) |
| Judge | output kind and length | ❌ (not built) |
| Preflight | per order, including orders never paid | ❌ |
| Storage | output size × retention | ❌ |
| Sample runs | per Way version, one-off (§10.6) | ❌ |
| Payment fee | price | ❌ (known rate, not stored) |
| Refunds and failures | Way quality | ❌ |

**Build requirement:** every component above lands on the run (or the Way version, for one-off costs) as an
append-only cost event with the price version used, so a run's cost can be explained after provider prices change
(`db/120_model_routing.sql` already keeps live prices; `db/137_ledger_cost_components.sql` already snapshots them per
row for the org ledger; extend the same pattern to runs).

### 10.5 Refunds, failures and who carries them

| Event | Buyer gets | Creator's 25% | kell carries | Recorded against |
|---|---|---|---|---|
| Preflight refuses the input | not charged | — | preflight cost | — |
| Run fails, rerun succeeds | the output | earned | cost of the failed attempt | the Way (failure rate) |
| Fails checks twice | **automatic full refund** | not earned | both attempts' cost **+ the Razorpay fee** (not returned on refund, to confirm) | the Way |
| kell-side failure (outage, preflight wrong) | full refund or free rerun | not earned | everything | kell, not the Way |
| Upheld problem report within 7 days | refund or free fix | reversed if not yet paid | the run's cost | the Way, or kell if kell-caused |
| Change of mind after delivery | nothing, unless the law requires it | earned | — | — |

So the **refund allowance** per band is: P(refund) × (price + both attempts' cost) + P(one failed attempt) × attempt
cost. It starts from the sample runs' failure rate and is re-estimated from live runs; a Way whose allowance pushes
its floor above what buyers pay is under-designed, not under-priced (the spec's §4.4 rule).

### 10.6 Sample runs (benchmarks): what they cost and how to recover it

*Illustrative:* a Way with three bands whose means are ₹5, ₹20 and ₹45, 10 runs each, plus judging:
**≈ ₹700 per Way version**, paid by kell (D5). With the §10.1 contribution of ~₹63 a sale, that is
**~11 sales to break even**. The real risk is the Ways that never sell: if 2 in 3 never do, each selling Way carries
~₹2,100 of benchmark cost.

Ways to bring it down, cheapest first:

1. **Measure lazily.** Run the smallest band at publish; measure larger bands only when someone first asks for them
   (they wait for the quote, or get the cost-estimate ceiling's higher price at once).
2. **Cap sample spend per Way** (e.g. ₹300), with fewer runs and a larger loading `k` when the cap binds.
3. **Charge nothing for the first sample band**, so creators can publish freely, as the spec recommends (§2.1).
4. **A refundable creator deposit**, returned from the first payouts. It filters out low-effort uploads without
   taxing good creators. Better than a flat upload fee.
5. **Ads**: only on free Ways and listing pages, never inside a paid run.

New Ways also carry **variance risk**: with few runs, the mean is uncertain. Until a band has 30 live runs, keep `k`
high (≥ 1) and cap that Way's daily sales, so one badly estimated Way cannot lose much.

### 10.7 Desktop price

The desktop saves kell the models and the sandbox, but not the judge, preflight, storage, tool calls, payment fee or
creator share. **Pass the saving through at cost, not grossed up:**

```
desktop price = cloud price − (mean model cost + mean sandbox cost)
```

Illustrative: ₹150 − (₹20 + ₹3) = **₹127**. kell's contribution in rupees barely changes (the fee and GST are
slightly lower), the creator's 25% applies to a smaller base, and the buyer is not charged twice for models they pay
through their own lane (§6). "Slightly lower" holds for Ways whose cost is a small share of the price; for model-heavy
Ways the gap is larger, which is correct.

### 10.8 Creator side

- **Share base:** net receipts = price − GST − Razorpay fee − refunds (§10.1). Stated in the creator terms exactly.
- **Accrual:** a run passes its checks → payable is recorded as *pending*; after the 7-day window with no upheld
  problem → *payable*; when paid → *paid*. A refund before payout reverses it; after payout it becomes a debit
  against future earnings.
- **Payout:** monthly, minimum balance (e.g. ₹500), out of band (bank transfer) until Razorpay Route is possible.
  Never show a withdrawable balance before a rail exists (`docs/procedure_billing.md`).
- **Price control:** the creator sets a price **at or above the floor**, never below. If the floor rises above their
  price (provider prices up, more failures), sales of that band pause and the creator is asked to reprice.
- **Tax (to confirm with a CA):** the structure decides it.
  - *kell as merchant of record (v1):* kell charges GST on the full price; paying creators is a purchase by kell.
  - *Marketplace (creators as sellers, later with Route):* kell collects GST TCS on creators' sales and deducts income
    tax under §194-O on payouts; kell's revenue is then its commission, not the full price, which also changes what
    "revenue" means on any dashboard (spec §13.3).

### 10.9 Fixed costs and break-even

Contribution pays for what does not scale per run: Railway (the backend), Vercel (the website), the database, R2's
base, the domain and email, moderation time, and the people. None of it is in §10.1.

```
monthly break-even runs = fixed costs per month / average contribution per run
```

At the illustrative ₹63 a run, every ₹10,000 of monthly fixed cost needs ~160 paid runs a month. Free Ways (kell pays
their runs; D5) add to fixed cost: give each person a small daily free-run cap and count them as acquisition spend.

### 10.10 Price governance

- **A sold run's price never changes.** Its purchase snapshots the tier, the version and the price.
- **When provider prices change** (`routing_prices`), every band's floor is recomputed; a floor that rises above the
  listed price pauses that band (§10.8).
- **When a Way's live distribution drifts** (live p95 more than 25% above the sample p95, or the refund rate past its
  allowance), the band is re-derived and the creator notified.
- **No automatic price cuts** (`open_questions.md` Q4): the creator sees the lower floor and chooses.
- **Currency:** INR for India; USD for foreign buyers, priced from the INR floor at a recorded rate. Whether GST
  applies to them as OIDAR is a counsel question (§7).

### 10.11 The dashboard this needs

Per run: price, GST, fee, net receipts, creator share, each cost component, contribution, estimated vs actual cost.
Per Way and band: sales, mean / p50 / p95 / p99 cost, failure and refund rates, contribution after refunds, how good the
estimate was. Marketplace: paid runs, net receipts, contribution, benchmark spend, free-run spend, refund rate, and
spend by provider. Most of the per-run cost data exists (`llm_spend`, `way_runs.cost_usd`); the money side (fee, GST,
creator payable, refunds) does not.

---

## 11. Forking a Way mid-run

**2026-12-09.** A run can be most of the way through when the person sees that a step's prompt is
the reason it is going wrong. Today the only options are to cancel and buy again, or live with it.
A fork fixes the step and continues.

### 11.1 What a fork is

A fork is a **private, recorded change to the steps a run has not reached yet**, made by the person
who owns the run.

| | |
|---|---|
| Scope | steps with `order > next_step`; a completed step is never rewritten |
| Owner | the run's owner. The fork is `visibility='private'` and is never listed |
| Record | one `run_forks` row: run id, from step, changed coordinates, before/after, reason, author, at |
| Purchase | **unchanged**. The same run continues, so the same purchase covers it |
| Price | the remaining steps are re-priced; the purchase's cap still applies |
| Published | never. Publishing a fork is a separate act with its own money story (11.4) |

### 11.2 Why the run does not change underneath itself

`way_runs.plan` is frozen at start (`db/206`) so a **creator** editing their Way cannot change a run
someone already paid for. A fork is the opposite case: the **buyer** deliberately changes their own
run. The two are kept apart by the record. A fork is an explicit row with an author, not a silent
re-read of the Way, and nothing else can change a plan mid-run.

### 11.3 The cost consequence

A prompt change changes what the remaining steps cost. So a fork:

1. recomputes the remaining steps' prices (`cost_estimate.per_step_prices`),
2. checks the total against the purchase's `cap_rupees`,
3. refuses the fork with the number when it would exceed the cap ("this fork needs about Rs X more;
   the purchase covers Rs Y"),
4. never silently raises what the buyer pays.

Where the cap is `NULL` (a Way measured fewer than `MIN_SAMPLES` times, `way_tiers._tier_json`), the
global per-run limit stands in, and the fork is still checked.

### 11.4 Not the same as a public derivative

A published fork is a different object with a different money story: the original creator's share
has to follow the derived work (`upstream_licences.royalty_bps`, the causal-DAG royalty tree in
`settlement.rs`). That path is designed and unwired. Until it is wired, a fork stays private, and a
person who wants to publish an improvement submits it as their own Way.

### 11.5 Limits

- **One fork per run.** Otherwise a run becomes an unlimited series of edits on one purchase.
- A fork is not a retry. A retry re-runs a step unchanged; a fork changes it first.
- A fork does not reset the failure count (`procedure_purchases.failed_attempts`).
- A completed step is never rewritten. If the problem is in step 2 and the run is at step 5, the
  fork does not help - that is a new run.

### 11.6 Status

🔵 designed, not built.

- `run_forks` table (run id, from step, changes, reason, author, at)
- `way_runs.forked_from` (run id, nullable) for lineage
- `POST /v1/goals/runs/{run_id}/fork`: validate, record, re-price, rewrite the remaining plan
- kernel path: the same action is an edit to the step definition plus `invalidate_downstream`,
  which the kernel already models as `STALE`
- the room shows the fork as an event: "Anil changed step 3's prompt before it ran"

### 11.7 Open questions

- **Q5.** Does a fork that fixes the creator's mistake still earn the creator 25%? Proposed: yes.
  The buyer paid for the output, and the run is built on the creator's work.
- **Q6.** May a buyer fork any step, or only a child Way? Proposed: any step not yet run. The plan is
  already flattened, so a fork is a run-local override and does not create a new child Way version.
- **Q7.** Should a fork's improvement be offered back to the creator? Proposed: not automatically.
  The creator can ask, and the fork's author decides.

## Sources

- AesEval-Bench, *Can Vision-Language Models Assess Graphic Design Aesthetics?* (ICLR 2026): https://arxiv.org/abs/2603.01083 ·
  https://mlanthology.org/iclr/2026/an2026iclr-visionlanguage/
- AUV-Bench, UI aesthetics: https://arxiv.org/pdf/2609.34854 (tables not extracted; not used for numbers)
- SlidesGen-Bench: https://arxiv.org/html/2601.09487.pdf
- *Design First, Code Later* (slide generation): https://arxiv.org/pdf/2605.26451
- VisJudge-Bench notes: https://en.papernotes.org/ICLR2026/multimodal_vlm/visjudge-bench_aesthetics_and_quality_assessment_of_visualizations/
- DeepInfra pricing: https://deepinfra.com/pricing · live list `https://api.deepinfra.com/models/list` (read 2026-12-03)
- Benchlm, DeepInfra models: https://benchlm.ai/hosts/deepinfra
