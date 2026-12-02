"""CollectionJob's stored rows move to the run states (req-tap-cares-run-collection-job).

The data half of `0002_collection_job_run_convention`. A database upgraded from a release before
this one has rows in the old states, so they are replaced in place, with each existing job made its
own owner: there is no dual-read period, and nothing reads the old values after this runs. It is a
migration of its own because PostgreSQL refuses to build an index in a transaction that still holds
the trigger events these updates queue (the upgrade lane on PR# 1459 - tap).
"""

from typing import Any

from django.db import migrations
from django.db.models import F

from tap.migration_transforms import Transform

# The old state -> the run state. READY folds into `running`: a queued run is `running` with
# `task_started_at` empty.
_STATES = {"READY": "running", "RUNNING": "running", "SUCCESSFUL": "complete", "FAILED": "failed"}
_BACK = {"running": "RUNNING", "complete": "SUCCESSFUL", "failed": "FAILED", "abandoned": "FAILED"}


# Old states whose task had started. Their task start is backfilled from `started_at` before the
# states fold, so a live RUNNING job is not read as queued by the mop-up (which times out a queued
# run differently) and history keeps the start it had. READY rows stay empty: their task never ran.
_STARTED = ("RUNNING", "SUCCESSFUL", "FAILED")


def _replace_states(apps: Any, schema_editor: Any) -> None:  # noqa: ARG001 - Django's RunPython signature
    for name in ("CollectionJob", "HistoricalCollectionJob"):
        model = apps.get_model("tap_cares", name)
        model.objects.filter(status__in=_STARTED, task_started_at__isnull=True).update(task_started_at=F("started_at"))
        # Then `started_at` takes RunMixin's meaning, the kickoff, which the old rows recorded as
        # `enqueued_at` (kickoff writes both). A row with no `enqueued_at` has no recorded kickoff.
        model.objects.update(started_at=F("enqueued_at"))
        for old, new in _STATES.items():
            model.objects.filter(status=old).update(status=new)
    apps.get_model("tap_cares", "CollectionJob").objects.filter(owner_job_id__isnull=True).update(
        owner_job_id=F("entity_id")
    )


def _restore_states(apps: Any, schema_editor: Any) -> None:  # noqa: ARG001 - Django's RunPython signature
    for name in ("CollectionJob", "HistoricalCollectionJob"):
        model = apps.get_model("tap_cares", name)
        model.objects.update(started_at=F("task_started_at"))
        for new, old in _BACK.items():
            model.objects.filter(status=new).update(status=old)


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0002_collection_job_run_convention"),
    ]

    operations = [
        migrations.RunPython(_replace_states, _restore_states),
    ]

    # The upgrade harness compares every stored value; these two are rewritten on purpose
    # (req-boot-upgrade-parity-3).
    tap_transforms = tuple(
        Transform(
            table=table,
            columns=("status", "started_at"),
            reason=(
                "the old states fold into the run states (READY and RUNNING to running, SUCCESSFUL to complete,"
                " FAILED to failed), and started_at takes RunMixin's kickoff from enqueued_at; the old task"
                " start moves to the added task_started_at (tap#1447)"
            ),
        )
        for table in ("tap_cares_collection_job", "tap_cares_historicalcollectionjob")
    )
