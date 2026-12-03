-- A thumbnail for every published Way (owner, 2026-12-03): the picture on its card in the catalogue and at the top
-- of its page. Two sources (app/services/way_thumbnails.py):
--   generated  drawn by an image model from the Way's title and description, in a style and palette chosen FROM
--              them, so the catalogue is varied instead of one look repeated.
--   custom     uploaded by the Way's author, normalised and screened before anyone else sees it.
--
-- One row per attempt, never updated into a different image: what was shown, rejected or held stays on record.
-- The thumbnail a Way shows is its newest `ready` custom row, else its newest `ready` generated row.
CREATE TABLE IF NOT EXISTS way_thumbnails (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    submission_id uuid NOT NULL REFERENCES goal_submissions(id) ON DELETE CASCADE,
    source        text NOT NULL CHECK (source IN ('generated', 'custom')),
    -- pending: being made or screened; ready: shown; held: waits for a person; rejected: never shown;
    -- failed: could not be made (the card draws its text tile); retired: replaced by the author.
    status        text NOT NULL CHECK (status IN ('pending', 'ready', 'held', 'rejected', 'failed', 'retired')),
    sha256        text,                  -- of the stored WebP; keys the public object and the served URL
    width         integer,
    height        integer,
    -- Where the bytes are: 'public' (the public bucket, thumbs/<sha256>.webp) or 'db' (the `webp` column below,
    -- served by the API) when no public bucket is configured.
    stored_in     text CHECK (stored_in IN ('public', 'db')),
    webp          bytea,
    art           jsonb,                 -- the art direction a generated one was drawn from (style, palette, subject)
    moderation    jsonb,                 -- what the screen said: provider, categories, scores
    reason        text,                  -- why it was held, rejected or failed; shown to the author
    phash         bigint,                -- perceptual hash, so a rejected picture cannot come back slightly changed
    created_by    text,                  -- the author's subject for a custom one; 'kell' for a generated one
    created_at    timestamptz NOT NULL DEFAULT now(),
    decided_at    timestamptz
);

CREATE INDEX IF NOT EXISTS idx_way_thumbnails_sub ON way_thumbnails (submission_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_way_thumbnails_ready ON way_thumbnails (submission_id) WHERE status = 'ready';
CREATE INDEX IF NOT EXISTS idx_way_thumbnails_sha ON way_thumbnails (sha256) WHERE status = 'ready';
CREATE INDEX IF NOT EXISTS idx_way_thumbnails_held ON way_thumbnails (created_at) WHERE status = 'held';
CREATE INDEX IF NOT EXISTS idx_way_thumbnails_rejected_phash ON way_thumbnails (phash) WHERE status = 'rejected';

COMMENT ON TABLE way_thumbnails IS
    'One row per thumbnail attempt for a published Way: generated from its text, or uploaded by its author and screened.';
