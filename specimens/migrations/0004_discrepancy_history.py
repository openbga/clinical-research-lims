"""Keep original findings, attributed responses and final resolutions on file."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("specimens", "0003_collection_time")]

    operations = [
        migrations.RunSQL(
            """
            CREATE TRIGGER discrepancy_retained BEFORE DELETE ON specimens_discrepancy
            FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
            CREATE TRIGGER discrepancy_history BEFORE UPDATE ON specimens_discrepancy
            FOR EACH ROW WHEN (
                OLD.resolved_at IS NOT NULL OR
                OLD.specimen_id IS DISTINCT FROM NEW.specimen_id OR
                OLD.kind IS DISTINCT FROM NEW.kind OR
                OLD.question IS DISTINCT FROM NEW.question OR
                OLD.finding IS DISTINCT FROM NEW.finding OR
                OLD.opened_at IS DISTINCT FROM NEW.opened_at OR
                OLD.opened_by_id IS DISTINCT FROM NEW.opened_by_id OR
                (OLD.answered_at IS NOT NULL AND (
                    OLD.answer IS DISTINCT FROM NEW.answer OR
                    OLD.answered_at IS DISTINCT FROM NEW.answered_at OR
                    OLD.answered_by_id IS DISTINCT FROM NEW.answered_by_id
                ))
            ) EXECUTE FUNCTION prevent_record_mutation();
            """,
            """
            DROP TRIGGER discrepancy_history ON specimens_discrepancy;
            DROP TRIGGER discrepancy_retained ON specimens_discrepancy;
            """,
        ),
    ]
