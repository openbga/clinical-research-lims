import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("results", "0003_result_formats"),
        ("studies", "0006_study_closeout"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="InstrumentAttempt",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("recorded_at", models.DateTimeField(auto_now_add=True)),
                ("profile", models.CharField(max_length=16)),
                ("source", models.CharField(max_length=16)),
                ("run", models.PositiveIntegerField()),
                ("attempt", models.PositiveSmallIntegerField()),
                ("checksum", models.CharField(max_length=64)),
                (
                    "status",
                    models.CharField(
                        choices=[("accepted", "Accepted"), ("rejected", "Rejected")], max_length=8
                    ),
                ),
                ("line_count", models.PositiveSmallIntegerField()),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL
                    ),
                ),
                (
                    "study",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, to="studies.study"
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="InstrumentLine",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("line", models.PositiveSmallIntegerField()),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("accepted", "Accepted"),
                            ("rejected", "Rejected"),
                            ("withheld", "Withheld"),
                        ],
                        max_length=8,
                    ),
                ),
                (
                    "reason_code",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("duplicate", "Repeated barcode"),
                            ("unavailable", "No specimen awaiting entry"),
                            ("protocol", "Check the test code and unit"),
                            ("value", "Check the result value"),
                            ("qc", "Use pass or hold"),
                            ("reason", "Check the reason for this result"),
                        ],
                        max_length=16,
                    ),
                ),
                (
                    "attempt",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="lines",
                        to="results.instrumentattempt",
                    ),
                ),
                (
                    "result",
                    models.OneToOneField(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="instrument_line",
                        to="results.result",
                    ),
                ),
            ],
            options={
                "ordering": ("line",),
                "default_permissions": (),
            },
        ),
        migrations.AddConstraint(
            model_name="instrumentattempt",
            constraint=models.UniqueConstraint(
                fields=("study", "source", "run", "attempt"), name="instrument_attempt_key"
            ),
        ),
        migrations.AddConstraint(
            model_name="instrumentattempt",
            constraint=models.UniqueConstraint(
                condition=models.Q(("status", "accepted")),
                fields=("study", "source", "run"),
                name="instrument_run_accepted_once",
            ),
        ),
        migrations.AddConstraint(
            model_name="instrumentattempt",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("attempt__range", (1, 9999)),
                    ("checksum__regex", "^[0-9a-f]{64}$"),
                    ("line_count__range", (1, 100)),
                    ("profile", "INS1"),
                    ("run__range", (1, 999999999)),
                    ("source", "SIM01"),
                    ("status__in", ("accepted", "rejected")),
                ),
                name="instrument_attempt_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="instrumentline",
            constraint=models.UniqueConstraint(
                fields=("attempt", "line"), name="instrument_attempt_line"
            ),
        ),
        migrations.AddConstraint(
            model_name="instrumentline",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("line__range", (2, 101)),
                    models.Q(
                        models.Q(
                            ("reason_code", ""), ("result__isnull", False), ("status", "accepted")
                        ),
                        models.Q(
                            ("reason_code", ""), ("result__isnull", True), ("status", "withheld")
                        ),
                        models.Q(
                            (
                                "reason_code__in",
                                ["duplicate", "unavailable", "protocol", "value", "qc", "reason"],
                            ),
                            ("result__isnull", True),
                            ("status", "rejected"),
                        ),
                        _connector="OR",
                    ),
                ),
                name="instrument_line_disposition",
            ),
        ),
        migrations.RunSQL(
            """
            CREATE TRIGGER instrument_attempt_immutable
                BEFORE UPDATE OR DELETE ON results_instrumentattempt
                FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
            CREATE TRIGGER instrument_line_immutable
                BEFORE UPDATE OR DELETE ON results_instrumentline
                FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

            -- A line cannot extend an existing receipt or point to a different study,
            -- author or revision. Keep the link even after a later correction.
            CREATE FUNCTION results_check_instrument_line() RETURNS trigger AS $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM results_instrumentattempt a
                    WHERE a.id = NEW.attempt_id AND NEW.line <= a.line_count + 1
                      AND (a.status = 'accepted') = (NEW.status = 'accepted')
                      AND (NEW.result_id IS NULL OR EXISTS (
                          SELECT 1 FROM results_result r
                          JOIN specimens_specimen s ON s.id = r.specimen_id
                          JOIN studies_visit v ON v.id = s.visit_id
                          JOIN studies_participant p ON p.id = v.participant_id
                          WHERE r.id = NEW.result_id AND r.revision = 1
                            AND r.entered_by_id = a.actor_id AND p.study_id = a.study_id
                      ))
                ) THEN
                    RAISE EXCEPTION 'Line does not belong to this instrument receipt';
                END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
            CREATE TRIGGER instrument_line_matches_receipt
                BEFORE INSERT ON results_instrumentline
                FOR EACH ROW EXECUTE FUNCTION results_check_instrument_line();

            -- A rejected attempt must have at least one failed row. Every numbered
            -- line must exist by commit, so later inserts cannot change its meaning.
            CREATE FUNCTION results_check_instrument_attempt() RETURNS trigger AS $$
            BEGIN
                IF NOT (
                    SELECT count(*) = NEW.line_count AND bool_or(status = NEW.status)
                    FROM results_instrumentline WHERE attempt_id = NEW.id
                ) THEN
                    RAISE EXCEPTION 'Incomplete instrument receipt';
                END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
            CREATE CONSTRAINT TRIGGER instrument_attempt_complete
                AFTER INSERT ON results_instrumentattempt DEFERRABLE INITIALLY DEFERRED
                FOR EACH ROW EXECUTE FUNCTION results_check_instrument_attempt();
            """,
            """
            DROP TRIGGER instrument_attempt_complete ON results_instrumentattempt;
            DROP FUNCTION results_check_instrument_attempt();
            DROP TRIGGER instrument_line_matches_receipt ON results_instrumentline;
            DROP FUNCTION results_check_instrument_line();
            DROP TRIGGER instrument_line_immutable ON results_instrumentline;
            DROP TRIGGER instrument_attempt_immutable ON results_instrumentattempt;
            """,
        ),
    ]
