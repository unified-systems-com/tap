"""The run report (req-tap-cares-run-report, tap#1447 step 3): the schema half.

RunMixin gains `conclusion`, `conclusion_reason` and `report` on both owner job types, and
`CollectionJob.summary` and `.results` drop: they moved into the report. Both also gain
`declared_scopes`, the scope declaration core persists at declare time (owner ruling 2026-12-01,
Q112a). A run that already closed gets its conclusion from its status in
`0005_run_report_conclusions`, a migration of its own so the indexes this one adds are built before
any row is rewritten.
"""

from django.db import migrations, models

from tap.migration_transforms import Drop


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0003_collection_job_run_states"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="collectionjob",
            name="results",
        ),
        migrations.RemoveField(
            model_name="collectionjob",
            name="summary",
        ),
        migrations.RemoveField(
            model_name="historicalcollectionjob",
            name="results",
        ),
        migrations.RemoveField(
            model_name="historicalcollectionjob",
            name="summary",
        ),
        migrations.AddField(
            model_name="collectionjob",
            name="conclusion",
            field=models.CharField(blank=True, db_index=True, default="", max_length=16),
        ),
        migrations.AddField(
            model_name="collectionjob",
            name="conclusion_reason",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.AddField(
            model_name="collectionjob",
            name="report",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="collectionjob",
            name="declared_scopes",
            field=models.JSONField(blank=True, default=None, null=True),
        ),
        migrations.AddField(
            model_name="emissionjob",
            name="conclusion",
            field=models.CharField(blank=True, db_index=True, default="", max_length=16),
        ),
        migrations.AddField(
            model_name="emissionjob",
            name="conclusion_reason",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.AddField(
            model_name="emissionjob",
            name="report",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="emissionjob",
            name="declared_scopes",
            field=models.JSONField(blank=True, default=None, null=True),
        ),
        migrations.AddField(
            model_name="historicalcollectionjob",
            name="conclusion",
            field=models.CharField(blank=True, db_index=True, default="", max_length=16),
        ),
        migrations.AddField(
            model_name="historicalcollectionjob",
            name="conclusion_reason",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.AddField(
            model_name="historicalcollectionjob",
            name="report",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="historicalcollectionjob",
            name="declared_scopes",
            field=models.JSONField(blank=True, default=None, null=True),
        ),
        migrations.AddField(
            model_name="historicalemissionjob",
            name="conclusion",
            field=models.CharField(blank=True, db_index=True, default="", max_length=16),
        ),
        migrations.AddField(
            model_name="historicalemissionjob",
            name="conclusion_reason",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.AddField(
            model_name="historicalemissionjob",
            name="report",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="historicalemissionjob",
            name="declared_scopes",
            field=models.JSONField(blank=True, default=None, null=True),
        ),
    ]

    # Dropping these loses what a run before the report wrote in them: its one-line summary and its
    # error/warn/info lists. They are not carried into the report, which stays empty for such a run
    # (owner ruling 2026-12-01, Q112e). The drop is declared so the upgrade harness checks it rather
    # than failing it (owner ruling 2026-12-02, Q121a; req-boot-upgrade-parity-8).
    tap_transforms = tuple(
        Drop(
            table=table,
            columns=("summary", "results"),
            reason=(
                "the run report replaces summary and results; a run closed before it keeps its status and"
                " conclusion, and its old summary text and result lists are dropped (Q112e, Q121a, tap#1447)"
            ),
        )
        for table in ("tap_cares_collection_job", "tap_cares_historicalcollectionjob")
    )
