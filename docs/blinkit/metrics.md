# Metrics — Investor Pitch & Production Monitoring (`docs/blinkit/metrics.md`)

> Metrics that drive investor fundraising (Seed / Series A) and daily production operations across the Way Room stack.

---

## 1. Investor Metrics (Verified AI Workflow Marketplace)

Investors evaluate this product across three combined lenses: **Marketplace Liquidity**, **Inference/Execution Unit Economics**, and **Enterprise Retention**.

| Metric | Formula / Source | What Investors Look For |
|---|---|---|
| **Verified Paid GMV** | `SUM(procedure_purchases.amount_paise)` (by cohort & MoM growth) | Early paid volume at Seed; steady MoM organic repeat GMV at Series A without heavy discounting |
| **Net Platform Take Rate & Margin** | `(gross - payment_fee - gst - creator - model - tool - reviewer) / gross` (`room_settlements`) | Marketplaces typically target **15%–30% take rate**; causal DAG royalties + `room_blobs`/verification lock in supply & prevent disintermediation |
| **Inference & Sandbox Gross Margin** | `(Net Revenue - SUM(model_attempts.cost_usd) - tool/sandbox COGS) / Net Revenue` | AI agents often start at **40%–60%**; investors look for a credible path to **65%–75%+** via DeepInfra/small-model routing (`auto`), KV prefix caching, isolated steps, and tier `size_limit` caps |
| **Verified First-Pass Success Rate** | `%` of rooms finishing `VERIFIED` without `ROLLBACK` / refund / human escalation | Directly proves why buyers pay ₹50–₹10,000 over free chat (measurable reliability) |
| **Goal Liquidity & Match Rate** | `%` of Goal searches (`/v1/search`, `choose_goal`) converting to a paid/verified run + active Ways per top Goal | High buyer match rate without empty dead ends; multiple competing Ways pushing quality up |
| **Cost per Task vs. Price Ceiling** | `P95` actual `model_attempts + tool_calls` cost vs `way_pricing` tier price | Zero runaway retry loops bleeding negative margin on long-tail PDFs/repos |
| **Net Revenue Retention (`NRR`) & CAC Payback** | Returning buyer/org spend month $M+N$ vs month $M$ (factoring compute COGS) | Series A target **> 110%–120% NRR** as teams compose more `goal://` workflows; COGS-adjusted payback < 12–18 months |
| **Discovery & Free-Tier Monetization (`S09`)** | `recommendation_to_run_pct`, `ad_revenue_inr`, `ctr_pct` | Shows whether `"Up Next"` recommendations drive multi-Way sessions and whether ads offset free-tier compute without touching paid runs |

---

## 2. Production Operational Monitoring & Alerts

Because agents are stateful and non-deterministic, HTTP `200 OK` hides broken outputs, infinite loops, and margin leaks. Track across five observability layers using OpenTelemetry (`gen_ai` semantic conventions) + Postgres telemetry tables:

### A. Execution Reliability & Latency
- **End-to-End & Component Latency (`P50`, `P95`, `P99`):** Split into **Model TTFT/Generation** (`model_attempts`), **Tool HTTP/MCP** (`tool_calls`), **Sandbox boot/run** (`agent37`), and **Retrieval** (`pgvector`).
- **True Completion vs. False Completion Rate:** Track `% VERIFIED` vs `% ROLLED_BACK` vs runs where LLM output returned text but `## Verify` (`step_refutations`) rejected it.
- **Step Retry / Loop Ratio:** Average attempts per step (`way_runs.step_records`). Alert on steps looping past retry caps.
- **Kernel Health:** `LeaseLost` frequency per hour (`pg_rooms`), `SUSPENDED` / `WAITING_CHILD` stuck time, and SSE `Last-Event-ID` reconnect/gap fallback rate (`room_canvas.py`).

### B. Cost, Margin & Tier Guards
- **Per-Run Margin Health (`P95` COGS / Gross):** Join `room_settlements` against `model_attempts` + `tool_calls`. **Alert immediately** whenever a published procedure version’s P95 cost crosses **80%** of its priced tier cap.
- **Token & Prefix Cache Efficiency:** Track `input_tokens`, `output_tokens`, and `cached_tokens` ratio across parallel `InvokeParallelBatch` calls and `context_group` runs.
- **`422 InputExceedsTier` & `BUDGET_EXCEEDED` Rates:** High `422` block rates tell Creator Studio to add a larger tier; high `BUDGET_EXCEEDED` rates catch prompt drift in `version + 1`.

### C. Trust, Privacy (`IFC`) & Closed-Loop Evals
- **Security Refusals:** Track SSRF blocks (`ssrf_vectors`), tool manifest drift blocks (`TOOL_DEFINITION_CHANGED`), non-ZDR rejections on `PRIVATE` data, and unverified `/internal/` attempts (`401`/`503`).
- **100% Capture on Failures & Overrides:** Sample routine verified traces if needed, **but retain 100%** of `ROLLED_BACK` / `step_refutations` / buyer `data-pinned` override traces into `problem_bank` (`mine_regression`) so production failures directly drive Stage 0 `shadow_replay` benchmarks (`clearinghouse.rs`).
