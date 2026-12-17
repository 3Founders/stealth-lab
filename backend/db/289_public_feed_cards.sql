-- Slice 30: Incremental CQRS read-projection table for the public homepage feed (`/` and `/task`).
-- Replaces expensive multi-join + correlated-subquery reads and avoids Neon Postgres
-- `REFRESH MATERIALIZED VIEW CONCURRENTLY` WAL/storage bloat by updating single rows on write.

CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE IF NOT EXISTS public_feed_cards (
    id                  TEXT PRIMARY KEY,          -- goal_submissions.id::text or 'proc-' || procedures.id::text
    source_kind         TEXT NOT NULL CHECK (source_kind IN ('submission', 'procedure')),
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
    thumb_source        TEXT,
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

CREATE INDEX IF NOT EXISTS idx_pfc_created_keyset
    ON public_feed_cards (created_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS idx_pfc_goal_created
    ON public_feed_cards (goal_id, created_at DESC, id DESC)
    WHERE goal_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_pfc_search_tsv
    ON public_feed_cards USING GIN (search_tsv);

CREATE INDEX IF NOT EXISTS idx_pfc_title_trgm
    ON public_feed_cards USING GIN (goal_name gin_trgm_ops);
