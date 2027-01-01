"""`RunConfiguration` gains `stamp_dimensions` (req-tap-cares-runconfig-stamp-dimensions).

Schema only: the column is nullable with no default, and no migration sets it on any stored
configuration. A null field stamps nothing, so no configuration needs a value and there is no data
step (req-tap-cares-runconfig-stamp-dimensions-10). The version the field belongs to is applied by
``0036_run_configuration_version_7``.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0034_history_subject_index"),
    ]

    operations = [
        migrations.AddField(
            model_name="historicalrunconfiguration",
            name="stamp_dimensions",
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="runconfiguration",
            name="stamp_dimensions",
            field=models.JSONField(blank=True, null=True),
        ),
    ]
