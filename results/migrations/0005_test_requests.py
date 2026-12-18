"""Expand first. Old writers continue to use the original singleton result guard."""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("results", "0004_instrument_receipts"),
        ("specimens", "0004_discrepancy_history"),
        ("studies", "0008_requirement_container"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="RequestDisposition",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("sequence", models.PositiveBigIntegerField()),
                (
                    "action",
                    models.CharField(
                        choices=[("close", "Close without result"), ("reopen", "Reopen request")],
                        max_length=6,
                    ),
                ),
                ("recorded_at", models.DateTimeField(auto_now_add=True)),
                ("reason", models.CharField(max_length=500)),
            ],
            options={
                "ordering": ("sequence",),
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="TestRequest",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.AddField(
            model_name="requestdisposition",
            name="actor",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL
            ),
        ),
        migrations.AddField(
            model_name="requestdisposition",
            name="result",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="dispositions",
                to="results.result",
            ),
        ),
        migrations.AddField(
            model_name="testrequest",
            name="requirement",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="test_requests",
                to="studies.requirement",
            ),
        ),
        migrations.AddField(
            model_name="testrequest",
            name="specimen",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="test_requests",
                to="specimens.specimen",
            ),
        ),
        migrations.AddField(
            model_name="requestdisposition",
            name="request",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="dispositions",
                to="results.testrequest",
            ),
        ),
        migrations.AddConstraint(
            model_name="testrequest",
            constraint=models.UniqueConstraint(
                fields=("specimen", "requirement"), name="result_test_request"
            ),
        ),
        migrations.AddConstraint(
            model_name="requestdisposition",
            constraint=models.UniqueConstraint(
                fields=("request", "sequence"), name="result_disposition_sequence"
            ),
        ),
        migrations.AddConstraint(
            model_name="requestdisposition",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("action__in", ["close", "reopen"]),
                    ("reason__regex", "\\S"),
                    ("sequence__gt", 0),
                ),
                name="result_disposition_evidence",
            ),
        ),
        migrations.RunSQL(
            """
            -- The earlier specimen identity rule protects the line's fields, but
            -- deferred FKs alone would permit replacing the row under the same ID.
            CREATE TRIGGER specimen_identity_retained BEFORE DELETE OR UPDATE OF id ON specimens_specimen
                FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
            CREATE TRIGGER test_request_immutable BEFORE UPDATE OR DELETE ON results_testrequest
                FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
            CREATE TRIGGER request_disposition_immutable BEFORE UPDATE OR DELETE ON results_requestdisposition
                FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
            -- Do not allow closure until result inserts can observe it (0007).
            CREATE TRIGGER request_disposition_pending BEFORE INSERT ON results_requestdisposition
                FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

            CREATE FUNCTION results_check_request() RETURNS trigger AS $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM specimens_specimen s
                    JOIN studies_visit v ON v.id = s.visit_id
                    JOIN studies_requirement root ON root.id = s.requirement_id
                        AND root.plan_id = v.plan_id AND root.container_id IS NULL
                        AND root.specimen_type = s.specimen_type
                    JOIN studies_requirement test ON test.id = NEW.requirement_id
                        AND test.plan_id = root.plan_id AND test.specimen_type = root.specimen_type
                        AND (test.id = root.id OR test.container_id = root.id)
                    WHERE s.id = NEW.specimen_id AND s.parent_id IS NULL
                ) THEN
                    RAISE EXCEPTION 'Test does not belong to this expected container';
                END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
            CREATE TRIGGER test_request_matches_container BEFORE INSERT ON results_testrequest
                FOR EACH ROW EXECUTE FUNCTION results_check_request();

            -- Insert the first test too. Its request guard checks the physical line's
            -- visit plan and type, even when the site declared it absent.
            CREATE FUNCTION results_create_requests() RETURNS trigger AS $$
            BEGIN
                INSERT INTO results_testrequest (specimen_id, requirement_id)
                    SELECT NEW.id, r.id FROM studies_requirement r
                    WHERE r.id = NEW.requirement_id OR r.container_id = NEW.requirement_id
                    ORDER BY r.id;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Use the first test on an expected container';
                END IF;
                RETURN NULL;
            END;
            $$ LANGUAGE plpgsql;
            CREATE TRIGGER specimen_test_requests AFTER INSERT ON specimens_specimen
                FOR EACH ROW WHEN (NEW.requirement_id IS NOT NULL)
                EXECUTE FUNCTION results_create_requests();
            """,
            """
            -- Also protect a rollback that starts partway through expansion.
            LOCK TABLE studies_requirement, results_requestdisposition IN SHARE ROW EXCLUSIVE MODE;
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM studies_requirement WHERE container_id IS NOT NULL)
                    OR EXISTS (SELECT 1 FROM results_requestdisposition) THEN
                    RAISE EXCEPTION 'Test requests are in use. Keep this schema and deploy a request-aware release.';
                END IF;
            END;
            $$;
            DROP TRIGGER specimen_test_requests ON specimens_specimen;
            DROP FUNCTION results_create_requests();
            DROP TRIGGER test_request_matches_container ON results_testrequest;
            DROP FUNCTION results_check_request();
            DROP TRIGGER request_disposition_pending ON results_requestdisposition;
            DROP TRIGGER request_disposition_immutable ON results_requestdisposition;
            DROP TRIGGER test_request_immutable ON results_testrequest;
            DROP TRIGGER specimen_identity_retained ON specimens_specimen;
            """,
        ),
    ]
