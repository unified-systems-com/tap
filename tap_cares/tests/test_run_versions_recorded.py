"""Versions carried before the adapter existed are recorded (Issue# 1717 - tap).

``collection_job`` 4 and 5 and ``emission_job`` 2 shipped in v0.6.4 with their rows converted by
``tap_cares`` migrations 0003 and 0005 and their versions never recorded. A grid created before
that release kept a catalog behind its rows, and the migration to ``collection_job`` 6 aborted on
it. Migration 0010 records the three versions through the adapter's ``carried_by`` form
(req-grid-entity-model-version rule 34), and 0011 then carries the type to 6.

The rows here are what such a grid holds: version 5 values under a catalog that says 3.
"""

from __future__ import annotations

import uuid
from importlib import import_module
from typing import Any, cast

import pytest
from django.db import connection, transaction
from django.db.migrations.loader import MigrationLoader

from tap_cares.models import CollectionJob
from tap_grid import model_version, version_migration
from tap_grid.models import BatchEvent

RECORDED = import_module("tap_cares.migrations.0010_run_versions_recorded")
VERSION_6 = import_module("tap_cares.migrations.0011_collection_job_version_6")

pytestmark = pytest.mark.django_db

#: A FLIP entry is opaque to a migration: it names the batch that asserted the field.
_STARTED, _ENQUEUED, _STATUS, _SUMMARY = ({"batch": name} for name in ("started", "enqueued", "status", "summary"))


@pytest.fixture(scope="module")
def historical(django_db_setup: Any, django_db_blocker: Any) -> Any:
    """The models as a migration sees them at 0011: what the adapter reads and writes rows through."""
    with django_db_blocker.unblock():
        loader = MigrationLoader(connection)
    return loader.project_state(("tap_cares", "0011_collection_job_version_6")).apps


def _job_from_before_the_run_convention(historical: Any) -> uuid.UUID:
    """A closed job as 0003 and 0005 left it: today's values, a FLIP map of version 3's fields."""
    from tap_grid.services import _create_node_internal

    result = _create_node_internal(
        "collection_job",
        {
            "name": "ran before v0.6.4",
            "status": "failed",
            "failure_kind": "error",
            "conclusion": "failed",
            "conclusion_reason": "error",
            "run_mode": "full",
        },
    )
    assert result.success, result.errors
    job_id = uuid.UUID(str(result.entity_id))
    # Through the historical model, as a migration writes: the row's own save path would stamp it.
    historical.get_model("tap_cares", "CollectionJob").objects.filter(entity_id=job_id).update(
        flip_map={"started_at": _STARTED, "enqueued_at": _ENQUEUED, "status": _STATUS, "summary": _SUMMARY}
    )
    return job_id


def _lag(type_slug: str, version: int) -> None:
    """Put the catalog where a grid created before v0.6.4 has it."""
    with transaction.atomic():
        model_version.set_applied_version(type_slug, version)


def _row(job_id: uuid.UUID) -> Any:
    return cast("Any", CollectionJob).all_objects.get(entity_id=job_id)


@pytest.mark.spec("req-grid-entity-model-version-34")
def test_a_lagging_grid_is_recorded_at_the_versions_its_rows_already_hold(historical: Any) -> None:
    job_id = _job_from_before_the_run_convention(historical)
    before = {f.attname: getattr(_row(job_id), f.attname) for f in CollectionJob._meta.concrete_fields}
    _lag("collection_job", 3)
    _lag("emission_job", 1)

    with transaction.atomic():
        RECORDED.forwards(historical, None)

    assert model_version.applied_version("collection_job") == 5
    assert model_version.applied_version("emission_job") == 2
    after = _row(job_id)
    # The FLIP entries follow the two steps' declarations (rule 31): the task's start takes the
    # entry of version 3's `started_at`, `started_at` takes the kickoff's, the conclusion takes the
    # status's, and the dropped summary's entry goes with it.
    assert after.flip_map == {
        "task_started_at": _STARTED,
        "started_at": _ENQUEUED,
        "enqueued_at": _ENQUEUED,
        "status": _STATUS,
        "conclusion": _STATUS,
    }
    changed = {
        name for name, value in before.items() if getattr(after, name) != value and name not in ("flip_map", "batch_id")
    }
    assert changed == set(), "no value of the row is converted a second time"
    events = BatchEvent.objects.filter(entity_id=job_id, metadata__reason=version_migration.REASON)
    assert sorted(e.metadata["to_version"] for e in events) == [4, 5], "each carried version is on the record"


@pytest.mark.spec("req-grid-entity-model-version-34")
def test_the_next_version_then_applies_where_it_aborted_before(historical: Any) -> None:
    _job_from_before_the_run_convention(historical)
    _lag("collection_job", 3)
    with pytest.raises(version_migration.VersionMigrationRefused, match="rows are at version 3"), transaction.atomic():
        VERSION_6.forwards(historical, None)

    with transaction.atomic():
        RECORDED.forwards(historical, None)
        VERSION_6.forwards(historical, None)
    assert model_version.applied_version("collection_job") == 6


@pytest.mark.spec("req-grid-entity-model-version-34")
def test_a_grid_created_at_the_declared_versions_is_left_alone(historical: Any) -> None:
    job_id = _job_from_before_the_run_convention(historical)
    flip = _row(job_id).flip_map
    with transaction.atomic():
        RECORDED.forwards(historical, None)
    assert model_version.applied_version("collection_job") == 6
    assert _row(job_id).flip_map == flip, "a grid already past the version has nothing carried"
    assert not BatchEvent.objects.filter(entity_id=job_id, metadata__reason=version_migration.REASON).exists()
