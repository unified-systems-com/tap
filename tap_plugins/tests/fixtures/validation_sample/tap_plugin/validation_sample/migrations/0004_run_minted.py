"""The two run results move onto `RunMinted`: `run_id` becomes the mixin's `tap_run_id`.

The types inherit `tap_cares.runs.RunMinted` (req-tap-cares-run-id), which supplies the stamp
under core's reserved name. The field keeps its type and index, so this is a rename of the column
on each table and on its history table.
"""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("validation_sample", "0003_sample_reception"),
    ]

    operations = [
        migrations.RenameField(model_name=model, old_name="run_id", new_name="tap_run_id")
        for model in (
            "samplegreeting",
            "historicalsamplegreeting",
            "samplereception",
            "historicalsamplereception",
        )
    ]
