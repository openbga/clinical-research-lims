from django.db import migrations, models

import studies.validators


class Migration(migrations.Migration):
    dependencies = [
        ("studies", "0003_visit_status"),
    ]

    operations = [
        migrations.AlterField(
            model_name="protocol",
            name="label",
            field=models.CharField(
                max_length=60,
                validators=[studies.validators.validate_export_text],
                verbose_name="protocol version",
            ),
        ),
        migrations.AlterField(
            model_name="requirement",
            name="specimen_type",
            field=models.CharField(
                max_length=80, validators=[studies.validators.validate_export_text]
            ),
        ),
        migrations.AlterField(
            model_name="requirement",
            name="unit",
            field=models.CharField(
                max_length=30, validators=[studies.validators.validate_export_text]
            ),
        ),
        migrations.AlterField(
            model_name="visitplan",
            name="name",
            field=models.CharField(
                max_length=80,
                validators=[studies.validators.validate_export_text],
                verbose_name="visit name",
            ),
        ),
        migrations.AlterField(
            model_name="visitplan",
            name="timepoint",
            field=models.CharField(
                blank=True,
                max_length=60,
                validators=[studies.validators.validate_export_text],
                verbose_name="time point",
            ),
        ),
    ]
