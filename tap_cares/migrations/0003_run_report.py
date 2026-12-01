"""The run report (req-tap-cares-run-report, tap#1447 step 3).

RunMixin gains `conclusion`, `conclusion_reason` and `report` on both owner job types, and
`CollectionJob.summary` and `.results` drop: they moved into the report. A run that already closed
gets its conclusion from its status, which is what that status meant before the report existed:
`complete` concludes `complete`, `failed` and `abandoned` conclude `failed` with their
`failure_kind` (or `error`) as the reason. Its report stays empty; nothing it stored can fill it
(owner ruling 2026-12-01, Q112e). Both also gain `declared_scopes`, the scope declaration core
persists at declare time (owner ruling 2026-12-01, Q112a).
"""

from typing import Any

from django.db import migrations, models
from django.db.models import F, Value
from django.db.models.functions import Coalesce, NullIf


def _conclude_closed_runs(apps: Any, schema_editor: Any) -> None:  # noqa: ARG001 - Django's RunPython signature
    for name in ("CollectionJob", "HistoricalCollectionJob", "EmissionJob", "HistoricalEmissionJob"):
        model = apps.get_model("tap_cares", name)
        model.objects.filter(status="complete").update(conclusion="complete", conclusion_reason="")
        model.objects.filter(status__in=("failed", "abandoned")).update(
            conclusion="failed",
            conclusion_reason=Coalesce(NullIf(F("failure_kind"), Value("")), Value("error")),
        )


def _clear_conclusions(apps: Any, schema_editor: Any) -> None:  # noqa: ARG001 - Django's RunPython signature
    for name in ("CollectionJob", "HistoricalCollectionJob", "EmissionJob", "HistoricalEmissionJob"):
        apps.get_model("tap_cares", name).objects.update(conclusion="", conclusion_reason="")


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0002_collection_job_run_convention"),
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
        migrations.RunPython(_conclude_closed_runs, _clear_conclusions),
    ]
