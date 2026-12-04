-- 237: "Propose an improvement" on a Way goes to its creator (owner, 2026-12-04).
--
-- A signed-in person writes a suggestion on a published Way; it is stored here and emailed to the Way's creator.
-- The creator reads them on their own Way page. One person may leave at most 5 suggestions a day on one Way.
-- Never shown to other buyers: a suggestion is private feedback, not a review.
--
-- Additive and idempotent. Next free number: 238.

CREATE TABLE IF NOT EXISTS way_suggestions (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    submission_id  uuid NOT NULL,
    author_user_id text NOT NULL,
    body           text NOT NULL,
    emailed_at     timestamptz,
    read_at        timestamptz,
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_way_suggestions_way ON way_suggestions (submission_id, created_at DESC);
