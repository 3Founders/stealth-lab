-- 282: social engagement on published Ways (likes, reposts, saves, feed hides, threaded comments, comment votes).
--
-- Kept strictly separate from measured capability/evidence tables: social engagement is community
-- interaction and never alters measured success rates or pricing.
--
-- Additive and idempotent.

CREATE TABLE IF NOT EXISTS way_reactions (
    submission_id   UUID NOT NULL,
    user_id         UUID NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('like', 'repost', 'save', 'hide')),
    scope           TEXT NOT NULL DEFAULT 'public',
    source          TEXT NOT NULL DEFAULT 'website',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (submission_id, user_id, kind)
);

CREATE INDEX IF NOT EXISTS idx_way_reactions_submission_kind
    ON way_reactions (submission_id, kind);

CREATE INDEX IF NOT EXISTS idx_way_reactions_user_kind
    ON way_reactions (user_id, kind, created_at DESC);

CREATE TABLE IF NOT EXISTS way_comments (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    submission_id   UUID NOT NULL,
    parent_id       UUID,
    author_user_id  UUID NOT NULL,
    author_name     TEXT,
    author_handle   TEXT,
    body            TEXT NOT NULL CHECK (length(body) BETWEEN 1 AND 4000),
    rating          SMALLINT CHECK (rating IS NULL OR rating BETWEEN 1 AND 5),
    scope           TEXT NOT NULL DEFAULT 'public',
    source          TEXT NOT NULL DEFAULT 'website',
    hidden          BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_way_comments_submission
    ON way_comments (submission_id, created_at DESC)
    WHERE hidden = FALSE;

CREATE TABLE IF NOT EXISTS way_comment_votes (
    comment_id      UUID NOT NULL,
    user_id         UUID NOT NULL,
    scope           TEXT NOT NULL DEFAULT 'public',
    source          TEXT NOT NULL DEFAULT 'website',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (comment_id, user_id)
);

CREATE INDEX IF NOT EXISTS idx_way_comment_votes_comment
    ON way_comment_votes (comment_id);
