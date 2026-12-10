# Slice S09 - Way Room recommendations ("Up Next"), per-file attribution & free-tier ads

**Last edited:** 2026-12-10
**Status:** 🟡 **Core S09 (`17bd4720`, `9597ef6a`, `803c9697`, `279f0fad`, deployed to `kell-mcp`) + Creator Studio `/studio` + pre-Guided flash fix (`5cc710a6`, `3f118aa0`) done. Remaining:** `§3.6` study steps & `[model]` `prompt:`/`locator:` schema, `§3.7` main-page hybrid search + zero-empty-state card fallback, removing margin mention on `/account/earnings`, and retiring `/download` & `/connect` pages.**

> Source: Reuses [`backend/app/api/search.py`](../../backend/app/api/search.py) (`POST /v1/search/recommend`, `domain_search.find_best_way`), [`WayPage.tsx`](../../routing_kell_frontend/components/way/WayPage.tsx) (`similar` logic), `room_blobs.created_by` / `FieldEntry.author`, [`RoomRail.tsx`](../../routing_kell_frontend/components/chat/RoomRail.tsx) (`<aside className="dg-rail">`), [`RunFilePanel.tsx`](../../routing_kell_frontend/components/chat/RunFilePanel.tsx), and [`RoomView.tsx`](../../routing_kell_frontend/components/chat/RoomView.tsx).

## 1. Goal & Measurable Success Criteria

Turn every Way Room and Chat into a fair, high-conversion discovery surface (YouTube-style right-rail recommendations with anti-popularity-bias + per-file creator attribution) while monetizing **free** runs and unpaid chats with strictly labeled, privacy-safe contextual sponsorships:

1. **YouTube-style "Up Next" recommendations with Anti-Popularity-Bias:** Every Way Room shows 4–6 relevant follow-up Ways in the right `<aside>` rail (next step in the workflow graph, narrower/sibling Ways under the same Goal, plus reserved exploration slots for small/new verified creators so famous authors do not monopolize discovery).
2. **Per-file creator attribution in the right rail & `RunFilePanel`:** Instead of crediting only the top-level Way author, every generated artifact or attached `room_blobs` file shows the specific creator (`PersonAvatar` + `@username` / child-Way or tool author) responsible for *that* file.
3. **Contextual sponsorships ONLY on free runs & free chats:** Unpaid runs (`price_paise = 0`) and casual free chat rooms can display up to **1 clearly badged `Sponsored` card** inside the recommendation rail or free-chat footer. Paid runs (`purchase_id IS NOT NULL`), enterprise seats, and `PRIVATE` (`IFC`) views **never** show ads.
4. **Zero `PRIVATE` PII leakage:** Both recommendations and ad targeting read **strictly public signals** (`goal_id`, `procedure_id`, coarse public category, and caller locale). Uploaded files, `fields{}` blackboard values, chat history, and private `rooms.display_name` values never touch ad targeting or recommendation logs.

## 2. Non-Goals

- Do **not** build real-time third-party RTB ad exchanges or tracking pixels. Direct first-party campaign billing in rupees (Razorpay prepaid budget) only.
- Do **not** mix organic recommendations and paid ads silently: every paid placement carries a visible **`Sponsored`** pill and never alters verification scores or `TaskRank`.
- Do **not** let recommendation or ad queries slow down or block `RoomView` or `WayRunPanel` (fail empty on error/timeout).

## 3. Locked Boundary Contracts

### 3.1 Migration `backend/db/260_recommendations_and_ads.sql` (idempotent)

```sql
CREATE TABLE IF NOT EXISTS ad_campaigns (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    advertiser_sub     text NOT NULL,
    target_kind        text NOT NULL CHECK (target_kind IN ('procedure', 'goal', 'external')),
    target_id          uuid,                        -- procedure_row_id or goal_id when internal
    target_url         text,                        -- vetted external URL (url_guard checked)
    title              text NOT NULL,
    body               text NOT NULL,
    cta_label          text NOT NULL DEFAULT 'Try now',
    -- Targeting is ONLY public Goal ids / coarse public tags; NEVER PII or private room content.
    target_goal_ids    uuid[] NOT NULL DEFAULT '{}',
    bid_cpm_paise      bigint NOT NULL DEFAULT 0 CHECK (bid_cpm_paise >= 0),
    bid_cpc_paise      bigint NOT NULL DEFAULT 0 CHECK (bid_cpc_paise >= 0),
    budget_paise       bigint NOT NULL CHECK (budget_paise >= 0),
    spent_paise        bigint NOT NULL DEFAULT 0 CHECK (spent_paise >= 0),
    daily_cap_paise    bigint CHECK (daily_cap_paise IS NULL OR daily_cap_paise >= 0),
    status             text NOT NULL DEFAULT 'draft'
                       CHECK (status IN ('draft', 'active', 'paused', 'exhausted', 'rejected')),
    created_at         timestamptz NOT NULL DEFAULT now(),
    CHECK (spent_paise <= budget_paise)
);

CREATE INDEX IF NOT EXISTS idx_ad_campaigns_active
    ON ad_campaigns (status, bid_cpc_paise DESC)
    WHERE status = 'active';

-- Deduplicated impression & click events so refreshes or double-clicks never double-bill.
CREATE TABLE IF NOT EXISTS ad_events (
    id             bigserial PRIMARY KEY,
    campaign_id    uuid NOT NULL REFERENCES ad_campaigns (id) ON DELETE CASCADE,
    room_id        uuid NOT NULL,
    viewer_sub     text NOT NULL,
    kind           text NOT NULL CHECK (kind IN ('impression', 'click', 'conversion')),
    window_bucket  bigint NOT NULL,                -- e.g. floor(epoch / 3600) for hourly dedupe
    charged_paise  bigint NOT NULL DEFAULT 0 CHECK (charged_paise >= 0),
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (campaign_id, room_id, viewer_sub, kind, window_bucket)
);

CREATE TABLE IF NOT EXISTS way_recommendation_events (
    id                bigserial PRIMARY KEY,
    source_room_id    uuid,
    source_goal_id    uuid,
    recommended_id    uuid NOT NULL,                -- recommended procedure_row_id
    creator_user_id   text,
    reason_tag        text NOT NULL,                -- next_step | same_goal | sibling_goal | popular | exploration
    position          smallint NOT NULL DEFAULT 0,  -- 1..6 for position-bias normalization
    exploration_slot  boolean NOT NULL DEFAULT false,
    viewer_sub        text NOT NULL,
    event_kind        text NOT NULL CHECK (event_kind IN ('shown', 'clicked', 'started')),
    created_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_way_rec_events_created ON way_recommendation_events (created_at DESC);
```

### 3.2 Recommendation Ranking Pipeline & Anti-Popularity Bias

For a room (`GET /v1/rooms/{id}/recommendations`), combine up to 3 public signals without inspecting private content:
1. **Workflow Graph ("Up Next"):** Query `procedure_goal_deps` & `goal_hierarchy` for common downstream siblings/follow-ups (e.g. finished `extract-pdf` $\rightarrow$ `make-presentation` or `term-sheet-audit`).
2. **Goal Alternatives & Specialists:** Query `domain_search.find_best_way` / `procedures` matching the same `achieves_goal_id` or narrower `SPECIALIZES` Goals (`verification_tier = 'verified'`, excluding the current procedure).
3. **Popular Public Fallback:** If no Goal is attached (e.g. fresh chat room), return verified public Ways with Creator avatar + pass rate + price badge (`Free` / `₹...`).

#### 3.2.1 Preventing Famous-Creator Monopoly (YouTube / X Anti-Matthew-Effect Rules)

Raw usage counts create a "rich get richer" feedback loop where one famous author gets 90% of impressions regardless of newer/better alternatives. Apply the same safeguards YouTube & X use:
- **Quality-per-impression ranking (not raw clicks/runs):** Score candidates by verified first-pass rate (`VERIFIED / runs`), completion rate, and Goal specialization fit rather than cumulative lifetime runs or author follower count.
- **Cold-start & small-creator exploration budget (`exploration_slot`):** Reserve **1–2 slots out of 5–6** in `"Up Next"` via Upper Confidence Bound / Thompson exploration for newly published or low-impression `verified` Ways matching the Goal (giving lesser-known builders an initial micro-audience testing window).
- **Hard Per-Creator Diversity Cap:** Maximum **1 recommendation card per `creator_user_id`** in a single `"Up Next"` response, preventing one viral author from filling the rail.
- **Position-normalized telemetry:** Log `position` and `exploration_slot` in `way_recommendation_events` so offline evaluation adjusts for top-slot bias rather than confusing position #1 exposure with intrinsic quality.

#### 3.2.2 Per-File Creator Attribution (Right Sidebar Files & `RunFilePanel`)

Right now the right panel only shows the root procedure's creator (`Built by`), hiding who produced each individual output or attached artifact (especially when steps invoke child `goal://` Ways or shared tools):
- Attach optional `author: { user_id, name, username, avatar_url, source_kind, step_coord }` on every file returned by `readiness.run.outputs` / `snapshot_json` (sourced from `room_blobs.created_by`, child Way `procedures.owner_id`, or `FieldEntry.author`).
- Render a compact creator chip (`PersonAvatar` + `@username`) on **every file row** in the right `<aside>` artifact list (`RoomView.tsx` / `WayRunPanel.tsx`), inside [`RunFilePanel.tsx`](../../routing_kell_frontend/components/chat/RunFilePanel.tsx)'s header (`Made by ...`), and carry consistent creator bylines + creator-only thumbnail edit gating (`can_edit_thumbnail`) across [`WayPage.tsx`](../../routing_kell_frontend/components/way/WayPage.tsx), `/task` cards ([`app/task/page.tsx`](../../routing_kell_frontend/app/task/page.tsx)), and [`RoomRail.tsx`](../../routing_kell_frontend/components/chat/RoomRail.tsx).

### 3.3 Ad Eligibility & Anti-Fraud Rules

- **Eligibility Gate (checked server-side before returning any `sponsored` object):**
  - `room.purchase_id IS NULL` (not a paid run),
  - `procedure.price_paise = 0` OR `room.room_type = 'chat'`,
  - caller is not on an ad-free paid/org tier,
  - no `PRIVATE` sensitivity flag triggered in contextual targeting (targeting uses **only** `source_goal_id` / coarse public category).
- **Atomic Budget Spend:** `POST /v1/ads/events` inserts `(campaign_id, room_id, viewer_sub, kind, floor(now/3600)) ON CONFLICT DO NOTHING`; only when inserted does an atomic `UPDATE ad_campaigns SET spent_paise = spent_paise + $charge WHERE id = $1 AND status = 'active' AND spent_paise + $charge <= budget_paise` run (auto-transitioning to `exhausted` when depleted).
- **Free-Way Sustainability Share (optional):** Free-tier verified Way authors can optionally accrue `creator_earnings` (`kind = 'ad_share'`) from qualifying ad clicks/conversions inside their free Way Room (`S05`/`S08`).

### 3.4 HTTP / JSON Contracts

- `GET /v1/rooms/{room_id}/recommendations` (Auth: room member via `_room_for_caller`):
  ```json
  {
    "items": [
      {
        "procedure_id": "...",
        "title": "Investor Pitch Deck Builder",
        "reason": "Common next step",
        "price_paise": 5000,
        "thumb_url": "...",
        "verified": true,
        "creator": {"name": "Asha K", "username": "asha", "avatar_url": "..."}
      }
    ],
    "sponsored": {
      "campaign_id": "...",
      "badge": "Sponsored",
      "title": "...",
      "body": "...",
      "cta_label": "Run check",
      "href": "/way/..."
    }
  }
  ```
  *(Returns `"sponsored": null` on every paid room, enterprise org room, or when `ADS_ENABLED=off`.)*
- `POST /v1/recommendations/events` (`{ source_room_id, recommended_id, reason_tag, position, exploration_slot, event_kind: "shown"|"clicked"|"started" }`): `200 { recorded: bool }` (logs position-normalized telemetry into `way_recommendation_events`).
- **Self-serve Campaign CRUD & Prepaid Budget (`POST /v1/ads/campaigns`, `GET /v1/ads/campaigns`, `POST /v1/ads/campaigns/{id}/fund`, `PATCH /v1/ads/campaigns/{id}`):** Lets verified creators/advertisers create a campaign (`target_kind`, `target_id`/`target_url`, `target_goal_ids`, `bid_cpc_paise`), vet `target_url` through `url_guard` SSRF checks, fund `budget_paise` via Razorpay prepaid order (`status: draft -> active`), and pause/resume without touching execution tables.
- `POST /v1/ads/events` (`{ campaign_id, room_id, kind: "impression"|"click"|"conversion" }`): `200 { recorded: bool }`.

### 3.5 Rollout, Failure Matrix, Observability & Consolidated UI Patches (`routing_kell_frontend/`)

- **Expand-Contract Rollout & Rollback:** Apply `260_recommendations_and_ads.sql` $\rightarrow$ deploy FastAPI (`recommendations.py`, `ads.py`, initially `ADS_ENABLED=off`) $\rightarrow$ deploy `RoomRail.tsx` + `RunFilePanel.tsx` + `/account/billing` campaign panel $\rightarrow$ flip `ADS_ENABLED=on`. Rollback sets `ADS_ENABLED=off` instantaneously (`sponsored: null`) without touching room execution.
- **Failure Modes & Timeouts:** Recommendation/ad query uses a strict **500 ms timeout**; on timeout or DB error, return `{ items: [], sponsored: null }` (`200` graceful degradation — never breaks `/chat` or Way execution). External `target_url` passes `url_guard` SSRF + safe-link screening before campaign activation.
- **Observability & Retention (`docs/blinkit/metrics.md`):** Track `recommendation_to_run_pct`, `ad_revenue_inr`, `ctr_pct`, and verify `sponsored_on_paid_room_count == 0` invariant alert. Archive raw `way_recommendation_events` / `ad_events` past 90 days; keep campaign billing ledger permanently.
- **Surveyed UI Patches across `routing_kell_frontend/` (`app/globals.css` + `docs/ios_animation.md`):**
  1. **`RoomRail.tsx` (replaces placeholder discovery & ad slot — do NOT duplicate as a second component):** Upgrade [`RoomRail.tsx`](../../routing_kell_frontend/components/chat/RoomRail.tsx) (`<aside className="dg-rail" aria-label="More Ways">`, already mounted at [`RoomView.tsx`](../../routing_kell_frontend/components/chat/RoomView.tsx#L2102)) to fetch `GET /v1/rooms/{id}/recommendations` instead of raw `listPublicWaysPage("", 13, 0)`, render the existing `"Built by"` creator card + `"Up Next"` items (Way thumbnail via `WayThumb`, creator avatar + `@username`, verified/exploration pill, price pill, inline preview card) + click/start logging (`POST /v1/recommendations/events`), and replace the static `.dg-rail-ad` placeholder with the conditional `Sponsored` card when non-null (otherwise keep only a neutral `"Sponsor a Goal"` link to `/account/billing`, never showing ads on paid/enterprise/`PRIVATE` rooms).
  2. **`RunFilePanel.tsx` & artifact rows (`components/chat/WayRunPanel.tsx`):** Render per-file `Made by @username` (`PersonAvatar`) chips on every file row in `WayRunPanel` (`files.map(...)`) and in [`RunFilePanel.tsx`](../../routing_kell_frontend/components/chat/RunFilePanel.tsx)'s header without blocking `Range: 206` playback.
  3. **Public discovery, Origin Parity & Clean UI Surface ([`revision.md`](file:///c:/Users/chait/Prog/3Found/Stealth/StealthLab/docs/blinkit/revision.md) `§3A.3`):**
     - **SSE Reconnect, Room-Switch Reset & DocSocket (`lib/sse.ts:123,153-168`, `WayRunPanel.tsx:563-633,937,1212,1228`, `RoomView.tsx`, `DocPanel.tsx:260,381`):** Fix `openRoomStream` so non-terminal closes still advance exponential backoff (only resetting `attempt` after stable frames + abortable sleep) instead of spinning a 500 ms loop; pause 3 s polling in `WayRunPanel` while SSE is healthy; reset `lastEvent`, `values`, `outputs`, `board`, and pending `AbortController`s cleanly on `roomId` transitions (never letting `draftFor` flush Room A's state into Room B); align `intakeComplete` to read `"${step}.${key}"`; **fix the pre-Guided-tab field flash (`WayRunPanel.tsx:1228`) by gating the `steps.length === 0` fallback form on `view !== null` (showing a calm loading skeleton until initial `view`/`steps` arrive, plus explicit `.dg-way-pane[hidden] { display: none !important; }` in `chat.css`)**; reactively sync `?room=`/`?way=`/`?start=inputs` in `RoomView.tsx`, key `controllers` by `${room}|${who}`, disable `Relay` polling in temp/Way rooms, clean up `unlockAudio` listeners, stop `SyncEngine` (`/v1/rooms`) polling when SSE is live, and replace `DocPanel` unmount save + doc-switch race and `docs-socket` infinite 1.5 s retries with bounded backoff + switch-safe guards.
     - **Client Vault, IDB, Checkout & Waterfalls (`vault.ts`, `store.ts`, `trials.ts`, `WayPage.tsx`, `PaidPage`):** Add singleflight `keyP`/re-read locks to `Vault.deviceKey()` and `HistoryStore.deviceId()`, call `HistoryStore.trim()`, add `BroadcastChannel` multi-tab coordination, generate `edit_key` per UI action (not inside `editField` retry loops), clear `sync-key-cache` on sign-out, stop `folder-backup.ts` 30 s full-tree re-encryption, guard `usePublicWays.more()` against concurrent `load()`, add a tier-generation guard + failure retry in `WayPage.prewarm`/`pickTier` and an explicit error state in `PaidPage` `Reviews`. Default [`lib/api.ts`](../../routing_kell_frontend/lib/api.ts#L4), [`avatarUrlFor()`](../../routing_kell_frontend/lib/kel-api.ts#L820), and [`lib/sync.ts`](../../routing_kell_frontend/lib/sync.ts#L106) safely to `API_URL || MCP_ORIGIN`; collapse layout/boot `getSession` duplicates and room waterfalls via `GET /v1/rooms/{id}/open` (`e54a625e`); retire duplicate [`components/way/WayRunPanel.tsx`](../../routing_kell_frontend/components/way/WayRunPanel.tsx); gate Desktop cards (`app/way/[id]/paid/page.tsx`, `app/desktop/`) behind V2 flag; and wire `TierLimitBanner` upgrade buttons once `upgrade_tier` is returned.
     - **Ads Integrity & Gateway Pool Parity (`api/ads.py:88-102`, `services/ads.py:97-188`, `mcp_server/rest_routes.py`):** Mount `recommendations.router` and `ads.router` in BOTH `app/main.py` and `mcp_server/rest_routes.py` (`USER_PREFIXES`); gate `POST /v1/ads/campaigns/{id}/fund` on verified Razorpay payment settlement, forbid `update_campaign` from forcing `status='active'` without review, include `room_id` in `record_event` dedupe rollback, compute daily cap against today's `ad_events` spend (not lifetime `spent_paise`), and reuse pooled `httpx.AsyncClient`s across `adapters.py`, `embeddings.py`, `gateway.py`, and `run_sandbox.py`.
     - **Multi-worker State Readiness (`revision.md §3.9` & `§3B`):** `railway.mcp.json:10` already deploys **`numReplicas: 2`**, making in-process state split-brain live today: move `tool_oauth._PENDING` PKCE state and `chat_routes.py:55` `Window` rate limiters (plus `edit_key` dedupe if scaled) into shared Postgres/Redis rows so multi-replica OAuth callbacks never 404/fail. Archive or ignore dormant root directories (`plat_v1/`, `frontend/`, `frontendv1`–`3/`, `prod_frontend/`, `stealth_md_editor_ui/`, `console/`, `admin/`, `pokemon_stealth/`) and remove stale `.github/dependabot.yml:13` `/prod_frontend` scanning once retired.
     - Verify [`app/task/page.tsx`](../../routing_kell_frontend/app/task/page.tsx) + [`WayPage.tsx`](../../routing_kell_frontend/components/way/WayPage.tsx) consistently display creator bylines (`CreatorByline`) and `can_edit_thumbnail` ownership.
  4. **Campaign UI (`app/account/billing/page.tsx`):** Add a compact **"Sponsored placements"** management section in `/account/billing` reusing `app/account` cards (`loading`, `signed-out`, `empty`, Razorpay fund flow, inline `url_guard` URL errors) so creators/advertisers can create, fund, and pause campaigns without inventing a new top-level app shell.
  5. **Design & Motion:** Reuse `app/globals.css` / `app/chat/chat.css` surface tokens (`--paper`, `--ink`, `--surface`, `--rule`, `--yellow`, dark-mode parity) and [`docs/ios_animation.md`](../ios_animation.md): `loading` compact 2-card skeleton, `empty` cleanly omitted rather than empty chrome, `ok` (`useSlideHighlight` hover indicator, `dg-rise` / `--dg-smooth` staggered entrance, `--dg-micro` press transitions, `transform`/`opacity` only, honoring `prefers-reduced-motion`).

### 3.6 Procedure Schema Extensions: Interactive Study Steps (`human:self`) & `[model]` `prompt:` + `locator:`

To support interactive learning, coaching, and self-assessment Ways (e.g., studying for an exam where the buyer answers questions or completes exercises) alongside structured model steps:

1. **Buyer-Answered Interactive Steps (`assignee: buyer` / `human:self`):**
   - Any `human:` step with `- assignee: buyer` (or URL `human:self`, `human:quiz`, `human:practice`) parks the room normally in `WayRunPanel` using `HumanForm` (or text box) so the **buyer** answers directly and resumes the run.
   - `htn-server/src/room_worker.rs` (`open_human_job`) and `backend/app/services/human_jobs.py` (`open_job` / `sync_run`) **skip** inserting a `human_jobs` external reviewer row (and pay zero reviewer reward) for buyer-assigned steps; only `assignee: expert` (or non-self `human:review` / `human:approve` steps) enter `/review`.
2. **`[model]` Step Schema (`heading` = Step Goal, optional `- prompt:`, optional `- locator:`):**
   - **Procedure Schema & Normalizer (`htn-core/src/parser.rs`, `backend/app/services/publication.py`):**
     - The step's `[label]` (or `### N. <Step Goal>` shorthand in Simple Markdown) is the **step goal**.
     - Optional `- prompt:` (`Step.prompt: Option<String>`, already present at `parser.rs:679`, extended cleanly for multi-line indented text) provides the explicit model instruction; when omitted, the kernel uses the step goal (`label`).
     - Optional `- locator:` (`Step.locator: Option<String>` — e.g. `https://...`, `tool:...`, `bb:sha256/...`, or `{type, value}` matching `goal_submission_steps.locator` in `SubmitWay.tsx`) is parsed onto `Step` in `htn-core/src/parser.rs`, preserved by `publication.py`, and forwarded to the kernel's model execution (`native_hal.rs::run_model`) and `room_runs.py` / `WayRunPanel.tsx` so both the LLM and the Guided View step card can reference the exact resource without violating URL-template bans.

### 3.7 Main-Page Search & Zero-Empty-State Fix, Earnings Copy, and Route Cleanup

1. **Fix Case-Insensitive Hybrid Search & Goals on `kell.org.in` (`domain_search.py:495-575`, `public_catalog.py:46,76`, `use-public-ways.ts:32-54`, `app/task/page.tsx`):**
   - **Goal search (`domain_search.py:_search_goals`):** Pass `raw.lower()` as `$4` (currently passes un-lowercased `raw` against `lower(...)`), replace bare `websearch_to_tsquery('simple', $4)` with prefix-enabled FTS (`to_tsquery` / `:*` on tokens) + `pg_trgm` `word_similarity(h.hay, $4)` + `ILIKE` token match, and remove reliance on an unverified SQL `normalize_goal_name(...)` function (use `lower(regexp_replace(trim(...), '\s+', ' ', 'g'))` in SQL so the query never silently fails and hides Goals).
   - **Way catalogue search (`public_catalog.py:list_public`):** Replace single-substring `ILIKE '%' || $1 || '%'` with case-insensitive multi-token + `pg_trgm` `word_similarity` + FTS (`websearch_to_tsquery('english', ...)`) + semantic/vector RRF fallback (`pgvector` `hnsw.iterative_scan`), so case changes, word-order changes, and partial prefixes always match.
   - **Never show empty card grid / bare names (`use-public-ways.ts`, `app/task/page.tsx`):** When a search returns `0` exact Way matches, keep fallback/popular Way cards rendered underneath a calm banner (`"No exact matches for '<query>' — showing related Ways"`), and render full cards (never bare goal/procedure titles alone).
2. **Remove margin / split percentage mention on `/account/earnings` (`app/account/earnings/page.tsx:98-101`):** Remove `"you earn 25% of what kell receives for it"` / margin wording and update the CTA link from `/submit` to `/studio`.
3. **Retire `/download` and `/connect` pages:** Remove `routing_kell_frontend/app/download/`, `routing_kell_frontend/app/connect/`, and all navigation/footer references to them (`Header.tsx`, `Footer.tsx`, `about/page.tsx`, `desktop/page.tsx`).

### 3.8 Complete Contextual Sponsorship System, YouTube-Style Settlements & `/account/tools` Redesign

#### A. Sponsorship Data Model (Additive Migration)
* **`advertiser_wallets` & `advertiser_wallet_ledger`:** Prepaid advertiser balance (`advertiser_sub PK`, `balance_paise >= 0`, `escrowed_paise >= 0`) with append-only double-entry postings (`DEBIT`/`CREDIT`, unique `idempotency_key`), funded via hosted checkout rather than pasting raw payment IDs.
* **`ad_campaigns` extensions:** Add `pacing_mode IN ('even', 'asap')`, `hourly_cap_paise`, `frequency_cap_per_24h` (default `3`), `creative_headline`, `creative_body`, `creative_cta`, `creative_image_sha256`, `starts_at`, `ends_at`, `rejection_reason`.
* **`ad_settlement_periods`:** Monthly close ledger (`period_month`, `status IN ('accruing', 'reconciling', 'locked', 'paid')`, `ivt_filtered_events`, `creator_pool_paise`, `locked_at`) supporting YouTube Studio-style estimated vs. finalized settlements.

#### B. Sponsorship Backend Services & YouTube-Style Settlement (`services/ads.py`, `services/creator_earnings.py`)
* **Stateless Contextual Matcher:** Matches solely on public `goal_id`, public category tags, and coarse locale — zero cookies, zero IP persistence, zero private room/blackboard reads; never served on paid or `PRIVATE` rooms.
* **Pacing & Ephemeral Frequency Capping:** Hourly token-bucket pacing prevents daily caps from exhausting immediately; an ephemeral 24 h hashed session bucket caps repeat views per creative (`<= 3 / 24h`) without storing user identifiers.
* **YouTube-Style Monthly Close:** Creator dashboards display real-time *Estimated earnings*; at month-end close, a reconciliation job strips Invalid Traffic (IVT / bot bursts), computes proportional verified creator `ad_share` splits, locks `ad_settlement_periods`, and moves finalized balances to scheduled bank/UPI payouts.
* **No payment-processor branding in UI/API copy:** Remove user-facing `"Razorpay"` / `"RazorpayX"` mentions from `app/account/earnings/page.tsx`, `SponsoredPlacements.tsx`, `WayPage.tsx`, and `DocsSidebar.tsx` (keep payment rails strictly internal).

#### C. Sponsorship UI, 1-Click `/account/tools` Redesign & YouTube-Style Way Cards (`docs/design.md` + `docs/ios_animation.md`)
* **Sponsorship UI (`components/billing/SponsoredPlacements.tsx`):** Strictly follow our brand style (`--paper`, `--surface`, `--ink`, `--yellow`, no-stroke `--shadow-card` / `--shadow-btn`, `springVars()`, `--dg-micro`, `useSlideHighlight`). Replace raw payment-ID text input with prepaid advertiser balance + 1-click top-up, live `RoomRail` card preview, pacing/schedule/frequency controls, `FilePick` for creative images, and daily impression/click/spend metrics.
* **1-Click `/account/tools` Form & Redesign (`app/account/tools/page.tsx` + `tools.css` + `backend/app/api/tools.py`):**
  * **Why current fields (`label`, `url`, `kind`, `visibility`, `pricing_model`, `unit_price_paise`) are NOT enough for 1-click MCP / Tools / APIs:**
    1. **1-Click Preset Catalog:** Add curated presets (e.g., GitHub MCP, Slack, Linear, Notion, Google Drive, Explee API) so a user clicks once $\to$ pre-fills URL/kind/auth mode and triggers OAuth or single API-key paste immediately.
    2. **Single-URL Auto-Detect + 1-Click Register/Approve:** Paste one URL $\to$ backend auto-probes Remote MCP (`tools/list`), OpenAPI/Swagger spec (for plain REST/HTTPS APIs so `inputSchema`/`outputSchema` can be pinned), and RFC 9728 OAuth metadata; present one unified **"Connect & Approve"** button instead of 4 manual steps.
    3. **Missing REST/API fields (behind a collapsible `"Advanced / Monetize"` fold):** `auth_mode` (`auto_oauth` | `bearer` | `api_key_header` | `none`), custom `header_name` (e.g., `X-API-Key`), optional `openapi_url` / spec upload (`FilePick`) for non-MCP HTTPS APIs, `description`, `execution_mode` (`sync` | `async_poll`), and `daily_call_cap`.
  * **Design fixes:** Replace all inline `style={{ ... }}` bordered boxes (`border: 1px solid #ddd`) with `tools.css` following `docs/design.md` (`border: 0`, `--shadow-card`, `--shadow-btn`) and `docs/ios_animation.md` (`springVars()`, `--dg-micro`, `prefers-reduced-motion`); fix dark-mode `<select>`/`<input>` contrast (`background: var(--paper)` instead of `transparent`); hide `unit_price_paise` unless `visibility === "public"` and `pricing === "per_call"`; add inline HTTPS/URL validation and fixed-footprint buttons; keep Expert Review inside Rooms / `/review` (never on `/studio`).
* **YouTube-Style Way Cards & `/way/[id]` Page (`app/task/page.tsx`, `app/task/route.css`, `components/way/WayPage.tsx`, `app/way/way.css`, `globals.css`):**
  * **YouTube-style avatar + title lockup:** Place the circular creator display picture (`36px × 36px` on catalogue cards, `40px × 40px` on `/way/[id]`) **directly to the left of the title** (`display: flex; align-items: flex-start; gap: 12px`), with the **title bold (`font-weight: 600`) in `Inter` aligned top-left** and creator name / `@handle` / metadata stacked cleanly underneath the title.
  * **No row divider lines:** Remove horizontal rule lines (`border-bottom: 0`) after card rows on `/` and `/task`.
  * **Remove all black strokes on the page:** Replace every `border: 1px solid var(--ink)` / `var(--rule-strong)` black outline across `/task` (`route.css`) and `/way/[id]` (`way.css`) with `border: 0` + `--shadow-btn` / `--shadow-card` per [`docs/design.md`](../design.md).
* **Creator Studio (`/studio`) StackEdit-Style Split Sync, Scroll Isolation & Zero-Stroke Form (`CreatorStudio.tsx`, `SubmitWay.tsx`, `lib/studio-markdown.ts`, `SmoothScroll.tsx`, `studio.css`):**
  * **Viewport scroll lock:** Disable page-level Lenis on `/studio` (`SmoothScroll.tsx`) and lock `html:has(.st-shell), body:has(.st-shell)` to `overflow: hidden; overscroll-behavior: none; height: 100dvh` (hiding `.footer` on desktop) so scrolling inside the center form/markdown panes never scrolls the outer page.
  * **Live two-way StackEdit sync:** Default to a side-by-side `Split view` (`Guided form` on the left, `procedure.md` / `goal.md` on the right) backed by one shared `WayDraft` (`lib/studio-markdown.ts` + controlled `SubmitWay`). Edits in the Guided form immediately regenerate `procedure.md` and `goal.md`; edits in `procedure.md` or `goal.md` immediately parse back into the Guided form without cursor jumps.
  * **Zero-stroke form controls:** Remove all `1px` borders/strokes on embedded `SubmitWay` / `ThumbnailSuggestion` inputs, textareas, step cards, segmented controls, and buttons inside `.st-page`, replacing them with soft elevation (`--shadow-card`, `--shadow-btn`, subtle surface fills) per [`docs/design.md`](../design.md).

## 4. Allowed Files

- `htn-kernel/crates/htn-core/src/parser.rs` (`Step.locator`, `Step.assignee`, multi-line `- prompt:`)
- `htn-kernel/crates/htn-runtime-native/src/native_hal.rs` & `htn-server/src/room_worker.rs` (pass `prompt`/`locator` to `run_model`; skip `open_human_job` for `assignee: buyer` / `human:self`)
- `backend/app/services/publication.py`, `backend/app/services/room_runs.py`, `backend/app/services/human_jobs.py` (normalize `### N.` goal headings, preserve `prompt:` + `locator:`, skip `human_jobs` on buyer-assigned steps)

- `backend/db/260_recommendations_and_ads.sql` *(new)*
- `backend/app/services/recommendations.py` *(new — reuses `domain_search.py` & `procedure_goal_deps`)*
- `backend/app/services/ads.py` *(new — eligibility, hourly dedupe, atomic budget deduction, `url_guard`)*
- `backend/app/api/recommendations.py` & `backend/app/api/ads.py` *(new)*
- `backend/app/main.py` (router registration only)
- `backend/tests/test_recommendations_offline.py` & `test_ads_offline.py` *(new)*
- `routing_kell_frontend/components/chat/RoomRail.tsx` (upgrade `"Up Next"` + `Sponsored` slot — do NOT create `RightSidebarRecommendations.tsx`)
- `routing_kell_frontend/components/chat/RoomView.tsx`, `components/chat/WayRunPanel.tsx`, `components/chat/HamburgerMenu.tsx`, `components/chat/NotificationBell.tsx`, & `RunFilePanel.tsx` (per-file creator chip, recommendation wiring, Pause button removed from menu, Way run lifecycle notifications wired into Alerts, no-stroke menu & alerts popover styling per `docs/design.md §5`)
- `routing_kell_frontend/app/task/page.tsx`, `components/way/WayPage.tsx`, `components/trial/GithubImportDialog.tsx`, `app/account/billing/page.tsx` *(Goal/creator tiles, `/chat?room=` nav sync if still pending from S05, and campaign drawer)*
- `routing_kell_frontend/app/chat/chat.css`

## 5. Exit Tests and Commands

1. **Paid rooms never show ads:** Seed a room with `purchase_id IS NOT NULL` (or paid `price_paise > 0`) + active matching campaign $\rightarrow$ `GET /v1/rooms/{id}/recommendations` returns `"sponsored": null`.
2. **Free rooms & chats show contextual `Sponsored` cards:** Seed free Way (`price_paise = 0`) + matching `target_goal_ids` campaign $\rightarrow$ returns valid `sponsored` item with `badge: "Sponsored"`; zero `fields{}` or chat text accessed.
3. **Click/impression fraud guard & cap:** Two clicks by same viewer in the same hour $\rightarrow$ charged once; campaign stops at `spent_paise == budget_paise` (`status = 'exhausted'`), never goes negative under concurrent requests.
4. **Anti-popularity bias & diversity cap:** Seed 5 verified Ways for the same creator with 1,000 runs vs 2 new/low-impression verified Ways from other creators $\rightarrow$ `"Up Next"` returns at most 1 Way from the viral creator and includes at least 1 `exploration_slot` Way.
5. **Per-file creator attribution:** Run producing 2 files from different authors/steps $\rightarrow$ right sidebar file list and `RunFilePanel` display each file's distinct creator avatar/name.
6. **Non-blocking failure:** Inject DB timeout in `recommendations.py` $\rightarrow$ room loads cleanly in <1s with empty rail instead of 500.
7. **Frontend build & tests:** `npx vitest run` verifies `"Up Next"` rail, per-file creator bylines, zero ads rendered when `sponsored === null`, and `Sponsored` pill when present; `npm run build` succeeds.

```powershell
cd backend; python -m pytest tests\test_recommendations_offline.py tests\test_ads_offline.py -q
cd ..\routing_kell_frontend; npx vitest run; npx tsc --noEmit; npm run build
```
