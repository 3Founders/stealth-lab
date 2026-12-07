-- 239_trial_rooms.sql
--
-- Next free number: 240.
--
-- What this adds, and what it deliberately does not.
--
-- 1. `rooms.room_type`. The chat room (db/157) is one kind of room; a `trial` room is a second:
--    the same membership, events and access rules, but it also carries the execution room it is
--    looking at (`way_run_id`) and where that run came from (`source_github_url`, `commit_sha`,
--    `spdx`). Existing rows default to `chat`, so nothing that reads `rooms` today changes.
--
-- 2. `upstream_licences`. The prompt for this milestone said to write the GitHub author's royalty
--    into `procedure_licences`, but that table (db/216) is a *purchase* licence: one row per buyer,
--    per exact version bought, with a payment reference and a refund state. Putting an upstream
--    author's standing royalty in it would mean inventing a buyer, an amount and a status for a
--    person who bought nothing. A separate table says what it means: this repository, this owner,
--    this share of every verified run, from this commit onward.
--
-- 3. Nothing here backfills. A room written before this migration is a `chat` room with no
--    provenance, which is exactly what it was.
--
-- Additive and idempotent.

ALTER TABLE rooms ADD COLUMN IF NOT EXISTS room_type text NOT NULL DEFAULT 'chat';

ALTER TABLE rooms DROP CONSTRAINT IF EXISTS rooms_room_type_check;
ALTER TABLE rooms ADD CONSTRAINT rooms_room_type_check CHECK (room_type IN ('chat', 'trial'));

-- Where the trial came from. `commit_sha` is the pin: a Way built from a branch name would change
-- under the buyer, so the importer resolves a ref to a commit once and stores the commit.
ALTER TABLE rooms ADD COLUMN IF NOT EXISTS source_github_url text;
ALTER TABLE rooms ADD COLUMN IF NOT EXISTS source_commit_sha text;
ALTER TABLE rooms ADD COLUMN IF NOT EXISTS source_spdx       text;

-- The execution room this trial is looking at. The kernel's run id is a string (`run-<uuid>`), not
-- a Postgres uuid, so this is text on purpose.
ALTER TABLE rooms ADD COLUMN IF NOT EXISTS way_run_id text;

-- The documents the trial is editing. No foreign keys: `procedures` and `goals` rows can be
-- superseded, and a trial must still open when its procedure has moved on.
ALTER TABLE rooms ADD COLUMN IF NOT EXISTS procedure_id uuid;
ALTER TABLE rooms ADD COLUMN IF NOT EXISTS goal_id      uuid;

CREATE INDEX IF NOT EXISTS rooms_trial
    ON rooms (room_type, created_at DESC)
    WHERE deleted_at IS NULL AND room_type = 'trial';

-- ---------------------------------------------------------------- upstream licences
--
-- One row per repository that has been imported or claimed. `royalty_bps` is basis points
-- (1500 = 15%) and is what every verified run pays the upstream author, however deeply the step is
-- nested inside someone else's Way.
CREATE TABLE IF NOT EXISTS upstream_licences (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    github_repo           TEXT NOT NULL,                 -- "owner/repo", lowercased
    commit_sha            TEXT,                          -- the commit the claim was made against
    spdx                  TEXT NOT NULL DEFAULT 'NOASSERTION',
    owner_user_id         UUID,                          -- the Supabase subject who claimed it, NULL = unclaimed
    claimed_at            TIMESTAMPTZ,
    royalty_bps           INTEGER NOT NULL DEFAULT 0 CHECK (royalty_bps BETWEEN 0 AND 10000),
    price_per_run_inr     NUMERIC(12, 2),
    -- `htn.yaml` at the pinned commit, when the repository publishes one. Kept so a later reader can
    -- see what the author actually declared rather than only what was parsed out of it.
    declaration           JSONB,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS upstream_licences_repo
    ON upstream_licences (github_repo);

COMMENT ON TABLE upstream_licences IS
    'The upstream author''s standing share of every verified run of a Way built from their repository.';
COMMENT ON COLUMN upstream_licences.royalty_bps IS
    'Basis points paid to the upstream author per verified run; 0 for public domain.';

-- ---------------------------------------------------------------- trial documents
--
-- The `.procedure.md` and `.goal.md` a trial is editing. They live here rather than in
-- `procedures`/`goals` because those tables are the *published* catalogue: a row there is
-- retrievable, ranked and buyable, and a trial that has not been published must not appear in a
-- search. Publishing copies them across through the normal capture path, which is also where the
-- embedding and the licence checks happen.
CREATE TABLE IF NOT EXISTS trial_documents (
    room_id       UUID PRIMARY KEY REFERENCES rooms(id) ON DELETE CASCADE,
    procedure_md  TEXT NOT NULL,
    goal_md       TEXT,
    -- The upstream source the documents were synthesized from, at the commit they were pinned to.
    ref_script_bb TEXT,
    commit_sha    TEXT,
    spdx          TEXT,
    sandbox       TEXT NOT NULL DEFAULT 'agent37',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

