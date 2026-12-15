"""Keep every specification, result snapshot and handoff immutable."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("core", "0002_database_rules"), ("transfers", "0001_initial")]

    operations = [
        migrations.RunSQL(
            f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();",
            f"DROP TRIGGER {table}_immutable ON {table};",
        )
        for table in (
            "transfers_specification",
            "transfers_transfer",
            "transfers_transferrow",
            "transfers_event",
        )
    ]
