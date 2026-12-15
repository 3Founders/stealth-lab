-- 283: social notifications for likes, reposts, comments, and comment upvotes.
--
-- Additive and idempotent.

CREATE TABLE IF NOT EXISTS social_notifications (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    recipient_user_id   UUID NOT NULL,
    actor_user_id       UUID NOT NULL,
    actor_name          TEXT,
    actor_handle        TEXT,
    kind                TEXT NOT NULL CHECK (kind IN ('like', 'repost', 'comment', 'comment_upvote')),
    submission_id       UUID NOT NULL,
    comment_id          UUID,
    excerpt             TEXT,
    scope               TEXT NOT NULL DEFAULT 'private',
    source              TEXT NOT NULL DEFAULT 'website',
    read_at             TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_social_notifications_recipient
    ON social_notifications (recipient_user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_social_notifications_unread
    ON social_notifications (recipient_user_id)
    WHERE read_at IS NULL;
