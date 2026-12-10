-- 257_human_jobs.sql
--
-- Next free number: 258.
--
-- S06: the Human Review Queue (docs/blinkit/slice06spec.md). A room that suspends on `htn://human`
-- becomes a job a person can claim, work and answer, with an SLA, a reward and an immutable record of
-- what they decided. Additive and idempotent.

CREATE TABLE IF NOT EXISTS human_jobs (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    room_id          uuid NOT NULL,
    run_id           uuid NOT NULL,
    coord            text NOT NULL,
    callback_id      text NOT NULL DEFAULT '',
    procedure_row_id uuid,
    owner_id         text NOT NULL,
    title            text NOT NULL DEFAULT '',
    brief            text NOT NULL DEFAULT '',
    form_schema      jsonb NOT NULL DEFAULT '{}'::jsonb,
    evidence         jsonb NOT NULL DEFAULT '{}'::jsonb,
    tier             text NOT NULL DEFAULT 'normal',
    reward_paise     bigint NOT NULL DEFAULT 0 CHECK (reward_paise >= 0),
    status           text NOT NULL DEFAULT 'open',
    claimed_by       text,
    claimed_at       timestamptz,
    claim_expires_at timestamptz,
    due_at           timestamptz,
    expires_at       timestamptz,
    answered_at      timestamptz,
    escalated_at     timestamptz,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    -- One job per suspending step: a re-suspension updates the same job rather than queueing a twin.
    UNIQUE (run_id, coord)
);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'human_jobs_tier_check') THEN
        ALTER TABLE human_jobs ADD CONSTRAINT human_jobs_tier_check
            CHECK (tier IN ('low', 'normal', 'high'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'human_jobs_status_check') THEN
        ALTER TABLE human_jobs ADD CONSTRAINT human_jobs_status_check
            CHECK (status IN ('open', 'claimed', 'answered', 'expired', 'cancelled'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'human_jobs_claimed_check') THEN
        -- A claimed job must say by whom and until when; an open one must not carry a claim at all.
        ALTER TABLE human_jobs ADD CONSTRAINT human_jobs_claimed_check CHECK (
            (status = 'claimed' AND claimed_by IS NOT NULL AND claim_expires_at IS NOT NULL)
            OR status <> 'claimed');
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_human_jobs_open
    ON human_jobs (status, tier, due_at) WHERE status = 'open';
CREATE INDEX IF NOT EXISTS idx_human_jobs_claimed_by ON human_jobs (claimed_by) WHERE claimed_by IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_human_jobs_owner ON human_jobs (owner_id, status);

COMMENT ON TABLE human_jobs IS
    'One row per room step parked on htn://human (S06). Ordered by risk then SLA: tier DESC, due_at ASC.';

-- The immutable record of what a reviewer decided. Append-only by trigger, like an audit log: a
-- correction is a new decision, never an edit of the old one.
CREATE TABLE IF NOT EXISTS human_job_decisions (
    id           bigserial PRIMARY KEY,
    job_id       uuid NOT NULL REFERENCES human_jobs (id) ON DELETE CASCADE,
    kind         text NOT NULL,
    decided_by   text NOT NULL,
    payload      jsonb NOT NULL DEFAULT '{}'::jsonb,
    note         text NOT NULL DEFAULT '',
    at           timestamptz NOT NULL DEFAULT now()
);
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'human_job_decisions_kind_check') THEN
        ALTER TABLE human_job_decisions ADD CONSTRAINT human_job_decisions_kind_check
            CHECK (kind IN ('answer', 'release', 'escalate', 'cancel', 'claim'));
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS idx_human_job_decisions_job ON human_job_decisions (job_id, at);

CREATE OR REPLACE FUNCTION human_job_decisions_immutable() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'human_job_decisions is append-only: a correction is a new decision, not an edit';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS human_job_decisions_no_mutation ON human_job_decisions;
CREATE TRIGGER human_job_decisions_no_mutation
    BEFORE UPDATE OR DELETE ON human_job_decisions
    FOR EACH ROW EXECUTE FUNCTION human_job_decisions_immutable();

-- Who may review, and up to which tier. `approved_at` is a person's decision; `revoked_at` closes it
-- without deleting the record.
CREATE TABLE IF NOT EXISTS reviewer_profiles (
    subject      text PRIMARY KEY,
    display_name text NOT NULL DEFAULT '',
    max_tier     text NOT NULL DEFAULT 'normal',
    approved_at  timestamptz,
    revoked_at   timestamptz,
    created_at   timestamptz NOT NULL DEFAULT now()
);
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'reviewer_profiles_tier_check') THEN
        ALTER TABLE reviewer_profiles ADD CONSTRAINT reviewer_profiles_tier_check
            CHECK (max_tier IN ('low', 'normal', 'high'));
    END IF;
END $$;

-- The kernel's ACL for a reviewer working one run: the callback and the room read are authorized by
-- this row, not by ownership. Expires, so a finished review cannot read the room forever.
CREATE TABLE IF NOT EXISTS way_run_acl (
    run_id     uuid NOT NULL,
    subject    text NOT NULL,
    role       text NOT NULL DEFAULT 'reviewer',
    expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, subject)
);
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'way_run_acl_role_check') THEN
        ALTER TABLE way_run_acl ADD CONSTRAINT way_run_acl_role_check
            CHECK (role IN ('owner', 'viewer', 'reviewer'));
    END IF;
END $$;

-- The ledger vocabulary S05/S06 share ('reviewer' was already widened by 255; this states it so a
-- later migration cannot narrow it by accident).
ALTER TABLE creator_earnings DROP CONSTRAINT IF EXISTS creator_earnings_kind_check;
ALTER TABLE creator_earnings
    ADD CONSTRAINT creator_earnings_kind_check
    CHECK (kind IN ('sale', 'refund_debit', 'reviewer', 'verifier', 'tool_usage', 'ad_share'));
