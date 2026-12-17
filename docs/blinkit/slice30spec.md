# Slice 30 — High-Throughput, Sub-100ms Public Feed & Outage-Resilient Read Architecture

**Status:** Researched Architecture Specification  
**Scope:** `routing_kell_frontend` (`kell.org.in/`, `/task`, `/goals`) + `backend` (`public_catalog.py`, `submission_routes.py`, `ranking.py`, `rest_routes.py`) + Neon Postgres (`public_feed_cards` CQRS projection) + Vercel Edge CDN + Railway zero-downtime healthchecks

---

## 1. Incident & Latency Root-Cause Diagnosis

### 1.1 Live Production 502 (`"The feed could not be reached."`)
Live probes against `mcp.kell.org.in` returned **`502 Bad Gateway` (~11s timeout)** on both:
- `GET https://mcp.kell.org.in/v1/goals/submissions/public?limit=12&offset=0` (`11,104 ms`)
- `GET https://mcp.kell.org.in/health` (`10,580 ms`)

**Exact crash in Railway `kell-mcp` logs:**
```text
File "/repo/backend/app/mcp_server/rest_routes.py", line 142, in _build_user_app
  from app.api import attribution, discussions, internal_ways, ranking
ImportError: cannot import name 'discussions' from 'app.api' (/repo/backend/app/api/__init__.py)
```
`rest_routes.py` was deployed referencing `app.api.discussions` and `app.api.ranking` while those untracked modules were absent from the deployed artifact. Additionally, commits `e1bd5c63` and `3d5b7dcd` used migration numbers `284_step_check_expr.sql` and `285_step_input_bindings.sql`, so Slice 28 / adapter migrations must be renumbered (`286+`) before deploying.

### 1.2 Structural Latency Bottlenecks in Current Code
1. **24+ Request Client-Side N+1 Storm on Every Homepage Load:**
   - `GoalFeed.tsx` calls `useWayFeedDetails(way.id)` per card; `feed-enrichment.ts` fires **2 uncached (`cache: "no-store"`) requests per card** (`GET /v1/goals/submissions/{id}` + `GET /v1/goals/submissions/{id}/social`, plus `/reviews` fallback).
   - 12 cards = **24 concurrent HTTP requests** + 4 bootstrap calls = **28 requests per visit** saturating one Railway Python process + Neon pool.
2. **Client-Side Waterfall + `cache: "no-store"`:**
   - `app/page.tsx` renders a `"use client"` `TaskPage`; `lib/public-ways.ts` sets `cache: "no-store"`, completely defeating the `Cache-Control` header set by `submission_routes.py`.
3. **Unindexed Per-Row Joins in `public_catalog.py`:**
   - Two queries (`goal_submissions` + `procedures`) with correlated `(SELECT count(*) FROM goal_submission_steps ...)`, `NOT EXISTS`, and `LATERAL` join casting `u.id::text = g.owner_id` (defeating B-tree index on `users.id`).
   - Inline `word_similarity` + `to_tsvector` + `regexp_split_to_table` on every search row.
   - Process-local dict cache (`_PUBLIC_CACHE`) with no singleflight protection (cache expiry triggers thundering herd).
4. **Shared Failure Domain & Missing Zero-Downtime Gate:**
   - Public homepage reads hit the same `kell-mcp` process as stateful MCP SSE streams/runs with no edge `stale-if-error` buffer and no failing-container deployment block.

---

## 2. Deep-Dive Architecture by Component

```text
Visitor -> Vercel Edge CDN (HTML/RSC via ISR + /api/feed with Vercel-CDN-Cache-Control)
              │   s-maxage=30, stale-while-revalidate=300, stale-if-error=86400
              ▼ (cache miss / async background revalidate only)
           Next.js Server (async RSC app/page.tsx, next: { revalidate: 30, tags: ['public-feed'] })
              │
              ├── Public Base: GET /v1/goals/submissions/public (Singleflight-guarded)
              │        └── Neon Postgres: `public_feed_cards` (Incremental CQRS Projection Table)
              │            - Single index scan (created_at DESC, id DESC) + GIN `search_tsv`
              │            - Zero MVCC full-refresh bloat
              │
              └── Signed-in Viewer Overlay (1 batched call, client-side only):
                       └── POST /v1/goals/submissions/social-batch  ({ way_ids: [...] })
                           -> { viewer_by_id: { [id]: { liked, reposted, saved, hidden } } }
```

---

### Component 1 — Public Hydrated Base + Personalized Viewer Overlay + Singleflight

**Research Findings & Trade-offs:**
- **Public Base vs. Viewer Overlay:** Never vary the main feed cache by `Authorization` or per-user cookie — that destroys CDN hit rates. Keep the feed payload 100% public/shared (cards, creator info, thumbnails, truncated output snippet, aggregate `counts: { likes, reposts, saves, comments }`) and overlay viewer-specific booleans (`liked`, `reposted`, `saved`, `hidden`) in **one** batched authenticated request after hydration.
- **Singleflight (Request Coalescing) against Cache Stampedes:** When a 30s TTL expires under 50 concurrent requests, naive caches fire 50 identical DB queries. Wrapping cache misses in an async Singleflight map (`_INFLIGHT: dict[Key, asyncio.Future]`) guarantees **exactly 1 DB query** runs per key while the other 49 await the same Future. Pair with soft-TTL background refresh (serve stale up to 60s while 1 background task refreshes) so p99 never waits on DB.
- **Keyset Pagination over `OFFSET`:** `OFFSET N` scans and discards `N` rows and causes duplicate/skipped cards when new Ways publish mid-scroll. Add opaque keyset cursor `(created_at, id)` while retaining `offset` for backward compatibility.

**Implementation Spec:**
1. Extend `public_catalog.py` output projection with `goal_id`, `thumb_url`, `thumb_source`, `output_preview` (<= 400 chars), and `counts: { likes, reposts, saves, comments }`.
2. Add `_singleflight_fetch(cache_key, loader)` with hard TTL (`300s`) + soft SWR TTL (`30s`) in `public_catalog.py`.
3. Add `POST /v1/goals/submissions/social-batch` (max 50 IDs, 1 `ANY($1::uuid[])` query) in `submission_routes.py`.
4. Update `GoalFeed.tsx` + `feed-enrichment.ts` to seed `DETAILS_CACHE` directly from hydrated feed items, fetch viewer flags once via `social-batch` (only if signed in), and load replies lazily on click. **Drops homepage requests from 28 → 1–2.**

---

### Component 2 — Next.js App Router RSC + ISR + Vercel Edge CDN (`stale-if-error`)

**Research Findings & Critical Pitfalls:**
- **Do NOT manually set `Cache-Control` / `Vercel-CDN-Cache-Control` on ISR pages:** Next.js App Router automatically coordinates `s-maxage` and `stale-while-revalidate` between RSC payloads, HTML, and Vercel's durable ISR cache. Manual header overrides on ISR pages can desynchronize RSC payloads from HTML.
- **Use `Vercel-CDN-Cache-Control` on dedicated Route Handlers (`/api/feed`):** Keep browser caching short while letting Vercel's Edge CDN cache longer and survive origin outages via RFC 5861 `stale-if-error`:
  ```http
  Cache-Control: public, max-age=10, stale-while-revalidate=60
  Vercel-CDN-Cache-Control: s-maxage=30, stale-while-revalidate=300, stale-if-error=86400
  ```
  If `kell-mcp` returns 502/503 during a deploy or restart, Vercel Edge serves the last known good feed for up to 24h instead of showing `"The feed could not be reached."`.
- **Beware the Double-CDN Proxy Trap:** If Cloudflare sits in front of Vercel with SWR enabled on both layers, staleness compounds across two cycles. Keep Vercel as the primary CDN for `www.kell.org.in` (or disable outer-layer SWR if DNS-proxied).
- **Prefer Granular `revalidateTag` over `revalidatePath('/')`:** Calling `revalidatePath('/')` flushes broad path caches and can cause origin stampedes; tag feed fetches with `next: { revalidate: 30, tags: ["public-feed"] }` and call `revalidateTag("public-feed")` from a signed webhook (`POST /api/revalidate-feed`) on publish/approve/edit/hide.
- **Verify with `x-vercel-cache`:** Confirm `HIT` / `STALE` / `REVALIDATED` headers in production.

**Implementation Spec:**
1. Convert `routing_kell_frontend/app/page.tsx` to an `async` Server Component fetching initial `limit=12` cards via `next: { revalidate: 30, tags: ["public-feed"] }` and passing `initialWays` + `initialGoals` to `TaskPage`.
2. Add `routing_kell_frontend/app/api/feed/route.ts` with `Vercel-CDN-Cache-Control: s-maxage=30, stale-while-revalidate=300, stale-if-error=86400`.
3. Remove `cache: "no-store"` from anonymous `listPublicWaysPage()` in `lib/public-ways.ts` and route anonymous reads through `/api/feed`.
4. Add `routing_kell_frontend/app/api/revalidate-feed/route.ts` (HMAC/secret-verified) calling `await revalidateTag("public-feed")`.

---

### Component 3 — Neon Postgres Read Projection: Incremental Table (`public_feed_cards`) vs. Materialized View

**Research Findings — Why We Upgrade from `MATERIALIZED VIEW` to an Incremental CQRS Projection Table on Neon:**
- **Pitfalls of `REFRESH MATERIALIZED VIEW CONCURRENTLY` on Neon Postgres:**
  1. Postgres builds a full temporary table, runs a full outer join (`refresh_by_match_merge`), and `DELETE`s + `INSERT`s rows on every refresh — generating massive MVCC dead tuples and index bloat.
  2. On **Neon's copy-on-write storage layer**, every rewritten 8KB page increases cloud storage bills and WAL write amplification, while full-join CPU spikes trigger unnecessary Neon compute autoscaling.
  3. Postgres allows only **one** concurrent refresh at a time per MV, and MVs cannot give instant read-your-own-writes consistency after a publish.
- **Superior Pattern for Neon:** A **denormalized read-projection table (`public_feed_cards`) maintained incrementally on write** (single-row `UPSERT` / `DELETE` on publish, approve, edit, hide, thumbnail update, or reaction count increment) + a periodic idempotent reconciliation job.
  - **Zero full-table rewrites**, **zero idle WAL/storage churn**, **instant read-your-own-writes**, and **`<5ms` single-index reads**.

**Schema & Index Spec (`backend/db/289_public_feed_cards.sql`):**
```sql
CREATE TABLE IF NOT EXISTS public_feed_cards (
    id                  TEXT PRIMARY KEY,          -- submission uuid or 'proc-' || proc_uuid
    source_kind         TEXT NOT NULL,             -- 'submission' | 'procedure'
    parent_procedure_id UUID,
    goal_id             UUID,
    goal_name           TEXT NOT NULL,
    description         TEXT NOT NULL DEFAULT '',
    mode                TEXT NOT NULL DEFAULT 'publish_way',
    status              TEXT NOT NULL,
    price_paise         INTEGER NOT NULL,
    price_currency      TEXT NOT NULL DEFAULT 'INR',
    step_count          INTEGER NOT NULL DEFAULT 0,
    owner_sub           TEXT,
    creator_name        TEXT,
    creator_username    TEXT,
    thumb_sha           TEXT,
    thumb_stored_in     TEXT,
    output_preview_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    likes_count         INTEGER NOT NULL DEFAULT 0,
    reposts_count       INTEGER NOT NULL DEFAULT 0,
    saves_count         INTEGER NOT NULL DEFAULT 0,
    comments_count      INTEGER NOT NULL DEFAULT 0,
    created_at          TIMESTAMPTZ NOT NULL,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    search_tsv          TSVECTOR GENERATED ALWAYS AS (
        setweight(to_tsvector('english', COALESCE(goal_name, '')), 'A') ||
        setweight(to_tsvector('english', COALESCE(description, '')), 'B')
    ) STORED
);

CREATE INDEX IF NOT EXISTS idx_pfc_created_keyset ON public_feed_cards (created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_pfc_goal_created   ON public_feed_cards (goal_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_pfc_search_tsv     ON public_feed_cards USING GIN (search_tsv);
CREATE INDEX IF NOT EXISTS idx_pfc_title_trgm     ON public_feed_cards USING GIN (goal_name gin_trgm_ops);
```
- Write hooks: `upsert_public_feed_card(pool, card_id)` called on publish/approve/edit/thumbnail-ready, `bump_public_feed_counter(pool, card_id, field, delta)` on like/repost/save/comment, `delete_public_feed_card(pool, card_id)` on hide/withdraw.
- Read path: `SELECT ... FROM public_feed_cards WHERE (created_at, id) < ($1, $2) ORDER BY created_at DESC, id DESC LIMIT $3` — **one table, zero joins, <5ms**.

---

### Component 4 — Zero-Downtime Railway Deploys, Neon PgBouncer Safety & Failure Isolation

**Research Findings & Pitfalls:**
1. **Prevent Broken Deploys from Causing 502s (`healthcheckPath`):**
   - Configure Railway `healthcheckPath = "/health"` and `healthcheckTimeout = 30` in `railway.toml`.
   - Keep `/health` a **pure static `200 OK`** with **zero DB queries** (a DB-touching health check under PgBouncer load causes false health-check timeouts and rolling-deploy 502s).
   - When a deploy crashes on `ImportError` (like today's outage), Railway fails the healthcheck on the new container and **keeps routing 100% of traffic to the previous healthy container** — zero downtime.
2. **`asyncpg` + Neon PgBouncer Transaction Pooling (`statement_cache_size=0`):**
   - `asyncpg` defaults to `statement_cache_size=100`, naming prepared statements per session (`__asyncpg_stmt_1__`). Under Neon's PgBouncer Transaction Pooling, connections multiplex across backend processes, causing `DuplicatePreparedStatementError` and startup/request 502s.
   - Ensure `asyncpg.create_pool(..., statement_cache_size=0)` is enforced whenever connecting through a `-pooler` Neon URL.
3. **Never Run DB Calls at Module Import Time:**
   - Keep all DB/pool initialization strictly inside FastAPI `lifespan`, and add a mandatory pre-deploy smoke check (`python -c "import app.mcp_server.server"`).
4. **Read-Path Failure Isolation:**
   - With Vercel Edge (`stale-if-error=86400`) + `public_feed_cards`, public homepage traffic hits Railway only ~2 times/minute regardless of user traffic. If scale grows further, point `/api/feed` to a dedicated stateless read service or Neon read replica completely isolated from `kell-mcp` workers.

---

## 3. Staged Rollout Plan & Success Metrics

| Stage | Deliverable | Target Metric |
| --- | --- | --- |
| **Stage 0 (Immediate Unblock)** | Fix `rest_routes.py` import crash, renumber colliding migrations (`284`/`285` → `286+`), enforce `statement_cache_size=0`, configure static `/health` `healthcheckPath` in `railway.toml` + CI import smoke check | `mcp.kell.org.in/health` = `200 OK`; broken deploys can never replace healthy instances |
| **Stage 1 (N+1 Elimination + Singleflight)** | Hydrated `list_public` payload + `Singleflight` soft-SWR cache + `POST /v1/goals/submissions/social-batch` + lazy replies in `GoalFeed.tsx` | Homepage API calls: **28 → ≤ 2**; zero cache stampedes |
| **Stage 2 (Next.js RSC + Edge Resilience)** | Async RSC `app/page.tsx` (`revalidate: 30, tags: ["public-feed"]`) + `/api/feed` (`Vercel-CDN-Cache-Control: s-maxage=30, stale-while-revalidate=300, stale-if-error=86400`) + `/api/revalidate-feed` | Cold TTFB on `kell.org.in/`: **<100ms**; 0% error page during Railway restarts |
| **Stage 3 (Incremental CQRS Projection)** | `public_feed_cards` table + GIN `tsvector`/`pg_trgm` + keyset cursor + write-side upserts & reconciler (replacing heavy multi-join `list_public`) | Origin DB query p95: **<5–15ms**; zero Neon MV refresh bloat |

---

## 4. Verification Checklist
- [ ] `python -c "import app.mcp_server.server"` passes locally and in CI before deploy.
- [ ] `railway.toml` configures `healthcheckPath = "/health"` (zero-DB static 200) and `asyncpg` pool sets `statement_cache_size=0` for pooled Neon URLs.
- [ ] `GET /v1/goals/submissions/public?limit=12` returns hydrated cards (`counts`, `thumb_url`, `output_preview`, `goal_id`) with singleflight coalescing verified under concurrent requests.
- [ ] DevTools Network tab on `kell.org.in/` shows **≤ 2** API calls on load (zero per-card `/social` or `/submissions/{id}` requests).
- [ ] `curl -I https://www.kell.org.in/api/feed` shows `x-vercel-cache: HIT` (or `STALE`) and `Vercel-CDN-Cache-Control` with `stale-if-error=86400`.
