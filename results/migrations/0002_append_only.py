"""A new value or decision can never erase the original observation."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("core", "0002_database_rules"), ("results", "0001_initial")]

    operations = [
        migrations.RunSQL(
            """
            CREATE TRIGGER result_immutable BEFORE UPDATE OR DELETE ON results_result
            FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
            CREATE TRIGGER result_review_immutable BEFORE UPDATE OR DELETE ON results_resultreview
            FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
            """,
            """
            DROP TRIGGER result_review_immutable ON results_resultreview;
            DROP TRIGGER result_immutable ON results_result;
            """,
        ),
    ]
