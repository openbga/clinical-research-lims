import django.contrib.postgres.fields
import django.core.validators
from django.db import migrations, models

import studies.validators


class Migration(migrations.Migration):
    dependencies = [
        ("studies", "0004_transfer_text"),
    ]

    operations = [
        migrations.AddField(
            model_name="requirement",
            name="allowed_codes",
            field=django.contrib.postgres.fields.ArrayField(
                base_field=models.CharField(
                    max_length=40,
                    validators=[
                        django.core.validators.RegexValidator(
                            "\\A[^\\W_][\\w./-]*\\Z",
                            "Use letters, numbers, periods, hyphens, slashes or underscores. Start with a letter or digit.",
                        ),
                        studies.validators.validate_export_text,
                    ],
                ),
                blank=True,
                db_default=[],
                default=list,
                error_messages={"item_invalid": "Check the code on line %(nth)s."},
                size=100,
            ),
        ),
        migrations.AddField(
            model_name="requirement",
            name="result_format",
            field=models.CharField(
                choices=[
                    ("numeric", "Numeric"),
                    ("qualitative", "Qualitative"),
                    ("coded", "Coded"),
                ],
                db_default="numeric",
                default="numeric",
                max_length=11,
            ),
        ),
        migrations.AlterField(
            model_name="requirement",
            name="unit",
            field=models.CharField(
                blank=True, max_length=30, validators=[studies.validators.validate_export_text]
            ),
        ),
        migrations.AddConstraint(
            model_name="requirement",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("allowed_codes__len", 0),
                        ("result_format", "numeric"),
                        models.Q(("unit", ""), _negated=True),
                    ),
                    models.Q(
                        ("allowed_codes__len", 0), ("result_format", "qualitative"), ("unit", "")
                    ),
                    models.Q(
                        ("allowed_codes__len__range", (1, 100)),
                        ("result_format", "coded"),
                        ("unit", ""),
                    ),
                    _connector="OR",
                ),
                name="study_requirement_result_format",
            ),
        ),
    ]
