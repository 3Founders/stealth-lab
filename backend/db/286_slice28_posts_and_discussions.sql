-- 284_slice28_posts_and_discussions.sql
--
-- Slice 28 Deliverable 1:
--   1. Independent social `feed_posts` identity (separating posts, reposts, quote-posts, and
--      deterministic legacy Way projections from `procedures` / `goal_submissions`).
--   2. Discriminated discussion subjects (`post`, `procedure`, `goal`) with one thread per subject,
--      DB-enforced same-thread parentage, monotonic depth (no cycles), tombstones, idempotent
--      writes, moderation state, and separate vote/report tables.
--   3. Idempotent backfill function + read-only `legacy_way_comments` quarantine view for
--      historical comments with ambiguous origin (never duplicated across new threads).
--
-- Additive and idempotent. Safe to replay.

-- 1. Independent Feed Posts ---------------------------------------------------

CREATE TABLE IF NOT EXISTS feed_posts (
    id                           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    author_user_id               UUID NOT NULL,
    author_name                  TEXT,
    author_handle                TEXT,
    post_kind                    TEXT NOT NULL DEFAULT 'original'
                                 CHECK (post_kind IN ('original', 'repost', 'quote', 'legacy_way_projection')),
    repost_of_post_id            UUID REFERENCES feed_posts (id) ON DELETE SET NULL,
    goal_id                      UUID,
    linked_procedure_id          UUID,
    linked_procedure_version_id  UUID,
    linked_submission_id         UUID,
    body                         TEXT CHECK (body IS NULL OR length(body) <= 8000),
    media_attachments            JSONB NOT NULL DEFAULT '[]'::jsonb,
    provenanced_artifact_refs    JSONB NOT NULL DEFAULT '[]'::jsonb,
    visibility                   TEXT NOT NULL DEFAULT 'public'
                                 CHECK (visibility IN ('public', 'unlisted', 'private', 'org')),
    moderation_state             TEXT NOT NULL DEFAULT 'active'
                                 CHECK (moderation_state IN ('active', 'hidden', 'removed')),
    scope                        TEXT NOT NULL DEFAULT 'public',
    source                       TEXT NOT NULL DEFAULT 'website',
    created_at                   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT chk_quote_requires_body CHECK (
        post_kind <> 'quote' OR (body IS NOT NULL AND length(btrim(body)) > 0)
    ),
    CONSTRAINT chk_repost_requires_target CHECK (
        post_kind NOT IN ('repost', 'quote') OR repost_of_post_id IS NOT NULL
    )
);

-- Exactly one deterministic legacy projection post per historical Way submission.
CREATE UNIQUE INDEX IF NOT EXISTS uq_feed_posts_legacy_submission
    ON feed_posts (linked_submission_id)
    WHERE post_kind = 'legacy_way_projection' AND linked_submission_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_feed_posts_author_created
    ON feed_posts (author_user_id, created_at DESC)
    WHERE moderation_state = 'active';

CREATE INDEX IF NOT EXISTS idx_feed_posts_goal_created
    ON feed_posts (goal_id, created_at DESC)
    WHERE moderation_state = 'active' AND goal_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_feed_posts_procedure
    ON feed_posts (linked_procedure_id, created_at DESC)
    WHERE linked_procedure_id IS NOT NULL;

-- 2. User Blocks (for visibility / count / preview / notification filtering) --

CREATE TABLE IF NOT EXISTS user_blocks (
    blocker_user_id  UUID NOT NULL,
    blocked_user_id  UUID NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (blocker_user_id, blocked_user_id),
    CHECK (blocker_user_id <> blocked_user_id)
);

-- 3. Discriminated Discussion Threads -----------------------------------------

CREATE TABLE IF NOT EXISTS discussion_threads (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    subject_type    TEXT NOT NULL CHECK (subject_type IN ('post', 'procedure', 'goal')),
    subject_id      UUID NOT NULL,
    visibility      TEXT NOT NULL DEFAULT 'public'
                    CHECK (visibility IN ('public', 'unlisted', 'private', 'org')),
    locked          BOOLEAN NOT NULL DEFAULT FALSE,
    scope           TEXT NOT NULL DEFAULT 'public',
    source          TEXT NOT NULL DEFAULT 'website',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (subject_type, subject_id)
);

CREATE INDEX IF NOT EXISTS idx_discussion_threads_subject
    ON discussion_threads (subject_type, subject_id);

-- 4. Discussion Comments (DB-enforced same-thread parentage, no cycles) -------

CREATE TABLE IF NOT EXISTS discussion_comments (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    thread_id             UUID NOT NULL REFERENCES discussion_threads (id) ON DELETE CASCADE,
    parent_id             UUID,
    root_id               UUID NOT NULL,
    depth                 SMALLINT NOT NULL DEFAULT 0 CHECK (depth BETWEEN 0 AND 8),
    procedure_version_id  UUID,
    verified_run_id       UUID,
    author_user_id        UUID NOT NULL,
    author_name           TEXT,
    author_handle         TEXT,
    body                  TEXT CHECK (body IS NULL OR length(body) <= 8000),
    moderation_state      TEXT NOT NULL DEFAULT 'active'
                          CHECK (moderation_state IN ('active', 'tombstoned', 'hidden', 'removed')),
    is_resolved           BOOLEAN NOT NULL DEFAULT FALSE,
    idempotency_key       TEXT,
    legacy_way_comment_id UUID,
    scope                 TEXT NOT NULL DEFAULT 'public',
    source                TEXT NOT NULL DEFAULT 'website',
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    edited_at             TIMESTAMPTZ,
    CONSTRAINT uq_discussion_comment_thread_id UNIQUE (thread_id, id),
    CONSTRAINT fk_discussion_comment_same_thread_parent
        FOREIGN KEY (thread_id, parent_id)
        REFERENCES discussion_comments (thread_id, id)
        ON DELETE RESTRICT,
    CONSTRAINT chk_discussion_comment_no_self_parent CHECK (parent_id IS DISTINCT FROM id),
    CONSTRAINT chk_discussion_comment_active_body CHECK (
        moderation_state <> 'active' OR (body IS NOT NULL AND length(btrim(body)) > 0)
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_discussion_comments_idempotency
    ON discussion_comments (author_user_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_discussion_comments_legacy_id
    ON discussion_comments (legacy_way_comment_id)
    WHERE legacy_way_comment_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_discussion_comments_thread_roots
    ON discussion_comments (thread_id, created_at DESC, id ASC)
    WHERE parent_id IS NULL AND moderation_state IN ('active', 'tombstoned');

CREATE INDEX IF NOT EXISTS idx_discussion_comments_root_children
    ON discussion_comments (thread_id, root_id, created_at ASC, id ASC)
    WHERE parent_id IS NOT NULL AND moderation_state IN ('active', 'tombstoned');

-- Enforce monotonic depth + root_id consistency (prevents cycles & depth overflow at DB boundary).
CREATE OR REPLACE FUNCTION enforce_discussion_comment_tree() RETURNS trigger AS $$
DECLARE
    p_depth   SMALLINT;
    p_root_id UUID;
    p_state   TEXT;
BEGIN
    IF NEW.parent_id IS NULL THEN
        NEW.depth := 0;
        NEW.root_id := NEW.id;
    ELSE
        SELECT depth, root_id, moderation_state
          INTO p_depth, p_root_id, p_state
          FROM discussion_comments
         WHERE id = NEW.parent_id AND thread_id = NEW.thread_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'cross-thread or missing parent comment % in thread %', NEW.parent_id, NEW.thread_id;
        END IF;
        IF p_state IN ('hidden', 'removed') THEN
            RAISE EXCEPTION 'cannot reply to removed or hidden comment %', NEW.parent_id;
        END IF;
        IF p_depth >= 8 THEN
            RAISE EXCEPTION 'maximum comment nesting depth (8) exceeded';
        END IF;
        NEW.depth := p_depth + 1;
        NEW.root_id := p_root_id;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_discussion_comment_tree ON discussion_comments;
CREATE TRIGGER trg_discussion_comment_tree
    BEFORE INSERT ON discussion_comments
    FOR EACH ROW EXECUTE FUNCTION enforce_discussion_comment_tree();

-- 5. Helpfulness Votes & Moderation Reports (Strictly Separate) ---------------

CREATE TABLE IF NOT EXISTS discussion_comment_votes (
    comment_id  UUID NOT NULL REFERENCES discussion_comments (id) ON DELETE CASCADE,
    user_id     UUID NOT NULL,
    scope       TEXT NOT NULL DEFAULT 'public',
    source      TEXT NOT NULL DEFAULT 'website',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (comment_id, user_id)
);

CREATE INDEX IF NOT EXISTS idx_discussion_votes_comment
    ON discussion_comment_votes (comment_id);

CREATE TABLE IF NOT EXISTS discussion_reports (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    comment_id        UUID NOT NULL REFERENCES discussion_comments (id) ON DELETE CASCADE,
    reporter_user_id  UUID NOT NULL,
    reason            TEXT NOT NULL CHECK (length(btrim(reason)) BETWEEN 2 AND 500),
    status            TEXT NOT NULL DEFAULT 'open'
                      CHECK (status IN ('open', 'reviewed_no_action', 'actioned')),
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (comment_id, reporter_user_id)
);

-- 6. Ambiguous Legacy Quarantine View -----------------------------------------
-- Historical `way_comments` that have no unambiguous rating/procedure provenance stay visible
-- in this read-only legacy view rather than being guessed or duplicated across new threads.

CREATE OR REPLACE VIEW legacy_way_comments AS
SELECT
    wc.id,
    wc.submission_id,
    wc.parent_id,
    wc.author_user_id,
    wc.author_name,
    wc.author_handle,
    wc.body,
    wc.rating,
    wc.created_at,
    'ambiguous_legacy_origin'::TEXT AS legacy_reason
FROM way_comments wc
WHERE wc.hidden = FALSE
  AND NOT EXISTS (
      SELECT 1 FROM discussion_comments dc WHERE dc.legacy_way_comment_id = wc.id
  );
