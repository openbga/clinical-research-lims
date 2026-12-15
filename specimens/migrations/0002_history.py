"""Protect recorded declarations and custody, including the original barcode on a line."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("core", "0002_database_rules"), ("specimens", "0001_initial")]

    operations = [
        migrations.RunSQL(
            """
            CREATE TRIGGER shipment_immutable BEFORE UPDATE OR DELETE ON specimens_shipment
            FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
            CREATE TRIGGER custody_immutable BEFORE UPDATE OR DELETE ON specimens_custodyevent
            FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
            CREATE TRIGGER specimen_identity BEFORE UPDATE ON specimens_specimen
            FOR EACH ROW WHEN (
                OLD.barcode IS DISTINCT FROM NEW.barcode OR
                OLD.visit_id IS DISTINCT FROM NEW.visit_id OR
                OLD.requirement_id IS DISTINCT FROM NEW.requirement_id OR
                OLD.parent_id IS DISTINCT FROM NEW.parent_id OR
                OLD.specimen_type IS DISTINCT FROM NEW.specimen_type OR
                (OLD.received_at IS NOT NULL AND OLD.received_at IS DISTINCT FROM NEW.received_at)
            ) EXECUTE FUNCTION prevent_record_mutation();
            """,
            """
            DROP TRIGGER specimen_identity ON specimens_specimen;
            DROP TRIGGER custody_immutable ON specimens_custodyevent;
            DROP TRIGGER shipment_immutable ON specimens_shipment;
            """,
        ),
    ]
