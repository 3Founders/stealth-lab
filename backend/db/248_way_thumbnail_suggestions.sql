-- 248: thumbnail suggestions from buyers (owner, 2026-12-09).
--
-- A published Way's thumbnail is the creator's: only its owner may replace it (app/services/way_thumbnails.py
-- _owned). Anyone else can now send a picture as a suggestion from /submit. It is private to the creator,
-- screened before it is stored, and never shown on the Way until the creator accepts it.
--
-- The bytes live here, not in the public bucket: a suggestion is not public and must not be fetchable by sha.
-- Accepting one copies it into way_thumbnails as a normal `custom` row, which is what the catalogue serves.
--
-- Additive and idempotent. Next free number: 249.

CREATE TABLE IF NOT EXISTS way_thumbnail_suggestions (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    submission_id  uuid NOT NULL REFERENCES goal_submissions(id) ON DELETE CASCADE,
    author_user_id text NOT NULL,
    sha256         text NOT NULL,
    webp           bytea NOT NULL,
    width          integer NOT NULL,
    height         integer NOT NULL,
    phash          bigint NOT NULL,
    note           text NOT NULL DEFAULT '',
    status         text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'rejected')),
    reason         text NOT NULL DEFAULT '',
    moderation     jsonb,
    created_at     timestamptz NOT NULL DEFAULT now(),
    decided_at     timestamptz,
    decided_by     text
);

CREATE INDEX IF NOT EXISTS idx_way_thumb_suggestions_way
    ON way_thumbnail_suggestions (submission_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_way_thumb_suggestions_pending
    ON way_thumbnail_suggestions (submission_id)
    WHERE status = 'pending';
