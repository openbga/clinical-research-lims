"""Leave earlier schedules unspecified and enforce a shared condition on grouped tests."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("studies", "0009_reference_range"),
    ]

    operations = [
        migrations.AddField(
            model_name="requirement",
            name="storage_condition",
            field=models.CharField(
                choices=[
                    ("ambient", "Ambient"),
                    ("refrigerated", "Refrigerated"),
                    ("frozen", "Frozen"),
                    ("deep_frozen", "Deep frozen"),
                ],
                db_default="",
                default="",
                max_length=12,
            ),
        ),
        migrations.RunSQL(
            """
            CREATE FUNCTION studies_check_storage_condition() RETURNS trigger AS $$
            BEGIN
                IF EXISTS (
                    SELECT 1 FROM studies_requirement member
                    JOIN studies_requirement root ON root.id = member.container_id
                    WHERE (member.id = NEW.id OR root.id = NEW.id)
                        AND member.storage_condition <> root.storage_condition
                ) THEN
                    RAISE EXCEPTION 'All tests must share the first test storage condition';
                END IF;
                RETURN NULL;
            END;
            $$ LANGUAGE plpgsql;
            CREATE CONSTRAINT TRIGGER study_container_condition
                AFTER INSERT OR UPDATE OF storage_condition, container_id ON studies_requirement
                DEFERRABLE INITIALLY DEFERRED
                FOR EACH ROW EXECUTE FUNCTION studies_check_storage_condition();
            """,
            """
            LOCK TABLE studies_requirement IN SHARE ROW EXCLUSIVE MODE;
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM studies_requirement WHERE storage_condition <> '') THEN
                    RAISE EXCEPTION 'Cannot remove recorded storage conditions. Keep this schema.';
                END IF;
            END;
            $$;
            DROP TRIGGER study_container_condition ON studies_requirement;
            DROP FUNCTION studies_check_storage_condition();
            """,
        ),
    ]
