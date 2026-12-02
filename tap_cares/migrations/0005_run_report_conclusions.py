"""A run that closed before the report existed gets its conclusion from its status.

The data half of `0004_run_report` (req-tap-cares-run-report): `complete` concludes `complete`,
`failed` and `abandoned` conclude `failed` with their `failure_kind` (or `error`) as the reason, and
the report stays empty (owner ruling 2026-12-01, Q112e). It is a migration of its own because
PostgreSQL refuses to build an index in a transaction that still holds the trigger events these
updates queue (the upgrade lane on PR# 1459 - tap).
"""

from typing import Any

from django.db import migrations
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
        ("tap_cares", "0004_run_report"),
    ]

    operations = [
        migrations.RunPython(_conclude_closed_runs, _clear_conclusions),
    ]
