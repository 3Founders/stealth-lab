-- Objections (owner, 2026-12-03): anyone signed in can object to a published Way, or to its thumbnail, because the
-- automated screens (the content screen on the text, the image screen on the picture) are not right every time.
-- An objection has a standard category, the person's description, and optionally a screenshot. It goes to a review
-- queue for kell's team (app/services/way_objections.py); a serious one re-runs the screen at once, and enough
-- of them hide the thumbnail or the Way until a person decides.
CREATE TABLE IF NOT EXISTS way_objections (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    submission_id    uuid NOT NULL REFERENCES goal_submissions(id) ON DELETE CASCADE,
    target           text NOT NULL CHECK (target IN ('way', 'thumbnail')),
    thumbnail_id     uuid REFERENCES way_thumbnails(id) ON DELETE SET NULL,   -- the picture the person saw
    category         text NOT NULL,
    description      text NOT NULL DEFAULT '',
    reporter         text NOT NULL,
    -- The screenshot, private: never served publicly, read only by the review queue. In the private object store
    -- when one is configured (`screenshot_locator`), else here.
    screenshot       bytea,
    screenshot_locator text,
    screenshot_sha   text,
    -- What happened on arrival: the automatic re-check, and whether it hid anything.
    auto             jsonb,
    status           text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'upheld', 'dismissed')),
    decided_by       text,
    decision_note    text,
    decided_at       timestamptz,
    created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_way_objections_open ON way_objections (created_at) WHERE status = 'open';
CREATE INDEX IF NOT EXISTS idx_way_objections_sub ON way_objections (submission_id, target, status);
CREATE INDEX IF NOT EXISTS idx_way_objections_reporter ON way_objections (reporter, created_at DESC);
-- One open objection per person per target: a second one from the same person adds nothing to the count.
CREATE UNIQUE INDEX IF NOT EXISTS uq_way_objections_open_per_person
    ON way_objections (submission_id, target, reporter) WHERE status = 'open';

-- A Way hidden pending review: off the catalogue and its public page, not runnable, still visible to its author
-- with the reason. Cleared when a reviewer dismisses the objections.
ALTER TABLE goal_submissions ADD COLUMN IF NOT EXISTS hidden_at timestamptz;
ALTER TABLE goal_submissions ADD COLUMN IF NOT EXISTS hidden_reason text;

COMMENT ON TABLE way_objections IS
    'Objections to a published Way or its thumbnail: a category, a description, an optional private screenshot; reviewed by kell.';
