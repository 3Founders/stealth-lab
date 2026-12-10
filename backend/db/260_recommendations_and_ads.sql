-- 260_recommendations_and_ads.sql
--
-- Next free number: 261. (258 is S07's step_refutations and 259 depends on it; this slice takes 260
-- by the founder's ruling and leaves both untouched.)
--
-- S09: discovery cards and self-serve ads (docs/blinkit/slice09spec.md).
-- Additive and idempotent: nothing here reads or rewrites an existing row.

-- ---------------------------------------------------------------------------------------------
-- 1. Ad campaigns. A campaign targets one thing and is funded up front; `spent_paise` can never pass
--    `budget_paise`, so an exhausted campaign stops by construction, not by a sweeper's timing.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ad_campaigns (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    advertiser_sub  text NOT NULL,
    target_kind     text NOT NULL DEFAULT 'procedure',
    target_id       uuid,
    target_url      text,
    title           text NOT NULL DEFAULT '',
    body            text NOT NULL DEFAULT '',
    cta_label       text NOT NULL DEFAULT 'Open',
    target_goal_ids uuid[] NOT NULL DEFAULT '{}'::uuid[],
    bid_cpm_paise   bigint NOT NULL DEFAULT 0 CHECK (bid_cpm_paise >= 0),
    bid_cpc_paise   bigint NOT NULL DEFAULT 0 CHECK (bid_cpc_paise >= 0),
    budget_paise    bigint NOT NULL DEFAULT 0 CHECK (budget_paise >= 0),
    spent_paise     bigint NOT NULL DEFAULT 0 CHECK (spent_paise >= 0),
    daily_cap_paise bigint CHECK (daily_cap_paise IS NULL OR daily_cap_paise >= 0),
    status          text NOT NULL DEFAULT 'draft',
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ad_campaigns_budget_check CHECK (spent_paise <= budget_paise)
);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ad_campaigns_target_kind_check') THEN
        ALTER TABLE ad_campaigns ADD CONSTRAINT ad_campaigns_target_kind_check
            CHECK (target_kind IN ('procedure', 'goal', 'external'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ad_campaigns_status_check') THEN
        ALTER TABLE ad_campaigns ADD CONSTRAINT ad_campaigns_status_check
            CHECK (status IN ('draft', 'active', 'paused', 'exhausted', 'rejected'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ad_campaigns_target_present_check') THEN
        -- A campaign must point at something: a row id, a URL, or a set of goals.
        ALTER TABLE ad_campaigns ADD CONSTRAINT ad_campaigns_target_present_check CHECK (
            target_id IS NOT NULL OR target_url IS NOT NULL OR cardinality(target_goal_ids) > 0);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_ad_campaigns_serving
    ON ad_campaigns (status, target_kind) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_ad_campaigns_advertiser ON ad_campaigns (advertiser_sub, created_at DESC);

COMMENT ON COLUMN ad_campaigns.spent_paise IS
    'Prepaid spend. `spent_paise <= budget_paise` is a CHECK, so the row itself refuses an overspend.';

-- ---------------------------------------------------------------------------------------------
-- 2. Ad events. One billable event per campaign, room, viewer and HOUR: a refresh storm on one room
--    cannot bill an impression twice, and the unique index is what enforces it rather than a read.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ad_events (
    id            bigserial PRIMARY KEY,
    campaign_id   uuid NOT NULL REFERENCES ad_campaigns (id) ON DELETE CASCADE,
    room_id       uuid,
    viewer_sub    text NOT NULL DEFAULT '',
    kind          text NOT NULL,
    window_bucket bigint NOT NULL,
    charge_paise  bigint NOT NULL DEFAULT 0 CHECK (charge_paise >= 0),
    at            timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ad_events_kind_check CHECK (kind IN ('impression', 'click'))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_ad_events_hourly
    ON ad_events (campaign_id, COALESCE(room_id, '00000000-0000-0000-0000-000000000000'::uuid),
                  viewer_sub, kind, window_bucket);

COMMENT ON INDEX uq_ad_events_hourly IS
    'Hourly dedupe (S09): the same viewer, room, kind and hour is one billable event, whatever the client retries.';

-- ---------------------------------------------------------------------------------------------
-- 3. Recommendation events: what was shown, clicked and started, with the slot and the reason, so the
--    quality-per-impression ranking and the exploration bonus can be computed from evidence.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS way_recommendation_events (
    id              bigserial PRIMARY KEY,
    source_room_id  uuid,
    source_goal_id  uuid,
    recommended_id  uuid,
    creator_user_id text,
    reason_tag      text NOT NULL DEFAULT '',
    position        integer NOT NULL DEFAULT 0 CHECK (position >= 0),
    exploration_slot boolean NOT NULL DEFAULT false,
    viewer_sub      text NOT NULL DEFAULT '',
    event_kind      text NOT NULL,
    at              timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT way_recommendation_events_kind_check
        CHECK (event_kind IN ('shown', 'clicked', 'started'))
);

CREATE INDEX IF NOT EXISTS idx_way_rec_events_recommended
    ON way_recommendation_events (recommended_id, event_kind);
CREATE INDEX IF NOT EXISTS idx_way_rec_events_room ON way_recommendation_events (source_room_id, at DESC);
