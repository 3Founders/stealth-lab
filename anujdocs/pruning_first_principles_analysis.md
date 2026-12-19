# First-Principles Pruning Analysis (Keep vs. Prune)

**Prompt:** *"this is amazing, can you try pruning even more, don't do itt because I'm asking you to, think from the perspective of what is needed and can be optimized, searach for best practtices"*

---

Thinking from first principles — looking at what actually burned compute/money in our live logs vs. what protects correctness and security — here is what is **genuinely worth pruning/consolidating** vs. what **must be kept**, grounded in production best practices.

---

## A. High-Leverage Prunes (Real Waste Observed Live)

1. **Prune the boot-time `sample_runs` VM storm (`backend/app/mcp_server/server.py:182-197` + `backend/app/services/auto_price.py:356-392`)**
   - **What happened live:** 15 seconds after `kell-mcp` deployed (`966f62c0`), `_auto_price_sweep_loop()` ran on **both** Railway replicas and spawned **9 concurrent `agent37-base` VMs (2 vCPU / 4 GB, `auto_delete_seconds: None`)** via legacy `way_runs` + `run_sandbox.py`, and most of them immediately failed or got cancelled as `sample run: abandoned`.
   - **Why it’s unnecessary:** `price_from_estimate()` already gives every approved Way an instant `$0` static price from its DAG, and real buyer/creator runs already upgrade prices via `price_from_measurement()`.
   - **Recommendation:** Stop auto-spawning `sample_runs` on every boot/30-min sweep. Keep `price_from_estimate()` on boot, and make `sample_runs` strictly opt-in (manual CLI/admin trigger) and routed through `htn-kernel`.
   - **Impact:** Eliminates **9+ wasted Agent37 VMs on every single deploy** and unblocks deleting the legacy Python executor below.

2. **Complete the Strangler Fig: Delete the legacy Python executor (`run_sandbox.py`, `run_worker.py`, `run_chat_routes.py`)**
   - **Why:** `kell-run-worker` is already down and `_use_kernel()` is unconditionally `True`, yet ~1,500+ LOC of legacy executor code remains in `backend/app/execution/` — and `sample_runs.py` was still secretly invoking it behind our backs, bypassing all of our new VM right-sizing, TTLs, Tier-0 fast path, and Flash-only clamps.
   - **Best practice:** Never leave a retired executor callable in the same codebase once the replacement (`htn-kernel`) handles 100% of live traffic; dual paths always drift and leak cost.

3. **Prune the duplicate LLM router inside `backend/app/api/harness_proxy.py:390-442`**
   - **What happened live:** `chat.py` routed Research Pipeline Steps 2–13 cleanly through Z.AI (`glm-5.3-flash`, `200 OK`), but Step 14 went through `harness_proxy.py`, which had its own hardcoded `candidates` list containing **only `hinoki` and `deepinfra`** (no Z.AI!) — so DeepInfra `HTTP 402` killed the entire run at Step 14.
   - **Best practice (LLM Gateway):** Keep **one** upstream provider registry + circuit breaker (`chat.py`). Treat `402 Payment Required` as an immediate billing-trip failover (zero retries on the same key, instant cross-provider fallback to Z.AI + alert), while keeping `429` out of full-provider circuit-breaker trips (honor `Retry-After` + jitter instead). Keep `harness_proxy.py` strictly as a thin auth/allowlist boundary (`KELL_RUN_TOKEN` + `allowed_model_listings`).

4. **Consolidate `kell-mcp` from 2 replicas → 1 replica (for now) + guard singleton loops with `pg_try_advisory_lock`**
   - **What we found:** Railway `kell-mcp` ran `numReplicas: 2` (`us-east4-eqdc4a`). That caused two concrete regressions:
     1. **7 background loops** in `backend/app/mcp_server/server.py:165-197` + `orphan_reconciler` ran **twice in parallel** with no leader election.
     2. In-memory `WARM_POOL` and `StepResultCache` in `backend/app/services/sandbox_providers.py` were **split 50/50** across replicas — Step 2 boots a VM on Replica A, Step 3 lands on Replica B and boots a second VM.
   - **Best practice:** At current traffic, **1 replica** immediately halves Railway compute and doubles `WARM_POOL` / `StepResultCache` hit rates. Wrapping the remaining maintenance loops in non-blocking `pg_try_advisory_lock(lock_id)` ensures that when you *do* scale back to ≥2 replicas for traffic, singleton crons never duplicate work (without needing Redis/Celery).

5. **Delete the dead `kell-api` Railway service**
   - `railway status` shows `kell-api` has been `FAILED` / stopped since Dec 7. Removing it cleans up the project surface.

---

## B. What NOT to Prune (Keep Intentionally)

- **MicroVM isolation for untrusted/networked/Pi/LaTeX steps:** Production consensus (2025–2026) is clear — in-process Python execution (our Tier-0 fast path) is only safe for strict `deny-all` stdlib transforms. Do **not** weaken isolation for `public_only`, package installs, or shell agents; optimize them via **warm-VM reuse** and **scale-to-zero hibernation** (e.g., `FlySprites` / CoW snapshots), not by removing the hypervisor boundary.
- **Tier-0 pure-Python fast path + `StepResultCache` + `orphan_reconciler`:** These are the exact high-leverage primitives that keep deterministic script steps at `~26 ms / $0` and guarantee zero leaked VMs.
- **HMAC `KELL_RUN_TOKEN` & fail-closed model/tool allowlists in `harness_proxy.py`:** Keep the security boundary intact; only prune the duplicated upstream HTTP routing inside it.
- **`htn-kernel` (single Rust binary + Postgres durability):** Already lean (`114 MB` volume) and proved clean escrow rollback on Step 14 failure.

---

## C. Suggested Execution Order
1. Disable boot-time `sample_runs` backfill in `auto_price.py` + remove unused `run_worker.py` / `run_sandbox.py` / `run_chat_routes.py` callers.
2. Unify `harness_proxy.py` `/v1/chat/completions` onto `chat.py`'s Z.AI/DeepInfra failover (with immediate `402` failover).
3. Add `pg_try_advisory_lock` to the singleton background loops in `server.py` / `sandbox_providers.py` (and optionally scale `kell-mcp` to 1 replica).
