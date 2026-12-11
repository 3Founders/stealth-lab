-- First-party Channel & UTM Attribution (visits + first-touch / last-touch user conversion tracking).

CREATE TABLE IF NOT EXISTS attribution_visits (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    visitor_id      TEXT NOT NULL,
    utm_source      TEXT,
    utm_medium      TEXT,
    utm_campaign    TEXT,
    utm_content     TEXT,
    utm_term        TEXT,
    ref_code        TEXT,
    referrer_host   TEXT,
    landing_path    TEXT NOT NULL DEFAULT '/',
    user_subject    TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS attribution_visits_created_idx
    ON attribution_visits (created_at DESC);
CREATE INDEX IF NOT EXISTS attribution_visits_visitor_idx
    ON attribution_visits (visitor_id);
CREATE INDEX IF NOT EXISTS attribution_visits_source_idx
    ON attribution_visits (utm_source, utm_campaign, created_at DESC);

CREATE TABLE IF NOT EXISTS user_attribution (
    subject             TEXT PRIMARY KEY,
    visitor_id          TEXT,
    first_source        TEXT,
    first_medium        TEXT,
    first_campaign      TEXT,
    first_content       TEXT,
    first_term          TEXT,
    first_ref           TEXT,
    first_referrer_host TEXT,
    first_landing_path  TEXT,
    first_touched_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_source         TEXT,
    last_medium         TEXT,
    last_campaign       TEXT,
    last_content        TEXT,
    last_term           TEXT,
    last_ref            TEXT,
    last_referrer_host  TEXT,
    last_landing_path   TEXT,
    last_touched_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS user_attribution_first_source_idx
    ON user_attribution (first_source, first_campaign);
CREATE INDEX IF NOT EXISTS user_attribution_last_source_idx
    ON user_attribution (last_source, last_campaign);
