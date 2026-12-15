from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("studies", "0002_schedule_rules"),
    ]

    operations = [
        migrations.AddField(
            model_name="visit",
            name="revision",
            field=models.PositiveIntegerField(default=1),
        ),
        migrations.AddField(
            model_name="visit",
            name="status",
            field=models.CharField(
                choices=[
                    ("scheduled", "Scheduled"),
                    ("missed", "Missed"),
                    ("cancelled", "Cancelled"),
                ],
                default="scheduled",
                max_length=12,
            ),
        ),
        migrations.AddConstraint(
            model_name="visit",
            constraint=models.CheckConstraint(
                condition=models.Q(("status__in", ["scheduled", "missed", "cancelled"])),
                name="study_visit_status",
            ),
        ),
        migrations.RunSQL(
            """
            DROP TRIGGER study_visit_identity ON studies_visit;
            CREATE TRIGGER study_visit_identity BEFORE DELETE OR UPDATE OF
                id, participant_id, plan_id, scheduled_on ON studies_visit
                FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
            """,
            """
            DROP TRIGGER study_visit_identity ON studies_visit;
            CREATE TRIGGER study_visit_identity BEFORE UPDATE OR DELETE ON studies_visit
                FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
            """,
        ),
    ]
