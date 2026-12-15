"""A published plan is the permanent source of expected specimens for every visit using it."""

from django.db import migrations

GUARDS = """
CREATE TRIGGER study_identity BEFORE UPDATE OR DELETE ON studies_study
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER study_participant_identity BEFORE UPDATE OR DELETE ON studies_participant
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER study_visit_identity BEFORE UPDATE OR DELETE ON studies_visit
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER study_site_identity BEFORE DELETE OR UPDATE OF study_id, site_id, code ON studies_studysite
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER study_published_protocol BEFORE UPDATE OR DELETE ON studies_protocol
    FOR EACH ROW WHEN (OLD.published_at IS NOT NULL) EXECUTE FUNCTION prevent_record_mutation();

-- Editing a draft and publishing it must conflict even when a writer bypasses the services.
-- Reparenting would also edit the old version. Never allow a row to move.
CREATE FUNCTION studies_check_draft() RETURNS trigger AS $$
DECLARE
    parent_id bigint;
    editable boolean;
BEGIN
    IF TG_TABLE_NAME = 'studies_visitplan' THEN
        IF TG_OP = 'UPDATE' AND NEW.protocol_id <> OLD.protocol_id THEN
            RAISE EXCEPTION 'A planned visit cannot change protocol';
        END IF;
        parent_id := COALESCE(NEW.protocol_id, OLD.protocol_id);
    ELSE
        IF TG_OP = 'UPDATE' AND NEW.plan_id <> OLD.plan_id THEN
            RAISE EXCEPTION 'A requirement cannot change visit';
        END IF;
        SELECT protocol_id INTO parent_id FROM studies_visitplan
        WHERE id = COALESCE(NEW.plan_id, OLD.plan_id);
    END IF;
    SELECT published_at IS NULL INTO editable FROM studies_protocol
    WHERE id = parent_id FOR UPDATE;
    IF editable IS NOT TRUE THEN
        RAISE EXCEPTION 'Only a draft schedule can be changed';
    END IF;
    RETURN COALESCE(NEW, OLD);
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER study_draft_plan BEFORE INSERT OR UPDATE OR DELETE ON studies_visitplan
    FOR EACH ROW EXECUTE FUNCTION studies_check_draft();
CREATE TRIGGER study_draft_requirement BEFORE INSERT OR UPDATE OR DELETE ON studies_requirement
    FOR EACH ROW EXECUTE FUNCTION studies_check_draft();

CREATE FUNCTION studies_check_visit() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM studies_participant AS participant
        JOIN studies_protocol AS protocol ON protocol.study_id = participant.study_id
        JOIN studies_visitplan AS plan ON plan.protocol_id = protocol.id
        WHERE participant.id = NEW.participant_id AND plan.id = NEW.plan_id
          AND protocol.published_at IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'A visit requires a published plan in the participant''s study';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER study_visit_plan_match BEFORE INSERT ON studies_visit
    FOR EACH ROW EXECUTE FUNCTION studies_check_visit();
"""

REVERSE = """
DROP TRIGGER study_visit_plan_match ON studies_visit;
DROP FUNCTION studies_check_visit();
DROP TRIGGER study_draft_requirement ON studies_requirement;
DROP TRIGGER study_draft_plan ON studies_visitplan;
DROP FUNCTION studies_check_draft();
DROP TRIGGER study_published_protocol ON studies_protocol;
DROP TRIGGER study_site_identity ON studies_studysite;
DROP TRIGGER study_visit_identity ON studies_visit;
DROP TRIGGER study_participant_identity ON studies_participant;
DROP TRIGGER study_identity ON studies_study;
"""


class Migration(migrations.Migration):
    dependencies = [("studies", "0001_initial"), ("core", "0002_database_rules")]
    operations = [migrations.RunSQL(GUARDS, REVERSE)]
