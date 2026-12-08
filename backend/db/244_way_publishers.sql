-- 244_way_publishers.sql
--
-- Next free number: 246.
--
-- `goal_submissions` is the authoring pipeline: one row per Way somebody submitted, with its steps,
-- review status and price. 47 places read it, and four migrations hang child rows off it by that
-- name (204 steps and runs, 219 reviews, 229 thumbnails, 230 objections).
--
-- What may not stay is the name: a submission is not what a room runs and not what a person pays
-- for. A room runs a PROCEDURE VERSION (`way_runs.procedure_row_id`), a purchase names a version,
-- and a run must keep working after its author withdraws or deletes the submission. "Submission"
-- reads as a second concept beside the Way that does not exist.
--
-- This is the first half of the rename and changes nothing that runs: a read-compatible view and an
-- INSTEAD OF trigger for inserts and updates. `DELETE`, the column renames below and the four child
-- tables go in the migration that retires the view (see the note at the end); a `definition` column
-- is deliberately NOT added here, because a view cannot be inserted into column by column once the
-- table gains a column the view does not list.
--
-- Access: the view is SECURITY INVOKER, so it carries none of its own rights; the row checks stay in
-- `goal_submissions`. Idempotent.

-- The identity a Way is published under: the other half of `goals.creator_id`. `owner_id` is its
-- text form and stays until the audience model lands; a new row gets one before it is written.
ALTER TABLE goal_submissions ADD COLUMN IF NOT EXISTS publisher_id uuid DEFAULT gen_random_uuid();

COMMENT ON COLUMN goal_submissions.publisher_id IS
    'The identity a Way is published under. `owner_id` is its text form, kept until the audience model
     replaces it.';

COMMENT ON TABLE goal_submissions IS
    'A Way publisher: one submitted Way with its steps, review state and price. Not a run and not a
     submission of work; new code reads `way_publishers`.';

CREATE OR REPLACE VIEW way_publishers AS
    SELECT * FROM goal_submissions;

COMMENT ON VIEW way_publishers IS
    '`goal_submissions` under its real name. Read it from new code; writes go through the trigger below
     until the table itself is renamed (migration 246).';

CREATE OR REPLACE FUNCTION way_publishers_insert() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO goal_submissions
        (id, owner_id, goal_id, goal_name, description, created_goal, mode, status, parent_procedure_id,
         notified_at, created_at, updated_at, goal_match, hidden_at, hidden_reason, publisher_id)
    VALUES
        (COALESCE(NEW.id, gen_random_uuid()), NEW.owner_id, NEW.goal_id, NEW.goal_name,
         COALESCE(NEW.description, ''), COALESCE(NEW.created_goal, false), COALESCE(NEW.mode, 'fully_ai'),
         COALESCE(NEW.status, 'reviewing'), NEW.parent_procedure_id, NEW.notified_at,
         COALESCE(NEW.created_at, now()), COALESCE(NEW.updated_at, now()),
         COALESCE(NEW.goal_match, '{}'::jsonb), NEW.hidden_at, NEW.hidden_reason,
         COALESCE(NEW.publisher_id, gen_random_uuid()))
    RETURNING * INTO NEW;
    RETURN NEW;
END
$$;

CREATE OR REPLACE FUNCTION way_publishers_update() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE goal_submissions SET
        owner_id = NEW.owner_id, goal_id = NEW.goal_id, goal_name = NEW.goal_name,
        description = NEW.description, created_goal = NEW.created_goal, mode = NEW.mode,
        status = NEW.status, parent_procedure_id = NEW.parent_procedure_id,
        notified_at = NEW.notified_at, updated_at = NEW.updated_at, goal_match = NEW.goal_match,
        hidden_at = NEW.hidden_at, hidden_reason = NEW.hidden_reason, publisher_id = NEW.publisher_id
    WHERE id = OLD.id;
    IF NOT FOUND THEN                             -- an UPDATE that matched nothing has nothing to update
        RETURN NULL;
    END IF;
    SELECT * INTO NEW FROM goal_submissions WHERE id = OLD.id;
    RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS way_publishers_insert ON way_publishers;
CREATE TRIGGER way_publishers_insert INSTEAD OF INSERT ON way_publishers
    FOR EACH ROW EXECUTE FUNCTION way_publishers_insert();

DROP TRIGGER IF EXISTS way_publishers_update ON way_publishers;
CREATE TRIGGER way_publishers_update INSTEAD OF UPDATE ON way_publishers
    FOR EACH ROW EXECUTE FUNCTION way_publishers_update();

-- Deliberately NOT here (they need DELETE, column renames and child-table FKs, and they land together
-- in migration 246 once no reader uses the old name):
--
--   ~ an INSTEAD OF DELETE trigger and a `way_publishers_delete` function (204, 219, 229, 230 cascade);
--   ~ owner_id -> publisher_id, goal_name -> name, goal_id -> goal, parent_procedure_id -> procedure_row_id;
--   ~ procedure editions: definition, first_published_at, legacy_id (a person renaming a published Way
--     creates a new edition that points at the old one, rather than changing what buyers already run);
--   ~ ALTER TABLE goal_submissions RENAME TO way_publishers, and the children's FKs re-pointed to it.
