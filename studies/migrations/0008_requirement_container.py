"""Keep every existing requirement as a separate container unless a draft groups it."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("studies", "0007_result_masking"),
    ]

    operations = [
        migrations.AddField(
            model_name="requirement",
            name="container",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="additional_tests",
                to="studies.requirement",
            ),
        ),
        migrations.RunSQL(
            """
            -- studies_check_draft already holds the protocol row until commit. Inspect
            -- both ends of an edit in the final graph so a whole group can change type.
            CREATE FUNCTION studies_check_container() RETURNS trigger AS $$
            BEGIN
                IF EXISTS (
                    SELECT 1 FROM studies_requirement member
                    LEFT JOIN studies_requirement root
                        ON root.id = member.container_id AND root.container_id IS NULL
                        AND root.plan_id = member.plan_id AND root.specimen_type = member.specimen_type
                    WHERE (member.id = NEW.id OR member.container_id = NEW.id)
                        AND member.container_id IS NOT NULL AND root.id IS NULL
                ) THEN
                    RAISE EXCEPTION 'Use a first test of the same type in the same visit plan';
                END IF;
                RETURN NULL;
            END;
            $$ LANGUAGE plpgsql;
            CREATE CONSTRAINT TRIGGER study_requirement_container
                AFTER INSERT OR UPDATE ON studies_requirement
                DEFERRABLE INITIALLY DEFERRED
                FOR EACH ROW EXECUTE FUNCTION studies_check_container();
            """,
            """
            LOCK TABLE studies_requirement IN SHARE ROW EXCLUSIVE MODE;
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM studies_requirement WHERE container_id IS NOT NULL) THEN
                    RAISE EXCEPTION 'Grouped tests exist. Keep this schema and deploy a request-aware release.';
                END IF;
            END;
            $$;
            DROP TRIGGER study_requirement_container ON studies_requirement;
            DROP FUNCTION studies_check_container();
            """,
        ),
    ]
