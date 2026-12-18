import django.core.validators
from django.conf import settings
from django.db import migrations, models

import studies.validators


class Migration(migrations.Migration):
    dependencies = [
        ("results", "0002_append_only"),
        ("specimens", "0004_discrepancy_history"),
        ("studies", "0005_result_formats"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="result",
            name="code",
            field=models.CharField(
                blank=True,
                db_default="",
                default="",
                max_length=40,
                validators=[
                    django.core.validators.RegexValidator(
                        "\\A[^\\W_][\\w./-]*\\Z",
                        "Use letters, numbers, periods, hyphens, slashes or underscores. Start with a letter or digit.",
                    ),
                    studies.validators.validate_export_text,
                ],
            ),
        ),
        migrations.AddField(
            model_name="result",
            name="qualitative",
            field=models.CharField(
                blank=True,
                db_default="",
                default="",
                max_length=100,
                validators=[studies.validators.validate_export_text],
            ),
        ),
        migrations.AlterField(
            model_name="result",
            name="decimal_places",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="result",
            name="number",
            field=models.DecimalField(blank=True, decimal_places=12, max_digits=24, null=True),
        ),
        migrations.AddConstraint(
            model_name="result",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("code", ""),
                        ("decimal_places__isnull", False),
                        ("number__isnull", False),
                        ("qualitative", ""),
                        models.Q(("unit", ""), _negated=True),
                    ),
                    models.Q(
                        ("decimal_places__isnull", True),
                        ("number__isnull", True),
                        ("unit", ""),
                        models.Q(
                            models.Q(("code", ""), models.Q(("qualitative", ""), _negated=True)),
                            models.Q(("qualitative", ""), models.Q(("code", ""), _negated=True)),
                            _connector="OR",
                        ),
                    ),
                    _connector="OR",
                ),
                name="result_one_observation",
            ),
        ),
        # A shape check alone cannot tie a code to the visit's own published list.
        # The specimen identity and published requirement are already immutable.
        migrations.RunSQL(
            """
            CREATE FUNCTION results_check_requirement() RETURNS trigger AS $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1
                    FROM specimens_specimen s
                    JOIN studies_visit v ON v.id = s.visit_id
                    JOIN studies_requirement r ON r.id = s.requirement_id AND r.plan_id = v.plan_id
                    WHERE s.id = NEW.specimen_id AND r.test_code = NEW.test_code AND r.unit = NEW.unit
                      AND (
                        (r.result_format = 'numeric' AND NEW.number IS NOT NULL)
                        OR (r.result_format = 'qualitative' AND btrim(NEW.qualitative) <> '')
                        OR (r.result_format = 'coded' AND NEW.code = ANY(r.allowed_codes))
                      )
                ) THEN
                    RAISE EXCEPTION 'Result does not match the original requirement';
                END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
            CREATE TRIGGER result_requirement BEFORE INSERT ON results_result
            FOR EACH ROW EXECUTE FUNCTION results_check_requirement();
            """,
            """
            DROP TRIGGER result_requirement ON results_result;
            DROP FUNCTION results_check_requirement();
            """,
        ),
    ]
